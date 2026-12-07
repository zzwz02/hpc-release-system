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


def apply_baseline(conn: sqlite3.Connection) -> None:
    """Execute ai_tools baseline DDL and reconcile legacy tables."""
    conn.executescript(load_baseline_sql())
    reconcile_baseline(conn)
