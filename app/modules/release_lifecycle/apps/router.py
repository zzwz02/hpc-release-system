"""App catalog, page state, historical lookup, app_info sync, and dependencies."""

from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Depends, Query, Request, Response

from app.core.api.errors import AuthzError
from app.core.context import AppContext
from app.modules.platform.public import has_capability
from app.modules.release_lifecycle.apps import (
    catalog_service,
    delete_service,
    lookup_service,
    state_service,
    sync_service,
)
from app.modules.release_lifecycle.cicd.ci_auth import owner_lookup_identity
from app.modules.release_lifecycle.deps import (
    get_app_context,
    get_db,
    require_capability,
    require_login,
    require_tab_access,
)

router = APIRouter(tags=["apps"])
require_rm = require_capability("release.manage", message="RM role required")
require_sync = require_capability("app.app_info.sync", message="无权同步 app_info")
require_dependencies_tab = require_tab_access("dependencies", message="无权查看组件依赖")
require_lookup_tab = require_tab_access("lookup", message="无权查看历史查询")
require_admin_manage = require_capability("admin.manage", message="Admin role required")


@router.get("/api/state")
def api_state(
    release_id: str = Query(default=""),
    include_allowed_actions: bool = Query(default=False),
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Return full page-state payload for the given (or latest) release."""
    return state_service.get_state(
        conn,
        user=user,
        release_id_param=release_id,
        include_allowed_actions=include_allowed_actions,
    )


@router.get("/api/apps/owner-lookup")
def api_apps_owner_lookup(
    git_url: str = Query(...),
    branch: str = Query(...),
    user: dict = Depends(owner_lookup_identity),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return state_service.lookup_latest_app_owner(conn, git_url=git_url, branch=branch)


@router.get("/api/apps/audit")
def api_app_audit(
    app_id: str = Query(...),
    release_id: str = Query(default=""),
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {
        "entries": state_service.get_app_audit(
            conn,
            app_id=app_id,
            release_id=release_id,
            username=user["username"],
            role=user["role"],
        )
    }


@router.get("/api/apps/detail")
def api_app_detail(
    app_id: str = Query(...),
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return catalog_service.app_detail(conn, app_id)


@router.post("/api/apps/profile")
def api_app_profile(
    body: dict,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    app = catalog_service.update_profile(
        conn,
        body["app_id"],
        body.get("fields") or {},
        user=user["username"],
        role=user["role"],
    )
    return {"app": app}


@router.get("/api/apps/app-info/version")
def api_app_info_version(
    version_id: int = Query(...),
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {"version": catalog_service.get_version_summary(conn, version_id)}


@router.post("/api/apps/app-info/sync")
def api_app_info_sync(
    body: dict,
    user: dict = Depends(require_sync),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    app = catalog_service.get_app_or_raise(conn, body["app_id"])
    if not has_capability(user["role"], "release.manage") and not catalog_service.is_owner(
        app, user["username"]
    ):
        raise AuthzError("只能同步自己负责的 App")
    return sync_service.sync_app(
        conn, app["id"], user=user["username"], force=bool(body.get("force"))
    )


@router.post("/api/apps/app-info/sync-all")
def api_app_info_sync_all(
    body: dict,
    user: dict = Depends(require_rm),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return sync_service.start_sync_all(
        conn,
        release_id=str(body.get("release_id") or ""),
        user=user["username"],
        job_registry=ctx.app_info_sync_jobs,
    )


@router.get("/api/apps/app-info/sync-status")
def api_app_info_sync_status(
    user: dict = Depends(require_rm),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return {
        "apps": sync_service.sync_status(conn),
        "job": sync_service.sync_all_state(ctx.app_info_sync_jobs),
    }


@router.get("/api/apps/dependencies")
def api_dependencies(
    user: dict = Depends(require_dependencies_tab),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return catalog_service.dependency_overview(conn, "development")


@router.get("/api/qa/lookup/latest-running")
def latest_running_releases(
    response: Response,
    user: dict = Depends(require_lookup_tab),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return lookup_service.latest_running_releases(conn)


@router.get("/api/lookup/latest-running/export")
def export_latest_running(
    component: str = Query(default=""),
    arch: str = Query(default=""),
    os: str = Query(default=""),
    chip: str = Query(default=""),
    search: str = Query(default=""),
    user: dict = Depends(require_lookup_tab),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    return Response(
        lookup_service.export_latest_running_csv(
            conn, component=component, arch=arch, os=os, chip=chip, search=search
        ),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="compatibility.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/qa/lookup/releases")
def published_releases(
    user: dict = Depends(require_lookup_tab),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {"releases": lookup_service.published_releases(conn)}


@router.get("/api/qa/lookup/release")
def published_apps(
    release_id: str = Query(...),
    user: dict = Depends(require_lookup_tab),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return lookup_service.published_apps(conn, release_id)


@router.get("/api/qa/lookup/app-info")
def app_info_source(
    image: str = Query(...),
    commit_id: str = Query(...),
    release_id: str = Query(default=""),
    app_id: str = Query(default=""),
    publication_key: str = Query(default=""),
    user: dict = Depends(require_lookup_tab),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    document = lookup_service.app_info_source(
        conn,
        image,
        commit_id,
        release_id=release_id,
        app_id=app_id,
        publication_key=publication_key,
    )
    return Response(
        json.dumps(document, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": 'inline; filename="app_info.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/qa/lookup/image")
def lookup_image(
    response: Response,
    image: str = Query(...),
    user: dict = Depends(require_lookup_tab),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return lookup_service.by_image(conn, image)


@router.post("/api/qa/lookup/images")
def lookup_images(
    body: dict,
    response: Response,
    user: dict = Depends(require_lookup_tab),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return lookup_service.batch_images(conn, body.get("images"))


@router.post("/api/apps/delete")
async def api_admin_delete_app(
    request: Request,
    user: dict = Depends(require_admin_manage),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Delete an app globally after confirmation (hosted in apps until Phase 4)."""
    body = await request.json()
    return delete_service.delete_app(
        conn,
        body.get("app_id", ""),
        confirm=body.get("confirm", ""),
        actor=user["username"],
    )
