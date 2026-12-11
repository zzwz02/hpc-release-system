"""Thin router for Jenkins failures, lifecycle, responsibility, and repro tasks."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from app.modules.cicd_agent.deps import (
    require_assistant_access,
    require_failure_lifecycle,
    require_jenkins_access,
)
from app.modules.cicd_agent.failures import service
from app.modules.cicd_agent.failures.domain import (
    FailureBatchLifecycleRequest,
    FailureLifecycleRequest,
    FailureReproContinue,
    FailureReproCreate,
    FailureResponsibilityFeedbackCreate,
    FailureResponsibilityResolutionCreate,
    TestCaseAnalysisRequest,
)

router = APIRouter(prefix="/api/cicd-agent", tags=["cicd-agent"])


@router.get("/failures")
def list_failures(
    request: Request,
    record_state: Literal["active", "trashed"] = Query(default="active"),
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.read_failures(
        "/api/v1/failures",
        query=request.url.query,
        record_state=record_state,
        record_state_count=len(request.query_params.getlist("record_state")),
        user=user,
    )


@router.get("/failures/summary")
def summarize_failures(
    request: Request,
    record_state: Literal["active", "trashed"] = Query(default="active"),
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.read_failures(
        "/api/v1/failures/summary",
        query=request.url.query,
        record_state=record_state,
        record_state_count=len(request.query_params.getlist("record_state")),
        user=user,
    )


@router.get("/failures/filter-options")
def failure_filter_options(
    request: Request,
    record_state: Literal["active", "trashed"] = Query(default="active"),
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.read_failures(
        "/api/v1/failures/filter-options",
        query=request.url.query,
        record_state=record_state,
        record_state_count=len(request.query_params.getlist("record_state")),
        user=user,
    )


@router.post("/failures/batch/record-state")
def change_failure_states(
    payload: FailureBatchLifecycleRequest,
    user: dict = Depends(require_failure_lifecycle),
) -> JSONResponse:
    return service.change_failure_states(payload, user)


@router.get("/failures/{record_id}")
def failure_detail(
    record_id: int,
    request: Request,
    record_state: Literal["active", "trashed"] = Query(default="active"),
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.read_failures(
        f"/api/v1/failures/{record_id}",
        query=request.url.query,
        record_state=record_state,
        record_state_count=len(request.query_params.getlist("record_state")),
        user=user,
    )


@router.post("/failures/{record_id}/test-case-analysis")
def analyze_failure_test_case(
    record_id: int,
    payload: TestCaseAnalysisRequest,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.analyze_test_case(record_id, payload, user)


@router.post("/failures/{record_id}/trash")
def trash_failure(
    record_id: int,
    payload: FailureLifecycleRequest,
    user: dict = Depends(require_failure_lifecycle),
) -> JSONResponse:
    return service.change_failure_state(record_id, "trash", payload, user)


@router.post("/failures/{record_id}/restore")
def restore_failure(
    record_id: int,
    payload: FailureLifecycleRequest,
    user: dict = Depends(require_failure_lifecycle),
) -> JSONResponse:
    return service.change_failure_state(record_id, "restore", payload, user)


@router.post("/failures/{record_id}/purge")
def purge_failure(
    record_id: int,
    payload: FailureLifecycleRequest,
    user: dict = Depends(require_failure_lifecycle),
) -> JSONResponse:
    return service.change_failure_state(record_id, "purge", payload, user)


@router.post("/failures/{record_id}/responsibility-feedback")
def submit_failure_responsibility_feedback(
    record_id: int,
    payload: FailureResponsibilityFeedbackCreate,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.submit_responsibility_feedback(record_id, payload, user)


@router.post("/failures/{record_id}/responsibility-resolution")
def resolve_failure_responsibility(
    record_id: int,
    payload: FailureResponsibilityResolutionCreate,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.resolve_responsibility(record_id, payload, user)


@router.get("/failures/{record_id}/repro-tasks")
def list_failure_repro_tasks(
    record_id: int,
    _user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.list_repro_tasks(record_id)


@router.post("/failures/{record_id}/repro-tasks")
def create_failure_repro_task(
    record_id: int,
    payload: FailureReproCreate,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.create_repro_task(record_id, payload, user)


@router.post("/repro-tasks/{task_id}/cancel")
def cancel_failure_repro_task(
    task_id: str,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.cancel_repro_task(task_id, user)


@router.post("/repro-tasks/{task_id}/continue")
def continue_failure_repro_task(
    task_id: str,
    payload: FailureReproContinue,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.continue_repro_task(task_id, payload, user)


@router.get("/repro-tasks/{task_id}/logs")
def list_repro_logs(
    task_id: str,
    _user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.list_repro_logs(task_id)


@router.get("/repro-tasks/{task_id}/logs/{name}")
def read_repro_log(
    task_id: str,
    name: str,
    before: int | None = Query(default=None, ge=0),
    _user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.read_repro_log(task_id, name, before=before)


@router.get("/repro-tasks/{task_id}/logs/{name}/download")
def download_repro_log(
    task_id: str,
    name: str,
    _user: dict = Depends(require_jenkins_access),
) -> Response:
    return service.download_repro_log(task_id, name)


@router.post("/failure-chat")
async def failure_chat(
    request: Request,
    _user: dict = Depends(require_assistant_access),
) -> JSONResponse:
    body = await request.json()
    return service.failure_chat(body)
