"""Public boundary for the ``release_lifecycle`` subsystem.

Other subsystems (for example ``ai_tools``) and ``app.main`` MUST only import
from this module — never from internal submodules under
``app.modules.release_lifecycle``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter

from app.modules.release_lifecycle.apps import delete_service, state_service
from app.modules.release_lifecycle.apps.router import router as apps_router
from app.modules.release_lifecycle.apps.sync_job import AppInfoSyncJobRegistry
from app.modules.release_lifecycle.artifacts.router import router as artifacts_router
from app.modules.release_lifecycle.cicd.gate_router import router as release_gate_router
from app.modules.release_lifecycle.cicd.router import router as cicd_router
from app.modules.release_lifecycle.coverage.catalog import CoverageSnapshots
from app.modules.release_lifecycle.coverage.router import router as coverage_router
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles.notifications import register_notification_jobs
from app.modules.release_lifecycle.cycles.router import router as cycles_router
from app.modules.release_lifecycle.entries.router import router as entries_router
from app.modules.release_lifecycle.qa.compat_router import router as compat_router
from app.modules.release_lifecycle.qa.component_compatibility_service import CompatPreviewCache
from app.modules.release_lifecycle.qa.jobs import QaJobRegistry
from app.modules.release_lifecycle.qa.router import router as qa_router


def get_routers() -> tuple[APIRouter, ...]:
    """Return all FastAPI routers owned by the release_lifecycle subsystem."""
    return (
        cycles_router,
        coverage_router,
        apps_router,
        entries_router,
        artifacts_router,
        qa_router,
        compat_router,
        cicd_router,
        release_gate_router,
    )


def list_release_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return ordered release cycle rows for platform notification polling."""
    return releases_repo.list_release_rows(conn)


def clear_release_tables(conn: sqlite3.Connection) -> None:
    """Delete release-lifecycle tables (used by platform dev reset hook)."""
    releases_repo.clear_release_tables(conn)


def delete_app_with_guard(
    conn: sqlite3.Connection,
    app_id: str,
    *,
    confirm: str,
    actor: str,
) -> dict[str, Any]:
    """Delete an App globally after checking publication guards."""
    return delete_service.delete_app(conn, app_id, confirm=confirm, actor=actor)


def get_app_summary(
    conn: sqlite3.Connection,
    *,
    git_url: str,
    branch: str,
) -> dict[str, Any]:
    """Look up an App owner summary by repo + branch."""
    return state_service.lookup_latest_app_owner(conn, git_url=git_url, branch=branch)


__all__ = [
    "AppInfoSyncJobRegistry",
    "CompatPreviewCache",
    "CoverageSnapshots",
    "QaJobRegistry",
    "clear_release_tables",
    "delete_app_with_guard",
    "get_app_summary",
    "get_routers",
    "list_release_rows",
    "register_notification_jobs",
]
