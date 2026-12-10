"""Public facade for the ``cicd_agent`` subsystem (SPEC.md §2.2)."""

from __future__ import annotations

from fastapi import APIRouter

from app.modules.cicd_agent.assistant.router import router as assistant_router
from app.modules.cicd_agent.failures.notifications import (
    jenkins_notification_counts,
    register_notification_jobs,
)
from app.modules.cicd_agent.failures.router import router as failures_router
from app.modules.cicd_agent.failures.service import fetch_daily_failure_summary
from app.modules.cicd_agent.platform_config.router import router as platform_config_router


def get_routers() -> tuple[APIRouter, ...]:
    """Return all FastAPI routers owned by the ``cicd_agent`` subsystem."""
    return (
        platform_config_router,
        failures_router,
        assistant_router,
    )


__all__ = [
    "fetch_daily_failure_summary",
    "get_routers",
    "jenkins_notification_counts",
    "register_notification_jobs",
]
