"""Admin service — user/role management and platform-scoped database reset."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from app.core.api.errors import AuthzError, DomainValidationError, NotFoundError
from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.db.sqlite import backup_sqlite, transaction
from app.core.security.passwords import hash_password, verify_password
from app.core.timeutil import beijing_timestamp
from app.modules.platform.admin import audit_repo
from app.modules.platform.auth import repo as auth_repo
from app.modules.platform.auth import service as auth_service
from app.modules.platform.auth.permissions import ROLES
from app.modules.platform.wiki import repo as wiki_repo


def _backup_database() -> Path:
    """Create a timestamped SQLite backup file beside the main DB."""
    stamp = time.strftime("%Y%m%d%H%M%S")
    backup = settings.db_path.parent / f"release_system_admin_backup_{stamp}.sqlite"
    if settings.db_path.exists():
        backup_sqlite(settings.db_path, backup)
    return backup


def list_users(conn: sqlite3.Connection) -> list[dict]:
    """Return all users."""
    return auth_repo.list_users(conn)


def create_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    role: str,
    actor: str,
) -> dict:
    """Create (or reset) a local user."""
    with transaction(conn):
        auth_repo.upsert_user(
            conn,
            username=username,
            password_hash=hash_password(password),
            role=role,
        )
    return {"ok": True}


def update_user_role(
    conn: sqlite3.Connection,
    username: str,
    *,
    role: str,
    actor: str,
) -> None:
    """Update a user's role."""
    if role not in ROLES:
        raise DomainValidationError(f"无效角色：{role}，合法值为 {sorted(ROLES)}")
    existing = auth_repo.get_user(conn, username)
    if not existing:
        raise NotFoundError(f"用户不存在：{username}")
    old_role = existing["role"]
    with transaction(conn):
        auth_repo.update_user_role(conn, username, role=role)
        audit_repo.log_audit(
            conn,
            f"修改用户角色：{username}  {old_role} → {role}",
            ts=beijing_timestamp(),
            user=actor,
            role="Admin",
            event="set_user_role",
            detail=[{"field": "role", "label": "角色", "old": old_role, "new": role}],
        )


def delete_user(conn: sqlite3.Connection, username: str, *, actor: str) -> None:
    """Delete a user (not currently exposed)."""
    raise NotImplementedError


def clear_business_data(
    conn: sqlite3.Connection,
    *,
    password: str,
    actor: str,
    business_clear_hooks: Iterable[Callable[[sqlite3.Connection], None]] = (),
) -> str:
    """Clear platform + registered business tables after verifying admin password."""
    if not password:
        raise AuthzError("清空数据库需要重新输入 admin 密码")

    stored_hash = auth_repo.get_password_hash(conn, actor)
    if stored_hash is None or not verify_password(password, stored_hash):
        raise AuthzError("admin 密码不正确")

    # Release the connection before backup copy.
    conn.close()
    backup = _backup_database()

    # Re-open a fresh connection for the clear operation.
    fresh_conn = open_main_db(settings.db_path)
    try:
        with transaction(fresh_conn):
            for hook in business_clear_hooks:
                hook(fresh_conn)
            wiki_repo.clear_all_wiki(fresh_conn)
            audit_repo.clear_all_audit(fresh_conn)
            auth_service.ensure_default_users(fresh_conn)
            audit_repo.log_audit(
                fresh_conn,
                "数据库已清空，默认账号已保留",
                ts=beijing_timestamp(),
                user=actor,
                role="Admin",
            )
    finally:
        fresh_conn.close()

    return backup.name
