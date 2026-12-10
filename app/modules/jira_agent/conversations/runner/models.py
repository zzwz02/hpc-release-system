"""Shared data structures, constants, and low-level helpers for the JIRA agent runner."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import sqlite3
import time
import urllib.error
from dataclasses import dataclass, field
from typing import Any

from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_now
from app.integrations.agent_runtime.codex_app_server import (
    CodexAppServerClient,
    CodexAppServerError,
)
from app.modules.jira_agent.conversations.domain.schema import RESULT_SCHEMA
from app.modules.jira_agent.conversations.repo import event_repo
from app.modules.jira_agent.shared.domain.config import AgentGroup

logger = logging.getLogger(__name__)

OUTPUT_LIMIT = 20_000
ARTIFACT_MAX_BYTES = 10 * 1024 * 1024
INTERRUPT_GRACE_SECONDS = 60
SCAN_SECONDS = 5.0
RECOVERY_LIMIT = 2
RECOVERY_BACKOFF_SECONDS = 2.0
GLM_COMPACTION_SECONDS = 15 * 60

STOP_TEXT = {
    "user": "已由用户取消",
    "closed": "对话已关闭，本轮已中断",
}


@dataclass
class ActiveTurn:
    turn_id: str
    conversation_id: str
    group: str
    workspace: str
    # preparing -> starting -> running -> finishing; after restart: recovering -> running ->
    # finishing
    phase: str = "preparing"
    client: CodexAppServerClient | None = None
    thread_id: str = ""
    codex_turn_id: str = ""
    stop_reason: str = ""  # "", "user", "closed", "timeout"
    task: asyncio.Task | None = None
    machine_targets: tuple[str, ...] = ()
    machine_used: str = ""
    machines_used: tuple[str, ...] = ()
    failure_kind: str = ""
    output_schema: dict = field(default_factory=lambda: RESULT_SCHEMA)
    result_schema: dict | None = None
    submitted_result: str = ""
    compaction_started: float = 0.0


def error_text(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            body = ""
        return f"HTTP {exc.code} {exc.reason} {body}".strip()
    return str(exc) or type(exc).__name__


def parse_timestamp(value: str) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def turn_deadline(turn: dict, group: AgentGroup) -> float:
    """Monotonic deadline of a turn; the limit counts from dequeue, also across restarts."""
    started = parse_timestamp(turn["started_at"])
    elapsed = max(0.0, (beijing_now() - started).total_seconds()) if started else 0.0
    return time.monotonic() + group.turn_timeout_seconds - elapsed


def add_event(
    conn: sqlite3.Connection,
    conversation_id: str,
    turn_id: str,
    kind: str,
    payload: dict,
    item_id: str = "",
) -> None:
    with transaction(conn):
        event_repo.add_event(
            conn,
            conversation_id=conversation_id,
            turn_id=turn_id,
            kind=kind,
            payload=payload,
            item_id=item_id,
        )


def compaction_state(conn: sqlite3.Connection, active: ActiveTurn, **changes: Any) -> dict:
    key = f"compaction-recovery:{active.turn_id}"
    event = event_repo.event_by_item_id(conn, active.conversation_id, key)
    state = {**(event["payload"] if event else {}), **changes}
    if changes:
        add_event(
            conn,
            active.conversation_id,
            active.turn_id,
            "status",
            {"status": "running", **state},
            key,
        )
    return state


async def interrupt_active(active: ActiveTurn) -> None:
    try:
        await active.client.interrupt_turn(active.thread_id, active.codex_turn_id)  # type: ignore[union-attr]
    except CodexAppServerError as exc:
        logger.warning("interrupt of %s failed: %s", active.turn_id, exc)
