"""Admin router — user/role management and platform database reset."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request

from app.core.api.errors import DomainValidationError
from app.core.context import AppContext
from app.modules.platform.admin import service
from app.modules.platform.deps import get_app_context, get_db, require_capability

router = APIRouter(prefix="/api/platform/admin", tags=["admin"])
require_admin_access = require_capability("admin.manage", message="Admin role required")


def get_users(
    _user: dict = Depends(require_admin_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Return all users."""
    return {"users": service.list_users(conn)}


router.add_api_route("/users", get_users, methods=["GET"])


async def post_set_role(
    request: Request,
    user: dict = Depends(require_admin_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Update a user's role."""
    body = await request.json()
    if not body.get("username") or not body.get("role"):
        raise DomainValidationError("username 和 role 均为必填")
    service.update_user_role(
        conn,
        body["username"],
        role=body["role"],
        actor=user["username"],
    )
    return {"ok": True}


router.add_api_route("/users/set-role", post_set_role, methods=["POST"])


async def post_clear_db(
    request: Request,
    user: dict = Depends(require_admin_access),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    """Clear all business data after password re-verification."""
    body = await request.json()
    if body.get("confirm") not in {"清空数据库", "CLEAR_DATABASE"}:
        raise DomainValidationError("确认文本必须是：清空数据库 或 CLEAR_DATABASE")
    backup_name = service.clear_business_data(
        conn,
        password=str(body.get("password") or ""),
        actor=user["username"],
        business_clear_hooks=ctx.business_clear_hooks,
    )
    return {"ok": True, "backup": backup_name}


router.add_api_route("/clear-db", post_clear_db, methods=["POST"])
