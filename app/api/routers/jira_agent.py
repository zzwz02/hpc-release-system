"""JIRA agent API: hand issues to a group's digital employee and talk to it.

The website only manages conversations, messages, files and records; the
agent itself runs on the group's Codex app-server (see docs/jira-agent.md).
"""
from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, SecretStr

from app.deps import require_tab_access
from app.api.jira_execution_models import ExecutionSubmission, PreflightBody
from app.services import jira_agent_preflight as preflight
from app.services import jira_agent_runner, jira_agent_ssh_key, jira_agent_service as service
from app.services import jira_agent_comments as comments, jira_agent_files as files
from app.services import jira_agent_connections as connections

router = APIRouter(prefix="/api/jira-agent")

require_jira_agent_access = require_tab_access(
    "jira-agent",
    message="无权访问 JIRA agent",
)


class UploadBody(BaseModel):
    filename: str
    content_base64: str


class HandoverBody(ExecutionSubmission):
    issue_key: str
    note: str = ""
    files: list[UploadBody] = Field(default_factory=list)
    new_conversation: bool = False
    # "" = the agent picks from the system machine list; else user@host
    machine: str = ""
    # the succeeded SSH key upload for a user@host machine; one per hand-over
    ssh_key_session_id: str = ""
    # Legacy input accepted for compatibility; analysis never publishes comments.
    post_comment: bool = False
    model: str = ""
    effort: str = ""
    model_provider: str = ""


class MessageBody(BaseModel):
    executor_backend: Literal['', 'codex', 'opencode'] = ''
    text: str = ""
    files: list[UploadBody] = Field(default_factory=list)
    # Legacy input ignored; publishing requires the separate reviewed-send endpoint.
    post_comment: bool = False
    model: str = ""
    effort: str = ""
    model_provider: str = ""


class MachineBody(BaseModel):
    agent_group: str = ""
    ssh_target: str
    description: str = ""


class ModelDefaultsBody(BaseModel):
    executor_backend: Literal['codex', 'opencode']
    connection_id: str = Field(default='', max_length=80)
    model_provider: str = Field(default='', max_length=200)
    model: str = Field(default='', max_length=200)
    effort: str = Field(default='', max_length=100)
    revision: int = Field(ge=0)


class ConnectionBody(BaseModel):
    executor_backend: Literal['codex', 'opencode'] = 'opencode'
    purpose: Literal['analysis', 'review'] = 'analysis'
    name: str = Field(max_length=80)
    url: str = Field(max_length=2048)
    token: SecretStr = SecretStr('')
    agent: str = Field(default='', max_length=200)
    workspace_root: str = Field(default='', max_length=2048)
    ssh_key_path: str = Field(default='', max_length=2048)
    ca_pem: str | None = Field(default=None, max_length=131072)
    revision: int = Field(default=0, ge=0)

    def values(self):
        return {**self.model_dump(exclude={'token'}), 'token': self.token.get_secret_value()}


class ReviewDefaultsBody(BaseModel):
    backend: Literal['codex', 'opencode']
    connection_id: str = Field(max_length=80)
    model_provider: str = Field(default='', max_length=200)
    model: str = Field(max_length=200)
    effort: str = Field(default='', max_length=100)
    timeout: int = Field(default=3600, ge=60, le=144000)
    revision: int = Field(ge=0)


class KeySessionBody(BaseModel):
    executor_backend: Literal['', 'codex', 'opencode'] = ''
    agent_group: str
    target: str


class KeyInputBody(BaseModel):
    data: str


class CommentSendBody(BaseModel):
    body: str = Field(max_length=32000)
    file_ids: list[str] = Field(default_factory=list, max_length=100)
    revision: int = Field(ge=0)


@router.get("/turns/{turn_id}/comment")
def comment_state(turn_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return comments.state(user, turn_id)


@router.post("/turns/{turn_id}/comment/send")
async def send_comment(turn_id: str, body: CommentSendBody, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await comments.send(user, turn_id, body.body, body.file_ids, body.revision)


class CommentAttachmentsBody(BaseModel):
    file_ids: list[str] = Field(default_factory=list, max_length=100)


@router.post("/turns/{turn_id}/comment/attachments")
async def add_comment_attachments(turn_id: str, body: CommentAttachmentsBody,
                                  user: dict = Depends(require_jira_agent_access)) -> dict:
    return await comments.add_attachments(user, turn_id, body.file_ids)


@router.get("/turns/{turn_id}/comment/history")
def comment_history(turn_id: str, before: int = 0, user: dict = Depends(require_jira_agent_access)) -> dict:
    return comments.history(user, turn_id, before)


@router.get("/turns/{turn_id}/artifacts.zip")
def download_artifacts(turn_id: str, user: dict = Depends(require_jira_agent_access)):
    archive, name = files.artifact_zip(user, turn_id)

    def chunks():
        try:
            while chunk := archive.read(64 * 1024):
                yield chunk
        finally:
            archive.close()
    return StreamingResponse(chunks(), media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/conversations/{conversation_id}/files/{file_id}/preview")
def preview_file(conversation_id: str, file_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return files.preview(user, conversation_id, file_id)


@router.get("/health")
async def health(user: dict = Depends(require_jira_agent_access)) -> dict:
    return {"groups": await jira_agent_runner.check_health()}


@router.get("/models")
async def models(group: str, executor_backend: str = '', conversation_id: str = '',
                 connection_id: str | None = None,
                 user: dict = Depends(require_jira_agent_access)) -> dict:
    return await service.list_models(user, group, executor_backend, conversation_id, connection_id)


@router.get('/connections/{group}')
def connection_list(group: str, purpose: Literal['analysis', 'review'] = 'analysis', user: dict = Depends(require_jira_agent_access)) -> dict:
    return connections.list_connections(user, group, purpose)


@router.get('/connections/{group}/skill.zip')
async def download_skill(group: str, executor_backend: Literal['codex', 'opencode'],
                         connection_id: str = '', user: dict = Depends(require_jira_agent_access)):
    data = await connections.download_skill(user, group, executor_backend, connection_id)
    return Response(data, media_type='application/zip', headers={
        'Content-Disposition': 'attachment; filename="skill-current.zip"', 'Cache-Control': 'no-store',
    })


@router.post('/connections/{group}/check')
async def check_connection(group: str, body: ConnectionBody, connection_id: str = '',
                           user: dict = Depends(require_jira_agent_access)) -> dict:
    return await connections.check(user, group, body.values(), connection_id)


@router.post('/connections/{group}')
async def add_connection(group: str, body: ConnectionBody, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await connections.save(user, group, body.values())


@router.put('/connections/{group}/{connection_id}')
async def update_connection(group: str, connection_id: str, body: ConnectionBody,
                            user: dict = Depends(require_jira_agent_access)) -> dict:
    return await connections.save(user, group, body.values(), connection_id)


@router.get('/review-settings/{group}/models')
async def review_models(group: str, connection_id: str, user: dict = Depends(require_jira_agent_access)):
    from app.services import jira_review_settings
    return await jira_review_settings.catalog(user, group, connection_id)


@router.get('/review-settings/{group}/{purpose}')
def review_settings(group: str, purpose: Literal['learning', 'evaluation'], user: dict = Depends(require_jira_agent_access)):
    from app.services import jira_review_settings
    return jira_review_settings.view(user, group, purpose)


@router.put('/review-settings/{group}/{purpose}')
async def save_review_settings(group: str, purpose: Literal['learning', 'evaluation'], body: ReviewDefaultsBody,
                               user: dict = Depends(require_jira_agent_access)):
    from app.services import jira_review_settings
    return await jira_review_settings.save(user, group, purpose, body.model_dump())


@router.get('/executors')
def executors(group: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return service.list_executors(user, group)


@router.get('/model-defaults')
def model_defaults(user: dict = Depends(require_jira_agent_access)) -> dict:
    return service.list_model_defaults(user)


@router.get('/model-defaults/{group}')
async def default_model(group: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await service.default_model(user, group)


@router.put('/model-defaults/{group}')
async def save_model_defaults(group: str, body: ModelDefaultsBody,
                              user: dict = Depends(require_jira_agent_access)) -> dict:
    return await service.save_model_defaults(user, group, body.model_dump())


@router.get("/issues")
async def search_issues(
    q: str = "",
    scope: str = "",
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    if scope == "handled":
        return await service.list_handled_issues(user)
    return await service.search_issues(user, q)


@router.get("/issues/{issue_key}")
async def preview_issue(issue_key: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await service.preview_issue(user, issue_key)


@router.get("/conversations")
async def list_conversations(user: dict = Depends(require_jira_agent_access)) -> dict:
    return service.list_conversations(user)


@router.post("/conversations")
async def handover(body: HandoverBody, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await service.handover(user, body.model_dump())


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return service.get_conversation_detail(user, conversation_id)


@router.get("/conversations/{conversation_id}/events")
async def list_events(
    conversation_id: str,
    after: int = 0,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return service.list_events(user, conversation_id, after)


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: str,
    body: MessageBody,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await service.send_message(user, conversation_id, body.model_dump(exclude_unset=True))


@router.post("/conversations/{conversation_id}/cancel")
async def cancel(conversation_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await service.cancel(user, conversation_id)


@router.post("/turns/{turn_id}/delivery/retry")
async def retry_delivery(turn_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await service.retry_delivery(user, turn_id)


@router.post("/turns/{turn_id}/comment/retry")
async def retry_comment(turn_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await comments.retry(user, turn_id)


@router.get("/conversations/{conversation_id}/files/{file_id}")
async def download_file(
    conversation_id: str,
    file_id: str,
    user: dict = Depends(require_jira_agent_access),
) -> FileResponse:
    path, name = service.file_for_download(user, conversation_id, file_id)
    return FileResponse(path, filename=name)


# ── execution machines ────────────────────────────────────────

@router.get("/machines")
async def list_machines(group: str = "", user: dict = Depends(require_jira_agent_access)) -> dict:
    return service.list_machines(user, group)


@router.post("/machines")
async def create_machine(body: MachineBody, user: dict = Depends(require_jira_agent_access)) -> dict:
    return service.create_machine(user, body.model_dump())


@router.put("/machines/{machine_id}")
async def update_machine(
    machine_id: str, body: MachineBody, user: dict = Depends(require_jira_agent_access),
) -> dict:
    return service.update_machine(user, machine_id, body.model_dump())


@router.delete("/machines/{machine_id}")
async def delete_machine(machine_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return service.delete_machine(user, machine_id)


@router.get("/ssh-key-info")
async def ssh_key_info(group: str, executor_backend: str = '', user: dict = Depends(require_jira_agent_access)) -> dict:
    return await jira_agent_ssh_key.key_info(group, executor_backend, user)


@router.post("/ssh-key-sessions")
async def start_key_session(body: KeySessionBody, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await jira_agent_ssh_key.sessions.start(user, body.agent_group, body.target, body.executor_backend)


@router.get("/ssh-key-sessions/{session_id}")
async def get_key_session(
    session_id: str, after: int = 0, user: dict = Depends(require_jira_agent_access),
) -> dict:
    return jira_agent_ssh_key.sessions.get(user, session_id, after)


@router.post("/ssh-key-sessions/{session_id}/input")
async def key_session_input(
    session_id: str, body: KeyInputBody, user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await jira_agent_ssh_key.sessions.write(user, session_id, body.data)


@router.post("/ssh-key-sessions/{session_id}/close")
async def close_key_session(session_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await jira_agent_ssh_key.sessions.close(user, session_id)


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await service.delete_conversation(user, conversation_id)


@router.post("/execution-preflights")
async def execution_preflight(body: PreflightBody, request: Request, user: dict = Depends(require_jira_agent_access)):
    prepared = await preflight.prepare(user, body.model_dump())
    if "application/x-ndjson" not in request.headers.get("accept", ""):
        return await preflight.create(user, prepared)

    async def stream():
        queue = asyncio.Queue()

        async def run():
            try:
                result = await preflight.create(user, prepared, lambda item: queue.put_nowait({"type": "target", "result": item}))
                await queue.put({"type": "completed", "result": result})
            except Exception as exc:
                await queue.put({"type": "error", "error": str(exc)})

        task = asyncio.create_task(run())
        try:
            while True:
                item = await queue.get()
                yield json.dumps(item, ensure_ascii=False) + "\n"
                if item["type"] in ("completed", "error"):
                    break
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})
