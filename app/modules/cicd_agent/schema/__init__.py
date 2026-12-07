"""CICD assistant SQLite schema assets and baseline reconciler."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.core.db.sqlite import ensure_column

BASELINE_SQL_PATH = Path(__file__).resolve().with_name("baseline.sql")


def load_baseline_sql() -> str:
    """Return the SQL DDL for the 3 CICD assistant tables."""
    return BASELINE_SQL_PATH.read_text(encoding="utf-8")


def reconcile_baseline(conn: sqlite3.Connection) -> None:
    """Idempotently ensure post-baseline columns on pre-existing assistant DBs."""
    ensure_column(
        conn,
        "assistant_conversation_state",
        "summarized_until_sequence",
        "INTEGER NOT NULL DEFAULT 0",
    )


def apply_baseline(conn: sqlite3.Connection) -> None:
    """Execute assistant baseline DDL and reconcile legacy tables."""
    conn.executescript(load_baseline_sql())
    reconcile_baseline(conn)
