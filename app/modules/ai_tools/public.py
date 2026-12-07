"""Public facade for the ``ai_tools`` subsystem (SPEC.md §2.2)."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter

from app.modules.ai_tools.mcp import repo as mcp_repo
from app.modules.ai_tools.mcp.router import router as mcp_router
from app.modules.ai_tools.mcp.state import McpRuntimeState
from app.modules.ai_tools.weekly_report import auto_repo as weekly_auto_repo
from app.modules.ai_tools.weekly_report import repo as weekly_check_repo
from app.modules.ai_tools.weekly_report.auto_jobs import AutoWeeklyReportRegistry
from app.modules.ai_tools.weekly_report.auto_router import router as auto_weekly_report_router
from app.modules.ai_tools.weekly_report.jobs import WeeklyReportRegistry
from app.modules.ai_tools.weekly_report.router import router as weekly_report_router


def get_mcp_router() -> APIRouter:
    return mcp_router


def get_weekly_report_routers() -> tuple[APIRouter, ...]:
    return (weekly_report_router, auto_weekly_report_router)


def get_routers() -> tuple[APIRouter, ...]:
    """Return all FastAPI routers owned by the ``ai_tools`` subsystem."""
    return (mcp_router, weekly_report_router, auto_weekly_report_router)


def clear_ai_tools_tables(conn: sqlite3.Connection) -> None:
    """Clear all ai_tools tables (MCP runtime + weekly report check/auto)."""
    mcp_repo.clear_mcp_tables(conn)
    weekly_check_repo.clear_weekly_check_tables(conn)
    weekly_auto_repo.clear_auto_reports(conn)


__all__ = [
    "AutoWeeklyReportRegistry",
    "McpRuntimeState",
    "WeeklyReportRegistry",
    "clear_ai_tools_tables",
    "get_mcp_router",
    "get_routers",
    "get_weekly_report_routers",
]
