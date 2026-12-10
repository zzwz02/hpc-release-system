"""JIRA agent conversation use cases: hand-over, follow-up messages, cancel, delete, models."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import shutil
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from app.core import runtime_config
from app.core.api.errors import ApiError, AuthzError
from app.core.config import settings
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import loads_json, new_id, transaction
from app.integrations.agent_runtime import jira_executor
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError
from app.modules.jira_agent.conversations import issue_query_service, views
from app.modules.jira_agent.conversations.repo import (
    conversation_repo,
    event_repo,
    machine_repo,
    turn_repo,
)
from app.modules.jira_agent.shared import (
    connections_repo,
    connections_service,
    group_config,
    issue_access,
    models_service,
    preflight_service,
)
from app.modules.jira_agent.shared.domain import config as domain_config
from app.modules.jira_agent.shared.domain import execution as domain_execution
from app.modules.jira_agent.testing import execution as testing_execution
from app.modules.platform.public import jira_username_for_user

if TYPE_CHECKING:
    from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner

logger = logging.getLogger(__name__)

_CLOSE_TEXT = {
    "superseded": "JIRA assignee 已变更，本对话已结束（只读）",
    "new_conversation": "已新建对话，本对话已结束（只读）",
}

_RECOVERING_TEXT = "正在重新接管本轮并核对远端状态，请稍后再试"


def _decode_uploads(files: list[dict] | None) -> list[tuple[str, bytes]]:
    files = files or []
    if len(files) > issue_query_service.MAX_UPLOAD_FILES:
        raise ValueError(f"一次最多上传 {issue_query_service.MAX_UPLOAD_FILES} 个文件")
    decoded = []
    for item in files:
        name = domain_config.safe_filename(item.get("filename") or "")
        try:
            data = base64.b64decode(item.get("content_base64") or "", validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"文件 {name} 内容不是有效的 base64") from exc
        if len(data) > issue_query_service.MAX_UPLOAD_BYTES:
            raise ValueError(
                f"文件 {name} 超过 {issue_query_service.MAX_UPLOAD_BYTES // (1024 * 1024)}MB"
            )
        decoded.append((name, data))
    return decoded


def _store_upload(
    conn: sqlite3.Connection,
    conversation_id: str,
    turn_id: str,
    name: str,
    data: bytes,
    *,
    remote_path: str = "",
) -> dict:
    folder = Path(settings.jira_agent_data_dir) / conversation_id / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    local = folder / name
    index = 1
    while local.exists():
        local = folder / f"{index}-{name}"
        index += 1
    local.write_bytes(data)
    return machine_repo.add_file(
        conn,
        conversation_id=conversation_id,
        turn_id=turn_id,
        direction="input",
        source="upload",
        name=name,
        size=len(data),
        local_path=str(local),
        remote_path=remote_path,
    )


def _is_recovering(conversation_id: str, runner: JiraAgentRunner | None) -> bool:
    if runner is None:
        return False
    active = runner.active_for_conversation(conversation_id)
    return active is not None and active.phase == "recovering"


def _check_not_recovering(conversation_id: str, runner: JiraAgentRunner | None) -> None:
    if _is_recovering(conversation_id, runner):
        raise ApiError(409, _RECOVERING_TEXT)


def _check_not_deleting(conversation_id: str, runner: JiraAgentRunner | None) -> None:
    if runner is not None and runner.is_deleting(conversation_id):
        raise ApiError(409, "对话正在删除，请稍后再操作")


def _check_not_delivering(
    conn: sqlite3.Connection,
    conversation_id: str,
    runner: JiraAgentRunner | None,
) -> None:
    _check_not_deleting(conversation_id, runner)
    if conversation_repo.get_conversation(conn, conversation_id) is None:
        raise ApiError(404, "对话不存在或已删除")
    latest = turn_repo.latest_turn(conn, conversation_id)
    if latest and latest["delivery_status"] == "collecting":
        raise ApiError(409, "正在回收本轮文件，请完成后再操作")


def list_conversations(user: dict, *, runner: JiraAgentRunner | None = None) -> dict:
    with open_jira_agent_db() as conn:
        rows = conversation_repo.list_conversations(
            conn, username=None if issue_access.is_rm(user) else user["username"]
        )
        return {
            "conversations": [
                views.conversation_view(conn, user, row, runner=runner) for row in rows
            ]
        }


def get_conversation_detail(
    user: dict, conversation_id: str, *, runner: JiraAgentRunner | None = None
) -> dict:
    with open_jira_agent_db() as conn:
        conversation = views.get_visible(conn, user, conversation_id)
        reporter_access = not views.can_view(user, conversation)
        history = [
            {
                "id": row["id"],
                "owner": row["owner"],
                "status": row["status"],
                "close_reason": row["close_reason"],
                "created_at": row["created_at"],
            }
            for row in conversation_repo.list_conversations(
                conn, issue_key=conversation["issue_key"]
            )
            if reporter_access or views.can_view(user, row)
        ]
        return {
            "conversation": views.conversation_view(conn, user, conversation, runner=runner),
            "turns": [
                views.turn_view(conn, turn) for turn in turn_repo.list_turns(conn, conversation_id)
            ],
            "files": [
                views.file_view(record) for record in machine_repo.list_files(conn, conversation_id)
            ],
            "events": event_repo.list_events(conn, conversation_id),
            "rev": event_repo.max_event_rev(conn, conversation_id),
            "issue_conversations": history,
            "upload_limits": {
                "max_files": issue_query_service.MAX_UPLOAD_FILES,
                "max_file_bytes": issue_query_service.MAX_UPLOAD_BYTES,
            },
        }


def list_events(
    user: dict,
    conversation_id: str,
    after_rev: int,
    *,
    runner: JiraAgentRunner | None = None,
) -> dict:
    with open_jira_agent_db() as conn:
        conversation = views.get_visible(conn, user, conversation_id)
        return {
            "conversation": views.conversation_view(conn, user, conversation, runner=runner),
            "events": event_repo.list_events(conn, conversation_id, after_rev=after_rev),
            "rev": event_repo.max_event_rev(conn, conversation_id),
        }


def _close_conversation_rows(
    conn: sqlite3.Connection,
    conversation: dict,
    reason: str,
    *,
    runner: JiraAgentRunner,
) -> str:
    if turn_repo.has_pending_comment_turn(conn, conversation["id"]):
        raise ApiError(409, "正在发送 JIRA 评论，请完成后再关闭对话")
    if any(runner.is_comment_busy(t["id"]) for t in turn_repo.list_turns(conn, conversation["id"])):
        raise ApiError(409, "正在发送 JIRA 评论，请完成后再关闭对话")
    _check_not_recovering(conversation["id"], runner)
    _check_not_delivering(conn, conversation["id"], runner)
    if not conversation_repo.close_conversation(conn, conversation["id"], reason):
        return ""
    turn = turn_repo.active_turn(conn, conversation["id"])
    running_turn_id = ""
    if turn is not None and not turn_repo.cancel_queued_turn(conn, turn["id"], _CLOSE_TEXT[reason]):
        running_turn_id = turn["id"]
    event_repo.add_event(
        conn,
        conversation_id=conversation["id"],
        kind="status",
        payload={"status": "closed", "text": _CLOSE_TEXT[reason]},
    )
    return running_turn_id


async def _finish_close(
    conn: sqlite3.Connection,
    conversation: dict,
    reason: str,
    running_turn_id: str,
    *,
    runner: JiraAgentRunner,
) -> None:
    if running_turn_id and not await runner.stop_turn(running_turn_id, "closed"):
        with transaction(conn):
            turn_repo.update_turn(
                conn,
                running_turn_id,
                status="interrupted",
                error=_CLOSE_TEXT[reason],
            )
    runner.schedule_archive(conversation["id"])


async def close_conversation(
    conn: sqlite3.Connection,
    conversation: dict,
    reason: str,
    *,
    runner: JiraAgentRunner,
) -> None:
    with transaction(conn):
        running_turn_id = _close_conversation_rows(conn, conversation, reason, runner=runner)
    await _finish_close(conn, conversation, reason, running_turn_id, runner=runner)


def list_model_defaults(user: dict) -> dict:
    if not issue_access.is_rm(user):
        raise AuthzError("只有 RM 可以管理默认模型")
    with open_jira_agent_db() as conn:
        return {
            "groups": [
                {
                    "agent_group": group.name,
                    "display_name": group.display_name,
                    **(
                        connections_repo.model_defaults(conn, group.name)
                        or {
                            "executor_backend": group.executor_backend,
                            "connection_id": "",
                            "model_provider": "",
                            "model": "",
                            "effort": "",
                            "revision": 0,
                            "updated_by": "",
                            "updated_at": "",
                        }
                    ),
                }
                for group in group_config.load_groups().values()
            ]
        }


async def default_model(user: dict, group_name: str) -> dict:
    group = group_config.load_groups().get(group_name)
    if group is None:
        raise ValueError("数字员工组不存在")
    group = connections_service.execution_group(user, group)
    catalog = await _model_catalog(group_name, selected_group=group, strict_defaults=True)
    model, effort = catalog.select(catalog.default_provider)
    return {
        "executor_backend": group.executor_backend,
        "model_provider": catalog.default_provider,
        "model": model,
        "effort": effort,
    }


async def save_model_defaults(user: dict, group_name: str, body: dict) -> dict:
    if not issue_access.is_rm(user):
        raise AuthzError("只有 RM 可以管理默认模型")
    catalog = await _model_catalog(
        group_name,
        executor_backend=body["executor_backend"],
        connection_id=body.get("connection_id", ""),
        use_defaults=False,
    )
    provider = body.get("model_provider") or catalog.default_provider
    model, effort = catalog.select(provider, body.get("model", ""), body.get("effort", ""))
    values = {
        "executor_backend": body["executor_backend"],
        "connection_id": body.get("connection_id", ""),
        "model_provider": provider,
        "model": model,
        "effort": effort,
    }
    with open_jira_agent_db() as conn, transaction(conn):
        if not connections_repo.save_model_defaults(
            conn, group_name, values, body["revision"], user["username"]
        ):
            raise ApiError(409, "默认模型已被其他人修改，请重新读取后再保存")
        return connections_repo.model_defaults(conn, group_name) or {}


def list_executors(user: dict, group_name: str) -> dict:
    if not issue_access.is_rm(user):
        raise AuthzError("只有 RM 可以选择执行后端")
    group = group_config.load_groups().get(group_name)
    if group is None:
        raise ValueError("数字员工组不存在")
    with open_jira_agent_db() as conn:
        saved = connections_repo.model_defaults(conn, group.name)
    return {
        "executors": jira_executor.choices(group),
        "default_executor": saved["executor_backend"] if saved else group.executor_backend,
    }


async def list_models(
    user: dict,
    group_name: str,
    executor_backend: str = "",
    conversation_id: str = "",
    connection_id: str | None = None,
) -> dict:
    if not issue_access.is_rm(user):
        raise AuthzError("只有 RM 可以选择模型和 effort")
    conversation = None
    if conversation_id:
        with open_jira_agent_db() as conn:
            conversation = views.get_visible(conn, user, conversation_id)
        if conversation["agent_group"] != group_name:
            raise ApiError(409, "对话所属组不一致")
    return (
        await _model_catalog(
            group_name,
            conversation,
            executor_backend,
            connection_id=connection_id,
        )
    ).view()


async def _model_catalog(
    group_name: str,
    conversation: dict | None = None,
    executor_backend: str = "",
    *,
    use_defaults: bool = True,
    strict_defaults: bool = False,
    connection_id: str | None = None,
    selected_group: domain_config.AgentGroup | None = None,
) -> models_service.ModelCatalog:
    group = group_config.load_groups().get(group_name)
    if group is None:
        raise ValueError("数字员工组不存在")
    if conversation is not None:
        group = jira_executor.for_conversation(group, conversation)
        if executor_backend and executor_backend != group.executor_backend:
            raise ApiError(409, "同一对话固定执行后端，切换请新建对话")
        if connection_id is not None and connection_id != group.connection_id:
            raise ApiError(409, "同一对话固定执行服务，切换请新建对话")
    else:
        group = selected_group or (
            jira_executor.select(group, executor_backend, connection_id)
            if connection_id is not None
            else connections_service.execution_group({"role": "RM"}, group, executor_backend)
        )
    try:
        async with jira_executor.create_client(group) as client:
            catalog = await models_service.read_catalog(client, group)
    except CodexAppServerError as exc:
        raise ApiError(502, str(exc)) from exc
    if conversation is None and use_defaults:
        with open_jira_agent_db() as conn:
            saved = connections_repo.model_defaults(conn, group_name)
        if (
            saved
            and saved["executor_backend"] == group.executor_backend
            and saved["connection_id"] == group.connection_id
        ):
            try:
                catalog.select(saved["model_provider"], saved["model"], saved["effort"])
            except ValueError as exc:
                message = "网站默认模型不可用，请由 RM 在平台配置中重新设置：" + str(exc)
                if strict_defaults:
                    raise ApiError(409, message) from exc
                catalog.errors.append({"provider": saved["model_provider"], "message": message})
            else:
                catalog.default_provider = saved["model_provider"]
                catalog.provider(saved["model_provider"]).update(
                    default_model=saved["model"], default_effort=saved["effort"]
                )
    return catalog


async def model_choice(
    user: dict,
    group_name: str,
    body: dict,
    *,
    fixed_provider: str = "",
    conversation: dict | None = None,
    selected_group: domain_config.AgentGroup | None = None,
) -> tuple[str, str, str]:
    return await _model_choice(
        user,
        group_name,
        body,
        fixed_provider=fixed_provider,
        conversation=conversation,
        selected_group=selected_group,
    )


async def _model_choice(
    user: dict,
    group_name: str,
    body: dict,
    *,
    fixed_provider: str = "",
    conversation: dict | None = None,
    selected_group: domain_config.AgentGroup | None = None,
) -> tuple[str, str, str]:
    model = (body.get("model") or "").strip()
    effort = (body.get("effort") or "").strip()
    provider = (body.get("model_provider") or "").strip()
    if (model or effort or provider) and not issue_access.is_rm(user):
        raise AuthzError("只有 RM 可以选择服务商、模型和 effort")
    if fixed_provider and provider and provider != fixed_provider:
        raise ApiError(409, "同一对话固定服务商，切换 GPT/DeepSeek 请新建对话")
    backend = (body.get("executor_backend") or "").strip()
    if backend and not issue_access.is_rm(user):
        connections_service.execution_group(user, group_config.load_groups()[group_name], backend)
    catalog = await _model_catalog(
        group_name,
        conversation,
        backend,
        selected_group=selected_group,
        strict_defaults=True,
    )
    provider = fixed_provider or provider or catalog.default_provider
    model, effort = catalog.select(provider, model, effort)
    return model, effort, provider


async def _resolve_legacy_provider(conn: sqlite3.Connection, conversation: dict) -> str:
    if conversation["model_provider"]:
        return str(conversation["model_provider"])
    group = group_config.load_groups().get(conversation["agent_group"])
    if group is None:
        raise ValueError("数字员工组不存在")
    group = jira_executor.for_conversation(group, conversation)
    try:
        async with jira_executor.create_client(group) as client:
            if conversation["thread_id"]:
                result = await client.request(
                    "thread/read",
                    {"threadId": conversation["thread_id"], "includeTurns": False},
                )
                provider = (result.get("thread") or {}).get("modelProvider") or ""
            else:
                provider = (await client.model_settings(group.workspace_root))["provider"]
        with transaction(conn):
            conversation_repo.bind_model_provider(conn, conversation["id"], provider)
        conversation["model_provider"] = provider
        return provider
    except CodexAppServerError as exc:
        raise ApiError(502, "无法确认旧对话的服务商，请检查 app-server 连接") from exc


async def handover(user: dict, body: dict, *, runner: JiraAgentRunner) -> dict:
    issue = await issue_access.fetch_issue(body.get("issue_key", ""))
    if not issue_access.can_view_issue(user):
        raise ApiError(404, "JIRA 工单不存在或无权访问")
    issue_access.check_actor(user, issue)
    assignee = issue_access.assignee_name(issue)
    if not assignee:
        raise ApiError(409, "工单没有 assignee，请先在 JIRA 指派负责人")
    note = (body.get("note") or "").strip()
    uploads = _decode_uploads(body.get("files"))
    post_comment = False
    group = domain_config.group_for_issue(group_config.load_groups(), issue["components"])
    group = connections_service.execution_group(user, group, body.get("executor_backend", ""))

    model, effort, provider = await _model_choice(user, group.name, body, selected_group=group)
    with open_jira_agent_db() as conn:
        prior = preflight_service.previous(conn, user, body)
        if prior:
            existing_conv = conversation_repo.get_conversation(conn, prior["consumed_by"])
            assert existing_conv is not None
            return {
                "created": False,
                "conversation": views.conversation_view(conn, user, existing_conv, runner=runner),
            }
        existing = conversation_repo.get_open_conversation(conn, issue["key"])
        if existing is not None:
            _check_not_recovering(existing["id"], runner)
            _check_not_delivering(conn, existing["id"], runner)
        scope = {"kind": "jira", "issue_key": issue["key"], "owner": assignee.casefold()}
        receipt = preflight_service.resolve(conn, user, group, body, scope)
        machine = domain_execution.legacy_machine(receipt["execution"])
        existing = conversation_repo.get_open_conversation(conn, issue["key"])
        if existing is not None:
            _check_not_deleting(existing["id"], runner)
            same_owner = issue_access.same_user(existing["owner"], assignee)
            if same_owner and not body.get("new_conversation"):
                return {
                    "created": False,
                    "conversation": views.conversation_view(conn, user, existing, runner=runner),
                }
        close_reason = (
            "new_conversation"
            if existing and issue_access.same_user(existing["owner"], assignee)
            else "superseded"
        )
        old_running_turn = ""
        conversation_id = new_id("jac")
        try:
            with transaction(conn):
                prior = preflight_service.previous(conn, user, body)
                if prior:
                    existing_conv = conversation_repo.get_conversation(conn, prior["consumed_by"])
                    assert existing_conv is not None
                    return {
                        "created": False,
                        "conversation": views.conversation_view(
                            conn, user, existing_conv, runner=runner
                        ),
                    }
                issue_access.check_risk_lock(user, issue["key"], conn)
                preflight_service.consume(conn, user, body, receipt, conversation_id)
                if existing:
                    old_running_turn = _close_conversation_rows(
                        conn, existing, close_reason, runner=runner
                    )
                conversation = conversation_repo.create_conversation(
                    conn,
                    conversation_id=conversation_id,
                    issue_key=issue["key"],
                    issue_summary=issue["summary"],
                    agent_group=group.name,
                    owner=assignee,
                    created_by=user["username"],
                    workspace=domain_config.workspace_path(group, issue["key"], conversation_id),
                    machine=machine,
                    model_provider=provider,
                    execution_config=receipt["execution"],
                    execution_snapshot=receipt["snapshot"],
                    executor_binding=jira_executor.binding(group),
                )
                turn = turn_repo.create_turn(
                    conn,
                    conversation_id=conversation_id,
                    trigger="handover",
                    created_by=user["username"],
                    input_text=note,
                    post_comment=post_comment,
                    model=model,
                    effort=effort,
                )
                for name, data in uploads:
                    _store_upload(conn, conversation_id, turn["id"], name, data)
                event_repo.add_event(
                    conn,
                    conversation_id=conversation_id,
                    turn_id=turn["id"],
                    kind="user_message",
                    payload={
                        "author": user["username"],
                        "text": note or f"把 {issue['key']} 交给 {group.display_name} 处理",
                        "files": [name for name, _ in uploads],
                        "mode": "handover",
                        "post_comment": post_comment,
                    },
                )
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, "该工单刚刚已被交给 agent，请刷新后查看") from exc
        if existing:
            await _finish_close(conn, existing, close_reason, old_running_turn, runner=runner)
        runner.wake()
        return {
            "created": True,
            "conversation": views.conversation_view(conn, user, conversation, runner=runner),
        }


async def send_message(
    user: dict, conversation_id: str, body: dict, *, runner: JiraAgentRunner
) -> dict:
    text = (body.get("text") or "").strip()
    uploads = _decode_uploads(body.get("files"))
    post_comment = False
    if not text and not uploads:
        raise ValueError("请输入补充信息或上传文件")

    with open_jira_agent_db() as conn:
        conversation = views.get_visible(conn, user, conversation_id)
        if conversation["source_kind"] == "test":
            raise ApiError(409, "测试运行不接受追加提示；请保存新版本或重新运行")
        if conversation["status"] != "open":
            raise ApiError(409, "该对话已结束（只读），请重新把工单交给 agent 新建对话")
        _check_not_recovering(conversation_id, runner)
        issue = await issue_access.fetch_issue(conversation["issue_key"])
        issue_access.check_risk_lock(user, issue["key"], conn)
        assignee = issue_access.assignee_name(issue)
        if not issue_access.same_user(assignee, conversation["owner"]):
            await close_conversation(conn, conversation, "superseded", runner=runner)
            raise ApiError(
                409,
                f"JIRA assignee 已变更为 {assignee or '无'}，本对话已结束；请由当前 "
                "assignee 交给 agent 新建对话",
            )
        issue_access.check_actor(user, issue)

        previous = turn_repo.latest_turn(conn, conversation_id) or {}
        if body.get("executor_backend"):
            bound = jira_executor.for_conversation(
                group_config.load_groups()[conversation["agent_group"]], conversation
            )
            if body["executor_backend"] != bound.executor_backend:
                raise ApiError(409, "同一对话固定执行后端，切换请新建对话")
        changing_model = any(key in body for key in ("model", "effort", "model_provider"))
        if changing_model:
            if not issue_access.is_rm(user):
                raise AuthzError("只有 RM 可以选择模型和 effort")
            provider = await _resolve_legacy_provider(conn, conversation)
            model, effort, _ = await _model_choice(
                user,
                conversation["agent_group"],
                body,
                fixed_provider=provider,
                conversation=conversation,
            )
        else:
            model, effort = previous.get("model", ""), previous.get("effort", "")
        if changing_model and turn_repo.active_turn(conn, conversation_id):
            raise ApiError(409, "本轮已排队或运行，模型和 effort 只能在新一轮选择")
        _check_not_delivering(conn, conversation_id, runner)
        names = [name for name, _ in uploads]
        active = runner.active_for_conversation(conversation_id)
        if active is not None and active.phase == "running":
            if not getattr(active.client, "supports_steer", True):
                backend = loads_json(conversation["executor_binding_json"] or "{}", {}).get(
                    "backend", "codex"
                )
                raise ApiError(
                    409,
                    f"{jira_executor.EXECUTOR_NAMES[backend]} 当前不支持运行中追加，请等本轮结束后发送下一轮",
                )
            return await _steer(
                conn, user, conversation, active, text, uploads, post_comment, runner=runner
            )
        if active is not None and active.phase != "preparing":
            raise ApiError(409, "agent 正在启动或收尾本轮，请几秒后再发送")

        with transaction(conn):
            issue_access.check_risk_lock(user, conversation["issue_key"], conn)
            turn = turn_repo.active_turn(conn, conversation_id)
            if turn is not None:
                turn_repo.append_turn_input(conn, turn["id"], text)
                turn_repo.update_turn(conn, turn["id"], post_comment=int(post_comment))
                mode = "merged"
            else:
                turn = turn_repo.create_turn(
                    conn,
                    conversation_id=conversation_id,
                    trigger="followup",
                    created_by=user["username"],
                    input_text=text,
                    post_comment=post_comment,
                    model=model,
                    effort=effort,
                )
                mode = "queued"
            for name, data in uploads:
                _store_upload(conn, conversation_id, turn["id"], name, data)
            event_repo.add_event(
                conn,
                conversation_id=conversation_id,
                turn_id=turn["id"],
                kind="user_message",
                payload={
                    "author": user["username"],
                    "text": text,
                    "files": names,
                    "mode": mode,
                    "post_comment": post_comment,
                },
            )
        runner.wake()
        return {
            "mode": mode,
            "conversation": views.conversation_view(conn, user, conversation, runner=runner),
        }


async def _steer(
    conn: sqlite3.Connection,
    user: dict,
    conversation: dict,
    active: Any,
    text: str,
    uploads: list[tuple[str, bytes]],
    post_comment: bool,
    *,
    runner: JiraAgentRunner,
) -> dict:
    remote = []
    try:
        for name, data in uploads:
            rel = f"uploads/{new_id('up')}-{name}"
            await runner.upload_to_active(active, f"{conversation['workspace']}/{rel}", data)
            with transaction(conn):
                _store_upload(
                    conn,
                    conversation["id"],
                    active.turn_id,
                    name,
                    data,
                    remote_path=rel,
                )
            remote.append(rel)
        issue_access.check_risk_lock(user, conversation["issue_key"], conn)
        steer_text = text or "用户上传了补充文件，请查看。"
        if remote:
            steer_text += "\n新上传文件：\n" + "\n".join(f"- {rel}" for rel in remote)
        await runner.steer(active, steer_text)
    except CodexAppServerError as exc:
        raise ApiError(409, f"补充信息未送达 agent（{exc}），请稍后重试") from exc
    with transaction(conn):
        turn_repo.update_turn(conn, active.turn_id, post_comment=int(post_comment))
        event_repo.add_event(
            conn,
            conversation_id=conversation["id"],
            turn_id=active.turn_id,
            kind="user_message",
            payload={
                "author": user["username"],
                "text": text,
                "files": [n for n, _ in uploads],
                "mode": "steer",
                "post_comment": post_comment,
            },
        )
    return {
        "mode": "steer",
        "conversation": views.conversation_view(conn, user, conversation, runner=runner),
    }


async def cancel(user: dict, conversation_id: str, *, runner: JiraAgentRunner) -> dict:
    with open_jira_agent_db() as conn:
        conversation = views.get_visible(conn, user, conversation_id)
        issue_access.check_risk_lock(user, conversation["issue_key"], conn)
        if not (
            issue_access.is_rm(user)
            or issue_access.same_user(user.get("username", ""), conversation["owner"])
            or issue_access.same_user(jira_username_for_user(user), conversation["owner"])
        ):
            raise AuthzError("只有对话 owner 或 RM 可以取消")
        _check_not_recovering(conversation_id, runner)
        turn = turn_repo.active_turn(conn, conversation_id)
        if turn is None:
            raise ApiError(409, "当前没有排队或运行中的轮次")
        with transaction(conn):
            cancelled = turn_repo.cancel_queued_turn(conn, turn["id"], "已由用户取消排队")
            if cancelled:
                event_repo.add_event(
                    conn,
                    conversation_id=conversation_id,
                    turn_id=turn["id"],
                    kind="status",
                    payload={"status": "cancelled", "text": "已由用户取消排队"},
                )
        if not cancelled and not await runner.stop_turn(turn["id"], "user"):
            with transaction(conn):
                turn_repo.update_turn(conn, turn["id"], status="interrupted", error="已由用户中断")
        return {"conversation": views.conversation_view(conn, user, conversation, runner=runner)}


async def retry_delivery(user: dict, turn_id: str, *, runner: JiraAgentRunner) -> dict:
    with open_jira_agent_db() as conn:
        turn = turn_repo.get_turn(conn, turn_id)
        if turn is None:
            raise ApiError(404, "轮次不存在")
        conversation = views.get_visible(conn, user, turn["conversation_id"])
        if conversation["status"] != "open":
            raise ApiError(409, "对话已结束，不能重试交付")
        if conversation["source_kind"] == "jira":
            issue = await issue_access.fetch_issue(conversation["issue_key"])
            issue_access.check_actor(user, issue)
            if not issue_access.same_user(issue_access.assignee_name(issue), conversation["owner"]):
                raise ApiError(409, "JIRA assignee 已变更，不能重试旧对话交付")
        group = group_config.load_groups().get(conversation["agent_group"])
        if group is None:
            raise ApiError(409, "数字员工组配置不可用")
        group = testing_execution.group_for(conn, conversation, group)
        with transaction(conn):
            _check_not_deleting(conversation["id"], runner)
            conversation = views.get_visible(conn, user, conversation["id"])
            latest = turn_repo.latest_turn(conn, conversation["id"])
            if (
                conversation["status"] != "open"
                or latest is None
                or latest["id"] != turn_id
                or turn_repo.active_turn(conn, conversation["id"])
                or runner.active_for_conversation(conversation["id"])
            ):
                raise ApiError(409, "仅可重试当前对话最新一轮的交付，请等待当前操作结束")
            if not turn_repo.claim_delivery(conn, turn_id):
                raise ApiError(409, "该轮交付无需重试或正在回收")
            runner.delivery_state(conn, conversation["id"], turn_id, "collecting", [])
        latest_turn = turn_repo.get_turn(conn, turn_id)
        assert latest_turn is not None
        await runner.retry_delivery(conn, group, conversation, latest_turn)
        return {"turn": views.turn_view(conn, turn_repo.get_turn(conn, turn_id))}


async def delete_conversation(user: dict, conversation_id: str, *, runner: JiraAgentRunner) -> dict:
    if not issue_access.is_rm(user):
        raise AuthzError("只有 RM 可以删除对话")
    if runner.is_deleting(conversation_id):
        raise ApiError(409, "该对话正在删除，请稍后再试")
    runner.mark_deleting(conversation_id)
    warnings: list[str] = []
    try:
        with open_jira_agent_db() as conn:
            conversation = conversation_repo.get_conversation(conn, conversation_id)
            if conversation is None:
                raise ApiError(404, "对话不存在或已删除")
            if conversation["source_kind"] == "test":
                raise ApiError(409, "测试记录不能通过 Jira 对话接口删除")
            if (
                any(
                    runner.is_comment_busy(t["id"])
                    for t in turn_repo.list_turns(conn, conversation_id)
                )
                or runner.active_for_conversation(conversation_id)
                or not conversation_repo.can_delete_conversation(conn, conversation_id)
            ):
                raise ApiError(409, "对话仍在执行、回收文件或发布评论，请稍后再删除")
            host = f"未知机器（组 {conversation['agent_group']}）"
            try:
                group = group_config.load_groups().get(conversation["agent_group"])
                if group is None:
                    raise ValueError("数字员工组配置不可用")
                group = jira_executor.for_conversation(group, conversation)
                host = urlsplit(group.endpoint).hostname or host
                if ":" in host:
                    host = f"[{host}]"
                workspace = domain_config.workspace_for_deletion(group, conversation)
                async with jira_executor.create_client(group) as client:
                    await client.remove_directory(workspace)
            except (
                CodexAppServerError,
                runtime_config.ConfigError,
                ValueError,
            ):
                warnings.append(
                    f"B 上目录未清理：{host}:{conversation['workspace']}，请联系管理员手动清理"
                )
                logger.warning(
                    "Could not remove B workspace for deleted conversation %s",
                    conversation_id,
                )
            with transaction(conn):
                if not conversation_repo.delete_conversation(conn, conversation_id):
                    raise ApiError(409, "对话状态已变化；记录已保留，请刷新后重试")
    finally:
        runner.unmark_deleting(conversation_id)

    if Path(conversation_id).name == conversation_id and conversation_id.startswith("jac_"):
        folder = Path(settings.jira_agent_data_dir) / conversation_id
        try:
            if folder.is_symlink():
                folder.unlink()
            elif folder.exists():
                await asyncio.to_thread(shutil.rmtree, folder)
        except OSError:
            logger.warning(
                "Could not remove local files for deleted conversation %s",
                conversation_id,
            )
            warnings.append("本地文件清理失败，请联系管理员清理")
    warning = "对话已删除，但" + "；".join(warnings) if warnings else ""
    return {
        "deleted": True,
        "issue_key": conversation["issue_key"],
        "warning": warning,
    }
