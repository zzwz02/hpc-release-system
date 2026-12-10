"""Persistence for JIRA agent turns, queue scheduling, and turn notifications."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import new_id, row_to_dict
from app.core.timeutil import beijing_timestamp
from app.modules.jira_agent.conversations.repo import conversation_repo

ACTIVE_TURN_STATUSES = ("queued", "running")

_TURN_UPDATABLE = {
    "execution_snapshot_json",
    "machines_used_json",
    "status",
    "codex_turn_id",
    "result_json",
    "conclusion",
    "comment_status",
    "delivery_status",
    "delivery_errors_json",
    "post_comment",
    "model",
    "effort",
    "comment_id",
    "comment_body",
    "comment_error",
    "error",
    "started_at",
    "finished_at",
    "recovery_attempts",
    "retry_pending",
    "failure_kind",
    "resume_from",
}


def _one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return row_to_dict(row) if row else None


def _all(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [row_to_dict(row) for row in conn.execute(sql, params).fetchall()]


def create_turn(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    trigger: str,
    created_by: str,
    input_text: str,
    post_comment: bool = True,
    model: str = "",
    effort: str = "",
) -> dict:
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM jira_agent_turns WHERE conversation_id = ?",
        (conversation_id,),
    ).fetchone()[0]
    turn_id = new_id("jat")
    conn.execute(
        """
        INSERT INTO jira_agent_turns (
            id, conversation_id, seq, trigger, created_by, input_text,
            post_comment, created_at, model, effort
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            turn_id,
            conversation_id,
            seq,
            trigger,
            created_by,
            input_text,
            int(post_comment),
            beijing_timestamp(),
            model,
            effort,
        ),
    )
    conversation_repo.touch_conversation(conn, conversation_id)
    return get_turn(conn, turn_id)  # type: ignore[return-value]


def get_turn(conn: sqlite3.Connection, turn_id: str) -> dict | None:
    return _one(conn, "SELECT * FROM jira_agent_turns WHERE id = ?", (turn_id,))


def list_turns(conn: sqlite3.Connection, conversation_id: str) -> list[dict]:
    return _all(
        conn,
        "SELECT * FROM jira_agent_turns WHERE conversation_id = ? ORDER BY seq",
        (conversation_id,),
    )


def latest_turn(conn: sqlite3.Connection, conversation_id: str) -> dict | None:
    return _one(
        conn,
        "SELECT * FROM jira_agent_turns WHERE conversation_id = ? ORDER BY seq DESC LIMIT 1",
        (conversation_id,),
    )


def active_turn(conn: sqlite3.Connection, conversation_id: str) -> dict | None:
    return _one(
        conn,
        """
        SELECT * FROM jira_agent_turns
        WHERE conversation_id = ? AND status IN ('queued', 'running')
        """,
        (conversation_id,),
    )


def has_pending_comment_turn(conn: sqlite3.Connection, conversation_id: str) -> bool:
    return (
        conn.execute(
            """
            SELECT 1 FROM jira_agent_turns
            WHERE conversation_id = ? AND comment_status = 'pending'
            """,
            (conversation_id,),
        ).fetchone()
        is not None
    )


def append_turn_input(conn: sqlite3.Connection, turn_id: str, text: str) -> None:
    if not text:
        return
    conn.execute(
        """
        UPDATE jira_agent_turns
        SET input_text = CASE
            WHEN input_text = '' THEN ?
            ELSE input_text || char(10) || char(10) || ?
        END
        WHERE id = ?
        """,
        (text, text, turn_id),
    )


def claim_turn(conn: sqlite3.Connection, turn_id: str) -> bool:
    cur = conn.execute(
        """
        UPDATE jira_agent_turns
        SET status = 'running',
            started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END
        WHERE id = ? AND status = 'queued'
        """,
        (beijing_timestamp(), turn_id),
    )
    return cur.rowcount == 1


def cancel_queued_turn(conn: sqlite3.Connection, turn_id: str, error: str) -> bool:
    cur = conn.execute(
        """
        UPDATE jira_agent_turns
        SET status = 'cancelled', error = ?, finished_at = ?
        WHERE id = ? AND status = 'queued'
        """,
        (error, beijing_timestamp(), turn_id),
    )
    return cur.rowcount == 1


def update_turn(conn: sqlite3.Connection, turn_id: str, **fields: Any) -> None:
    unknown = set(fields) - _TURN_UPDATABLE
    if unknown:
        raise ValueError(f"unknown turn fields: {sorted(unknown)}")
    if not fields:
        return
    if fields.get("error"):
        turn = get_turn(conn, turn_id)
        if turn:
            conversation_repo.record_risk_warning(
                conn, turn["conversation_id"], turn_id, fields["error"]
            )
    assignments = ", ".join(f"{name} = ?" for name in fields)
    conn.execute(
        f"UPDATE jira_agent_turns SET {assignments} WHERE id = ?",
        (*fields.values(), turn_id),
    )


def queued_groups(conn: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT c.agent_group
            FROM jira_agent_turns t
            JOIN jira_agent_conversations c ON c.id = t.conversation_id
            WHERE t.status = 'queued'
            """
        ).fetchall()
    ]


def queued_turns(conn: sqlite3.Connection, agent_group: str) -> list[dict]:
    return _all(
        conn,
        """
        SELECT t.* FROM jira_agent_turns t
        JOIN jira_agent_conversations c ON c.id = t.conversation_id
        WHERE t.status = 'queued' AND c.agent_group = ?
        ORDER BY t.rowid
        """,
        (agent_group,),
    )


def queue_position(conn: sqlite3.Connection, turn_id: str) -> int:
    row = conn.execute(
        """
        SELECT
          (SELECT COUNT(*) FROM jira_agent_turns t2
             JOIN jira_agent_conversations c2 ON c2.id = t2.conversation_id
            WHERE c2.agent_group = c.agent_group AND t2.status = 'running')
          +
          (SELECT COUNT(*) FROM jira_agent_turns t3
             JOIN jira_agent_conversations c3 ON c3.id = t3.conversation_id
            WHERE c3.agent_group = c.agent_group AND t3.status = 'queued'
              AND t3.rowid < t.rowid)
        FROM jira_agent_turns t
        JOIN jira_agent_conversations c ON c.id = t.conversation_id
        WHERE t.id = ?
        """,
        (turn_id,),
    ).fetchone()
    return int(row[0]) if row else 0


def running_turns(conn: sqlite3.Connection) -> list[dict]:
    return _all(
        conn,
        "SELECT * FROM jira_agent_turns WHERE status = 'running' ORDER BY rowid",
    )


def requeue_turn(conn: sqlite3.Connection, turn_id: str) -> bool:
    cur = conn.execute(
        """
        UPDATE jira_agent_turns SET status = 'queued'
        WHERE id = ? AND status = 'running'
        """,
        (turn_id,),
    )
    return cur.rowcount == 1


def claim_delivery(conn: sqlite3.Connection, turn_id: str) -> bool:
    cursor = conn.execute(
        """
        UPDATE jira_agent_turns SET delivery_status = 'collecting'
        WHERE id = ? AND status = 'completed' AND delivery_status = 'incomplete'
        """,
        (turn_id,),
    )
    return cursor.rowcount == 1


def collecting_deliveries(conn: sqlite3.Connection) -> list[dict]:
    return _all(
        conn,
        "SELECT * FROM jira_agent_turns WHERE delivery_status = 'collecting'",
    )


def pending_comment_turns(conn: sqlite3.Connection) -> list[dict]:
    return _all(
        conn,
        """
        SELECT t.* FROM jira_agent_turns t
        LEFT JOIN jira_agent_comment_publications p ON p.turn_id = t.id
        WHERE t.status = 'completed' AND t.post_comment = 1
          AND (t.comment_status = 'pending' OR p.state IN ('sending', 'uncertain'))
          AND t.delivery_status IN ('', 'complete')
        ORDER BY t.rowid
        """,
    )


def mark_skill_updates_uncertain_on_restart(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE jira_skill_updates
        SET status = 'uncertain', error = '网站重启，请核对更新结果'
        WHERE status = 'updating'
        """
    )


def ensure_notification_activation(conn: sqlite3.Connection) -> str:
    conn.execute(
        "INSERT OR IGNORE INTO notification_receipts VALUES ('activation', ?)",
        (beijing_timestamp(),),
    )
    row = conn.execute(
        "SELECT sent_at FROM notification_receipts WHERE event_key = 'activation'"
    ).fetchone()
    return str(row[0])


def list_unnotified_completed_turns(conn: sqlite3.Connection, since: str) -> list[dict]:
    return _all(
        conn,
        """
        SELECT t.*, c.issue_key
        FROM jira_agent_turns t
        JOIN jira_agent_conversations c ON c.id = t.conversation_id
        WHERE c.source_kind = 'jira'
          AND t.status IN ('completed', 'failed', 'interrupted')
          AND t.finished_at >= ?
          AND t.delivery_status != 'collecting'
          AND NOT EXISTS (
              SELECT 1 FROM notification_receipts n WHERE n.event_key = 'jira:' || t.id
          )
        ORDER BY t.finished_at
        """,
        (since,),
    )


def latest_bound_turn(conn: sqlite3.Connection, conversation_id: str) -> dict | None:
    row = conn.execute(
        "SELECT codex_turn_id FROM jira_agent_turns WHERE conversation_id=? "
        "AND codex_turn_id!='' ORDER BY seq DESC LIMIT 1", (conversation_id,),
    ).fetchone()
    return dict(row) if row else None
