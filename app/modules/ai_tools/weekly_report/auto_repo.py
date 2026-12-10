"""Automatic weekly report persistence, separate from Excel check results."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import dumps_json, loads_json

COLUMNS = "id, jira_group, since, until, report_date, created_by, created_at, revision"


def list_reports(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            f"SELECT {COLUMNS} FROM auto_weekly_reports ORDER BY report_date DESC, "
            "created_at DESC, rowid DESC"
        )
    ]


def get(conn: sqlite3.Connection, report_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM auto_weekly_reports WHERE id=?", (report_id,)).fetchone()
    if not row:
        return None
    result = dict(row)
    result["evidence"] = loads_json(result.pop("evidence_json"), {})
    result["llm"] = loads_json(result.pop("llm_json"), {})
    return result


def previous(conn: sqlite3.Connection, group: str, report_date: str) -> dict | None:
    row = conn.execute(
        "SELECT id FROM auto_weekly_reports WHERE jira_group=? AND report_date<? "
        "ORDER BY report_date DESC, created_at DESC, rowid DESC LIMIT 1",
        (group, report_date),
    ).fetchone()
    return get(conn, row["id"]) if row else None


def replace(conn: sqlite3.Connection, report: dict) -> str:
    """Save a completed report, replacing its week atomically; keep its ID."""
    conn.execute(
        """INSERT INTO auto_weekly_reports
        (id,jira_group,since,until,report_date,created_by,created_at,markdown,notes,evidence_json,llm_json,revision)
        VALUES (
            :id,:group,:since,:until,:report_date,:created_by,
            :created_at,:markdown,:notes,:evidence,:llm,1
        )
        ON CONFLICT(report_date) DO UPDATE SET
            jira_group=excluded.jira_group,
            since=excluded.since,
            until=excluded.until,
            created_by=excluded.created_by,
            created_at=excluded.created_at,
            markdown=excluded.markdown,
            notes=excluded.notes,
            evidence_json=excluded.evidence_json,
            llm_json=excluded.llm_json,
            revision=auto_weekly_reports.revision+1""",
        {
            **report,
            "evidence": dumps_json(report["evidence"]),
            "llm": dumps_json(report["llm"]),
        },
    )
    return str(
        conn.execute(
            "SELECT id FROM auto_weekly_reports WHERE report_date=?", (report["report_date"],)
        ).fetchone()["id"]
    )


def update(
    conn: sqlite3.Connection,
    report_id: str,
    markdown: str,
    notes: str,
    revision: int,
) -> bool:
    return (
        conn.execute(
            "UPDATE auto_weekly_reports SET markdown=?,notes=?,revision=revision+1 "
            "WHERE id=? AND revision=?",
            (markdown, notes, report_id, revision),
        ).rowcount
        == 1
    )


def clear_auto_reports(conn: sqlite3.Connection) -> None:
    """Clear automatic weekly report rows."""
    conn.execute("DELETE FROM auto_weekly_reports")


def _decode_checkpoint(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["llm"] = loads_json(result.pop("llm_json"), {})
    result["state"] = loads_json(result.pop("state_json"), {})
    return result


def list_checkpoints(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """List saved automatic weekly report checkpoints, newest updated first."""
    return [
        _decode_checkpoint(r)
        for r in conn.execute(
            "SELECT * FROM auto_weekly_report_checkpoints "
            "ORDER BY updated_at DESC, report_date DESC"
        )
    ]


def get_checkpoint(conn: sqlite3.Connection, report_date: str) -> dict[str, Any] | None:
    """Fetch a single automatic weekly report checkpoint by Friday report_date."""
    row = conn.execute(
        "SELECT * FROM auto_weekly_report_checkpoints WHERE report_date=?",
        (report_date,),
    ).fetchone()
    return _decode_checkpoint(row) if row else None


def save_checkpoint(conn: sqlite3.Connection, checkpoint: dict[str, Any]) -> None:
    """Upsert a resumable automatic weekly report checkpoint for one week."""
    conn.execute(
        """INSERT INTO auto_weekly_report_checkpoints
        (report_date,jira_group,since,until,status,stage,error,
         created_by,updated_by,created_at,updated_at,elapsed_seconds,llm_json,state_json)
        VALUES (
            :report_date,:group,:since,:until,:status,:stage,:error,
            :created_by,:updated_by,:created_at,:updated_at,:elapsed_seconds,:llm,:state
        )
        ON CONFLICT(report_date) DO UPDATE SET
            jira_group=excluded.jira_group,
            since=excluded.since,
            until=excluded.until,
            status=excluded.status,
            stage=excluded.stage,
            error=excluded.error,
            updated_by=excluded.updated_by,
            updated_at=excluded.updated_at,
            elapsed_seconds=excluded.elapsed_seconds,
            llm_json=excluded.llm_json,
            state_json=excluded.state_json""",
        {
            **checkpoint,
            "llm": dumps_json(checkpoint["llm"]),
            "state": dumps_json(checkpoint["state"]),
        },
    )


def update_checkpoint_status(
    conn: sqlite3.Connection,
    report_date: str,
    *,
    status: str,
    stage: str,
    error: str,
    updated_by: str,
    updated_at: str,
    elapsed_seconds: int,
    llm: dict[str, Any],
) -> bool:
    """Update checkpoint status/metadata without rewriting the saved stage state JSON."""
    return (
        conn.execute(
            "UPDATE auto_weekly_report_checkpoints "
            "SET status=?,stage=?,error=?,updated_by=?,updated_at=?,elapsed_seconds=?,llm_json=? "
            "WHERE report_date=?",
            (
                status,
                stage,
                error,
                updated_by,
                updated_at,
                elapsed_seconds,
                dumps_json(llm),
                report_date,
            ),
        ).rowcount
        == 1
    )


def delete_checkpoint(conn: sqlite3.Connection, report_date: str) -> bool:
    """Delete a saved automatic weekly report checkpoint by Friday report_date."""
    return (
        conn.execute(
            "DELETE FROM auto_weekly_report_checkpoints WHERE report_date=?",
            (report_date,),
        ).rowcount
        == 1
    )


def get_schedule(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Fetch the singleton automatic weekly report schedule row, if saved."""
    row = conn.execute("SELECT * FROM auto_weekly_report_schedule WHERE id=1").fetchone()
    if not row:
        return None
    result = dict(row)
    result["enabled"] = bool(result["enabled"])
    return result


def save_schedule(
    conn: sqlite3.Connection,
    *,
    enabled: bool,
    jira_group: str,
    weekday: int,
    hour: int,
    minute: int,
    updated_at: str,
    updated_by: str,
    reset_last_report_date: bool = False,
) -> None:
    """Upsert singleton schedule configuration while preserving runtime trigger fields."""
    conn.execute(
        """INSERT INTO auto_weekly_report_schedule
        (id,enabled,jira_group,weekday,hour,minute,updated_at,updated_by)
        VALUES (1,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            enabled=excluded.enabled,
            jira_group=excluded.jira_group,
            weekday=excluded.weekday,
            hour=excluded.hour,
            minute=excluded.minute,
            updated_at=excluded.updated_at,
            updated_by=excluded.updated_by,
            last_scheduled_report_date=CASE
                WHEN ? THEN ''
                ELSE auto_weekly_report_schedule.last_scheduled_report_date
            END""",
        (
            1 if enabled else 0,
            jira_group,
            weekday,
            hour,
            minute,
            updated_at,
            updated_by,
            1 if reset_last_report_date else 0,
        ),
    )


def record_schedule_trigger(
    conn: sqlite3.Connection,
    *,
    report_date: str,
    triggered_at: str,
    job_id: str,
    status: str,
    error: str,
) -> None:
    """Record a scheduled trigger attempt (ensuring row id=1 exists even on default settings)."""
    conn.execute(
        """INSERT INTO auto_weekly_report_schedule
        (id,last_scheduled_report_date,last_triggered_at,last_job_id,last_status,last_error)
        VALUES (1,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            last_scheduled_report_date=excluded.last_scheduled_report_date,
            last_triggered_at=excluded.last_triggered_at,
            last_job_id=excluded.last_job_id,
            last_status=excluded.last_status,
            last_error=excluded.last_error""",
        (report_date, triggered_at, job_id, status, error),
    )


def update_schedule_job_outcome(
    conn: sqlite3.Connection,
    *,
    job_id: str,
    status: str,
    error: str,
) -> None:
    """Update last_status/last_error when a scheduled job reaches terminal state."""
    conn.execute(
        "UPDATE auto_weekly_report_schedule SET last_status=?,last_error=? "
        "WHERE id=1 AND last_job_id=?",
        (status, error, job_id),
    )
