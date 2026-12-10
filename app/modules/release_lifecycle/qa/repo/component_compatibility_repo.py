"""SQL storage for component validation snapshots and per-App conclusions."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import dumps_json, loads_json


def list_reports(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT r.*, COUNT(a.app_id) AS app_count,
                   SUM(CASE WHEN a.qa_status='pass' THEN 1 ELSE 0 END) AS passed,
                   SUM(CASE WHEN a.qa_status='fail' THEN 1 ELSE 0 END) AS failed
            FROM component_compatibility_reports r
            LEFT JOIN component_compatibility_apps a ON a.report_id=r.id
            GROUP BY r.id ORDER BY r.id DESC
            """
        )
    ]


def get_report(conn: sqlite3.Connection, report_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM component_compatibility_reports WHERE id=?", (report_id,)
    ).fetchone()
    return dict(row) if row else None


def find_report(conn: sqlite3.Connection, component: str, version: str) -> int | None:
    row = conn.execute(
        "SELECT id FROM component_compatibility_reports WHERE component=? AND component_version=?",
        (component, version),
    ).fetchone()
    return int(row["id"]) if row else None


def _app(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    return {**loads_json(item.pop("snapshot_json"), {}), **item}


def list_apps(conn: sqlite3.Connection, report_id: int) -> list[dict[str, Any]]:
    return [
        _app(row)
        for row in conn.execute(
            "SELECT * FROM component_compatibility_apps WHERE report_id=? ORDER BY app_id",
            (report_id,),
        )
    ]


def get_app(conn: sqlite3.Connection, report_id: int, app_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM component_compatibility_apps WHERE report_id=? AND app_id=?",
        (report_id, app_id),
    ).fetchone()
    return _app(row) if row else None


def create(
    conn: sqlite3.Connection,
    component: str,
    version: str,
    apps: list[dict[str, Any]],
    *,
    timestamp: str,
    user: str,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO component_compatibility_reports
            (component, component_version, created_at, created_by)
        VALUES (?,?,?,?)
        """,
        (component, version, timestamp, user),
    )
    report_id = int(cursor.lastrowid or 0)
    conn.executemany(
        "INSERT INTO component_compatibility_apps(report_id,app_id,snapshot_json) VALUES (?,?,?)",
        [(report_id, app["app_id"], dumps_json(app)) for app in apps],
    )
    return report_id


def update_app(
    conn: sqlite3.Connection,
    report_id: int,
    app_id: str,
    *,
    status: str,
    comment: str,
    revision: int,
    timestamp: str,
    user: str,
) -> int:
    return conn.execute(
        """
        UPDATE component_compatibility_apps
        SET qa_status=?, qa_comment=?, revision=revision+1, updated_at=?, updated_by=?
        WHERE report_id=? AND app_id=? AND revision=?
        """,
        (status, comment, timestamp, user, report_id, app_id, revision),
    ).rowcount
