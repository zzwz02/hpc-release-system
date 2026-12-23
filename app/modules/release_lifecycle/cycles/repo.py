"""Releases & release-schedule repository."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import row_to_dict

_CYCLE_ORDER_COLUMNS = ("release_date", "created_at", "rowid")


def cycle_order_sql(alias: str, *, newest_first: bool = False) -> str:
    """SQL fragment for trusted repository aliases, never request input."""
    direction = "DESC" if newest_first else "ASC"
    return ", ".join(f"{alias}.{column} {direction}" for column in _CYCLE_ORDER_COLUMNS)


def _row(row: sqlite3.Row) -> dict[str, Any]:
    data = row_to_dict(row)
    data["released_locked"] = bool(data.get("released_locked"))
    return data


def get_release_row(conn: sqlite3.Connection, release_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM releases WHERE id = ?", (release_id,)).fetchone()
    return _row(row) if row else None


def list_release_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """All cycles, oldest first."""
    return [
        _row(row)
        for row in conn.execute(f"SELECT * FROM releases r ORDER BY {cycle_order_sql('r')}")
    ]


def list_entry_stats(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Return {release_id: {entry_count, released_count}} across all cycles."""
    return {
        row["release_id"]: {
            "entry_count": int(row["entry_count"] or 0),
            "released_count": int(row["released_count"] or 0),
        }
        for row in conn.execute(
            """
            SELECT release_id,
                   SUM(status = 'active') AS entry_count,
                   SUM(result = 'released') AS released_count
            FROM entries GROUP BY release_id
            """
        )
    }


def name_exists(conn: sqlite3.Connection, name: str, *, exclude_id: str = "") -> bool:
    row = conn.execute(
        "SELECT 1 FROM releases WHERE name = ? AND id <> ?", (name, exclude_id)
    ).fetchone()
    return row is not None


def insert_release(conn: sqlite3.Connection, release: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO releases(id, name, signup_deadline, qa_deadline, release_date,
                             released_locked, released_locked_at, released_locked_by,
                             created_at, created_by)
        VALUES (?, ?, ?, ?, ?, 0, '', '', ?, ?)
        """,
        (
            release["id"],
            release["name"],
            release["signup_deadline"],
            release["qa_deadline"],
            release["release_date"],
            release["created_at"],
            release.get("created_by", ""),
        ),
    )


def update_settings(
    conn: sqlite3.Connection,
    release_id: str,
    *,
    name: str,
    signup_deadline: str,
    qa_deadline: str,
    release_date: str,
) -> None:
    conn.execute(
        """
        UPDATE releases SET name = ?, signup_deadline = ?, qa_deadline = ?, release_date = ?
        WHERE id = ?
        """,
        (name, signup_deadline, qa_deadline, release_date, release_id),
    )


def lock_release(
    conn: sqlite3.Connection, release_id: str, *, locked_at: str, locked_by: str
) -> None:
    conn.execute(
        "UPDATE releases SET released_locked = 1, released_locked_at = ?,"
        " released_locked_by = ? WHERE id = ?",
        (locked_at, locked_by, release_id),
    )


def unlock_release(conn: sqlite3.Connection, release_id: str) -> None:
    conn.execute("DELETE FROM coverage_catalogs WHERE scope=?", ("release:" + release_id,))
    conn.execute(
        "UPDATE releases SET released_locked = 0, released_locked_at = '',"
        " released_locked_by = '' WHERE id = ?",
        (release_id,),
    )


def delete_release(conn: sqlite3.Connection, release_id: str) -> None:
    conn.execute("DELETE FROM coverage_catalogs WHERE scope=?", ("release:" + release_id,))
    conn.execute("DELETE FROM releases WHERE id = ?", (release_id,))


def list_environment(conn: sqlite3.Connection, release_id: str) -> list[dict[str, Any]]:
    return [
        row_to_dict(row)
        for row in conn.execute(
            "SELECT id, component, version, note, sort FROM cycle_environment"
            " WHERE release_id = ? ORDER BY sort, id",
            (release_id,),
        )
    ]


def replace_environment(
    conn: sqlite3.Connection,
    release_id: str,
    rows: list[dict[str, str]],
) -> None:
    conn.execute("DELETE FROM cycle_environment WHERE release_id = ?", (release_id,))
    for index, row in enumerate(rows):
        conn.execute(
            "INSERT INTO cycle_environment(release_id, component, version, note, sort)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                release_id,
                row["component"],
                row.get("version", ""),
                row.get("note", ""),
                index,
            ),
        )


def list_base_images(conn: sqlite3.Connection, release_id: str) -> list[dict[str, Any]]:
    return [
        row_to_dict(row)
        for row in conn.execute(
            "SELECT id, release_id, name, image, digest, note FROM base_images"
            " WHERE release_id = ? ORDER BY id",
            (release_id,),
        )
    ]


def get_base_image(conn: sqlite3.Connection, image_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM base_images WHERE id = ?", (image_id,)).fetchone()
    return row_to_dict(row) if row else None


def insert_base_image(conn: sqlite3.Connection, release_id: str, image: dict[str, str]) -> int:
    cur = conn.execute(
        "INSERT INTO base_images(release_id, name, image, digest, note) VALUES (?, ?, ?, ?, ?)",
        (
            release_id,
            image["name"],
            image.get("image", ""),
            image.get("digest", ""),
            image.get("note", ""),
        ),
    )
    return int(cur.lastrowid or 0)


def update_base_image(conn: sqlite3.Connection, image_id: int, image: dict[str, str]) -> None:
    conn.execute(
        "UPDATE base_images SET name = ?, image = ?, digest = ?, note = ? WHERE id = ?",
        (
            image["name"],
            image.get("image", ""),
            image.get("digest", ""),
            image.get("note", ""),
            image_id,
        ),
    )


def delete_base_image(conn: sqlite3.Connection, image_id: int) -> None:
    conn.execute("DELETE FROM base_images WHERE id = ?", (image_id,))


def count_active_entries_for_base_image(conn: sqlite3.Connection, image_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM entries WHERE base_image_id = ? AND status = 'active'",
        (image_id,),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def base_images_by_digest(conn: sqlite3.Connection, digest: str) -> list[dict[str, Any]]:
    return [
        row_to_dict(row)
        for row in conn.execute("SELECT * FROM base_images WHERE digest = ?", (digest,))
    ]


def list_schedule(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all release schedule entries (non-empty dates first, then by date)."""
    rows = conn.execute(
        "SELECT * FROM release_schedule "
        "ORDER BY CASE WHEN branch_cut_at = '' THEN 1 ELSE 0 END, branch_cut_at, "
        "         CASE WHEN release_at = '' THEN 1 ELSE 0 END, release_at, created_at"
    )
    return [row_to_dict(row) for row in rows]


def get_schedule_entry(conn: sqlite3.Connection, entry_id: str) -> dict[str, Any] | None:
    """Return a single schedule entry or None."""
    row = conn.execute("SELECT * FROM release_schedule WHERE id = ?", (entry_id,)).fetchone()
    return row_to_dict(row) if row else None


def insert_schedule_entry(
    conn: sqlite3.Connection,
    *,
    entry_id: str,
    version: str,
    branch_cut_at: str,
    release_at: str,
    note: str,
    created_at: str,
    created_by: str,
) -> None:
    """Insert a new schedule entry."""
    conn.execute(
        "INSERT INTO release_schedule(id, version, branch_cut_at, release_at, note, "
        "created_at, created_by, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, '', '')",
        (entry_id, version, branch_cut_at, release_at, note, created_at, created_by),
    )


def update_schedule_entry(
    conn: sqlite3.Connection,
    entry_id: str,
    *,
    version: str,
    branch_cut_at: str,
    release_at: str,
    note: str,
    updated_at: str,
    updated_by: str,
) -> None:
    """Update a schedule entry."""
    conn.execute(
        "UPDATE release_schedule SET version = ?, branch_cut_at = ?, release_at = ?, "
        "note = ?, updated_at = ?, updated_by = ? WHERE id = ?",
        (version, branch_cut_at, release_at, note, updated_at, updated_by, entry_id),
    )


def delete_schedule_entry(conn: sqlite3.Connection, entry_id: str) -> bool:
    """Delete a schedule entry. Returns True if it existed."""
    row = conn.execute("SELECT version FROM release_schedule WHERE id = ?", (entry_id,)).fetchone()
    if not row:
        return False
    conn.execute("DELETE FROM release_schedule WHERE id = ?", (entry_id,))
    return True


_CLEAR_ORDER = (
    "coverage_catalogs",
    "release_build_versions",
    "artifacts",
    "component_compatibility_apps",
    "component_compatibility_reports",
    "qa_test_results",
    "qa_test_reports",
    "qa_logs",
    "qa_ai_suggestions",
    "scope_requests",
    "official_versions",
    "entries",
    "base_images",
    "cycle_environment",
    "releases",
    "app_dependencies",
    "app_info_versions",
    "cicd_tasks",
    "cicd_task_requests",
    "cicd_notifications",
    "apps",
    "release_schedule",
)


def clear_release_tables(conn: sqlite3.Connection) -> None:
    """Clear all release_lifecycle tables (respecting FK order)."""
    for table in _CLEAR_ORDER:
        conn.execute(f"DELETE FROM {table}")  # noqa: S608
