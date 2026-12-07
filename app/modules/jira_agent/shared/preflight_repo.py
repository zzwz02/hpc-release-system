"""Repository queries for execution preflights, key claims, and risk locks."""

from __future__ import annotations

import sqlite3

from app.core.db.sqlite import dumps_json, row_to_dict


def issue_locked(conn: sqlite3.Connection, issue_key: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM jira_agent_issue_locks WHERE issue_key = ?",
            (issue_key,),
        ).fetchone()
        is not None
    )


def get_test_version_case_id(conn: sqlite3.Connection, version_id: str) -> str | None:
    row = conn.execute(
        "SELECT case_id FROM jira_test_versions WHERE id = ?",
        (version_id,),
    ).fetchone()
    return str(row["case_id"]) if row else None


def list_latest_test_cases(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT v.case_id AS id, v.id AS version_id
            FROM jira_test_versions v
            WHERE v.version = (
                SELECT MAX(version) FROM jira_test_versions WHERE case_id = v.case_id
            )
            ORDER BY v.created_at DESC, v.rowid DESC
            """
        )
    ]


def key_claim_exists(conn: sqlite3.Connection, session_id: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM jira_agent_key_claims WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        is not None
    )


def insert_preflight(
    conn: sqlite3.Connection,
    *,
    preflight_id: str,
    username: str,
    agent_group: str,
    scope: dict,
    execution: dict,
    snapshot: dict,
    proofs: dict,
    policy_hash: str,
    expires_at: float,
    created_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO jira_agent_preflights (
            id, username, agent_group, scope_json, execution_json,
            snapshot_json, key_sessions_json, policy_hash, expires_at, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            preflight_id,
            username,
            agent_group,
            dumps_json(scope),
            dumps_json(execution),
            dumps_json(snapshot),
            dumps_json(proofs),
            policy_hash,
            expires_at,
            created_at,
        ),
    )


def get_preflight_by_request(
    conn: sqlite3.Connection, username: str, request_id: str
) -> dict | None:
    row = conn.execute(
        "SELECT * FROM jira_agent_preflights WHERE username = ? AND request_id = ?",
        (username, request_id),
    ).fetchone()
    return row_to_dict(row) if row else None


def get_preflight(conn: sqlite3.Connection, preflight_id: str, username: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM jira_agent_preflights WHERE id = ? AND username = ?",
        (preflight_id, username),
    ).fetchone()
    return row_to_dict(row) if row else None


def insert_consumed_auto_preflight(
    conn: sqlite3.Connection,
    *,
    preflight_id: str,
    username: str,
    agent_group: str,
    scope_json: str,
    execution: dict,
    snapshot: dict,
    created_at: str,
    consumed_by: str,
    request_id: str,
    submission_hash: str,
) -> None:
    conn.execute(
        """
        INSERT INTO jira_agent_preflights (
            id, username, agent_group, scope_json, execution_json, snapshot_json,
            key_sessions_json, policy_hash, expires_at, created_at, consumed_by,
            request_id, submission_hash
        )
        VALUES (?, ?, ?, ?, ?, ?, '{}', '', 0, ?, ?, ?, ?)
        """,
        (
            preflight_id,
            username,
            agent_group,
            scope_json,
            dumps_json(execution),
            dumps_json(snapshot),
            created_at,
            consumed_by,
            request_id,
            submission_hash,
        ),
    )


def consume_preflight(
    conn: sqlite3.Connection,
    *,
    consumed_by: str,
    request_id: str,
    submission_hash: str,
    preflight_id: str,
    now_ts: float,
) -> bool:
    cur = conn.execute(
        """
        UPDATE jira_agent_preflights
        SET consumed_by = ?, request_id = ?, submission_hash = ?
        WHERE id = ? AND consumed_by = '' AND expires_at > ?
        """,
        (consumed_by, request_id, submission_hash, preflight_id, now_ts),
    )
    return cur.rowcount == 1


def insert_key_claim(conn: sqlite3.Connection, session_id: str, preflight_id: str) -> None:
    conn.execute(
        "INSERT INTO jira_agent_key_claims VALUES (?, ?)",
        (session_id, preflight_id),
    )
