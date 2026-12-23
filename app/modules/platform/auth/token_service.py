"""Account API tokens service."""

from __future__ import annotations

import sqlite3

from app.core.api.errors import ApiError, AuthzError
from app.core.db.sqlite import transaction
from app.core.security.tokens import generate_token, hash_token, token_hint
from app.core.timeutil import beijing_timestamp
from app.modules.platform.admin import audit_repo
from app.modules.platform.auth import repo
from app.modules.platform.auth.permissions import roles_for_capability

TOKEN_PREFIX = "rsapi_"
MAX_ACTIVE_TOKENS = 5
CI_ROLES = frozenset(roles_for_capability("ci.automation"))
CI_OPERATIONS = frozenset(
    {"owner_lookup", "release_check", "failure_report", "test_results", "release_gate_failure", "build_dedup", "coverage_event"}
)


def list_tokens_for_user(conn: sqlite3.Connection, user: dict) -> dict:
    """Return non-secret token metadata and CI eligibility for *user*."""
    return {
        "tokens": repo.list_tokens(conn, user["username"]),
        "ci_allowed": user["role"] in CI_ROLES,
    }


def create(conn: sqlite3.Connection, user: dict, name: str) -> dict:
    name = name.strip()
    if not name or len(name) > 60:
        raise ValueError("Token 名称需为 1 至 60 个字符")
    token = generate_token(TOKEN_PREFIX)
    now = beijing_timestamp()
    with transaction(conn, immediate=True):
        current = repo.get_user(conn, user["username"])
        if not current:
            raise PermissionError("账号已不存在，请重新登录")
        if repo.active_count(conn, user["username"]) >= MAX_ACTIVE_TOKENS:
            raise ApiError(409, "最多保留 5 个有效 Token，请先撤销不再使用的 Token")
        token_id = repo.insert_token(
            conn,
            user["username"],
            name,
            hash_token(token),
            token_hint(token, TOKEN_PREFIX),
            now,
        )
        audit_repo.log_audit(
            conn,
            "创建平台 API Token",
            ts=now,
            user=user["username"],
            role=current["role"],
            event="api_token.create",
            detail={"token_id": token_id},
        )
    created = repo.get_token(conn, token_id, user["username"])
    assert created is not None
    return {**created, "token": token}


def revoke(conn: sqlite3.Connection, user: dict, token_id: int) -> dict:
    with transaction(conn, immediate=True):
        token = repo.get_token(conn, token_id, user["username"])
        if not token:
            raise ApiError(404, "Token 不存在")
        if not token["revoked_at"]:
            now = beijing_timestamp()
            repo.revoke_token(conn, token_id, user["username"], now)
            audit_repo.log_audit(
                conn,
                "撤销平台 API Token",
                ts=now,
                user=user["username"],
                role=user["role"],
                event="api_token.revoke",
                detail={"token_id": token_id},
            )
    updated = repo.get_token(conn, token_id, user["username"])
    assert updated is not None
    return updated


def delete(conn: sqlite3.Connection, user: dict, token_id: int) -> None:
    with transaction(conn, immediate=True):
        token = repo.get_token(conn, token_id, user["username"])
        if not token:
            raise ApiError(404, "Token 不存在")
        if not token["revoked_at"]:
            raise ApiError(409, "请先撤销 Token，再删除")
        repo.delete_revoked_token(conn, token_id, user["username"])
        audit_repo.log_audit(
            conn,
            "删除已撤销的平台 API Token",
            ts=beijing_timestamp(),
            user=user["username"],
            role=user["role"],
            event="api_token.delete",
            detail={
                "token_id": token_id,
                "name": token["name"],
                "token_hint": token["token_hint"],
                "created_at": token["created_at"],
                "revoked_at": token["revoked_at"],
                "last_used_at": token["last_used_at"],
                "last_operation": token["last_operation"],
            },
        )


def authenticate(conn: sqlite3.Connection, authorization: str, operation: str) -> dict:
    if operation not in CI_OPERATIONS:
        raise AuthzError("平台 Token 不支持此操作")
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token.startswith(TOKEN_PREFIX) or len(token) > 128:
        raise PermissionError("需要平台 API Token")
    # Re-read the role and revocation state on every request; no permission cache.
    with transaction(conn, immediate=True):
        identity = repo.authenticate_token(conn, hash_token(token))
        if not identity:
            raise PermissionError("平台 API Token 无效或已撤销")
        if identity["role"] not in CI_ROLES:
            raise AuthzError("当前账号角色不能调用 CI 自动化接口")
        repo.touch_token(conn, identity["token_id"], beijing_timestamp(), operation)
    return identity
