"""CICD router — task, request, and delivery workflow endpoints."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query, Request

from app.modules.platform.public import has_capability
from app.modules.release_lifecycle.apps.domain.access_actions import cicd_request_allowed_actions
from app.modules.release_lifecycle.apps.domain.app_profile import DOC_TARGETS
from app.modules.release_lifecycle.cicd import delivery_service, request_service, task_service
from app.modules.release_lifecycle.cicd.domain.cicd_config import CICD_REPO_TYPE_DEFAULT
from app.modules.release_lifecycle.cicd.domain.cicd_requests import lifecycle_fields
from app.modules.release_lifecycle.deps import get_db, require_capability, require_login

task_service.register_jira_db_lookup()

router = APIRouter(prefix="/api/cicd", tags=["cicd"])

require_cicd_submit = require_capability(
    "cicd.request.submit",
    message="只有 Owner、RM 可以提交 CICD 任务申请",
)
require_cicd_fetch_preview = require_capability(
    "cicd.request.submit",
    message="只有 Owner、RM 可以预览 Gerrit app_info",
)
require_cicd_first_create = require_capability(
    "cicd.request.submit",
    message="只有 Owner、RM 可以发起 CICD-first 建 app",
)
require_cicd_approve = require_capability(
    "cicd.request.approve",
    message="只有 RM 可以审批",
)
require_cicd_reject = require_capability(
    "cicd.request.reject",
    message="只有 RM 可以拒绝",
)
require_cicd_cancel = require_capability(
    "cicd.request.cancel",
    message="只有提交人或 RM 可以取消申请",
)
require_delivery_view = require_capability(
    "cicd.delivery.view",
    message="无权访问交付列表",
)
require_delivery_confirm = require_capability(
    "cicd.delivery.confirm",
    message="只有 SPD、RM 可以标记已交付",
)
require_delivery_return = require_capability(
    "cicd.delivery.return",
    message="只有 SPD 可以退回交付申请",
)
require_delivery_redispatch = require_capability(
    "cicd.delivery.redispatch",
    message="只有 RM 可以重新下发",
)
require_delivery_apply_returned = require_capability(
    "cicd.delivery.apply_returned",
    message="只有 RM 可以直接生效",
)
require_delivery_reject_returned = require_capability(
    "cicd.delivery.reject_returned",
    message="只有 RM 可以拒绝",
)


@router.get("/tasks")
def get_tasks(
    status: str | None = Query(default=None),
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """List all CICD tasks, optionally filtered by status."""
    tasks = task_service.list_tasks(conn, status_filter=status)
    return {"tasks": tasks}


@router.get("/config")
def get_config(user: dict = Depends(require_login)) -> dict:
    """Return browser-safe CICD integration configuration."""
    return task_service.get_cicd_config()


@router.get("/tasks/{task_id}/history")
def get_task_history(
    task_id: str,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Return approved request history for a task."""
    history = task_service.get_task_history(conn, task_id)
    return {"history": history}


@router.get("/requests")
def get_requests(
    only_mine: str = Query(default=""),
    task_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    since_days: str | None = Query(default=None),
    include_allowed_actions: bool = Query(default=False),
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """List requests with filters."""
    role = user["role"]
    username = user["username"]
    is_only_mine = only_mine == "1"
    days = int(since_days) if since_days else None
    requests = request_service.list_requests(
        conn,
        username=username if is_only_mine else None,
        role=role,
        task_id=task_id,
        status_filter=status,
        since_days=days,
        exclude_cancelled=True,
    )
    if include_allowed_actions:
        for item in requests:
            item.update(lifecycle_fields(item))
            item["allowed_actions"] = cicd_request_allowed_actions(
                item,
                role=role,
                username=username,
            )
    return {"requests": requests}


@router.get("/notifications")
def get_notifications(
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Notification badge counts."""
    return task_service.get_notifications(conn, user["username"], user["role"])


@router.get("/deliveries")
def get_deliveries(
    status: str | None = Query(default=None),
    include_allowed_actions: bool = Query(default=False),
    user: dict = Depends(require_delivery_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """List delivery workflow requests."""
    role = user["role"]
    submitter_filter = (
        user["username"]
        if has_capability(role, "cicd.delivery.view.owned")
        and not has_capability(role, "cicd.delivery.view.all")
        else None
    )
    deliveries = delivery_service.list_deliveries(
        conn,
        status_filter=status,
        role=role,
        submitter=submitter_filter,
    )
    if include_allowed_actions:
        for item in deliveries:
            item.update(lifecycle_fields(item))
            item["allowed_actions"] = cicd_request_allowed_actions(
                item,
                role=role,
                username=user["username"],
            )
    return {"deliveries": deliveries}


@router.post("/requests/submit")
async def post_submit(
    request: Request,
    user: dict = Depends(require_cicd_submit),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Submit a create/modify request."""
    body: dict = await request.json()
    role = user["role"]
    req = request_service.submit_request(
        conn,
        task_id=body.get("task_id") or None,
        request_type=body.get("request_type", "create"),
        payload=body.get("payload", {}),
        submitter=user["username"],
        submitter_role=role,
        submitter_display=user.get("display_name", ""),
        source=body.get("source", "cicd_workbench"),
        replace_open=bool(body.get("replace_open")),
    )
    return {"ok": True, "request": req}


@router.post("/requests/approve")
async def post_approve(
    request: Request,
    user: dict = Depends(require_cicd_approve),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """RM approves a pending request (with optional JIRA auto-creation on SPD dispatch)."""
    body: dict = await request.json()
    return request_service.approve_and_dispatch(
        conn,
        int(body["request_id"]),
        reviewer=user["username"],
        reviewer_role=user["role"],
        review_note=body.get("review_note", ""),
        approval_mode=body.get("approval_mode", "immediate"),
        jira_id=body.get("jira_id", ""),
        jira_auto_created=int(body.get("jira_auto_created", 0)),
    )


@router.post("/requests/reject")
async def post_reject(
    request: Request,
    user: dict = Depends(require_cicd_reject),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """RM rejects a pending request."""
    body: dict = await request.json()
    req = request_service.reject_request(
        conn,
        int(body["request_id"]),
        reviewer=user["username"],
        reviewer_role=user["role"],
        review_note=body.get("review_note", ""),
    )
    return {"ok": True, "request": req}


@router.post("/requests/cancel")
async def post_cancel(
    request: Request,
    user: dict = Depends(require_cicd_cancel),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Cancel a pending request."""
    body: dict = await request.json()
    req = request_service.cancel_request(
        conn,
        int(body["request_id"]),
        username=user["username"],
        role=user["role"],
    )
    return {"ok": True, "request": req}


@router.post("/requests/deliver")
async def post_deliver(
    request: Request,
    user: dict = Depends(require_delivery_confirm),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """SPD/RM marks a request as delivered."""
    body: dict = await request.json()
    req = delivery_service.deliver_request(
        conn,
        int(body["request_id"]),
        deliverer=user["username"],
        deliverer_role=user["role"],
    )
    return {"ok": True, "request": req}


@router.post("/requests/return-delivery")
async def post_return_delivery(
    request: Request,
    user: dict = Depends(require_delivery_return),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """SPD returns a delivery request to RM."""
    body: dict = await request.json()
    req = delivery_service.return_delivery(
        conn,
        int(body["request_id"]),
        returner=user["username"],
        returner_role=user["role"],
        reason=body.get("reason", ""),
    )
    return {"ok": True, "request": req}


@router.post("/requests/reject-returned")
async def post_reject_returned(
    request: Request,
    user: dict = Depends(require_delivery_reject_returned),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """RM rejects a returned delivery."""
    body: dict = await request.json()
    req = delivery_service.reject_returned_request(
        conn,
        int(body["request_id"]),
        reviewer=user["username"],
        reviewer_role=user["role"],
        review_note=body.get("review_note", ""),
    )
    return {"ok": True, "request": req}


@router.post("/requests/re-dispatch")
async def post_re_dispatch(
    request: Request,
    user: dict = Depends(require_delivery_redispatch),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """RM re-dispatches a returned delivery."""
    body: dict = await request.json()
    req = delivery_service.re_dispatch_request(
        conn,
        int(body["request_id"]),
        actor=user["username"],
        actor_role=user["role"],
    )
    return {"ok": True, "request": req}


@router.post("/requests/apply-returned")
async def post_apply_returned(
    request: Request,
    user: dict = Depends(require_delivery_apply_returned),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """RM applies a returned request immediately."""
    body: dict = await request.json()
    req = delivery_service.apply_returned_request(
        conn,
        int(body["request_id"]),
        actor=user["username"],
        actor_role=user["role"],
    )
    return {"ok": True, "request": req}


@router.post("/apps/fetch-preview")
async def post_cicd_apps_fetch_preview(
    request: Request,
    user: dict = Depends(require_cicd_fetch_preview),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Resolve the repo identity, reject duplicates, and preview app_info."""
    body: dict = await request.json()
    return task_service.preview_app_info(
        conn,
        repo_type=body.get("repo_type", CICD_REPO_TYPE_DEFAULT),
        repo_name=body.get("repo_name", ""),
        branch=body.get("branch", ""),
        submitter_role=user["role"],
    )


@router.post("/apps/new")
async def post_cicd_apps_new(
    request: Request,
    user: dict = Depends(require_cicd_first_create),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Submit a request for a new App."""
    body: dict = await request.json()
    if not isinstance(body.get("doc_target"), str) or body["doc_target"] not in DOC_TARGETS:
        raise ValueError("请选择类型（HPC/AI4Sci）")
    if not isinstance(body.get("app_type"), str) or not body["app_type"].strip():
        raise ValueError("请填写 APP 类型")
    return request_service.submit_new_app(
        conn,
        official_name=body.get("official_name", ""),
        repo_type=body.get("repo_type", CICD_REPO_TYPE_DEFAULT),
        repo_name=body.get("repo_name", ""),
        branch=body.get("branch", ""),
        doc_target=body["doc_target"],
        app_type=body["app_type"],
        config=body,
        submitter=user["username"],
        submitter_role=user["role"],
        submitter_display=user.get("display_name", ""),
    )


@router.post("/notifications/mark-visited")
async def post_mark_visited(
    request: Request,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Reset notification badge."""
    task_service.mark_visited(conn, user["username"])
    return {"ok": True}
