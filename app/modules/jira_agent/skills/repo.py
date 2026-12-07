"""SQLite persistence for skill uploads, updates, candidates, and review defaults."""

from __future__ import annotations

import hashlib
import sqlite3

from app.core.db.sqlite import row_to_dict


def update_target_id(endpoint: str) -> str:
    return hashlib.sha256(endpoint.rstrip("/").encode()).hexdigest()


def insert_upload(
    conn: sqlite3.Connection,
    *,
    upload_id: str,
    agent_group: str,
    created_by: str,
    created_at: str,
    filename: str,
    pack_id: str,
) -> None:
    conn.execute(
        """
        INSERT INTO jira_skill_uploads
            (id, agent_group, created_by, created_at, filename, pack_id)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (upload_id, agent_group, created_by, created_at, filename, pack_id),
    )


def get_upload(conn: sqlite3.Connection, upload_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM jira_skill_uploads WHERE id = ?", (upload_id,)).fetchone()
    return row_to_dict(row) if row else None


def set_upload_comparison(conn: sqlite3.Connection, upload_id: str, comparison_json: str) -> None:
    conn.execute(
        "UPDATE jira_skill_uploads SET comparison_json = ? WHERE id = ?",
        (comparison_json, upload_id),
    )


def bind_upload_job(conn: sqlite3.Connection, upload_id: str, job_id: str) -> None:
    conn.execute(
        "UPDATE jira_skill_uploads SET job_id = ? WHERE id = ?",
        (job_id, upload_id),
    )


def update_candidate_review(conn: sqlite3.Connection, candidate_id: str, review_json: str) -> None:
    conn.execute(
        "UPDATE jira_skill_candidates SET review_json = ? WHERE id = ?",
        (review_json, candidate_id),
    )


def get_review_default(conn: sqlite3.Connection, agent_group: str, purpose: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM jira_review_defaults WHERE agent_group = ? AND purpose = ?",
        (agent_group, purpose),
    ).fetchone()
    return row_to_dict(row) if row else None


def get_review_default_revision(conn: sqlite3.Connection, agent_group: str, purpose: str) -> int:
    row = conn.execute(
        """
        SELECT revision FROM jira_review_defaults
        WHERE agent_group = ? AND purpose = ?
        """,
        (agent_group, purpose),
    ).fetchone()
    return int(row["revision"]) if row else 0


def upsert_review_default(
    conn: sqlite3.Connection,
    *,
    agent_group: str,
    purpose: str,
    config_json: str,
    revision: int,
    updated_by: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO jira_review_defaults
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(agent_group, purpose) DO UPDATE SET
            config_json = excluded.config_json,
            revision = excluded.revision,
            updated_by = excluded.updated_by,
            updated_at = excluded.updated_at
        """,
        (agent_group, purpose, config_json, revision, updated_by, updated_at),
    )


def is_update_busy(conn: sqlite3.Connection, endpoint: str) -> bool:
    return (
        conn.execute(
            """
            SELECT 1 FROM jira_skill_updates
            WHERE target = ? AND status IN ('updating', 'uncertain')
            """,
            (update_target_id(endpoint),),
        ).fetchone()
        is not None
    )


def running_conversation_bindings(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        """
        SELECT c.executor_binding_json
        FROM jira_agent_conversations c
        JOIN jira_agent_turns t ON t.conversation_id = c.id
        WHERE t.status = 'running'
        """
    ).fetchall()
    return [str(r[0] or "") for r in rows]


def insert_skill_update(
    conn: sqlite3.Connection,
    *,
    uid: str,
    target: str,
    agent_group: str,
    backend: str,
    connection_id: str,
    before_id: str,
    after_id: str,
    status: str,
    created_by: str,
    created_at: str,
    error: str,
    candidate_id: str,
    target_name: str,
) -> None:
    conn.execute(
        """
        INSERT INTO jira_skill_updates (
            id, target, agent_group, backend, connection_id,
            before_id, after_id, status, created_by, created_at,
            error, candidate_id, target_name
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            uid,
            target,
            agent_group,
            backend,
            connection_id,
            before_id,
            after_id,
            status,
            created_by,
            created_at,
            error,
            candidate_id,
            target_name,
        ),
    )


def set_skill_update_status(conn: sqlite3.Connection, uid: str, status: str, error: str) -> None:
    conn.execute(
        "UPDATE jira_skill_updates SET status = ?, error = ? WHERE id = ?",
        (status, error, uid),
    )


def list_skill_updates(conn: sqlite3.Connection, target: str, limit: int = 20) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            """
            SELECT id, before_id, after_id, status, created_by, created_at, error
            FROM jira_skill_updates
            WHERE target = ?
            ORDER BY rowid DESC
            LIMIT ?
            """,
            (target, limit),
        ).fetchall()
    ]


def get_skill_update(conn: sqlite3.Connection, uid: str, target: str | None = None) -> dict | None:
    if target is not None:
        row = conn.execute(
            "SELECT * FROM jira_skill_updates WHERE id = ? AND target = ?",
            (uid, target),
        ).fetchone()
    else:
        row = conn.execute("SELECT * FROM jira_skill_updates WHERE id = ?", (uid,)).fetchone()
    return row_to_dict(row) if row else None


def finalize_uncertain_update(conn: sqlite3.Connection, uid: str, status: str) -> None:
    conn.execute(
        """
        UPDATE jira_skill_updates
        SET status = ?, error = ''
        WHERE id = ? AND status = 'uncertain'
        """,
        (status, uid),
    )
