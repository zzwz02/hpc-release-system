"""Platform schema assets."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.core.db.sqlite import ensure_column
from app.core.security.passwords import DEFAULT_USERS, hash_password

BASELINE_SQL_PATH = Path(__file__).resolve().with_name("baseline.sql")


def load_baseline_sql() -> str:
    """Return the SQL DDL for the 9 platform tables."""
    return BASELINE_SQL_PATH.read_text(encoding="utf-8")


def _ensure_default_user(conn: sqlite3.Connection) -> None:
    """Ensure built-in dev users exist without overwriting existing accounts."""
    for username, password, role in DEFAULT_USERS:
        conn.execute(
            "INSERT OR IGNORE INTO users(username, password_hash, role) VALUES (?,?,?)",
            (username, hash_password(password), role),
        )


def reconcile_baseline(conn: sqlite3.Connection) -> None:
    """Seed built-in dev accounts and ensure post-baseline platform columns."""
    _ensure_default_user(conn)
    ensure_column(conn, "users", "auth_source", "TEXT NOT NULL DEFAULT 'local'")
    ensure_column(conn, "users", "display_name", "TEXT NOT NULL DEFAULT ''")


_V2_LLM_SETTINGS_DDL = """
CREATE TABLE IF NOT EXISTS llm_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    base_url TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    api_key TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT ''
);
"""


def apply_baseline(conn: sqlite3.Connection) -> None:
    """Execute platform baseline DDL and reconcile legacy tables."""
    conn.executescript(load_baseline_sql())
    reconcile_baseline(conn)


def apply_v2_llm_settings(conn: sqlite3.Connection) -> None:
    """Migration v2: create singleton llm_settings table for Platform Config UI."""
    conn.execute(_V2_LLM_SETTINGS_DDL)
