"""Persistence for JIRA agent conversations and risk locks."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import dumps_json, loads_json, row_to_dict
from app.core.timeutil import beijing_timestamp
from app.modules.jira_agent.shared.domain.config import is_cybersecurity_risk_warning


def _one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return row_to_dict(row) if row else None


def _all(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [row_to_dict(row) for row in conn.execute(sql, params).fetchall()]


def create_conversation(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    issue_key: str,
    issue_summary: str,
    agent_group: str,
    owner: str,
    created_by: str,
    workspace: str,
    machine: str = "",
    model_provider: str = "",
    source_kind: str = "jira",
    execution_config: dict | None = None,
    execution_snapshot: dict | None = None,
    executor_binding: dict | None = None,
) -> dict:
    now = beijing_timestamp()
    conn.execute(
        """
        INSERT INTO jira_agent_conversations (
            id, issue_key, issue_summary, agent_group, owner, created_by,
            workspace, machine, created_at, updated_at, model_provider, source_kind
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            conversation_id,
            issue_key,
            issue_summary,
            agent_group,
            owner,
            created_by,
            workspace,
            machine,
            now,
            now,
            model_provider,
            source_kind,
        ),
    )
    if executor_binding is not None:
        conn.execute(
            "UPDATE jira_agent_conversations SET executor_binding_json = ? WHERE id = ?",
            (dumps_json(executor_binding), conversation_id),
        )
    if execution_config is not None:
        conn.execute(
            """
            UPDATE jira_agent_conversations
            SET execution_config_json = ?, execution_snapshot_json = ?
            WHERE id = ?
            """,
            (
                dumps_json(execution_config),
                dumps_json(execution_snapshot or {}),
                conversation_id,
            ),
        )
    return get_conversation(conn, conversation_id)  # type: ignore[return-value]


def bind_model_provider(conn: sqlite3.Connection, conversation_id: str, provider: str) -> None:
    """Resolve a legacy conversation once; never overwrite its established provider."""
    if not provider:
        raise ValueError("无法确定对话服务商")
    conn.execute(
        """
        UPDATE jira_agent_conversations
        SET model_provider = ?
        WHERE id = ? AND model_provider = ''
        """,
        (provider, conversation_id),
    )
    conversation = get_conversation(conn, conversation_id)
    if conversation is None or conversation["model_provider"] != provider:
        raise ValueError("对话服务商不一致，切换服务商请新建对话")


def get_conversation(conn: sqlite3.Connection, conversation_id: str) -> dict | None:
    return _one(
        conn,
        "SELECT * FROM jira_agent_conversations WHERE id = ?",
        (conversation_id,),
    )


def get_open_conversation(conn: sqlite3.Connection, issue_key: str) -> dict | None:
    return _one(
        conn,
        """
        SELECT * FROM jira_agent_conversations
        WHERE source_kind = 'jira' AND issue_key = ? AND status = 'open'
        """,
        (issue_key,),
    )


def open_conversations_by_issue(conn: sqlite3.Connection, issue_keys: list[str]) -> dict[str, dict]:
    if not issue_keys:
        return {}
    marks = ",".join("?" * len(issue_keys))
    rows = _all(
        conn,
        f"""
        SELECT * FROM jira_agent_conversations
        WHERE source_kind = 'jira' AND status = 'open' AND issue_key IN ({marks})
        """,
        tuple(issue_keys),
    )
    return {row["issue_key"]: row for row in rows}


def list_conversations(
    conn: sqlite3.Connection,
    *,
    username: str | None = None,
    issue_key: str | None = None,
    limit: int = 200,
) -> list[dict]:
    clauses: list[str] = ["source_kind = 'jira'"]
    params: list[Any] = []
    if username is not None:
        clauses.append("(owner = ? COLLATE NOCASE OR created_by = ? COLLATE NOCASE)")
        params += [username, username]
    if issue_key is not None:
        clauses.append("issue_key = ?")
        params.append(issue_key)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return _all(
        conn,
        f"""
        SELECT * FROM jira_agent_conversations {where}
        ORDER BY updated_at DESC, rowid DESC
        LIMIT ?
        """,
        (*params, limit),
    )


def handled_issues(conn: sqlite3.Connection) -> tuple[int, list[dict]]:
    total = conn.execute(
        "SELECT COUNT(DISTINCT issue_key) FROM jira_agent_conversations WHERE source_kind = 'jira'"
    ).fetchone()[0]
    rows = _all(
        conn,
        """
        SELECT issue_key, COUNT(*) AS conversation_count, MAX(updated_at) AS last_activity
        FROM jira_agent_conversations
        WHERE source_kind = 'jira'
        GROUP BY issue_key
        ORDER BY last_activity DESC, MAX(rowid) DESC
        """,
    )
    return int(total), rows


def has_owner_history(conn: sqlite3.Connection, issue_key: str, username: str) -> bool:
    return (
        conn.execute(
            """
            SELECT 1 FROM jira_agent_conversations
            WHERE source_kind = 'jira'
              AND issue_key = ?
              AND (owner = ? COLLATE NOCASE OR created_by = ? COLLATE NOCASE)
            LIMIT 1
            """,
            (issue_key, username, username),
        ).fetchone()
        is not None
    )


def handled_issue_keys(
    conn: sqlite3.Connection,
    agent_group: str,
    issue_keys: list[str],
) -> set[str]:
    result: set[str] = set()
    for start in range(0, len(issue_keys), 500):
        chunk = issue_keys[start : start + 500]
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"""
            SELECT DISTINCT issue_key FROM jira_agent_conversations
            WHERE source_kind = 'jira' AND agent_group = ? AND issue_key IN ({marks})
            """,
            (agent_group, *chunk),
        ).fetchall()
        result.update(row["issue_key"] for row in rows)
    return result


def touch_conversation(conn: sqlite3.Connection, conversation_id: str) -> None:
    conn.execute(
        "UPDATE jira_agent_conversations SET updated_at = ? WHERE id = ?",
        (beijing_timestamp(), conversation_id),
    )


def set_thread_id(conn: sqlite3.Connection, conversation_id: str, thread_id: str) -> None:
    conn.execute(
        "UPDATE jira_agent_conversations SET thread_id = ?, updated_at = ? WHERE id = ?",
        (thread_id, beijing_timestamp(), conversation_id),
    )


def close_conversation(conn: sqlite3.Connection, conversation_id: str, reason: str) -> bool:
    now = beijing_timestamp()
    cur = conn.execute(
        """
        UPDATE jira_agent_conversations
        SET status = 'closed', close_reason = ?, closed_at = ?, updated_at = ?
        WHERE id = ? AND status = 'open'
        """,
        (reason, now, now, conversation_id),
    )
    return cur.rowcount == 1


def mark_thread_archived(conn: sqlite3.Connection, conversation_id: str) -> None:
    conn.execute(
        "UPDATE jira_agent_conversations SET thread_archived = 1 WHERE id = ?",
        (conversation_id,),
    )


def set_machine_used(conn: sqlite3.Connection, conversation_id: str, machine: str) -> None:
    conn.execute(
        "UPDATE jira_agent_conversations SET machine_used = ? WHERE id = ?",
        (machine, conversation_id),
    )


_DELETABLE_CONVERSATION = (
    "id = ? AND NOT EXISTS ("
    "SELECT 1 FROM jira_agent_turns WHERE conversation_id = ? "
    "AND (status IN ('queued', 'running') OR delivery_status = 'collecting' "
    "OR comment_status = 'pending')"
    ")"
)


def can_delete_conversation(conn: sqlite3.Connection, conversation_id: str) -> bool:
    return (
        conn.execute(
            f"SELECT 1 FROM jira_agent_conversations WHERE {_DELETABLE_CONVERSATION}",
            (conversation_id, conversation_id),
        ).fetchone()
        is not None
    )


def delete_conversation(conn: sqlite3.Connection, conversation_id: str) -> bool:
    return (
        conn.execute(
            f"DELETE FROM jira_agent_conversations WHERE {_DELETABLE_CONVERSATION}",
            (conversation_id, conversation_id),
        ).rowcount
        == 1
    )


def issue_locked(conn: sqlite3.Connection, issue_key: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM jira_agent_issue_locks WHERE issue_key = ?",
            (issue_key,),
        ).fetchone()
        is not None
    )


def record_risk_warning(
    conn: sqlite3.Connection, conversation_id: str, turn_id: str, text: str
) -> None:
    if not is_cybersecurity_risk_warning(text):
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO jira_agent_issue_locks
            (issue_key, reason, conversation_id, turn_id, created_at)
        SELECT issue_key, 'cybersecurity_risk', id, ?, ?
        FROM jira_agent_conversations
        WHERE id = ? AND source_kind = 'jira'
        """,
        (turn_id, beijing_timestamp(), conversation_id),
    )


def backfill_issue_locks(conn: sqlite3.Connection) -> None:
    for row in conn.execute(
        "SELECT conversation_id, id, error FROM jira_agent_turns WHERE lower(error) LIKE '%cyber%'"
    ).fetchall():
        record_risk_warning(conn, row[0], row[1], row[2])
    for row in conn.execute(
        """
        SELECT conversation_id, turn_id, kind, payload_json
        FROM jira_agent_events
        WHERE kind IN ('error', 'warning', 'status')
          AND lower(payload_json) LIKE '%cyber%'
        """
    ).fetchall():
        payload = loads_json(row[3], {})
        if row[2] in ("error", "warning") or payload.get("status") == "warning":
            record_risk_warning(conn, row[0], row[1], payload.get("text", ""))
