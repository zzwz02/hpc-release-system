"""JIRA agent HTTP router (thin transport layer)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, SecretStr

from app.modules.jira_agent.conversations import (
    comments_service,
    conversation_service,
    files_service,
    issue_query_service,
    machine_service,
)
from app.modules.jira_agent.conversations.runner.health import check_health
from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner
from app.modules.jira_agent.deps import (
    get_jira_agent_runner,
    get_ssh_key_sessions,
)
from app.modules.jira_agent.shared import (
    connections_service,
    preflight_service,
    ssh_key_service,
)
from app.modules.jira_agent.shared.execution_models import (
    ExecutionSubmission,
    PreflightBody,
)
from app.modules.jira_agent.shared.ssh_key_service import KeySessionManager
from app.modules.jira_agent.skills import review_settings_service
from app.modules.platform.public import require_tab_access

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
    machine: str = ""
    ssh_key_session_id: str = ""
    post_comment: bool = False
    model: str = ""
    effort: str = ""
    model_provider: str = ""


class MessageBody(BaseModel):
    executor_backend: Literal["", "codex", "opencode"] = ""
    text: str = ""
    files: list[UploadBody] = Field(default_factory=list)
    post_comment: bool = False
    model: str = ""
    effort: str = ""
    model_provider: str = ""


class MachineBody(BaseModel):
    agent_group: str = ""
    ssh_target: str
    description: str = ""


class ModelDefaultsBody(BaseModel):
    executor_backend: Literal["codex", "opencode"]
    connection_id: str = Field(default="", max_length=80)
    model_provider: str = Field(default="", max_length=200)
    model: str = Field(default="", max_length=200)
    effort: str = Field(default="", max_length=100)
    revision: int = Field(ge=0)


class ConnectionBody(BaseModel):
    executor_backend: Literal["codex", "opencode"] = "opencode"
    purpose: Literal["analysis", "review"] = "analysis"
    name: str = Field(max_length=80)
    url: str = Field(max_length=2048)
    token: SecretStr = SecretStr("")
    agent: str = Field(default="", max_length=200)
    workspace_root: str = Field(default="", max_length=2048)
    ssh_key_path: str = Field(default="", max_length=2048)
    ca_pem: str | None = Field(default=None, max_length=131072)
    revision: int = Field(default=0, ge=0)

    def values(self) -> dict:
        return {
            **self.model_dump(exclude={"token"}),
            "token": self.token.get_secret_value(),
        }


class ReviewDefaultsBody(BaseModel):
    backend: Literal["codex", "opencode"]
    connection_id: str = Field(max_length=80)
    model_provider: str = Field(default="", max_length=200)
    model: str = Field(max_length=200)
    effort: str = Field(default="", max_length=100)
    timeout: int = Field(default=3600, ge=60, le=144000)
    revision: int = Field(ge=0)


class KeySessionBody(BaseModel):
    executor_backend: Literal["", "codex", "opencode"] = ""
    agent_group: str
    target: str


class KeyInputBody(BaseModel):
    data: str


class CommentSendBody(BaseModel):
    body: str = Field(max_length=32000)
    file_ids: list[str] = Field(default_factory=list, max_length=100)
    revision: int = Field(ge=0)


class CommentAttachmentsBody(BaseModel):
    file_ids: list[str] = Field(default_factory=list, max_length=100)


@router.get("/turns/{turn_id}/comment")
def comment_state(turn_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return comments_service.state(user, turn_id)


@router.post("/turns/{turn_id}/comment/send")
async def send_comment(
    turn_id: str,
    body: CommentSendBody,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await comments_service.send(
        user, turn_id, body.body, body.file_ids, body.revision, runner=runner
    )


@router.post("/turns/{turn_id}/comment/attachments")
async def add_comment_attachments(
    turn_id: str,
    body: CommentAttachmentsBody,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await comments_service.add_attachments(user, turn_id, body.file_ids, runner=runner)


@router.get("/turns/{turn_id}/comment/history")
def comment_history(
    turn_id: str,
    before: int = 0,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return comments_service.history(user, turn_id, before)


@router.get("/turns/{turn_id}/artifacts.zip")
def download_artifacts(
    turn_id: str, user: dict = Depends(require_jira_agent_access)
) -> StreamingResponse:
    archive, name = files_service.artifact_zip(user, turn_id)

    def chunks() -> Any:
        try:
            while chunk := archive.read(64 * 1024):
                yield chunk
        finally:
            archive.close()

    return StreamingResponse(
        chunks(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/conversations/{conversation_id}/files/{file_id}/preview")
def preview_file(
    conversation_id: str,
    file_id: str,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return files_service.preview(user, conversation_id, file_id)


@router.get("/health")
async def health(
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return {"groups": await check_health(runner)}


@router.get("/models")
async def models(
    group: str,
    executor_backend: str = "",
    conversation_id: str = "",
    connection_id: str | None = None,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await conversation_service.list_models(
        user, group, executor_backend, conversation_id, connection_id
    )


@router.get("/connections/{group}")
def connection_list(
    group: str,
    purpose: Literal["analysis", "review"] = "analysis",
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return connections_service.list_connections(user, group, purpose)


@router.get("/connections/{group}/skill.zip")
async def download_skill(
    group: str,
    executor_backend: Literal["codex", "opencode"],
    connection_id: str = "",
    user: dict = Depends(require_jira_agent_access),
) -> Response:
    data = await connections_service.download_skill(user, group, executor_backend, connection_id)
    return Response(
        data,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="skill-current.zip"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/connections/{group}/check")
async def check_connection(
    group: str,
    body: ConnectionBody,
    connection_id: str = "",
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await connections_service.check(user, group, body.values(), connection_id)


@router.post("/connections/{group}")
async def add_connection(
    group: str,
    body: ConnectionBody,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await connections_service.save(user, group, body.values())


@router.put("/connections/{group}/{connection_id}")
async def update_connection(
    group: str,
    connection_id: str,
    body: ConnectionBody,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await connections_service.save(user, group, body.values(), connection_id)


@router.get("/review-settings/{group}/models")
async def review_models(
    group: str,
    connection_id: str,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await review_settings_service.catalog(user, group, connection_id)


@router.get("/review-settings/{group}/{purpose}")
def review_settings(
    group: str,
    purpose: Literal["learning", "evaluation"],
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return review_settings_service.view(user, group, purpose)


@router.put("/review-settings/{group}/{purpose}")
async def save_review_settings(
    group: str,
    purpose: Literal["learning", "evaluation"],
    body: ReviewDefaultsBody,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await review_settings_service.save(user, group, purpose, body.model_dump())


@router.get("/executors")
def executors(group: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return conversation_service.list_executors(user, group)


@router.get("/model-defaults")
def model_defaults(user: dict = Depends(require_jira_agent_access)) -> dict:
    return conversation_service.list_model_defaults(user)


@router.get("/model-defaults/{group}")
async def default_model(group: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return await conversation_service.default_model(user, group)


@router.put("/model-defaults/{group}")
async def save_model_defaults(
    group: str,
    body: ModelDefaultsBody,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await conversation_service.save_model_defaults(user, group, body.model_dump())


@router.get("/issues")
async def search_issues(
    q: str = "",
    scope: str = "",
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    if scope == "handled":
        return await issue_query_service.list_handled_issues(user)
    return await issue_query_service.search_issues(user, q)


@router.get("/issues/{issue_key}")
async def preview_issue(
    issue_key: str,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await issue_query_service.preview_issue(user, issue_key, runner=runner)


@router.get("/conversations")
async def list_conversations(
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return conversation_service.list_conversations(user, runner=runner)


@router.post("/conversations")
async def handover(
    body: HandoverBody,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await conversation_service.handover(user, body.model_dump(), runner=runner)


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return conversation_service.get_conversation_detail(user, conversation_id, runner=runner)


@router.get("/conversations/{conversation_id}/events")
async def list_events(
    conversation_id: str,
    after: int = 0,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return conversation_service.list_events(user, conversation_id, after, runner=runner)


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: str,
    body: MessageBody,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await conversation_service.send_message(
        user, conversation_id, body.model_dump(exclude_unset=True), runner=runner
    )


@router.post("/conversations/{conversation_id}/cancel")
async def cancel(
    conversation_id: str,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await conversation_service.cancel(user, conversation_id, runner=runner)


@router.post("/turns/{turn_id}/delivery/retry")
async def retry_delivery(
    turn_id: str,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await conversation_service.retry_delivery(user, turn_id, runner=runner)


@router.post("/turns/{turn_id}/comment/retry")
async def retry_comment(
    turn_id: str,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await comments_service.retry(user, turn_id, runner=runner)


@router.get("/conversations/{conversation_id}/files/{file_id}")
async def download_file(
    conversation_id: str,
    file_id: str,
    user: dict = Depends(require_jira_agent_access),
) -> FileResponse:
    path, name = files_service.file_for_download(user, conversation_id, file_id)
    return FileResponse(path, filename=name)


@router.get("/machines")
async def list_machines(group: str = "", user: dict = Depends(require_jira_agent_access)) -> dict:
    return machine_service.list_machines(user, group)


@router.post("/machines")
async def create_machine(
    body: MachineBody, user: dict = Depends(require_jira_agent_access)
) -> dict:
    return machine_service.create_machine(user, body.model_dump())


@router.put("/machines/{machine_id}")
async def update_machine(
    machine_id: str,
    body: MachineBody,
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return machine_service.update_machine(user, machine_id, body.model_dump())


@router.delete("/machines/{machine_id}")
async def delete_machine(machine_id: str, user: dict = Depends(require_jira_agent_access)) -> dict:
    return machine_service.delete_machine(user, machine_id)


@router.get("/ssh-key-info")
async def ssh_key_info(
    group: str,
    executor_backend: str = "",
    user: dict = Depends(require_jira_agent_access),
) -> dict:
    return await ssh_key_service.key_info(group, executor_backend, user)


@router.post("/ssh-key-sessions")
async def start_key_session(
    body: KeySessionBody,
    user: dict = Depends(require_jira_agent_access),
    sessions: KeySessionManager = Depends(get_ssh_key_sessions),
) -> dict:
    return await sessions.start(user, body.agent_group, body.target, body.executor_backend)


@router.get("/ssh-key-sessions/{session_id}")
async def get_key_session(
    session_id: str,
    after: int = 0,
    user: dict = Depends(require_jira_agent_access),
    sessions: KeySessionManager = Depends(get_ssh_key_sessions),
) -> dict:
    return sessions.get(user, session_id, after)


@router.post("/ssh-key-sessions/{session_id}/input")
async def key_session_input(
    session_id: str,
    body: KeyInputBody,
    user: dict = Depends(require_jira_agent_access),
    sessions: KeySessionManager = Depends(get_ssh_key_sessions),
) -> dict:
    return await sessions.write(user, session_id, body.data)


@router.post("/ssh-key-sessions/{session_id}/close")
async def close_key_session(
    session_id: str,
    user: dict = Depends(require_jira_agent_access),
    sessions: KeySessionManager = Depends(get_ssh_key_sessions),
) -> dict:
    return await sessions.close(user, session_id)


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    user: dict = Depends(require_jira_agent_access),
    runner: JiraAgentRunner = Depends(get_jira_agent_runner),
) -> dict:
    return await conversation_service.delete_conversation(user, conversation_id, runner=runner)


@router.post("/execution-preflights")
async def execution_preflight(
    body: PreflightBody,
    request: Request,
    user: dict = Depends(require_jira_agent_access),
    sessions: KeySessionManager = Depends(get_ssh_key_sessions),
) -> Any:
    prepared = await preflight_service.prepare(user, body.model_dump(), ssh_sessions=sessions)
    if "application/x-ndjson" not in request.headers.get("accept", ""):
        return await preflight_service.create(user, prepared)

    async def stream() -> Any:
        queue: asyncio.Queue = asyncio.Queue()

        async def run() -> None:
            try:
                result = await preflight_service.create(
                    user,
                    prepared,
                    lambda item: queue.put_nowait({"type": "target", "result": item}),
                )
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

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )
