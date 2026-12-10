"""Queue scanning, startup recovery, and background thread archival."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from typing import Any

from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.integrations.agent_runtime import jira_executor
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError
from app.modules.jira_agent.conversations.repo import (
    conversation_repo,
    event_repo,
    turn_repo,
)
from app.modules.jira_agent.conversations.runner import models
from app.modules.jira_agent.conversations.runner.artifact_collector import delivery_state
from app.modules.jira_agent.conversations.runner.models import (
    STOP_TEXT,
    ActiveTurn,
)
from app.modules.jira_agent.conversations.runner.recovery import run_turn
from app.modules.jira_agent.shared import group_config
from app.modules.jira_agent.shared.domain.config import AgentGroup
from app.modules.jira_agent.skills import repo as skills_repo
from app.modules.jira_agent.testing import repo as testing_repo

logger = logging.getLogger(__name__)


def recover_on_startup(
    runner: Any, conn: sqlite3.Connection, groups: dict[str, AgentGroup]
) -> None:
    with transaction(conn):
        turn_repo.mark_skill_updates_uncertain_on_restart(conn)
        conversation_repo.backfill_issue_locks(conn)
    for turn in turn_repo.collecting_deliveries(conn):
        delivery_state(
            conn,
            turn["conversation_id"],
            turn["id"],
            "incomplete",
            [{"path": "", "error": "网站在文件回收期间停止，请重试回收文件"}],
        )
    for turn in turn_repo.running_turns(conn):
        recover_turn(runner, conn, turn, groups)
    with transaction(conn):
        for turn in turn_repo.pending_comment_turns(conn):
            turn_repo.update_turn(
                conn,
                turn["id"],
                comment_status="failed",
                comment_error="网站重启，发送结果待核对，请手动重试",
            )


def recover_turn(
    runner: Any, conn: sqlite3.Connection, turn: dict, groups: dict[str, AgentGroup]
) -> None:
    """Pick up a turn a previous process left running."""
    conversation = conversation_repo.get_conversation(conn, turn["conversation_id"])
    assert conversation is not None
    cid, tid = conversation["id"], turn["id"]
    group = groups.get(conversation["agent_group"])
    closed = conversation["status"] != "open"
    if group is None or (closed and not conversation["thread_id"]):
        if group is None:
            status = "interrupted"
            error = (
                f"网站重启后找不到数字员工组 {conversation['agent_group']}（release_system.conf）"
            )
        else:
            status, error = "cancelled", STOP_TEXT["closed"]
        with transaction(conn):
            turn_repo.update_turn(
                conn, tid, status=status, error=error, finished_at=beijing_timestamp()
            )
            event_repo.add_event(
                conn,
                conversation_id=cid,
                turn_id=tid,
                kind="status",
                payload={"status": status, "text": error},
            )
        return
    if not conversation["thread_id"]:
        text = "网站重启，本轮尚未开始，已重新排队"
        with transaction(conn):
            if turn_repo.requeue_turn(conn, tid):
                event_repo.add_event(
                    conn,
                    conversation_id=cid,
                    turn_id=tid,
                    kind="status",
                    payload={"status": "queued", "text": text},
                )
        return
    active = ActiveTurn(
        turn_id=tid,
        conversation_id=cid,
        group=group.name,
        workspace=conversation["workspace"],
        phase="recovering",
    )
    if closed:
        active.stop_reason = "closed"
    runner.register_active(active, recover=True, group=group)


def schedule_once(runner: Any) -> None:
    groups = group_config.load_groups()
    conn = open_jira_agent_db()
    try:
        for group_name in turn_repo.queued_groups(conn):
            group = groups.get(group_name)
            if group is None:
                for turn in turn_repo.queued_turns(conn, group_name):
                    error = f"未配置数字员工组 {group_name}（release_system.conf）"
                    with transaction(conn):
                        if turn_repo.cancel_queued_turn(conn, turn["id"], error):
                            turn_repo.update_turn(conn, turn["id"], status="failed")
                            event_repo.add_event(
                                conn,
                                conversation_id=turn["conversation_id"],
                                turn_id=turn["id"],
                                kind="error",
                                payload={"status": "failed", "text": error},
                            )
                continue
            running = runner.running_count(group_name)
            for turn in turn_repo.queued_turns(conn, group_name):
                if running >= group.max_concurrent:
                    break
                conversation = conversation_repo.get_conversation(conn, turn["conversation_id"])
                assert conversation is not None
                if conversation["status"] != "open":
                    with transaction(conn):
                        if turn_repo.cancel_queued_turn(conn, turn["id"], STOP_TEXT["closed"]):
                            event_repo.add_event(
                                conn,
                                conversation_id=conversation["id"],
                                turn_id=turn["id"],
                                kind="status",
                                payload={
                                    "status": "cancelled",
                                    "text": STOP_TEXT["closed"],
                                },
                            )
                    continue
                if conversation["source_kind"] == "test" and not testing_repo.can_schedule(
                    conn, conversation["id"]
                ):
                    continue
                with transaction(conn, immediate=True):
                    endpoint = (
                        json.loads(conversation.get("executor_binding_json") or "{}").get(
                            "endpoint"
                        )
                        or group.endpoint
                    )
                    if skills_repo.is_update_busy(conn, endpoint):
                        continue
                    claimed = turn_repo.claim_turn(conn, turn["id"])
                if not claimed:
                    continue
                active = ActiveTurn(
                    turn_id=turn["id"],
                    conversation_id=turn["conversation_id"],
                    group=group_name,
                    workspace=conversation["workspace"],
                )
                runner.register_active(active, recover=False, group=group)
                running += 1
    finally:
        conn.close()


async def schedule_loop(runner: Any, wakeup: asyncio.Event) -> None:
    while True:
        wakeup.clear()
        try:
            schedule_once(runner)
        except Exception:
            logger.exception("JIRA agent scheduling failed")
        try:
            await asyncio.wait_for(wakeup.wait(), models.SCAN_SECONDS)
        except TimeoutError:
            pass


async def archive_thread(runner: Any, conversation_id: str) -> None:
    """Best effort: archive a closed conversation's thread on the host."""
    active = runner.active_for_conversation(conversation_id)
    if active is not None and active.task is not None:
        await asyncio.wait([active.task], timeout=models.INTERRUPT_GRACE_SECONDS + 30)
    conn = open_jira_agent_db()
    try:
        conversation = conversation_repo.get_conversation(conn, conversation_id)
        if not conversation or not conversation["thread_id"] or conversation["thread_archived"]:
            return
        group = group_config.load_groups().get(conversation["agent_group"])
        if group is None:
            return
        try:
            group = jira_executor.for_conversation(group, conversation)
            if group.executor_backend == "antigravity":
                # The SSH child ends with its connection. ACP has no archive operation.
                return
            async with jira_executor.create_client(group) as client:
                await client.archive_thread(conversation["thread_id"])
        except CodexAppServerError as exc:
            logger.warning("archive thread of %s failed: %s", conversation_id, exc)
            return
        with transaction(conn):
            conversation_repo.mark_thread_archived(conn, conversation_id)
    finally:
        conn.close()


__all__ = [
    "archive_thread",
    "recover_on_startup",
    "recover_turn",
    "run_turn",
    "schedule_loop",
    "schedule_once",
]
