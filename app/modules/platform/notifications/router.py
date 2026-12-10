"""Notification settings (one DingTalk robot per kind) and poller status."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.core.context import AppContext
from app.modules.platform.deps import get_app_context, get_db, require_capability
from app.modules.platform.notifications import service

router = APIRouter(prefix="/api/platform/notifications", tags=["notifications"])
require_manage = require_capability("notification.manage", message="RM role required")


@router.get("/status")
def notification_status(
    _user: dict = Depends(require_manage),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    poller = ctx.notification_poller
    if poller is None:
        return {"enabled": False, "last_check": "", "errors": {}}
    return dict(poller.status())


@router.get("/channels")
def list_channels(
    _user: dict = Depends(require_manage),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {"channels": service.list_settings(conn)}


@router.post("/channels/save")
def save_channel(
    body: dict,
    user: dict = Depends(require_manage),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    channel = service.save_settings(
        conn,
        body["kind"],
        enabled=bool(body.get("enabled")),
        access_token=body.get("access_token"),
        secret=body.get("secret"),
        at_user_ids=list(body.get("at_user_ids") or []),
        user=user["username"],
        role=user["role"],
    )
    return {"channel": channel}


@router.post("/channels/test")
def test_channel(
    body: dict,
    user: dict = Depends(require_manage),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    service.send_test(conn, body["kind"], user=user["username"])
    return {"ok": True}
