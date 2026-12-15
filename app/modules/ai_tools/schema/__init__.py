"""AI Tools schema assets."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.core.db.sqlite import ensure_column

BASELINE_SQL_PATH = Path(__file__).resolve().with_name("baseline.sql")


def load_baseline_sql() -> str:
    """Return the SQL DDL for the 10 ai_tools tables."""
    return BASELINE_SQL_PATH.read_text(encoding="utf-8")


def reconcile_baseline(conn: sqlite3.Connection) -> None:
    """Ensure post-baseline columns on pre-existing ai_tools tables."""
    ensure_column(conn, "mcp_sessions", "client_capabilities", "TEXT NOT NULL DEFAULT ''")
    ensure_column(
        conn,
        "mcp_guest_jira_writers",
        "jira_write_all",
        "INTEGER NOT NULL DEFAULT 0 CHECK (jira_write_all IN (0, 1))",
    )
    ensure_column(conn, "mcp_sessions", "verified_at", "TEXT NOT NULL DEFAULT ''")


_V3_AUTO_WEEKLY_REPORT_CHECKPOINTS_DDL = """
CREATE TABLE IF NOT EXISTS auto_weekly_report_checkpoints (
    report_date TEXT PRIMARY KEY,
    jira_group TEXT NOT NULL,
    since TEXT NOT NULL,
    until TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    elapsed_seconds INTEGER NOT NULL DEFAULT 0,
    llm_json TEXT NOT NULL DEFAULT '{}',
    state_json TEXT NOT NULL DEFAULT '{}'
);
"""


_V3_AUTO_WEEKLY_REPORT_SCHEDULE_DDL = """
CREATE TABLE IF NOT EXISTS auto_weekly_report_schedule (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    jira_group TEXT NOT NULL DEFAULT 'pde_hpc',
    weekday INTEGER NOT NULL DEFAULT 6 CHECK (weekday BETWEEN 0 AND 6),
    hour INTEGER NOT NULL DEFAULT 3 CHECK (hour BETWEEN 0 AND 23),
    minute INTEGER NOT NULL DEFAULT 0 CHECK (minute BETWEEN 0 AND 59),
    last_scheduled_report_date TEXT NOT NULL DEFAULT '',
    last_triggered_at TEXT NOT NULL DEFAULT '',
    last_job_id TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT ''
);
"""


_V4_AUTO_WEEKLY_REPORT_MEMBERS_DDL = """
CREATE TABLE IF NOT EXISTS auto_weekly_report_members (
    id TEXT PRIMARY KEY,
    report_id TEXT NOT NULL,
    report_date TEXT NOT NULL,
    jira_group TEXT NOT NULL,
    member_username TEXT NOT NULL,
    member_display_name TEXT NOT NULL DEFAULT '',
    since TEXT NOT NULL,
    until TEXT NOT NULL,
    markdown TEXT NOT NULL,
    notes TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    llm_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    UNIQUE(report_id, member_username)
);
CREATE INDEX IF NOT EXISTS idx_auto_weekly_report_members_report
    ON auto_weekly_report_members(report_id, member_username);
"""


def apply_baseline(conn: sqlite3.Connection) -> None:
    """Execute ai_tools baseline DDL and reconcile legacy tables."""
    conn.executescript(load_baseline_sql())
    reconcile_baseline(conn)


def apply_v3_auto_weekly_report_state(conn: sqlite3.Connection) -> None:
    """Migration v3: store automatic weekly report checkpoints and schedule settings."""
    conn.execute(_V3_AUTO_WEEKLY_REPORT_CHECKPOINTS_DDL)
    conn.execute(_V3_AUTO_WEEKLY_REPORT_SCHEDULE_DDL)


def apply_v4_auto_weekly_report_members(conn: sqlite3.Connection) -> None:
    """Migration v4: store per-member automatic weekly reports."""
    conn.executescript(_V4_AUTO_WEEKLY_REPORT_MEMBERS_DDL)
