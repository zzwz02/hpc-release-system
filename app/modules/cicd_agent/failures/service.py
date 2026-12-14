"""Application service for Jenkins failures, lifecycle, responsibility, and repro tasks."""

from __future__ import annotations

import urllib.parse
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse

from app.core.api.errors import UpstreamError
from app.modules.cicd_agent import proxy
from app.modules.cicd_agent.failures.domain import (
    FailureBatchLifecycleRequest,
    FailureLifecycleRequest,
    FailureReproContinue,
    FailureReproCreate,
    FailureResponsibilityFeedbackCreate,
    FailureResponsibilityResolutionCreate,
    TestCaseAnalysisRequest,
)


def read_failures(
    path: str,
    *,
    query: str,
    record_state: str,
    record_state_count: int,
    user: dict[str, Any],
) -> JSONResponse:
    # Reject ambiguous state queries before forwarding to a different query parser.
    if record_state_count > 1:
        raise HTTPException(status_code=422, detail="record_state 只能指定一次")
    if record_state == "trashed" and user.get("role") != "RM":
        raise HTTPException(status_code=403, detail="只有 RM 可以查看 Jenkins 失败回收站")
    response = proxy.request_agent("GET", path, query=query, actor=user)
    response.headers["Cache-Control"] = "no-store"
    return response


def analyze_test_case(record_id: int, payload: TestCaseAnalysisRequest, user: dict) -> JSONResponse:
    response = proxy.request_agent(
        "POST", f"/api/v1/failures/{record_id}/test-case-analysis",
        body=payload.model_dump(exclude_defaults=True), actor=user,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def change_failure_states(
    payload: FailureBatchLifecycleRequest,
    user: dict[str, Any],
) -> JSONResponse:
    response = proxy.request_agent(
        "POST",
        "/api/v1/failures/batch/record-state",
        body={
            **payload.model_dump(),
            "actor": proxy.actor_user_id(user),
            "actor_role": str(user.get("role") or ""),
        },
        actor=user,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def change_failure_state(
    record_id: int,
    action: str,
    payload: FailureLifecycleRequest,
    user: dict[str, Any],
) -> JSONResponse:
    response = proxy.request_agent(
        "POST",
        f"/api/v1/failures/{record_id}/{action}",
        body={
            "actor": proxy.actor_user_id(user),
            "actor_role": str(user.get("role") or ""),
            "reason": payload.reason,
        },
        actor=user,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def submit_responsibility_feedback(
    record_id: int,
    payload: FailureResponsibilityFeedbackCreate,
    user: dict[str, Any],
) -> JSONResponse:
    body = payload.model_dump()
    body["actor_user"] = proxy.actor_user_id(user)
    body["actor_role"] = str(user.get("role") or "")
    return proxy.request_agent(
        "POST",
        f"/api/v1/failures/{record_id}/responsibility-feedback",
        body=body,
    )


def resolve_responsibility(
    record_id: int,
    payload: FailureResponsibilityResolutionCreate,
    user: dict[str, Any],
) -> JSONResponse:
    if user.get("role") != "RM" and not payload.source_repro_task_id:
        raise HTTPException(
            status_code=403,
            detail="只有 RM 可以直接人工改判；相关人员可采纳复议报告",
        )
    body = payload.model_dump()
    body["actor_user"] = proxy.actor_user_id(user)
    body["actor_role"] = str(user.get("role") or "")
    return proxy.request_agent(
        "POST",
        f"/api/v1/failures/{record_id}/responsibility-resolution",
        body=body,
    )


def list_repro_tasks(record_id: int) -> JSONResponse:
    return proxy.request_agent("GET", f"/api/v1/failures/{record_id}/repro-tasks")


def create_repro_task(
    record_id: int,
    payload: FailureReproCreate,
    user: dict[str, Any],
) -> JSONResponse:
    return proxy.request_agent(
        "POST",
        f"/api/v1/failures/{record_id}/repro-tasks",
        body={
            "reason": payload.reason,
            "actor_user": proxy.actor_user_id(user),
            "actor_role": str(user.get("role") or ""),
        },
    )


def cancel_repro_task(task_id: str, user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent(
        "POST",
        f"/api/v1/repro-tasks/{task_id}/cancel",
        body={
            "actor_user": proxy.actor_user_id(user),
            "actor_role": str(user.get("role") or ""),
        },
    )


def continue_repro_task(
    task_id: str,
    payload: FailureReproContinue,
    user: dict[str, Any],
) -> JSONResponse:
    return proxy.request_agent(
        "POST",
        f"/api/v1/repro-tasks/{urllib.parse.quote(task_id, safe='')}/continue",
        body={
            "reason": payload.reason,
            "agent_mode": payload.agent_mode,
            "expected_selection_revision": payload.expected_selection_revision,
            "actor_user": proxy.actor_user_id(user),
            "actor_role": str(user.get("role") or ""),
        },
    )


def list_repro_logs(task_id: str) -> JSONResponse:
    response = proxy.request_agent(
        "GET",
        f"/api/v1/repro-tasks/{urllib.parse.quote(task_id, safe='')}/logs",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def read_repro_log(
    task_id: str,
    name: str,
    *,
    before: int | None,
) -> JSONResponse:
    path = (
        f"/api/v1/repro-tasks/{urllib.parse.quote(task_id, safe='')}/logs/"
        f"{urllib.parse.quote(name, safe='')}"
    )
    query = urllib.parse.urlencode({"before": before}) if before is not None else ""
    response = proxy.request_agent("GET", path, query=query)
    response.headers["Cache-Control"] = "no-store"
    return response


def download_repro_log(task_id: str, name: str) -> JSONResponse | PlainTextResponse:
    path = (
        f"/api/v1/repro-tasks/{urllib.parse.quote(task_id, safe='')}/logs/"
        f"{urllib.parse.quote(name, safe='')}"
    )
    status, payload = proxy.request_agent_payload("GET", path, query="full=true")
    if status != 200:
        return JSONResponse(
            payload,
            status_code=status,
            headers={"Cache-Control": "no-store"},
        )
    return PlainTextResponse(
        payload["content"],
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "attachment; filename=repro-log.txt",
        },
    )


def failure_chat(body: Any) -> JSONResponse:
    return proxy.request_agent("POST", "/api/v1/failure-chat", body=body)


def fetch_daily_failure_summary(today: str) -> dict[str, Any]:
    """Fetch daily Jenkins failure counts grouped by owner_role for *today* (YYYY-MM-DD)."""
    query = urllib.parse.urlencode({"date_from": today, "date_to": today, "group_by": "owner_role"})
    status, payload = proxy.request_agent_payload(
        "GET",
        "/api/v1/failures/summary",
        query=query,
    )
    if status != 200:
        raise UpstreamError(f"Jenkins 查询失败（HTTP {status}）")
    if not isinstance(payload, dict):
        raise UpstreamError("Jenkins 汇总响应格式错误")
    return payload
