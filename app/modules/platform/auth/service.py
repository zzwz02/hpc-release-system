"""Authentication service — local login, LDAP login, logout, session management.

Zero raw SQL; all DB access goes through ``app.modules.platform.auth.repo`` and
``app.modules.platform.admin.audit_repo``.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.core import runtime_config
from app.core.api.errors import DomainValidationError
from app.core.db.sqlite import transaction
from app.core.security.passwords import DEFAULT_USERS, hash_password, verify_password
from app.core.timeutil import beijing_timestamp
from app.integrations import ldap as ldap_integration
from app.modules.platform.admin.audit_repo import log_audit
from app.modules.platform.auth import permissions, repo


def ensure_default_users(conn: sqlite3.Connection) -> None:
    """Recreate the default test accounts if missing."""
    for username, password, role in DEFAULT_USERS:
        repo.insert_default_user(
            conn,
            username=username,
            password_hash=hash_password(password),
            role=role,
        )


def ensure_admin_user(
    conn: sqlite3.Connection,
    *,
    password_file: Path,
) -> str:
    """Ensure the local admin account exists.

    HPC_ADMIN_PASSWORD > admin_password.local > generated password file.
    """
    if repo.get_user(conn, "admin"):
        return "existing"
    password = os.environ.get("HPC_ADMIN_PASSWORD", "")
    source = "HPC_ADMIN_PASSWORD"
    if not password:
        if password_file.exists():
            raw = password_file.read_text(encoding="utf-8")
            for line in raw.splitlines():
                if line.startswith("password="):
                    password = line.split("=", 1)[1].strip()
                    break
            source = "admin_password.local"
        else:
            password = secrets.token_urlsafe(24)
            password_file.write_text(
                f"username=admin\npassword={password}\n",
                encoding="utf-8",
            )
            source = "generated"
    repo.insert_user(
        conn,
        username="admin",
        password_hash=hash_password(password),
        role="Admin",
        auth_source="local",
        display_name="Admin",
    )
    conn.commit()
    return source


def ldap_status() -> dict:
    """Return LDAP enabled flag and URI without validating remaining keys."""
    return ldap_integration.ldap_status()


def login(conn: sqlite3.Connection, username: str, password: str) -> dict:
    """Verify local credentials and create a session."""
    stored_hash = repo.get_password_hash(conn, username)
    if stored_hash is None or not verify_password(password, stored_hash):
        return {"ok": False}
    token = secrets.token_urlsafe(32)
    repo.create_session(
        conn,
        token=token,
        username=username,
        created_at=beijing_timestamp(),
    )
    conn.commit()
    return {"ok": True, "token": token}


def login_ldap(
    conn: sqlite3.Connection,
    username: str,
    display_name: str,
    groups: list[str],
) -> str:
    """Ensure an LDAP-authenticated user exists, then return a session token."""
    ensure_ldap_user(conn, username, display_name, groups)
    token = secrets.token_urlsafe(32)
    with transaction(conn):
        repo.create_session(
            conn,
            token=token,
            username=username,
            created_at=beijing_timestamp(),
        )
    return token


def authenticate_ldap(
    conn: sqlite3.Connection,
    username: str,
    password: str,
) -> str:
    """Verify username/password against LDAP and return a website session token."""
    try:
        uname, display, groups = ldap_integration.authenticate(
            username,
            password,
            ldap_config=ldap_integration.current_ldap_config(),
        )
    except RuntimeError as exc:
        raise DomainValidationError(str(exc)) from exc
    return login_ldap(conn, uname, display, groups)


def verify_local_or_ldap_credentials(
    conn: sqlite3.Connection,
    username: str,
    password: str,
) -> dict:
    """Verify credentials without opening a website session; return user dict."""
    uname = (username or "").strip()
    if not uname or not password:
        raise PermissionError("用户名和密码不能为空")
    if ldap_integration.ldap_status().get("enabled"):
        try:
            resolved, display, groups = ldap_integration.authenticate(
                uname,
                password,
                ldap_config=ldap_integration.current_ldap_config(),
            )
        except RuntimeError as exc:
            raise DomainValidationError(str(exc)) from exc
        ensure_ldap_user(conn, resolved, display, groups)
    else:
        stored_hash = repo.get_password_hash(conn, uname)
        if stored_hash is None or not verify_password(password, stored_hash):
            raise PermissionError("用户名或密码不正确")
        resolved = uname
    user = repo.get_user(conn, resolved)
    if not user:
        raise PermissionError("账号不存在")
    return user


def ensure_ldap_user(
    conn: sqlite3.Connection,
    username: str,
    display_name: str,
    groups: list[str],
) -> None:
    """Provision a first-time LDAP user (role from groups) or refresh display_name."""
    with transaction(conn):
        existing = repo.get_user(conn, username)
        if not existing:
            initial_role = permissions.ldap_role_from_groups(groups)
            repo.insert_user(
                conn,
                username=username,
                password_hash="",
                role=initial_role,
                auth_source="ldap",
                display_name=display_name,
            )
            log_audit(
                conn,
                f"域账号首次登录，自动创建 {initial_role} 用户：{username}",
                ts=beijing_timestamp(),
                user=username,
                role=initial_role,
                event="ldap_first_login",
                detail={"groups": list(groups or [])},
            )
        elif display_name and (existing.get("display_name") or "") != display_name:
            repo.update_display_name(conn, username, display_name=display_name)


def logout(conn: sqlite3.Connection, token: str) -> None:
    """Invalidate a session token."""
    if token:
        repo.delete_session(conn, token)
        conn.commit()


def whoami(conn: sqlite3.Connection, token: str | None) -> dict | None:
    """Return user info for a session token, or None if no valid session."""
    if not token:
        return None
    return repo.get_session(conn, token)


def change_password(
    conn: sqlite3.Connection,
    username: str,
    old_password: str,
    new_password: str,
) -> None:
    """Change a user's local password."""
    if not new_password:
        raise ValueError("新密码不能为空")
    stored_hash = repo.get_password_hash(conn, username)
    if stored_hash is None or not verify_password(old_password, stored_hash):
        raise PermissionError("原密码不正确")
    repo.update_password_hash(conn, username, password_hash=hash_password(new_password))
    conn.commit()


def jira_username_for_user(user: Mapping[str, Any]) -> str:
    """Map an Owner's site login to Jira without changing the audit identity."""
    username = str(user.get("username") or "")
    if user.get("role") != "Owner":
        return username
    return str(runtime_config.section("jira_agent_users").get(username, "") or username)
