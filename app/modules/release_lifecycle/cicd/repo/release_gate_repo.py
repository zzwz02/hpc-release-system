"""Exact release-build versions; retain deleted rows for audit and monotonic revisions."""

from __future__ import annotations

import sqlite3
from typing import Any


def list_versions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT v.*, r.name AS release_name, r.released_locked "
            "FROM release_build_versions v "
            "JOIN releases r ON r.id=v.release_id "
            "WHERE v.deleted_at='' ORDER BY v.updated_at DESC, v.maca_version"
        )
    ]


def get_version(
    conn: sqlite3.Connection, version: str, *, include_deleted: bool = False
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM release_build_versions WHERE maca_version=?"
        + ("" if include_deleted else " AND deleted_at=''"),
        (version,),
    ).fetchone()
    return dict(row) if row else None


def save_version(
    conn: sqlite3.Connection,
    version: str,
    release_id: str,
    enabled: bool,
    note: str,
    revision: int,
    user: str,
    ts: str,
) -> None:
    conn.execute(
        "INSERT INTO release_build_versions "
        "(maca_version, release_id, enabled, note, revision, updated_at, updated_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(maca_version) DO UPDATE SET "
        "release_id=excluded.release_id, enabled=excluded.enabled, note=excluded.note, "
        "deleted_at='', revision=excluded.revision, updated_at=excluded.updated_at, "
        "updated_by=excluded.updated_by",
        (version, release_id, int(enabled), note, revision, ts, user),
    )


def delete_version(conn: sqlite3.Connection, version: str, user: str, ts: str) -> None:
    conn.execute(
        "UPDATE release_build_versions SET enabled=0, deleted_at=?, revision=revision+1, "
        "updated_at=?, updated_by=? WHERE maca_version=?",
        (ts, ts, user, version),
    )
