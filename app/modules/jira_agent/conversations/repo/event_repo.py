"""Persistence for JIRA agent conversation timeline events."""

from __future__ import annotations

import sqlite3

from app.core.db.sqlite import dumps_json, loads_json, new_id, row_to_dict
from app.core.timeutil import beijing_timestamp
from app.modules.jira_agent.conversations.repo import conversation_repo


def _one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return row_to_dict(row) if row else None


def _all(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [row_to_dict(row) for row in conn.execute(sql, params).fetchall()]


def _event_view(row: dict) -> dict:
    row["payload"] = loads_json(row.pop("payload_json"), {})
    return row


def add_event(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    kind: str,
    payload: dict,
    turn_id: str = "",
    item_id: str = "",
) -> dict:
    """Insert an event, or update the one with the same item_id in place."""
    if kind in ("error", "warning") or (kind == "status" and payload.get("status") == "warning"):
        conversation_repo.record_risk_warning(
            conn, conversation_id, turn_id, payload.get("text", "")
        )
    now = beijing_timestamp()
    rev = conn.execute(
        "SELECT COALESCE(MAX(rev), 0) + 1 FROM jira_agent_events WHERE conversation_id = ?",
        (conversation_id,),
    ).fetchone()[0]
    existing = None
    if item_id:
        existing = _one(
            conn,
            "SELECT id FROM jira_agent_events WHERE conversation_id = ? AND item_id = ?",
            (conversation_id, item_id),
        )
    if existing:
        conn.execute(
            """
            UPDATE jira_agent_events
            SET kind = ?, payload_json = ?, rev = ?, updated_at = ?
            WHERE id = ?
            """,
            (kind, dumps_json(payload), rev, now, existing["id"]),
        )
        event_id = existing["id"]
    else:
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM jira_agent_events WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()[0]
        event_id = new_id("jae")
        conn.execute(
            """
            INSERT INTO jira_agent_events (
                id, conversation_id, turn_id, seq, rev, item_id, kind,
                payload_json, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                conversation_id,
                turn_id,
                seq,
                rev,
                item_id,
                kind,
                dumps_json(payload),
                now,
                now,
            ),
        )
    conversation_repo.touch_conversation(conn, conversation_id)
    return _event_view(_one(conn, "SELECT * FROM jira_agent_events WHERE id = ?", (event_id,)))  # type: ignore[arg-type]


def event_by_item_id(conn: sqlite3.Connection, conversation_id: str, item_id: str) -> dict | None:
    row = _one(
        conn,
        "SELECT * FROM jira_agent_events WHERE conversation_id = ? AND item_id = ?",
        (conversation_id, item_id),
    )
    return _event_view(row) if row else None


def list_events(
    conn: sqlite3.Connection, conversation_id: str, *, after_rev: int = 0
) -> list[dict]:
    return [
        _event_view(row)
        for row in _all(
            conn,
            """
            SELECT * FROM jira_agent_events
            WHERE conversation_id = ? AND rev > ?
            ORDER BY seq
            """,
            (conversation_id, after_rev),
        )
    ]


def max_event_rev(conn: sqlite3.Connection, conversation_id: str) -> int:
    return int(
        conn.execute(
            "SELECT COALESCE(MAX(rev), 0) FROM jira_agent_events WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()[0]
    )
