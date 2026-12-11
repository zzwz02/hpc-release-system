"""Low-level turn execution primitives (input sync, start, consume, item recording, finish)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import time
from pathlib import Path

from app.core.config import settings
from app.core.db.sqlite import dumps_json, transaction
from app.core.timeutil import beijing_timestamp
from app.integrations import jira
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError
from app.modules.jira_agent.conversations.domain.prompts import (
    RESULT_TOOL_INSTRUCTIONS,
    build_issue_snapshot,
    build_turn_prompt,
    continuation_result,
    developer_instructions,
    render_issue_markdown,
)
from app.modules.jira_agent.conversations.domain.schema import (
    RESULT_SCHEMA,
    parse_result,
    parse_stored_result,
    parse_submitted_result,
    result_tool_schema,
)
from app.modules.jira_agent.conversations.repo import (
    conversation_repo,
    event_repo,
    machine_repo,
    turn_repo,
)
from app.modules.jira_agent.conversations.runner import execution_evidence, models
from app.modules.jira_agent.conversations.runner.artifact_collector import (
    deliver_result,
    delivery_state,
)
from app.modules.jira_agent.conversations.runner.models import (
    OUTPUT_LIMIT,
    ActiveTurn,
    add_event,
    compaction_state,
    error_text,
    interrupt_active,
)
from app.modules.jira_agent.shared import models_service, preflight_service, usage_repo
from app.modules.jira_agent.shared.domain import execution as domain_execution
from app.modules.jira_agent.shared.domain.config import (
    AgentGroup,
    detect_machine,
    is_cybersecurity_risk_warning,
    safe_filename,
)
from app.modules.jira_agent.shared.domain.usage import codex_usage
from app.modules.jira_agent.testing import execution as testing_execution

logger = logging.getLogger(__name__)


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


def unique_rel(folder: str, name: str, used: set[str], salt: str) -> str:
    rel = f"{folder}/{name}"
    if rel in used:
        rel = f"{folder}/{salt}-{name}"
    used.add(rel)
    return rel


def note_machine(conn: sqlite3.Connection, active: ActiveTurn, machine: str) -> None:
    """Show the machine on the conversation while the turn is still running."""
    if not machine or machine in active.machines_used:
        return
    if machine not in active.machine_targets:
        add_event(
            conn,
            active.conversation_id,
            active.turn_id,
            "status",
            {"status": "warning", "text": f"结果报告了本轮允许范围之外的机器：{machine}"},
        )
        return
    active.machines_used = (*active.machines_used, machine)
    active.machine_used = machine if len(active.machines_used) == 1 else ""
    with transaction(conn):
        turn_repo.update_turn(
            conn, active.turn_id, machines_used_json=dumps_json(list(active.machines_used))
        )
        conversation_repo.set_machine_used(conn, active.conversation_id, active.machine_used)


def record_item(
    conn: sqlite3.Connection, active: ActiveTurn, item: dict, completed: bool
) -> str | None:
    """Store one thread item as a timeline event; returns agent message text."""
    cid, tid = active.conversation_id, active.turn_id
    kind, item_id = item.get("type", ""), item.get("id", "")
    if kind == "agentMessage":
        if not completed:
            return None
        text = item.get("text") or ""
        try:
            parse_result(text, schema=active.output_schema)
        except ValueError:
            add_event(
                conn,
                cid,
                tid,
                "agent_message",
                {"text": text, "phase": item.get("phase") or ""},
                item_id,
            )
        return text
    if kind == "commandExecution":
        add_event(
            conn,
            cid,
            tid,
            "command",
            {
                "command": item.get("command") or "",
                "cwd": item.get("cwd") if isinstance(item.get("cwd"), str) else "",
                "status": item.get("status") or "",
                "exit_code": item.get("exitCode"),
                "duration_ms": item.get("durationMs"),
                "output": clip(item.get("aggregatedOutput") or "", OUTPUT_LIMIT),
            },
            item_id,
        )
        for target in active.machine_targets:
            if detect_machine(item.get("command") or "", (target,)):
                note_machine(conn, active, target)
    elif kind == "fileChange" and completed:
        add_event(
            conn,
            cid,
            tid,
            "file_change",
            {
                "status": item.get("status") or "",
                "changes": [
                    {
                        "path": change.get("path") or "",
                        "kind": (change.get("kind") or {}).get("type", ""),
                        "diff": clip(change.get("diff") or "", OUTPUT_LIMIT),
                    }
                    for change in item.get("changes") or []
                ],
            },
            item_id,
        )
    elif kind == "reasoning" and completed:
        parts = [
            part if isinstance(part, str) else str(part.get("text", ""))
            for part in item.get("summary") or []
        ]
        summary = "\n".join(p for p in parts if p).strip()
        if summary:
            add_event(conn, cid, tid, "reasoning", {"text": summary}, item_id)
    elif kind == "acpTool" or (completed and kind not in ("userMessage", "hookPrompt", "contextCompaction")):
        detail = {k: v for k, v in item.items() if k not in ("id", "type")}
        output = detail.pop("output", None) if kind == "acpTool" else None
        if output:
            execution_evidence.record(Path(settings.jira_agent_data_dir) / cid / tid, item)
        add_event(
            conn,
            cid,
            tid,
            "tool",
            {
                "type": kind,
                "detail": clip(json.dumps(detail, ensure_ascii=False), 2000),
                **({"output": clip(output, OUTPUT_LIMIT)} if output else {}),
            },
            item_id,
        )
    return None


async def submit_result(conn: sqlite3.Connection, active: ActiveTurn, message: dict) -> None:
    params = message.get("params") or {}
    success = False
    try:
        if (
            active.result_schema is None
            or active.stop_reason
            or params.get("namespace")
            or params.get("tool") != "submit_result"
            or not params.get("callId")
            or params.get("threadId") != active.thread_id
            or params.get("turnId") != active.codex_turn_id
        ):
            raise ValueError("该请求不属于正在执行的结果提交任务")
        tool = event_repo.event_by_item_id(
            conn, active.conversation_id, f"result-tool:{active.thread_id}"
        )
        flat = bool(tool and tool["payload"].get("arguments_format") == "flat-v1")
        result = parse_submitted_result(params.get("arguments"), active.result_schema, flat=flat)
        if active.submitted_result and json.loads(active.submitted_result) != result:
            raise ValueError("本轮已经接收结果，请结束本轮，不再修改或重复执行任务")
        if not active.submitted_result:
            # Commit before acknowledgement: reconnect can recover this exact
            # submission even if the reply or completed notification is lost.
            add_event(
                conn,
                active.conversation_id,
                active.turn_id,
                "tool",
                {
                    "type": "submit_result",
                    "result": result,
                    "detail": "结构化结论已校验并接收",
                },
                f"submitted-result:{active.codex_turn_id}",
            )
            active.submitted_result = dumps_json(result)
        success, text = True, "结果已接收，请结束本轮，不再调用工具。"
    except ValueError as exc:
        text = f"结果未接收：{exc}。请修正参数后重试。"
    await active.client.respond_tool(  # type: ignore[union-attr]
        message["id"],
        {"success": success, "contentItems": [{"type": "inputText", "text": text}]},
    )


async def stop_leftover_turn(conn: sqlite3.Connection, active: ActiveTurn, thread: dict) -> None:
    """Interrupt a turn still running on the thread from an abandoned run."""
    if (thread.get("status") or {}).get("type") != "active":
        return
    client, cid, tid = active.client, active.conversation_id, active.turn_id
    turns = await client.list_turns(active.thread_id, items_view="notLoaded")  # type: ignore[union-attr]
    leftover = next((t for t in turns if t.get("status") == "inProgress"), None)
    if leftover is None:
        return
    add_event(
        conn,
        cid,
        tid,
        "status",
        {"status": "running", "text": "执行服务上本对话还有未结束的上一轮，先中断它"},
    )
    try:
        await client.interrupt_turn(active.thread_id, leftover["id"])  # type: ignore[union-attr]
    except CodexAppServerError as exc:
        logger.warning("interrupt of leftover turn %s failed: %s", leftover["id"], exc)
    deadline = time.monotonic() + models.INTERRUPT_GRACE_SECONDS
    while time.monotonic() < deadline:
        message = await client.next_event(timeout=models.SCAN_SECONDS)  # type: ignore[union-attr]
        if message and message.get("method") == "turn/completed":
            if ((message.get("params") or {}).get("turn") or {}).get("id") == leftover["id"]:
                return
    raise CodexAppServerError("执行服务上的上一轮未能在限时内中断，请稍后再发送")


async def sync_inputs(
    conn: sqlite3.Connection, active: ActiveTurn, conversation: dict, issue: dict
) -> list[str]:
    """Write issue.md, new JIRA attachments and pending uploads to the workspace."""
    client, cid, tid = active.client, conversation["id"], active.turn_id
    workspace = conversation["workspace"]
    for sub in ("attachments", "uploads", "work", "artifacts"):
        await client.create_directory(f"{workspace}/{sub}")  # type: ignore[union-attr]

    attachment_paths = machine_repo.jira_attachment_paths(conn, cid)
    used = machine_repo.remote_paths(conn, cid)
    for att in issue.get("attachments") or []:
        if att["id"] in attachment_paths:
            continue
        rel = unique_rel("attachments", safe_filename(att["filename"]), used, att["id"])
        try:
            data = await asyncio.to_thread(jira.download_attachment, att["content_url"])
        except Exception as exc:
            attachment_paths[att["id"]] = f"下载失败：{error_text(exc)}"
            add_event(
                conn,
                cid,
                tid,
                "error",
                {"text": f"附件 {att['filename']} 下载失败：{error_text(exc)}"},
            )
            continue
        await client.write_file(f"{workspace}/{rel}", data)  # type: ignore[union-attr]
        with transaction(conn):
            machine_repo.add_file(
                conn,
                conversation_id=cid,
                turn_id=tid,
                direction="input",
                source="jira",
                source_ref=att["id"],
                name=att["filename"],
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                remote_path=rel,
            )
        attachment_paths[att["id"]] = rel
    markdown = render_issue_markdown(issue, attachment_paths)
    await client.write_file(f"{workspace}/issue.md", markdown.encode("utf-8"))  # type: ignore[union-attr]
    snapshot = build_issue_snapshot(issue, attachment_paths, markdown)
    await client.write_file(  # type: ignore[union-attr]
        f"{workspace}/issue.json",
        json.dumps(snapshot, ensure_ascii=False).encode("utf-8"),
    )
    acquisition = issue.get("acquisition") or {}
    if acquisition.get("status") != "complete":
        incomplete = [
            name
            for name, part in (acquisition.get("parts") or {}).items()
            if part.get("status") != "complete"
        ]
        add_event(
            conn,
            cid,
            tid,
            "status",
            {
                "status": "running",
                "text": "工单材料采集不完整，已保留可用内容与缺失原因：" + ", ".join(incomplete),
            },
        )

    uploaded: list[str] = []
    for record in machine_repo.pending_uploads(conn, cid):
        data = Path(record["local_path"]).read_bytes()
        rel = unique_rel("uploads", safe_filename(record["name"]), used, record["id"])
        await client.write_file(f"{workspace}/{rel}", data)  # type: ignore[union-attr]
        with transaction(conn):
            machine_repo.set_file_remote_path(conn, record["id"], rel)
        uploaded.append(rel)
    add_event(
        conn,
        cid,
        tid,
        "status",
        {
            "status": "running",
            "text": (
                f"已同步工单快照、{len(attachment_paths)} 个附件、{len(uploaded)} 个上传文件到 "
                f"{workspace}"
            ),
        },
    )
    return uploaded


async def consume(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    deadline: float,
    final_text: str = "",
    *,
    compaction_only: bool = False,
) -> tuple[str, str, str]:
    """Record notifications until turn/completed; returns (status, error, final text)."""
    grace_deadline: float | None = None
    cid, tid = active.conversation_id, active.turn_id
    turn_row = turn_repo.get_turn(conn, tid)
    assert turn_row is not None
    guarded = getattr(group, "executor_backend", "codex") == "codex" and turn_row[
        "model"
    ].lower().startswith("glm-")
    if compaction_only:
        active.compaction_started = compaction_state(conn, active)["started"]
    while True:
        now = time.monotonic()
        if not active.stop_reason and now >= deadline:
            active.stop_reason = "timeout"
            add_event(
                conn,
                cid,
                tid,
                "status",
                {"status": "running", "text": "已到本轮限时，正在中断"},
            )
            if not compaction_only:
                await interrupt_active(active)
        if active.stop_reason and grace_deadline is None:
            if compaction_only:
                await interrupt_active(active)
            grace_deadline = now + models.INTERRUPT_GRACE_SECONDS
        if grace_deadline is not None and now >= grace_deadline:
            return "interrupted", "", final_text

        message = await active.client.next_event(timeout=models.SCAN_SECONDS) or {}  # type: ignore[union-attr]
        method = message.get("method", "")
        params = message.get("params") or {}
        if method == "item/tool/call":
            if compaction_only:
                await active.client.respond_tool(  # type: ignore[union-attr]
                    message["id"],
                    {
                        "success": False,
                        "contentItems": [
                            {
                                "type": "inputText",
                                "text": "当前仅进行上下文压缩，不接收业务结果。",
                            }
                        ],
                    },
                )
                continue
            await submit_result(conn, active, message)
            continue
        if params.get("threadId") and params["threadId"] != active.thread_id:
            continue
        if params.get("turnId") and params["turnId"] != active.codex_turn_id:
            continue
        if method == "client/requestRetry":
            add_event(
                conn, cid, tid, "status", {"status": "running", "text": params["message"]}
            )
            continue
        if method in ("error", "warning"):
            warning = (params.get("error") or {}).get("message") or params.get("message") or ""
            if is_cybersecurity_risk_warning(warning):
                add_event(conn, cid, tid, "warning", {"text": warning})
        if method in ("thread/tokenUsage/updated", "session/usage"):
            if (
                params.get("threadId") != active.thread_id
                or params.get("turnId") != active.codex_turn_id
            ):
                continue
            usage = (
                codex_usage(params.get("tokenUsage"))
                if method == "thread/tokenUsage/updated"
                else params.get("usage")
            )
            with transaction(conn):
                usage_repo.save(conn, cid, active.thread_id, active.codex_turn_id, usage)
        elif method in ("item/started", "item/completed"):
            if params.get("turnId") and params["turnId"] != active.codex_turn_id:
                continue
            item = params.get("item") or {}
            completed = method == "item/completed"
            if guarded and item.get("type") == "contextCompaction":
                if compaction_only:
                    if completed:
                        compaction_state(conn, active, completed=True)
                        active.compaction_started = 0
                        grace_deadline = time.monotonic() + models.INTERRUPT_GRACE_SECONDS
                else:
                    active.compaction_started = (
                        0 if completed else active.compaction_started or time.time()
                    )
                    add_event(
                        conn,
                        cid,
                        tid,
                        "status",
                        {
                            "status": "running",
                            "text": "上下文压缩完成" if completed else "正在压缩上下文",
                            "started": active.compaction_started,
                            "completed": completed,
                            "item_id": item.get("id"),
                        },
                        f"compaction:{active.codex_turn_id}",
                    )
            elif guarded and not compaction_only and active.compaction_started:
                active.compaction_started = 0
                add_event(
                    conn,
                    cid,
                    tid,
                    "status",
                    {
                        "status": "running",
                        "text": "上下文压缩完成，继续执行",
                        "started": 0,
                        "completed": True,
                    },
                    f"compaction:{active.codex_turn_id}",
                )
            text = None if compaction_only else record_item(conn, active, item, completed)
            if text is not None:
                final_text = text
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("id") != active.codex_turn_id:
                continue
            with transaction(conn):
                usage_repo.save(
                    conn,
                    cid,
                    active.thread_id,
                    active.codex_turn_id,
                    turn.get("sessionUsage"),
                )
                usage_repo.finish(conn, cid, active.thread_id, active.codex_turn_id)
            if turn.get("status") in ("failed", "interrupted"):
                active.failure_kind = (
                    "response" if turn.get("failure_kind") == "response" else "model"
                )
            if compaction_only and turn.get("status") == "completed":
                confirmed = compaction_state(conn, active).get("completed")
                return (
                    ("compacted", "", "")
                    if confirmed
                    else ("failed", "压缩轮次结束但未确认压缩成功", "")
                )
            return (
                turn.get("status") or "failed",
                ((turn.get("error") or {}).get("message") or ""),
                active.submitted_result if active.result_schema is not None else final_text,
            )
        elif method == "error" and not params.get("willRetry"):
            add_event(
                conn,
                cid,
                tid,
                "error",
                {"text": (params.get("error") or {}).get("message", "执行服务错误")},
            )
        elif method == "client/serverRequestRejected":
            add_event(
                conn,
                cid,
                tid,
                "error",
                {
                    "text": (
                        f"app-server 请求了网站不处理的交互 {params.get('method')}，"
                        "请检查 B 的 approval_policy"
                    )
                },
            )
        if (
            guarded
            and active.compaction_started
            and not active.stop_reason
            and time.time() - active.compaction_started >= models.GLM_COMPACTION_SECONDS
        ):
            if not compaction_only:
                compaction_state(
                    conn,
                    active,
                    phase="interrupting",
                    source_turn_id=active.codex_turn_id,
                    text="上下文压缩超时，正在中断当前轮",
                )
            active.failure_kind = "model"
            return "compaction_timeout", "上下文压缩超时", ""


async def start_turn(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    conversation: dict,
    deadline: float,
) -> tuple[str, str, str]:
    """Sync inputs, start or resume the thread, start the turn and consume it."""
    cid, tid = active.conversation_id, active.turn_id
    turn = turn_repo.get_turn(conn, tid)
    assert turn is not None
    first_execution = turn["seq"] == 1 or (
        conversation["source_kind"] == "test"
        and not any(t["codex_turn_id"] for t in turn_repo.list_turns(conn, cid))
    )
    snapshot = await preflight_service.refresh(group, conversation, first_turn=first_execution)
    active.machine_targets = tuple(snapshot["available_targets"])
    with transaction(conn):
        turn_repo.update_turn(conn, tid, execution_snapshot_json=dumps_json(snapshot))
        if domain_execution.configuration(conversation)["mode"] == "custom":
            event_repo.add_event(
                conn,
                conversation_id=cid,
                turn_id=tid,
                kind="environment_check",
                payload=snapshot,
            )
    if active.stop_reason or time.monotonic() >= deadline:
        return "interrupted", "", ""
    test = None
    if conversation["source_kind"] == "test":
        test = await testing_execution.prepare(conn, active.client, conversation, tid)
        issue, uploaded = test["input"]["issue"], []
    else:
        issue = await asyncio.to_thread(
            jira.get_issue_snapshot,
            conversation["issue_key"],
            timeout_seconds=max(0, deadline - time.monotonic()),
        )
        uploaded = await sync_inputs(conn, active, conversation, issue)

    turn = turn_repo.get_turn(conn, tid)
    assert turn is not None
    provider = conversation["model_provider"]
    # Resolve old rows from their original thread, not today's default.
    if not provider and conversation["thread_id"]:
        thread = await active.client.resume_thread(conversation["thread_id"])  # type: ignore[union-attr]
        provider = thread["effective_model_provider"]
    catalog = await models_service.read_catalog(active.client, group)  # type: ignore[arg-type]
    provider = provider or catalog.default_provider
    model, effort = catalog.select(
        provider,
        test["config"]["model"] if test else turn["model"],
        test["config"]["effort"] if test else turn["effort"],
    )
    config = models_service.thread_config(group, provider)
    if group.executor_backend == "codex" and provider == "metax":
        if conversation["thread_id"] and active.result_schema is None:
            raise ValueError(
                "此 MetaX 旧对话未注册结果提交工具，请新建对话后继续处理；原记录和产物保留"
            )
        active.result_schema = test["config"]["output_schema"] if test else RESULT_SCHEMA
    with transaction(conn):
        conversation_repo.bind_model_provider(conn, cid, provider)
        turn_repo.update_turn(conn, tid, model=model, effort=effort)

    if conversation["thread_id"]:
        active.thread_id = conversation["thread_id"]
        thread = await active.client.resume_thread(  # type: ignore[union-attr]
            active.thread_id, model=model, model_provider=provider, config=config
        )
    else:
        instructions = (
            test["config"]["instructions"].replace("/TEST_WORKSPACE", conversation["workspace"])
            if test
            else developer_instructions(group, conversation["issue_key"], conversation["workspace"])
        ) + (RESULT_TOOL_INSTRUCTIONS if active.result_schema is not None else "")
        tools = (
            [
                {
                    "type": "function",
                    "name": "submit_result",
                    "description": (
                        "Submit the final task result after completing and verifying the work."
                    ),
                    "inputSchema": result_tool_schema(active.result_schema),
                    "deferLoading": False,
                }
            ]
            if active.result_schema is not None
            else None
        )
        thread = await active.client.start_thread(  # type: ignore[union-attr]
            cwd=conversation["workspace"],
            developer_instructions=instructions,
            model=model,
            model_provider=provider,
            config=config,
            service_name="release-system-jira-agent",
            tools=tools,
        )
        active.thread_id = thread["id"]
        with transaction(conn):
            conversation_repo.set_thread_id(conn, cid, thread["id"])
            if active.result_schema is not None:
                event_repo.add_event(
                    conn,
                    conversation_id=cid,
                    turn_id=tid,
                    kind="metadata",
                    item_id=f"result-tool:{thread['id']}",
                    payload={"arguments_format": "flat-v1"},
                )

    if thread["effective_model_provider"] != provider:
        raise CodexAppServerError("实际 thread 的服务商与本对话不一致，请新建对话，未发送模型请求")
    await stop_leftover_turn(conn, active, thread)
    active.phase = "starting"
    turn = turn_repo.get_turn(conn, tid)  # re-read: messages may have been merged
    assert turn is not None
    previous = [
        item
        for item in turn_repo.list_turns(conn, cid)
        if item["seq"] < turn["seq"] and item["result_json"]
    ]
    prev = previous[-1] if previous else {}
    previous_result = parse_stored_result(prev["result_json"]) if prev else {}
    previous_summary = continuation_result(previous_result)
    prompt = build_turn_prompt(
        trigger=turn["trigger"],
        seq=turn["seq"],
        issue=issue,
        owner=conversation["owner"],
        created_by=turn["created_by"],
        input_text=turn["input_text"],
        uploaded=uploaded,
        machine_text=domain_execution.instructions(
            domain_execution.configuration(conversation), snapshot
        ),
        previous_result=dumps_json(previous_summary) if previous_summary else "",
        previous_comment=(
            prev.get("comment_body", "") if prev.get("comment_status") == "posted" else ""
        ),
    )
    if active.stop_reason or time.monotonic() >= deadline:
        active.stop_reason = active.stop_reason or "timeout"
        return "interrupted", "", ""
    heading = (
        "本轮执行机器"
        if domain_execution.configuration(conversation)["mode"] == "auto"
        else "出队环境复核"
    )
    full_prompt = (
        (test["config"]["prompt"] if test else prompt)
        + f"\n\n{heading}（以此为准）：\n"
        + domain_execution.instructions(domain_execution.configuration(conversation), snapshot)
        + (RESULT_TOOL_INSTRUCTIONS if active.result_schema is not None else "")
    )
    extra = (
        {
            "skill": (
                "hpc-jira-agent",
                conversation["workspace"] + "/.agents/skills/hpc-jira-agent/SKILL.md",
            )
        }
        if test and test["pack"].get("candidate_id") and group.executor_backend == "codex"
        else {}
    )
    codex_turn = await active.client.start_turn(  # type: ignore[union-attr]
        active.thread_id,
        full_prompt,
        output_schema=(
            None
            if active.result_schema is not None
            else (test["config"]["output_schema"] if test else RESULT_SCHEMA)
        ),
        model=model,
        effort=effort,
        **extra,
    )
    active.codex_turn_id = codex_turn["id"]
    active.phase = "running"
    with transaction(conn):
        turn_repo.update_turn(conn, tid, codex_turn_id=codex_turn["id"])
    if active.stop_reason:
        await interrupt_active(active)
    return await consume(conn, active, group, deadline)


async def finish_completed(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    conversation: dict,
    turn: dict,
    result: dict,
) -> None:
    # Persist the analysis before any file I/O; a transfer failure must not
    # discard it or trigger a new model run on restart.
    with transaction(conn):
        turn_repo.update_turn(
            conn,
            turn["id"],
            status="completed",
            result_json=dumps_json(result),
            conclusion=result["conclusion"],
            delivery_status="collecting",
            finished_at=beijing_timestamp(),
        )
        event_repo.add_event(
            conn,
            conversation_id=conversation["id"],
            turn_id=turn["id"],
            kind="result",
            item_id=f"result:{turn['id']}",
            payload=result,
        )
    delivery_state(conn, conversation["id"], turn["id"], "collecting", [])
    reported = result.get("machines_used")
    if not isinstance(reported, list):
        reported = [result.get("machine", "")]
    for target in reported:
        if isinstance(target, str):
            note_machine(conn, active, target.strip())
    await deliver_result(conn, active, group, conversation, turn, result)
