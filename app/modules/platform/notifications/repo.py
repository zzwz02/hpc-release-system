"""Notifications repository — channels, repo watches, and receipts.

SQL only, no business rules.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import dumps_json, loads_json, row_to_dict


def _channel(row: sqlite3.Row) -> dict[str, Any]:
    data = row_to_dict(row)
    data["enabled"] = bool(data["enabled"])
    data["at_user_ids"] = loads_json(data.pop("at_user_ids_json", None), [])
    return data


def get_channel(conn: sqlite3.Connection, kind: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM notification_channels WHERE kind = ?", (kind,)).fetchone()
    return _channel(row) if row else None


def list_channels(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    return {
        row["kind"]: _channel(row) for row in conn.execute("SELECT * FROM notification_channels")
    }


def save_channel(
    conn: sqlite3.Connection,
    kind: str,
    *,
    enabled: bool,
    access_token: str,
    secret: str,
    at_user_ids: list[str],
    updated_at: str,
    updated_by: str,
) -> None:
    conn.execute(
        """
        INSERT INTO notification_channels(kind, enabled, access_token, secret,
                                          at_user_ids_json, updated_at, updated_by)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(kind) DO UPDATE SET
          enabled = excluded.enabled,
          access_token = excluded.access_token,
          secret = excluded.secret,
          at_user_ids_json = excluded.at_user_ids_json,
          updated_at = excluded.updated_at,
          updated_by = excluded.updated_by
        """,
        (
            kind,
            int(enabled),
            access_token,
            secret,
            dumps_json(at_user_ids),
            updated_at,
            updated_by,
        ),
    )


def has_receipt(conn: sqlite3.Connection, event_key: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM notification_receipts WHERE event_key = ?",
        (event_key,),
    ).fetchone()
    return row is not None


def insert_receipt(
    conn: sqlite3.Connection,
    event_key: str,
    sent_at: str,
    *,
    ignore: bool = False,
) -> None:
    verb = "INSERT OR IGNORE INTO" if ignore else "INSERT INTO"
    conn.execute(
        f"{verb} notification_receipts(event_key, sent_at) VALUES (?, ?)",
        (event_key, sent_at),
    )


def get_receipt_sent_at(conn: sqlite3.Connection, event_key: str) -> str | None:
    row = conn.execute(
        "SELECT sent_at FROM notification_receipts WHERE event_key = ?",
        (event_key,),
    ).fetchone()
    return str(row[0]) if row else None


def get_repo_watch(conn: sqlite3.Connection, watch_key: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT watch_key, repo_head_commit, path_commit, last_checked_date, "
        "alert_start_date, alert_commit, last_notified_date, updated_at "
        "FROM notification_repo_watches WHERE watch_key = ?",
        (watch_key,),
    ).fetchone()
    return dict(row) if row else None


def upsert_repo_watch(
    conn: sqlite3.Connection,
    *,
    watch_key: str,
    repo_head_commit: str,
    path_commit: str,
    last_checked_date: str,
    alert_start_date: str,
    alert_commit: str,
    last_notified_date: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO notification_repo_watches (
            watch_key, repo_head_commit, path_commit, last_checked_date,
            alert_start_date, alert_commit, last_notified_date, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(watch_key) DO UPDATE SET
            repo_head_commit = excluded.repo_head_commit,
            path_commit = excluded.path_commit,
            last_checked_date = excluded.last_checked_date,
            alert_start_date = excluded.alert_start_date,
            alert_commit = excluded.alert_commit,
            last_notified_date = excluded.last_notified_date,
            updated_at = excluded.updated_at
        """,
        (
            watch_key,
            repo_head_commit,
            path_commit,
            last_checked_date,
            alert_start_date,
            alert_commit,
            last_notified_date,
            updated_at,
        ),
    )


def update_repo_watch_notified(
    conn: sqlite3.Connection,
    watch_key: str,
    *,
    last_notified_date: str,
    updated_at: str,
) -> None:
    conn.execute(
        "UPDATE notification_repo_watches "
        "SET last_notified_date = ?, updated_at = ? "
        "WHERE watch_key = ?",
        (last_notified_date, updated_at, watch_key),
    )
