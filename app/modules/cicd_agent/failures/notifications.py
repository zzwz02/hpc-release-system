"""Jenkins daily failure threshold notification job."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from app.core import runtime_config
from app.core.timeutil import beijing_timestamp
from app.modules.cicd_agent.failures.service import fetch_daily_failure_summary
from app.modules.platform import public as platform_public

# Hourly Jenkins failure threshold alert rules (10:00-20:00 Beijing time).
_JENKINS_THRESHOLDS: dict[str, int] = {"Code Owner": 20, "SPD": 30}
_JENKINS_START_HOUR = 10
_JENKINS_END_HOUR = 20


def jenkins_notification_counts(payload: dict[str, Any]) -> dict[str, int]:
    """Aggregate Jenkins daily failure counts by owner role from summary payload."""
    if payload.get("group_by") != "owner_role" or not isinstance(payload.get("groups"), list):
        raise ValueError("Jenkins 汇总响应格式错误")
    counts = dict.fromkeys(_JENKINS_THRESHOLDS, 0)
    for group in payload["groups"]:
        role = group["group"]
        if role == "DevOps":
            role = "SPD"
        count = group["failure_count"]
        if type(count) is not int or count < 0:
            raise ValueError("Jenkins 错误数无效")
        if role in counts:
            counts[role] += count
    return counts


def register_notification_jobs(poller: platform_public.NotificationPoller) -> None:
    """Register Jenkins failure threshold notification jobs onto *poller*."""

    async def _jenkins_failures(
        channel: dict[str, Any],
        send_once_main: Callable[[dict[str, Any], str, str], Awaitable[None]],
    ) -> None:
        if not runtime_config.section("cicd_agent"):
            return
        today = beijing_timestamp()[:10]
        payload = await asyncio.to_thread(fetch_daily_failure_summary, today)
        counts = jenkins_notification_counts(payload)
        if any(counts[role] > limit for role, limit in _JENKINS_THRESHOLDS.items()):
            await send_once_main(
                channel,
                f"jenkins:{today}",
                f"{today} Jenkins 当天错误：Code Owner {counts['Code Owner']} 个（阈值 20），"
                f"SPD / DevOps {counts['SPD']} 个（阈值 30）；已触发超限提醒",
            )

    poller.register_job(
        "jenkins_failures",
        _jenkins_failures,
        error_key="jenkins",
        hourly_range=(_JENKINS_START_HOUR, _JENKINS_END_HOUR),
    )
