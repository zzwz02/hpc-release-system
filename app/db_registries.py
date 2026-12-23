"""Process-level SQLite database registries composing the five subsystem schemas."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.core.config import PROJECT_ROOT, settings
from app.core.db.migrations import MigrationStep
from app.core.db.registries import (
    SqliteDbRegistry,
    default_has_existing_tables,
    register_db_connector,
    register_db_registry,
)
from app.core.db.sqlite import ManagedConnection  # noqa: F401
from app.modules.ai_tools import schema as ai_tools_schema
from app.modules.cicd_agent import schema as cicd_agent_schema
from app.modules.jira_agent import schema as jira_agent_schema
from app.modules.platform import schema as platform_schema
from app.modules.release_lifecycle import schema as release_lifecycle_schema


def init_db(conn: sqlite3.Connection) -> None:
    """Create/reconcile all main ``release_system.db`` tables across 3 subsystems."""
    legacy_snapshots = release_lifecycle_schema.prepare_legacy_snapshots(conn)
    platform_schema.apply_baseline(conn)
    release_lifecycle_schema.apply_baseline(conn, legacy_snapshots=legacy_snapshots)
    ai_tools_schema.apply_baseline(conn)
    if not isinstance(conn, ManagedConnection) or not conn._transaction_depth:
        conn.commit()


def init_jira_agent_db(conn: sqlite3.Connection) -> None:
    """Create/reconcile all 40 tables in ``jira_agent_tasks.db``."""
    jira_agent_schema.apply_baseline(conn)
    if not isinstance(conn, ManagedConnection) or not conn._transaction_depth:
        conn.commit()


def init_assistant_db(conn: sqlite3.Connection) -> None:
    """Create/reconcile all 3 tables in ``assistant_conversations.db``."""
    cicd_agent_schema.apply_baseline(conn)
    if not isinstance(conn, ManagedConnection) or not conn._transaction_depth:
        conn.commit()


MAIN_MIGRATIONS = (
    MigrationStep(
        version=1,
        name="baseline_schema",
        apply=init_db,
        checksum_source="main_db_baseline_v1",
    ),
    MigrationStep(
        version=2,
        name="platform_llm_settings",
        apply=platform_schema.apply_v2_llm_settings,
        checksum_source="main_db_platform_llm_settings_v2",
    ),
    MigrationStep(
        version=3,
        name="auto_weekly_report_state",
        apply=ai_tools_schema.apply_v3_auto_weekly_report_state,
        checksum_source="main_db_auto_weekly_report_state_v3",
    ),
    MigrationStep(
        version=4,
        name="auto_weekly_report_members",
        apply=ai_tools_schema.apply_v4_auto_weekly_report_members,
        checksum_source="main_db_auto_weekly_report_members_v4",
    ),
    MigrationStep(
        version=5,
        name="auto_weekly_report_week_ids",
        apply=ai_tools_schema.apply_v5_auto_weekly_report_week_ids,
        checksum_source="main_db_auto_weekly_report_week_ids_v5",
    ),
    MigrationStep(
        version=6,
        name="coverage_catalogs",
        apply=release_lifecycle_schema.apply_v6_coverage,
        checksum_source="main_db_coverage_catalogs_v6",
    ),
)

JIRA_AGENT_MIGRATIONS = (
    MigrationStep(
        version=1,
        name="baseline_schema",
        apply=init_jira_agent_db,
        checksum_source="jira_agent_db_baseline_v1",
    ),
)

ASSISTANT_MIGRATIONS = (
    MigrationStep(
        version=1,
        name="baseline_schema",
        apply=init_assistant_db,
        checksum_source="assistant_db_baseline_v1",
    ),
)

MAIN_REGISTRY = SqliteDbRegistry(
    "main",
    MAIN_MIGRATIONS,
    has_existing_tables=default_has_existing_tables,
    verify_tables=("users", "apps", "releases", "entries", "audit"),
)

JIRA_AGENT_REGISTRY = SqliteDbRegistry(
    "jira_agent",
    JIRA_AGENT_MIGRATIONS,
    has_existing_tables=default_has_existing_tables,
    verify_tables=(
        "jira_agent_conversations",
        "jira_agent_turns",
        "jira_agent_events",
        "jira_learning_jobs",
    ),
)

ASSISTANT_REGISTRY = SqliteDbRegistry(
    "assistant",
    ASSISTANT_MIGRATIONS,
    has_existing_tables=default_has_existing_tables,
    verify_tables=(
        "assistant_conversations",
        "assistant_messages",
        "assistant_conversation_state",
    ),
)


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    target = settings.db_path if path is None else path
    return MAIN_REGISTRY.open(target, project_root=PROJECT_ROOT)


def connect_jira_agent(database_url: str | None = None) -> sqlite3.Connection:
    target = settings.jira_agent_database_url if database_url is None else database_url
    return JIRA_AGENT_REGISTRY.open(target, project_root=PROJECT_ROOT)


def connect_assistant(database_url: str | None = None) -> sqlite3.Connection:
    target = settings.assistant_database_url if database_url is None else database_url
    return ASSISTANT_REGISTRY.open(target, project_root=PROJECT_ROOT)


def reset_init_state() -> None:
    MAIN_REGISTRY.reset()


def reset_jira_agent_init_state() -> None:
    JIRA_AGENT_REGISTRY.reset()


def reset_assistant_init_state() -> None:
    ASSISTANT_REGISTRY.reset()


def register_all_db_connectors() -> dict[str, SqliteDbRegistry]:
    register_db_registry("main", MAIN_REGISTRY)
    register_db_connector("main", connect)
    register_db_registry("jira_agent", JIRA_AGENT_REGISTRY)
    register_db_connector("jira_agent", connect_jira_agent)
    register_db_registry("assistant", ASSISTANT_REGISTRY)
    register_db_connector("assistant", connect_assistant)
    return {
        "main": MAIN_REGISTRY,
        "jira_agent": JIRA_AGENT_REGISTRY,
        "assistant": ASSISTANT_REGISTRY,
    }


register_all_db_connectors()
