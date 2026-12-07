"""Public facade for the ``cicd_agent`` subsystem (SPEC.md §2.2)."""

from __future__ import annotations

import urllib.parse
from typing import Any

from fastapi import APIRouter

from app.core.api.errors import UpstreamError
from app.modules.cicd_agent import proxy
from app.modules.cicd_agent.assistant.router import router as assistant_router
from app.modules.cicd_agent.failures.router import router as failures_router
from app.modules.cicd_agent.platform_config.router import router as platform_config_router


def get_routers() -> tuple[APIRouter, ...]:
    """Return all FastAPI routers owned by the ``cicd_agent`` subsystem."""
    return (
        platform_config_router,
        failures_router,
        assistant_router,
    )


def fetch_daily_failure_summary(today: str) -> dict[str, Any]:
    """Fetch daily Jenkins failure counts grouped by owner_role for *today* (YYYY-MM-DD)."""
    query = urllib.parse.urlencode({"date_from": today, "date_to": today, "group_by": "owner_role"})
    status, payload = proxy.request_agent_payload(
        "GET",
        "/api/v1/failures/summary",
        query=query,
    )
    if status != 200:
        raise UpstreamError(f"Jenkins 查询失败（HTTP {status}）")
    if not isinstance(payload, dict):
        raise UpstreamError("Jenkins 汇总响应格式错误")
    return payload


__all__ = [
    "fetch_daily_failure_summary",
    "get_routers",
]
