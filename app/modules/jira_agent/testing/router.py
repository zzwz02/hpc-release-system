"""Test runs HTTP router (thin transport layer)."""

from __future__ import annotations

from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.core.api.errors import ApiError
from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner
from app.modules.jira_agent.deps import get_jira_agent_runner
from app.modules.jira_agent.shared.execution_models import ExecutionSubmission
from app.modules.jira_agent.testing import (
    batches as batches_service,
)
from app.modules.jira_agent.testing import (
    evaluation_service,
    import_service,
    service,
)
from app.modules.jira_agent.testing.domain import package as test_package
from app.modules.platform.public import require_roles

router = APIRouter(
    prefix="/api/jira-agent/testing",
    dependencies=[Depends(require_roles("RM"))],
)
reviewer = require_roles("RM")


class CaseBody(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    input: dict
    criteria: str = Field(default="", max_length=20000)
    reference: str = Field(default="", max_length=100000)
    provenance: dict = Field(default_factory=dict)
    package_import: bool = False
    import_update: str = ""


class RunBody(ExecutionSubmission):
    version_id: str
    agent_group: str
    machine: str = ""
    ssh_key_session_id: str = ""
    model: str = Field(default="", max_length=100)
    model_provider: str = Field(default="", max_length=100)
    effort: str = Field(default="", max_length=40)
    skill_ref: Literal[""] = ""


class ReviewBody(BaseModel):
    decision: Literal["pass", "partial", "fail", "environment", "platform", "cancelled", "unknown"]
    note: str = Field(default="", max_length=20000)
    confirm_ai: bool = False
    evaluation_id: str = ""
    evidence_key: str = ""


class ImportComment(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    body: str = Field(max_length=1_000_000)


class ImportSelection(BaseModel):
    snapshot: str = Field(min_length=64, max_length=64)
    comments: list[ImportComment] = Field(default_factory=list, max_length=1000)
    file_ids: list[str] = Field(default_factory=list, max_length=100)


class ResumeBody(BaseModel):
    turn_id: str = Field(min_length=1, max_length=100)


class SuiteBody(RunBody):
    candidate_id: str = Field(default="", max_length=80)
    version_id: str = ""
    case_ids: list[str] = Field(default_factory=list, max_length=100)
    request_id: str = Field(min_length=8, max_length=100)


class DraftBody(BaseModel):
    agent_group: str
    input: dict
    reference: str = Field(default="", max_length=100000)


@router.get("/cases")
def listing(request: Request) -> dict:
    return {
        **service.listing(),
        "builtin_warning": getattr(request.app.state, "jira_testing_warning", ""),
    }


@router.get("/import/{conversation_id}")
async def import_conversation(conversation_id: str) -> dict:
    return await import_service.preview(conversation_id)


@router.post("/import/{conversation_id}")
async def prepare_import(conversation_id: str, body: ImportSelection) -> dict:
    return await import_service.prepare(conversation_id, body.model_dump())


@router.get("/import/{conversation_id}/files/{file_id}")
async def download_import_file(conversation_id: str, file_id: str, snapshot: str) -> Response:
    raw, name = await import_service.download(conversation_id, file_id, snapshot)
    return Response(
        raw,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/packages/preview")
async def preview_package(request: Request) -> dict:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > test_package.MAX_BYTES:
        raise ApiError(413, "用例包超过 41MB 限制")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > test_package.MAX_BYTES:
            raise ApiError(413, "用例包超过 41MB 限制")
        raw.extend(chunk)
    return await run_in_threadpool(service.preview_package, bytes(raw))


@router.get("/cases/{case_id}/versions/{version_id}/package")
def export_package(case_id: str, version_id: str) -> Response:
    return Response(
        service.export_package(case_id, version_id),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="test-case.zip"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/cases")
def create(body: CaseBody, user: dict = Depends(reviewer)) -> dict:
    return service.save(user, body.model_dump())


@router.get("/cases/{case_id}")
def detail(case_id: str) -> dict:
    return service.detail(case_id)


@router.get("/cases/{case_id}/batches")
def batches(case_id: str) -> dict:
    return service.batches(case_id)


@router.post("/cases/{case_id}/versions")
def version(case_id: str, body: CaseBody, user: dict = Depends(reviewer)) -> dict:
    return service.save(user, body.model_dump(), case_id)


@router.post("/cases/{case_id}/batches")
async def run(
    case_id: str,
    body: RunBody,
    user: dict = Depends(reviewer),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await service.run(user, case_id, body.model_dump(), runner=runner)


@router.post("/runs/{conversation_id}/review")
def review(conversation_id: str, body: ReviewBody, user: dict = Depends(reviewer)) -> dict:
    return service.review(user, conversation_id, body.model_dump())


@router.post("/runs/{conversation_id}/resume")
def resume(
    conversation_id: str,
    body: ResumeBody,
    user: dict = Depends(reviewer),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return service.resume(user, conversation_id, body.turn_id, runner=runner)


@router.post("/runs/{conversation_id}/usage/refresh")
async def refresh_usage(conversation_id: str) -> dict:
    return await service.refresh_usage(conversation_id)


@router.post("/batches/{batch_id}/cancel")
async def cancel_batch(
    batch_id: str,
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await service.cancel_batch(batch_id, runner=runner)


@router.get("/suites")
def suites() -> dict:
    return batches_service.listing()


@router.post("/suites")
async def submit_suite(body: SuiteBody, user: dict = Depends(reviewer)) -> dict:
    return await batches_service.submit(user, body.model_dump())


@router.get("/suites/{suite_id}")
def suite(suite_id: str) -> dict:
    return batches_service.detail(suite_id)


@router.post("/suites/{suite_id}/stop")
def stop_suite(
    suite_id: str,
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return batches_service.stop(suite_id, runner=runner)


@router.post("/suites/{suite_id}/retry")
def retry_suite(suite_id: str) -> dict:
    return batches_service.retry(suite_id)


@router.get("/runs/{conversation_id}/evaluations")
def evaluation_history(conversation_id: str) -> dict:
    return evaluation_service.history(conversation_id)


@router.get("/runs/{conversation_id}/evaluations/{evaluation_id}/evidence")
def evaluation_evidence(conversation_id: str, evaluation_id: str) -> dict:
    return evaluation_service.evidence(conversation_id, evaluation_id)


@router.post("/runs/{conversation_id}/evaluate")
def retry_evaluation(conversation_id: str) -> dict:
    return evaluation_service.retry(conversation_id)


@router.post("/criteria/draft")
async def draft_criteria(body: DraftBody) -> dict:
    return await evaluation_service.draft(body.model_dump())
