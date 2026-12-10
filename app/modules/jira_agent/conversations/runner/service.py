"""Runtime orchestrator for JIRA agent turns (lifecycle, queue wakeup, turn control)."""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any

from app.core.db.registries import open_jira_agent_db
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError
from app.modules.jira_agent.conversations.runner import (
    artifact_collector,
    comment_publisher,
    scheduler,
)
from app.modules.jira_agent.conversations.runner.models import (
    ActiveTurn,
    interrupt_active,
)
from app.modules.jira_agent.conversations.runner.recovery import run_turn
from app.modules.jira_agent.shared import group_config
from app.modules.jira_agent.shared.domain.config import AgentGroup


class JiraAgentRunner:
    """In-process coordinator for running JIRA agent turns and per-turn locks."""

    def __init__(self) -> None:
        self._active: dict[str, ActiveTurn] = {}
        self._posting: set[str] = set()
        self._comment_busy: set[str] = set()
        self._deleting_conversations: set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wakeup: asyncio.Event | None = None
        self._loop_task: asyncio.Task | None = None
        self._background: set[asyncio.Task] = set()

    # ── lifecycle ─────────────────────────────────────────────

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wakeup = asyncio.Event()
        groups = group_config.load_groups()
        conn = open_jira_agent_db()
        try:
            scheduler.recover_on_startup(self, conn, groups)
        finally:
            conn.close()
        self._loop_task = asyncio.create_task(scheduler.schedule_loop(self, self._wakeup))

    async def stop(self) -> None:
        tasks = [t for t in (self._loop_task, *(a.task for a in self._active.values())) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, *self._background, return_exceptions=True)
        self._loop_task = None
        self._loop = None

    def wake(self) -> None:
        if self._loop is None or self._wakeup is None:
            return
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is self._loop:
            self._wakeup.set()
        else:
            self._loop.call_soon_threadsafe(self._wakeup.set)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def register_active(self, active: ActiveTurn, *, recover: bool, group: AgentGroup) -> None:
        self._active[active.turn_id] = active
        active.task = asyncio.create_task(run_turn(self, active, group, recover=recover))

    def on_turn_finished(self, turn_id: str) -> None:
        self._active.pop(turn_id, None)
        self.wake()

    # ── scheduling & turn state ───────────────────────────────

    def running_count(self, group: str) -> int:
        return sum(1 for active in self._active.values() if active.group == group)

    def is_turn_active(self, turn_id: str) -> bool:
        return turn_id in self._active

    def active_for_conversation(self, conversation_id: str) -> ActiveTurn | None:
        for active in self._active.values():
            if active.conversation_id == conversation_id:
                return active
        return None

    async def steer(self, active: ActiveTurn, text: str) -> None:
        if active.phase != "running" or active.client is None or active.stop_reason:
            raise CodexAppServerError("本轮不在可接收补充信息的状态")
        await active.client.steer_turn(active.thread_id, active.codex_turn_id, text)

    async def upload_to_active(self, active: ActiveTurn, remote_path: str, data: bytes) -> None:
        if active.client is None:
            raise CodexAppServerError("本轮尚未连接执行服务")
        await active.client.write_file(remote_path, data)

    async def stop_turn(self, turn_id: str, reason: str) -> bool:
        """Interrupt a running turn; False if this process is not running it."""
        active = self._active.get(turn_id)
        if active is None:
            return False
        if active.stop_reason:
            return True
        active.stop_reason = reason
        if active.phase == "running" and active.client is not None:
            await interrupt_active(active)
        elif active.phase == "preparing" and active.task is not None:
            active.task.cancel()
        return True

    def schedule_archive(self, conversation_id: str) -> None:
        if self._loop is None:
            return
        self._spawn(scheduler.archive_thread(self, conversation_id))

    # ── comment / delivery / deletion coordination ────────────

    async def post_turn_comment(self, conn: sqlite3.Connection, turn_id: str) -> dict:
        return await comment_publisher.post_turn_comment(conn, turn_id, posting=self._posting)

    async def retry_delivery(
        self, conn: sqlite3.Connection, group: AgentGroup, conversation: dict, turn: dict
    ) -> None:
        await artifact_collector.retry_delivery(conn, group, conversation, turn)

    def delivery_state(
        self, conn: sqlite3.Connection, cid: str, tid: str, status: str, errors: list[dict]
    ) -> None:
        artifact_collector.delivery_state(conn, cid, tid, status, errors)

    def is_deleting(self, conversation_id: str) -> bool:
        return conversation_id in self._deleting_conversations

    def mark_deleting(self, conversation_id: str) -> None:
        self._deleting_conversations.add(conversation_id)

    def unmark_deleting(self, conversation_id: str) -> None:
        self._deleting_conversations.discard(conversation_id)

    def is_comment_busy(self, turn_id: str) -> bool:
        return turn_id in self._comment_busy

    def claim_comment_busy(self, turn_id: str) -> bool:
        if turn_id in self._comment_busy:
            return False
        self._comment_busy.add(turn_id)
        return True

    def release_comment_busy(self, turn_id: str) -> None:
        self._comment_busy.discard(turn_id)


__all__ = ["ActiveTurn", "JiraAgentRunner"]
