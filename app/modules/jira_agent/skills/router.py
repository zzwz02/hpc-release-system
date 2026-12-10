"""RM operations on uploaded and deployed knowledge packages (thin HTTP router)."""

from __future__ import annotations

import base64
import binascii

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.modules.jira_agent.shared.execution_models import OptionalBackend
from app.modules.jira_agent.skills import (
    candidates_service,
    packages_service,
    sources_service,
    updates_service,
)
from app.modules.platform.public import require_roles

router = APIRouter(prefix="/api/jira-agent/skills")
reviewer = require_roles("RM", message="只有 RM 可以管理 Skill")


class Upload(BaseModel):
    agent_group: str = "HPC"
    filename: str = Field(max_length=250)
    content_base64: str = Field(max_length=12 * 1024 * 1024)


class Target(BaseModel):
    agent_group: str = "HPC"
    executor_backend: OptionalBackend = ""
    connection_id: str = ""


class Preview(Target):
    upload_id: str = ""
    candidate_id: str = ""


class Apply(Preview):
    before_id: str
    after_id: str
    target: dict[str, str]


@router.post("/uploads")
def upload(body: Upload, user: dict = Depends(reviewer)) -> dict:
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except binascii.Error as exc:
        raise ValueError("上传文件编码无效") from exc
    return packages_service.upload(user, body.agent_group, body.filename, data)


@router.post("/uploads/{uid}/compare")
async def compare(uid: str, body: Target, user: dict = Depends(reviewer)) -> dict:
    packages_service.get(user, uid, body.agent_group)
    return await packages_service.compare(user, uid, body.executor_backend, body.connection_id)


@router.post("/preview")
async def preview(body: Preview, user: dict = Depends(reviewer)) -> dict:
    return await updates_service.preview(
        user,
        body.agent_group,
        body.executor_backend,
        body.connection_id,
        body.upload_id,
        body.candidate_id,
    )


@router.post("/apply")
async def apply(body: Apply, user: dict = Depends(reviewer)) -> dict:
    return await updates_service.apply(
        user,
        body.agent_group,
        body.executor_backend,
        body.connection_id,
        body.upload_id,
        body.candidate_id,
        body.before_id,
        body.after_id,
        body.target,
    )


@router.post("/history")
def history(body: Target, user: dict = Depends(reviewer)) -> dict:
    return updates_service.history(
        user, body.agent_group, body.executor_backend, body.connection_id
    )


@router.post("/updates/{uid}/reconcile")
async def reconcile(uid: str, body: Target, user: dict = Depends(reviewer)) -> dict:
    return await updates_service.reconcile(
        user, body.agent_group, body.executor_backend, body.connection_id, uid
    )


def _zip_response(data: bytes) -> Response:
    return Response(
        data,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="skill.zip"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/candidates/{cid}/download")
def candidate(cid: str, user: dict = Depends(reviewer)) -> Response:
    return _zip_response(candidates_service.download_candidate(cid))


@router.get("/jobs/{jid}/download")
def baseline(jid: str, user: dict = Depends(reviewer)) -> Response:
    return _zip_response(sources_service.download_baseline(jid))


@router.get("/updates/{uid}/backup")
def backup(uid: str, user: dict = Depends(reviewer)) -> Response:
    return _zip_response(updates_service.backup_zip(uid))
