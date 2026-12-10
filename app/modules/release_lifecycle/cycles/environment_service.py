"""Cycle environment service (RM edits while signup is open)."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.modules.platform.public import log_audit
from app.modules.release_lifecycle.cycles import crud_service
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles.domain import phases


def save_environment(
    conn: sqlite3.Connection,
    release_id: str,
    rows: list[dict[str, Any]],
    *,
    user: str,
    role: str,
) -> list[dict[str, Any]]:
    """Replace the cycle environment (only while signup is open)."""
    crud_service.require_rm(role)
    release = crud_service.get_release(conn, release_id)
    phases.require_can(release, "edit_environment", "报名已截止，当月环境已冻结")
    clean = []
    for row in rows:
        component = str(row.get("component") or "").strip()
        if not component:
            continue
        clean.append(
            {
                "component": component,
                "version": str(row.get("version") or "").strip(),
                "note": str(row.get("note") or "").strip(),
            }
        )
    with transaction(conn):
        releases_repo.replace_environment(conn, release_id, clean)
        log_audit(
            conn,
            "更新当月环境：" + "，".join(f"{r['component']} {r['version']}".strip() for r in clean),
            ts=beijing_timestamp(),
            user=user,
            role=role,
            release_id=release_id,
            event="update_environment",
            detail=clean,
        )
    return releases_repo.list_environment(conn, release_id)
