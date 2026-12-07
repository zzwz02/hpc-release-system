"""Independent component validation records, readable alongside compatibility inventory."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Response

from app.core.context import AppContext
from app.modules.release_lifecycle.deps import (
    get_app_context,
    get_db,
    require_capability,
    require_tab_access,
)
from app.modules.release_lifecycle.qa import component_compatibility_service as service

router = APIRouter(tags=["component-compatibility"])
reader = require_tab_access("dependencies")
writer = require_capability("qa.edit")


@router.get("/api/component-compatibility/components")
def components(
    response: Response,
    user: dict = Depends(reader),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return service.components(
        conn, user=user["username"], role=user["role"], cache=ctx.compat_preview_cache
    )


@router.get("/api/qa/component-compatibility")
def reports(
    response: Response,
    user: dict = Depends(reader),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return service.list_reports(conn)


@router.post("/api/qa/component-compatibility")
def create(
    body: dict,
    user: dict = Depends(writer),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return service.create(
        conn, body, user=user["username"], role=user["role"], cache=ctx.compat_preview_cache
    )


@router.get("/api/qa/component-compatibility/{report_id}")
def detail(
    report_id: int,
    response: Response,
    user: dict = Depends(reader),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return service.get_report(conn, report_id)


@router.post("/api/qa/component-compatibility/{report_id}/apps/{app_id}")
def save_app(
    report_id: int,
    app_id: str,
    body: dict,
    user: dict = Depends(writer),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.save_app(conn, report_id, app_id, body, user=user["username"], role=user["role"])
