"""Turn recovery, compaction recovery, reattachment, and test resumption."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import sqlite3
import time
from typing import Any

from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import dumps_json, transaction
from app.core.timeutil import BEIJING_TZ, beijing_timestamp
from app.integrations.agent_runtime import jira_executor
from app.integrations.agent_runtime.codex_app_server import (
    CodexAppServerError,
    CodexTransportError,
)
from app.modules.jira_agent.conversations.domain.prompts import (
    COMMENT_INSTRUCTIONS,
    RESULT_TOOL_INSTRUCTIONS,
)
from app.modules.jira_agent.conversations.domain.schema import (
    RESULT_SCHEMA,
    parse_result,
)
from app.modules.jira_agent.conversations.repo import (
    conversation_repo,
    event_repo,
    machine_repo,
    turn_repo,
)
from app.modules.jira_agent.conversations.runner import models
from app.modules.jira_agent.conversations.runner.models import (
    RECOVERY_LIMIT,
    STOP_TEXT,
    ActiveTurn,
    add_event,
    compaction_state,
    error_text,
    interrupt_active,
    parse_timestamp,
    turn_deadline,
)
from app.modules.jira_agent.conversations.runner.turn_executor import (
    consume,
    finish_completed,
    record_item,
    start_turn,
    stop_leftover_turn,
)
from app.modules.jira_agent.shared import models_service, usage_repo
from app.modules.jira_agent.shared.domain import execution as domain_execution
from app.modules.jira_agent.shared.domain.config import (
    AgentGroup,
    is_model_capacity_error,
)
from app.modules.jira_agent.testing import execution as testing_execution
from app.modules.jira_agent.testing import repo as testing_repo
from app.modules.jira_agent.testing.domain import testing as domain_testing

logger = logging.getLogger(__name__)


async def reserve_recovery(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    deadline: float,
    reason: str,
    *,
    retry_pending: bool = False,
    result_repair: bool = False,
) -> bool:
    turn = turn_repo.get_turn(conn, active.turn_id)
    assert turn is not None
    count = turn["recovery_attempts"]
    delay = models.RECOVERY_BACKOFF_SECONDS * (count + 1)
    if active.stop_reason or count >= RECOVERY_LIMIT or time.monotonic() + delay >= deadline:
        return False
    with transaction(conn):
        kwargs: dict[str, Any] = {"recovery_attempts": count + 1}
        if retry_pending:
            kwargs["retry_pending"] = 1
        turn_repo.update_turn(conn, active.turn_id, **kwargs)
        event_repo.add_event(
            conn,
            conversation_id=active.conversation_id,
            turn_id=active.turn_id,
            item_id=f"result-repair:{active.turn_id}" if result_repair else "",
            kind="status",
            payload={
                "status": "running",
                "recovery_attempt": count + 1,
                "codex_turn_id": active.codex_turn_id,
                "text": f"本轮第 {count + 1} 次恢复：{reason}；沿用原时间预算",
            },
        )
    active.phase = "recovering"
    await asyncio.sleep(delay)
    return not active.stop_reason and time.monotonic() < deadline


def tool_free_failure(target: dict) -> bool:
    return (
        target.get("status") == "failed"
        and isinstance(target.get("items"), list)
        and all(item.get("type") in {"reasoning", "agentMessage"} for item in target["items"])
    )


def capacity_failure(error: str) -> bool:
    return is_model_capacity_error(error)


def rollout_compaction_started(text: str, not_before: float) -> float:
    """Recover a missed start from Codex's persisted compaction output only."""
    started = 0.0
    for line in text.splitlines():
        try:
            item = json.loads(line)
            timestamp = dt.datetime.fromisoformat(item["timestamp"]).timestamp()
        except (ValueError, KeyError, TypeError):
            continue
        if timestamp < not_before:
            continue
        if item.get("type") == "response_item":
            if (item.get("metadata") or {}).get("compaction_output"):
                started = started or timestamp
            else:
                started = 0.0
        elif item.get("type") == "compacted" or (
            item.get("type") == "event_msg"
            and (item.get("payload") or {}).get("type")
            in ("task_started", "task_complete", "turn_aborted")
        ):
            started = 0.0
    return started


def is_this_turn(codex_turn: dict, turn: dict) -> bool:
    if turn["codex_turn_id"]:
        return bool(codex_turn.get("id") == turn["codex_turn_id"])
    if "websiteTurnId" in codex_turn:
        return bool(codex_turn["websiteTurnId"] == turn["id"])
    claimed = parse_timestamp(turn["started_at"])
    started_at = codex_turn.get("startedAt")
    if not (claimed and started_at):
        return False
    return bool(started_at >= claimed.replace(tzinfo=BEIJING_TZ).timestamp())


async def recover_compaction(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    conversation: dict,
    deadline: float,
) -> tuple[str, str, str]:
    """Retry only compaction, once per business turn. Never replay original input."""
    conversation = conversation_repo.get_conversation(conn, active.conversation_id) or conversation
    active.thread_id = conversation["thread_id"]
    active.phase = "starting"
    state = compaction_state(conn, active)
    thread = await active.client.resume_thread(active.thread_id)  # type: ignore[union-attr]
    turns = await active.client.list_turns(active.thread_id)  # type: ignore[union-attr]
    if not turns:
        raise CodexAppServerError("无法核对压缩恢复状态，未启动新任务")
    latest = turns[0]
    if state["phase"] == "interrupting":
        if latest["id"] != state["source_turn_id"]:
            raise CodexAppServerError("压缩恢复时远端轮次已改变，未启动新任务")
        active.codex_turn_id = latest["id"]
        if latest["status"] == "completed":
            compaction_state(conn, active, phase="done", text="本轮已完成，继续回收结果")
            return await reattach(conn, active, group, conversation, deadline)
        await stop_leftover_turn(conn, active, thread)
        latest = (await active.client.list_turns(active.thread_id))[0]  # type: ignore[union-attr]
        if latest["id"] != active.codex_turn_id or latest["status"] == "inProgress":
            raise CodexAppServerError("未确认原轮次停止，未重试压缩")
        if active.stop_reason or time.monotonic() >= deadline:
            active.stop_reason = active.stop_reason or "timeout"
            return "interrupted", "", ""
        if state.get("attempted"):
            compaction_state(conn, active, phase="failed")
            return (
                "failed",
                "上下文压缩再次超时；本轮已使用一次自动恢复，已有记录和产物保留",
                "",
            )
        state = compaction_state(
            conn,
            active,
            phase="requested",
            attempted=True,
            started=time.time(),
            completed=False,
            text="压缩超时，正在重试（1/1）",
        )
        await active.client.request(  # type: ignore[union-attr]
            "thread/compact/start", {"threadId": active.thread_id}
        )
        turns = await active.client.list_turns(active.thread_id)  # type: ignore[union-attr]
        latest = turns[0]
    if state["phase"] == "requested":
        end = min(deadline, time.monotonic() + models.INTERRUPT_GRACE_SECONDS)
        while latest["id"] == state["source_turn_id"] and time.monotonic() < end:
            await asyncio.sleep(models.SCAN_SECONDS)
            latest = (await active.client.list_turns(active.thread_id))[0]  # type: ignore[union-attr]
        if latest["id"] == state["source_turn_id"] or (
            (latest.get("startedAt") or 0) < int(state["started"])
        ):
            raise CodexAppServerError("无法确认压缩请求是否执行，未重复发送")
        state = compaction_state(conn, active, phase="compacting", remote_turn_id=latest["id"])
    if state["phase"] == "compacting":
        if latest["id"] != state["remote_turn_id"]:
            raise CodexAppServerError("压缩轮次与记录不一致，未继续执行")
        active.codex_turn_id = latest["id"]
        with transaction(conn):
            turn_repo.update_turn(conn, active.turn_id, codex_turn_id=latest["id"])
        if latest["status"] == "inProgress":
            status, error, _ = await consume(conn, active, group, deadline, compaction_only=True)
        else:
            confirmed = state.get("completed") or any(
                i.get("type") == "contextCompaction" for i in latest.get("items", [])
            )
            status = (
                "compacted"
                if latest["status"] == "completed" and not latest.get("error") and confirmed
                else "failed"
            )
            error = "未确认压缩成功，已有记录和产物保留"
        if status == "compaction_timeout":
            thread = await active.client.resume_thread(active.thread_id)  # type: ignore[union-attr]
            await stop_leftover_turn(conn, active, thread)
            status, error = "failed", "上下文压缩重试超时，已有记录和产物保留"
        if status != "compacted":
            compaction_state(conn, active, phase="failed")
            active.failure_kind = "model"
            return status, error or "上下文压缩重试失败，已有记录和产物保留", ""
        state = compaction_state(conn, active, phase="ready", text="压缩完成，准备继续处理原任务")
    if state["phase"] == "resuming":
        if latest["id"] == state["remote_turn_id"] or (
            (latest.get("startedAt") or 0) < int(state["resume_started"])
        ):
            raise CodexAppServerError("无法确认续办请求是否执行，未重复启动任务")
        with transaction(conn):
            turn_repo.update_turn(conn, active.turn_id, codex_turn_id=latest["id"])
            compaction_state(conn, active, phase="done", remote_turn_id=latest["id"])
        return await reattach(conn, active, group, conversation, deadline)
    compaction_state(conn, active, phase="resuming", resume_started=time.time())
    active.compaction_started = 0
    return await start_retry(conn, active, group, conversation, deadline, compacted=True)


async def start_retry(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    conversation: dict,
    deadline: float,
    *,
    compacted: bool = False,
) -> tuple[str, str, str]:
    if active.stop_reason or time.monotonic() >= deadline:
        active.stop_reason = active.stop_reason or "timeout"
        return "interrupted", "", ""
    config = (
        testing_repo.context(conn, conversation["id"])["config"]
        if conversation["source_kind"] == "test"
        else {}
    )
    saved = turn_repo.get_turn(conn, active.turn_id)
    assert saved is not None
    result_only = event_repo.event_by_item_id(
        conn, active.conversation_id, f"result-repair:{active.turn_id}"
    )
    if compacted:
        prompt = (
            "上下文压缩已完成，继续本线程原任务。先核对已有进程、证据和产物，接着完成未完成的工作，"
            "不要从头重跑实验。原时间预算和机器授权继续有效。"
        )
    elif result_only:
        prompt = (
            "上一轮已经结束，但未成功提交结构化结果。本轮仅补交已有结果：依据已保存的报告和证据，"
            "不要重新调查、实验、下载或修改报告。按本轮结果格式修正下方校验错误，填写全部必填字段；"
            "不要为通过校验改变事实或删去真实的协助请求。"
            "artifacts 必须是相对于工作目录的实际文件路径，保留 artifacts/ 等真实目录前缀。"
        )
        prompt += "\n校验反馈：\n" + result_only["payload"]["text"]
    else:
        prompt = (
            "这是同一业务轮次的容量故障恢复，不是用户新增轮次。继续处理本线程已收到的要求和补充；"
            "先核对已有任务及产物状态，不重复启动实验。原时间预算和机器授权继续有效。"
        )
    active.phase = "starting"
    turn = await active.client.start_turn(  # type: ignore[union-attr]
        active.thread_id,
        prompt
        + "\n"
        + COMMENT_INSTRUCTIONS
        + (RESULT_TOOL_INSTRUCTIONS if active.result_schema is not None else ""),
        output_schema=(
            None if active.result_schema is not None else config.get("output_schema", RESULT_SCHEMA)
        ),
        model=saved["model"] or config.get("model", group.model),
        effort=saved["effort"] or config.get("effort", ""),
    )
    active.codex_turn_id = turn["id"]
    with transaction(conn):
        turn_repo.update_turn(conn, active.turn_id, codex_turn_id=turn["id"], retry_pending=0)
        event_repo.add_event(
            conn,
            conversation_id=active.conversation_id,
            turn_id=active.turn_id,
            kind="status",
            payload={
                "status": "running",
                "text": "已恢复本轮执行",
                "codex_turn_id": turn["id"],
            },
        )
        if compacted:
            compaction_state(
                conn,
                active,
                phase="done",
                remote_turn_id=turn["id"],
                text="压缩完成，继续处理原任务",
            )
    active.phase = "running"
    if active.stop_reason:
        await interrupt_active(active)
    return await consume(conn, active, group, deadline)


async def resume_test(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    conversation: dict,
    deadline: float,
) -> tuple[str, str, str]:
    """Continue an explicitly requested test attempt without replaying its inputs."""
    active.phase = "recovering"
    saved = turn_repo.get_turn(conn, active.turn_id)
    assert saved is not None
    previous = turn_repo.get_turn(conn, saved["resume_from"])
    if not previous or previous["conversation_id"] != conversation["id"]:
        raise ValueError("原对话不可恢复，请重新运行测试")
    startup_retry = (
        domain_testing.recovery_action(
            previous,
            "",
            conversation["status"],
            has_remote_turn=any(
                t["codex_turn_id"] for t in turn_repo.list_turns(conn, conversation["id"])
            ),
        )
        == "start"
    )
    if not conversation["thread_id"]:
        if not startup_retry:
            raise ValueError("原会话缺失且无法确认尚未执行，未重试启动")
        active.phase = "preparing"
        return await start_turn(conn, active, group, conversation, deadline)
    if (
        group.executor_backend == "codex"
        and conversation["model_provider"] == "metax"
        and active.result_schema is None
    ):
        raise ValueError("此 MetaX 旧测试未注册结果提交工具，请重新运行测试")
    if saved["codex_turn_id"]:
        return await reattach(conn, active, group, conversation, deadline)
    active.thread_id = conversation["thread_id"]
    try:
        thread = await active.client.resume_thread(  # type: ignore[union-attr]
            active.thread_id,
            model=saved["model"],
            model_provider=conversation["model_provider"],
            config=models_service.thread_config(group, conversation["model_provider"]),
        )
        try:
            latest = await active.client.list_turns(active.thread_id)  # type: ignore[union-attr]
        except CodexAppServerError as exc:
            if startup_retry and "not materialized" in str(exc).casefold():
                latest = []
            else:
                raise
    except CodexAppServerError as exc:
        if any(
            text in str(exc).casefold()
            for text in ("not found", "no such file", "not materialized")
        ):
            raise ValueError("原对话不可用，请重新运行测试") from exc
        raise
    if thread["effective_model_provider"] != conversation["model_provider"]:
        raise ValueError("原模型服务商已改变，请重新运行测试")
    target = next(iter(latest), None)
    if not target:
        if startup_retry and (thread.get("status") or {}).get("type") == "idle":
            active.phase = "preparing"
            return await start_turn(conn, active, group, conversation, deadline)
        raise ValueError("原对话执行记录不可用，请重新运行测试")
    same = is_this_turn(target, previous)
    visited = {saved["id"], previous["id"]}
    while not same and not previous["codex_turn_id"] and previous["resume_from"]:
        ancestor = turn_repo.get_turn(conn, previous["resume_from"])
        if (
            not ancestor
            or ancestor["id"] in visited
            or ancestor["conversation_id"] != conversation["id"]
        ):
            raise ValueError("恢复记录无法核对，未启动新的执行")
        visited.add(ancestor["id"])
        previous = ancestor
        same = is_this_turn(target, previous)
    accepted = not same and is_this_turn(target, saved)
    if not same and not accepted:
        raise ValueError("远端对话已有其他轮次，无法确认恢复位置，请重新运行测试")
    await testing_execution.check_workspace(conn, active.client, conversation)
    status = target.get("status")
    adopt = accepted or status == "inProgress"
    if same and status == "completed" and previous["failure_kind"] != "response":
        if active.result_schema is not None:
            adopt = bool(
                event_repo.event_by_item_id(
                    conn, active.conversation_id, f"submitted-result:{target['id']}"
                )
            )
        else:
            messages = [
                item.get("text", "")
                for item in target.get("items", [])
                if item.get("type") == "agentMessage"
            ]
            try:
                parse_result(messages[-1] if messages else "", schema=active.output_schema)
                adopt = True
            except ValueError:
                pass
    if adopt:
        with transaction(conn):
            turn_repo.update_turn(conn, active.turn_id, codex_turn_id=target["id"])
        return await reattach(conn, active, group, conversation, deadline)
    if (
        status not in ("failed", "interrupted", "completed")
        or (thread.get("status") or {}).get("type") != "idle"
    ):
        raise ValueError("远端执行状态尚未确定，未启动新的执行")
    if active.stop_reason or time.monotonic() >= deadline:
        active.stop_reason = active.stop_reason or "timeout"
        return "interrupted", "", ""
    config = testing_repo.context(conn, conversation["id"])["config"]
    failure = next(
        (
            turn
            for turn in reversed(turn_repo.list_turns(conn, conversation["id"]))
            if turn["codex_turn_id"] == target["id"] and turn["error"]
        ),
        previous,
    )
    prompt = (
        "本次测试尚未完成，现按用户要求继续执行。沿用原任务、输入和机器范围；"
        "先核对已有实验和产物，接着完成原任务，不重复启动仍在运行的实验。\n"
        "上次执行结束信息（用于核对现场）：\n" + str(failure["error"] or "未记录具体原因") + "\n"
    )
    if failure["failure_kind"] == "response":
        prompt += (
            "若已有结论和实验产物，只修正上述错误涉及的结论字段及必要的产物引用，"
            "复用已有证据，不重复已完成的实验。不要仅复制旧结论，"
            "也不要为通过校验改变事实或删去真实的协助请求。\n"
        )
    active.phase = "starting"
    turn = await active.client.start_turn(  # type: ignore[union-attr]
        active.thread_id,
        prompt
        + COMMENT_INSTRUCTIONS
        + (RESULT_TOOL_INSTRUCTIONS if active.result_schema is not None else ""),
        model=saved["model"],
        effort=saved["effort"],
        output_schema=(None if active.result_schema is not None else config["output_schema"]),
    )
    active.codex_turn_id = turn["id"]
    with transaction(conn):
        turn_repo.update_turn(conn, active.turn_id, codex_turn_id=turn["id"])
    active.phase = "running"
    if active.stop_reason:
        await interrupt_active(active)
    return await consume(conn, active, group, deadline)


async def reattach(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    conversation: dict,
    deadline: float,
) -> tuple[str, str, str]:
    """Resume the thread of a turn a previous process left running."""
    cid, tid = active.conversation_id, active.turn_id
    turn = turn_repo.get_turn(conn, tid)
    assert turn is not None
    if conversation["source_kind"] == "test" and turn["resume_from"] and not turn["codex_turn_id"]:
        if group.executor_backend == "antigravity":
            await active.client.connect()
        return await resume_test(conn, active, group, conversation, deadline)
    active.thread_id = conversation["thread_id"]
    provider = conversation["model_provider"]
    thread = await active.client.resume_thread(  # type: ignore[union-attr]
        active.thread_id,
        model=turn["model"] if provider else "",
        model_provider=provider,
        config=models_service.thread_config(group, provider),
        **({"receipt_only": True} if group.executor_backend == "antigravity" else {}),
    )
    with transaction(conn):
        conversation_repo.bind_model_provider(conn, cid, thread["effective_model_provider"])
    latest = await active.client.list_turns(active.thread_id)  # type: ignore[union-attr]
    if turn["retry_pending"] and not latest:
        return "failed", "无法核对远端恢复尝试，未启动新实验", ""
    if turn["retry_pending"] and latest:
        if latest[0].get("id") == turn["codex_turn_id"]:
            repair = event_repo.event_by_item_id(conn, cid, f"result-repair:{tid}")
            result_only = (
                repair
                and repair["payload"]["codex_turn_id"] == turn["codex_turn_id"]
                and latest[0].get("status") == "completed"
            )
            if (thread.get("status") or {}).get("type") == "idle" and (
                tool_free_failure(latest[0]) or result_only
            ):
                return await start_retry(conn, active, group, conversation, deadline)
            return "failed", "恢复前远端状态与已记录的失败不一致，未启动重复实验", ""
        if is_this_turn(latest[0], {**turn, "codex_turn_id": ""}):
            with transaction(conn):
                turn_repo.update_turn(conn, tid, codex_turn_id=latest[0]["id"], retry_pending=0)
            turn = turn_repo.get_turn(conn, tid) or turn
        else:
            return "failed", "无法确认远端恢复尝试的身份，未启动新实验", ""
    target = latest[0] if latest and is_this_turn(latest[0], turn) else None
    if target is None:
        if group.executor_backend == "antigravity" and turn["codex_turn_id"]:
            return "interrupted", "未找到本轮 ACP 完成记录，请核对现场后续办", ""
        return "requeue", "网站重启，本轮尚未在执行服务上开始，已重新排队", ""
    active.codex_turn_id = target["id"]
    with transaction(conn):
        usage_repo.save(
            conn,
            cid,
            active.thread_id,
            target["id"],
            target.get("sessionUsage"),
            finalized=target.get("status") != "inProgress",
        )
    submission = event_repo.event_by_item_id(conn, cid, f"submitted-result:{active.codex_turn_id}")
    active.submitted_result = dumps_json(submission["payload"]["result"]) if submission else ""
    if turn["codex_turn_id"] != target["id"]:
        with transaction(conn):
            turn_repo.update_turn(conn, tid, codex_turn_id=target["id"])

    final_text = ""
    progressed = False
    compact = event_repo.event_by_item_id(conn, cid, f"compaction:{active.codex_turn_id}")
    for item in target.get("items") or []:
        if (
            compact
            and not compact["payload"].get("completed")
            and (
                (
                    item.get("type") == "contextCompaction"
                    and item.get("id") == compact["payload"].get("item_id")
                )
                or (
                    item.get("type") in ("commandExecution", "fileChange", "agentMessage")
                    and not event_repo.event_by_item_id(conn, cid, item.get("id", ""))
                )
            )
        ):
            progressed = True
        text = record_item(conn, active, item, True)
        if text is not None:
            final_text = text
    active.compaction_started = (
        compact["payload"]["started"]
        if compact and not compact["payload"].get("completed") and not progressed
        else 0
    )
    if compact and progressed:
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
    status = target.get("status")
    thread_active = (thread.get("status") or {}).get("type") == "active"
    if status != "inProgress" or not thread_active:
        add_event(
            conn,
            cid,
            tid,
            "status",
            {"status": "running", "text": "本轮已在网站重启期间结束，正在收尾"},
        )
        if status not in ("completed", "failed", "interrupted"):
            status = "interrupted"
        if status in ("failed", "interrupted"):
            active.failure_kind = (
                "response" if target.get("failure_kind") == "response" else "model"
            )
        return (
            status,
            ((target.get("error") or {}).get("message") or ""),
            active.submitted_result if active.result_schema is not None else final_text,
        )

    if (
        not active.compaction_started
        and thread.get("path")
        and target.get("startedAt")
        and getattr(group, "executor_backend", "codex") == "codex"
        and turn["model"].lower().startswith("glm-")
    ):
        try:
            tail = await active.client.exec_command(  # type: ignore[union-attr]
                ["tail", "-c", "1048576", "--", thread["path"]], timeout_ms=5000
            )
        except CodexAppServerError as exc:
            tail = {"stderr": error_text(exc)}
        if tail.get("exitCode") == 0:
            active.compaction_started = rollout_compaction_started(
                tail.get("stdout", ""), target["startedAt"]
            )
            if active.compaction_started:
                add_event(
                    conn,
                    cid,
                    tid,
                    "status",
                    {
                        "status": "running",
                        "text": "接管时发现未完成的上下文压缩，已恢复计时",
                        "started": active.compaction_started,
                        "completed": False,
                    },
                    f"compaction:{active.codex_turn_id}",
                )
        else:
            logger.warning(
                "Cannot inspect compaction checkpoint for %s: %s",
                tid,
                tail.get("stderr", ""),
            )

    active.phase = "running"
    add_event(
        conn,
        cid,
        tid,
        "status",
        {"status": "running", "text": "已重新接管执行服务上仍在运行的本轮"},
    )
    if active.stop_reason:
        await interrupt_active(active)
    return await consume(conn, active, group, deadline, final_text)


async def execute_with_recovery(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    conversation: dict,
    deadline: float,
    run: Any,
) -> tuple[str, str, str]:
    while True:
        try:
            if active.client is None:
                active.client = jira_executor.create_client(
                    group,
                    workspace=conversation["workspace"],
                    conversation_id=active.conversation_id,
                    website_turn_id=active.turn_id,
                    test_workspace=conversation["source_kind"] == "test",
                    dynamic_tools=group.executor_backend == "codex",
                    open_timeout=max(0.1, min(15, deadline - time.monotonic())),
                )
                if group.executor_backend != "antigravity" or run is not reattach:
                    await active.client.connect()
            compact = compaction_state(conn, active)
            if compact.get("phase") in (
                "interrupting",
                "requested",
                "compacting",
                "ready",
                "resuming",
            ):
                result = await recover_compaction(conn, active, group, conversation, deadline)
            else:
                if run is start_turn:
                    active.phase = "preparing"
                result = await run(conn, active, group, conversation, deadline)
            status, error, _ = result
            if status == "compaction_timeout":
                continue
            if status == "completed":
                try:
                    if active.result_schema is not None and not result[2]:
                        raise ValueError("本轮未通过 submit_result 提交有效结论")
                    parse_result(result[2], schema=active.output_schema)
                except ValueError as exc:
                    reason = f"结论校验失败：{exc}"
                    if (
                        not active.stop_reason
                        and not event_repo.event_by_item_id(
                            conn, active.conversation_id, f"result-repair:{active.turn_id}"
                        )
                        and await reserve_recovery(
                            conn,
                            active,
                            deadline,
                            reason + "；仅补交已有结论，不重新执行任务",
                            retry_pending=True,
                            result_repair=True,
                        )
                    ):
                        conversation = (
                            conversation_repo.get_conversation(conn, active.conversation_id)
                            or conversation
                        )
                        run = reattach
                        continue
                    if active.stop_reason:
                        return "interrupted", "", ""
                    active.failure_kind = "response"
                    return "failed", reason + "；已有记录和产物保留", ""
            if status != "failed" or not capacity_failure(error) or active.stop_reason:
                return result
            if group.executor_backend == "antigravity":
                # ACP does not certify that a failed prompt never ran a tool.
                return result
            thread = await active.client.resume_thread(active.thread_id)
            latest = await active.client.list_turns(active.thread_id)
            safe = (
                latest
                and latest[0].get("id") == active.codex_turn_id
                and (thread.get("status") or {}).get("type") == "idle"
                and tool_free_failure(latest[0])
            )
            if not safe or not await reserve_recovery(
                conn,
                active,
                deadline,
                "模型容量不足，已确认尚未执行工具",
                retry_pending=True,
            ):
                return ("interrupted", "", "") if active.stop_reason else result
            conversation = (
                conversation_repo.get_conversation(conn, active.conversation_id) or conversation
            )
            run = reattach
        except CodexTransportError:
            phase = active.phase
            if not await reserve_recovery(conn, active, deadline, "连接中断，先核对远端执行状态"):
                raise
            if active.client is not None:
                await active.client.close()
            active.client = None
            conversation = (
                conversation_repo.get_conversation(conn, active.conversation_id) or conversation
            )
            run = (
                reattach
                if conversation["thread_id"] and phase in {"starting", "running", "recovering"}
                else start_turn
            )


async def run_turn(
    runner: Any,
    active: ActiveTurn,
    group: AgentGroup,
    *,
    recover: bool = False,
) -> None:
    conn = open_jira_agent_db()
    final_status, error = "failed", ""
    cancelled = False
    cid, tid = active.conversation_id, active.turn_id
    try:
        conversation = conversation_repo.get_conversation(conn, cid)
        assert conversation is not None
        group = jira_executor.for_conversation(group, conversation)
        group = testing_execution.group_for(conn, conversation, group)
        active.output_schema = (
            testing_repo.context(conn, cid)["config"]["output_schema"]
            if conversation["source_kind"] == "test"
            else RESULT_SCHEMA
        )
        if event_repo.event_by_item_id(conn, cid, f"result-tool:{conversation['thread_id']}"):
            active.result_schema = active.output_schema
        if conversation["source_kind"] == "test" and not conversation.get("execution_config_json"):
            historical = testing_repo.context(conn, cid)["config"]
            conversation["execution_config_json"] = dumps_json(
                domain_execution.normalize(machine=historical.get("machine", ""))
            )
            conversation["execution_snapshot_json"] = dumps_json(
                domain_execution.legacy_snapshot(
                    historical.get("machine", ""), historical.get("machines", [])
                )
            )
        active.machine_targets = (
            testing_repo.machine_targets(conn, cid)
            if conversation["source_kind"] == "test"
            else tuple(t["target"] for t in domain_execution.configuration(conversation)["targets"])
            if domain_execution.configuration(conversation)["mode"] == "custom"
            else tuple(m["ssh_target"] for m in machine_repo.list_machines(conn, group.name))
        )
        turn_row = turn_repo.get_turn(conn, tid)
        assert turn_row is not None
        saved_snapshot = json.loads(turn_row.get("execution_snapshot_json") or "{}")
        if (recover or turn_row["resume_from"]) and saved_snapshot:
            active.machine_targets = tuple(saved_snapshot.get("available_targets", []))
        active.machine_used = ""
        active.machines_used = tuple(json.loads(turn_row.get("machines_used_json", "[]")))
        deadline = turn_deadline(turn_row, group)
        if recover:
            text, run = "网站已重启，正在重新连接执行服务查看本轮", reattach
        elif conversation["source_kind"] == "test" and turn_row["resume_from"]:
            active.phase = "recovering"
            text = (
                "正在恢复测试，核对原任务及工作目录"
                if conversation["thread_id"]
                else "正在重试启动，沿用原测试输入和配置"
            )
            run = resume_test
        else:
            text, run = f"开始执行（{group.display_name}）", start_turn
        add_event(conn, cid, tid, "status", {"status": "running", "text": text})
        status, turn_error, final_text = await execute_with_recovery(
            conn, active, group, conversation, deadline, run
        )
        turn = turn_repo.get_turn(conn, tid)
        assert turn is not None
        active.phase = "finishing"
        if status == "requeue" and active.stop_reason:
            final_status = "cancelled"
            error = STOP_TEXT.get(active.stop_reason, "已中断")
        elif status == "requeue":
            final_status, error = "queued", turn_error
        elif status == "completed":
            try:
                if active.result_schema is not None and not final_text:
                    raise ValueError("本轮未通过 submit_result 提交有效结论，请继续处理")
                result = parse_result(final_text, schema=active.output_schema)
            except ValueError:
                active.failure_kind = "response"
                raise
            await finish_completed(conn, active, group, conversation, turn, result)
            final_status = "completed"
        elif status == "interrupted":
            if active.stop_reason == "timeout":
                final_status = "failed"
                error = f"超过 {group.turn_timeout_seconds} 秒限时，已中断"
            elif active.stop_reason:
                final_status = "cancelled"
                error = STOP_TEXT.get(active.stop_reason, "已中断")
            elif group.executor_backend == "antigravity" and turn_error:
                final_status, error = "interrupted", turn_error
            elif recover:
                final_status = "interrupted"
                error = "网站重启期间远端本轮已中断（执行服务可能重启过）；发送消息可继续处理"
            else:
                final_status, error = "interrupted", "远端本轮被中断"
        else:
            error = turn_error or "远端本轮执行失败"
    except asyncio.CancelledError:
        cancelled = True
        current_turn = turn_repo.get_turn(conn, tid)
        if current_turn and current_turn["status"] == "completed":
            final_status = "completed"
        elif active.stop_reason:
            final_status = "cancelled"
            error = STOP_TEXT.get(active.stop_reason, "已中断")
        elif active.phase == "preparing":
            final_status, error = "queued", "网站停止，本轮尚未开始，重启后重新排队"
        else:
            final_status = "running"
            error = "网站停止；本轮仍在执行服务上运行，重启后重新接管"
    except Exception as exc:
        logger.exception("JIRA agent turn %s failed", tid)
        error = error_text(exc)
        if isinstance(exc, CodexAppServerError) and active.phase in (
            "starting",
            "running",
            "recovering",
        ):
            active.failure_kind = "model"
        current_turn = turn_repo.get_turn(conn, tid)
        conv_row = conversation_repo.get_conversation(conn, cid)
        if current_turn and current_turn["status"] == "completed":
            final_status = "completed"
        elif active.stop_reason in STOP_TEXT:
            final_status = "cancelled"
            error = f"{STOP_TEXT[active.stop_reason]}（{error}）"
        elif isinstance(exc, CodexAppServerError) and conv_row and not conv_row["thread_id"]:
            active.failure_kind = "startup"
            error = f"执行服务启动失败，尚未取得会话 ID（{error}）；可重试启动"
        elif active.phase == "recovering" and current_turn and not current_turn["resume_from"]:
            final_status = "interrupted"
            context = "网站重启后未能重新接管本轮" if recover else "连接中断后未能恢复本轮"
            error = f"{context}（{error}）；发送消息可继续处理"
    finally:
        if active.client is not None:
            await active.client.close()
        try:
            if final_status == "queued":
                with transaction(conn):
                    if turn_repo.requeue_turn(conn, tid):
                        event_repo.add_event(
                            conn,
                            conversation_id=cid,
                            turn_id=tid,
                            kind="status",
                            payload={"status": "queued", "text": error},
                        )
            elif final_status == "running":
                current_turn = turn_repo.get_turn(conn, tid)
                if current_turn and current_turn["status"] == "running":
                    add_event(conn, cid, tid, "status", {"status": "running", "text": error})
            elif final_status != "completed":
                with transaction(conn):
                    turn_repo.update_turn(
                        conn,
                        tid,
                        status=final_status,
                        error=error,
                        finished_at=beijing_timestamp(),
                        failure_kind=active.failure_kind if not active.stop_reason else "",
                    )
                    event_repo.add_event(
                        conn,
                        conversation_id=cid,
                        turn_id=tid,
                        kind="error" if final_status == "failed" else "status",
                        payload={"status": final_status, "text": error},
                    )
        finally:
            conn.close()
            runner.on_turn_finished(tid)
    if cancelled:
        raise asyncio.CancelledError
