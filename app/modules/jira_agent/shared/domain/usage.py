"""Executor-reported usage. Input includes cache; output includes reasoning."""

from __future__ import annotations

from datetime import datetime

from app.core.timeutil import BEIJING_TZ, beijing_now
from app.integrations.agent_runtime.usage_parser import (  # noqa: F401
    codex_usage,
    count,
    opencode_usage,
)


def _time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.replace(tzinfo=BEIJING_TZ) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def execution_time(turns: list[dict]) -> dict:
    """Sum execution intervals, excluding queue and pauses before manual resume."""
    now = beijing_now().replace(tzinfo=BEIJING_TZ)
    seconds = 0.0
    observed = False
    partial = False
    running = False
    for turn in turns:
        start, end = _time(turn["started_at"]), _time(turn["finished_at"])
        if turn["status"] == "running":
            running = True
            end = now
        if start is None:
            partial |= turn["status"] not in ("queued", "cancelled")
            continue
        if end is None or end < start:
            partial = True
            continue
        observed = True
        seconds += (end - start).total_seconds()
    return {
        "duration_seconds": round(seconds, 1) if observed else None,
        "duration_partial": partial,
        "running": running,
    }
