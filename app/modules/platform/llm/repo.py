"""Repository for platform-managed shared LLM settings (singleton row id = 1)."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import row_to_dict


def get_llm_settings(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Return the saved platform LLM settings row, or None if not yet stored."""
    row = conn.execute(
        "SELECT base_url, model, api_key, updated_at, updated_by FROM llm_settings WHERE id = 1"
    ).fetchone()
    return row_to_dict(row) if row else None


def save_llm_settings(
    conn: sqlite3.Connection,
    *,
    base_url: str,
    model: str,
    api_key: str,
    updated_at: str,
    updated_by: str,
) -> None:
    """Upsert the singleton platform LLM settings row."""
    conn.execute(
        """
        INSERT INTO llm_settings (id, base_url, model, api_key, updated_at, updated_by)
        VALUES (1, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
          base_url = excluded.base_url,
          model = excluded.model,
          api_key = excluded.api_key,
          updated_at = excluded.updated_at,
          updated_by = excluded.updated_by
        """,
        (base_url, model, api_key, updated_at, updated_by),
    )
