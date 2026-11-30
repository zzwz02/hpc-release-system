"""Persistence for JIRA agent conversations, turns, timeline events and files.

Module-level functions fn(conn, ...); callers wrap writes in transaction().
The queued rows of jira_agent_turns are the persistent FIFO queue (rowid order).
"""
from __future__ import annotations

import sqlite3
from typing import Any

from app.repositories.base import dumps_json, loads_json, new_id, row_to_dict
from app.timeutil import beijing_timestamp

ACTIVE_TURN_STATUSES = ("queued", "running")

_TURN_UPDATABLE = {
    "execution_snapshot_json", "machines_used_json",
    "status",
    "codex_turn_id",
    "result_json",
    "conclusion",
    "comment_status",
    "delivery_status",
    "delivery_errors_json",
    "post_comment", "model", "effort",
    "comment_id",
    "comment_body",
    "comment_error",
    "error",
    "started_at",
    "finished_at",
    "recovery_attempts",
    "retry_pending",
    "failure_kind", "resume_from",
}


def _one(conn: sqlite3.Connection, sql: str, params: tuple) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return row_to_dict(row) if row else None


def _all(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [row_to_dict(row) for row in conn.execute(sql, params).fetchall()]


# ─────────────────────────────────────────────────────────────
# Conversations
# ─────────────────────────────────────────────────────────────

def model_defaults(conn, group: str) -> dict | None:
    return _one(conn, 'SELECT * FROM jira_agent_model_defaults WHERE agent_group=?', (group,))


def save_model_defaults(conn, group: str, values: dict, revision: int, actor: str) -> bool:
    params = (values['executor_backend'], values['model_provider'], values['model'], values['effort'],
              values.get('connection_id', ''), actor, beijing_timestamp())
    if revision == 0:
        cursor = conn.execute('''INSERT INTO jira_agent_model_defaults
            (agent_group, executor_backend, model_provider, model, effort, connection_id, updated_by, updated_at, revision)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1) ON CONFLICT(agent_group) DO NOTHING''', (group, *params))
    else:
        cursor = conn.execute('''UPDATE jira_agent_model_defaults SET executor_backend=?, model_provider=?,
            model=?, effort=?, connection_id=?, updated_by=?, updated_at=?, revision=revision+1
            WHERE agent_group=? AND revision=?''', (*params, group, revision))
    return cursor.rowcount == 1


def connections(conn, group: str) -> list[dict]:
    return [dict(row) for row in conn.execute(
        'SELECT * FROM jira_agent_connections WHERE agent_group=? ORDER BY rowid', (group,))]


def save_connection(conn, group: str, key: str, values: dict, revision: int, actor: str) -> bool:
    params = (values['name'], values['endpoint'], dumps_json(values['config']), values['token_ciphertext'],
              actor, beijing_timestamp())
    if revision == 0:
        cursor = conn.execute('''INSERT INTO jira_agent_connections
            (name, endpoint, config_json, token_ciphertext, updated_by, updated_at, revision, agent_group, id)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) ON CONFLICT DO NOTHING''', (*params, group, key))
    else:
        cursor = conn.execute('''UPDATE jira_agent_connections SET name=?, endpoint=?, config_json=?,
            token_ciphertext=?, updated_by=?, updated_at=?, revision=revision+1
            WHERE agent_group=? AND id=? AND revision=?''', (*params, group, key, revision))
    return cursor.rowcount == 1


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
        INSERT INTO jira_agent_conversations
            (id, issue_key, issue_summary, agent_group, owner, created_by,
             workspace, machine, created_at, updated_at, model_provider, source_kind)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (conversation_id, issue_key, issue_summary, agent_group, owner,
         created_by, workspace, machine, now, now, model_provider, source_kind),
    )
    if executor_binding is not None:
        conn.execute("UPDATE jira_agent_conversations SET executor_binding_json=? WHERE id=?",
                     (dumps_json(executor_binding), conversation_id))
    if execution_config is not None:
        conn.execute("UPDATE jira_agent_conversations SET execution_config_json=?, execution_snapshot_json=? WHERE id=?",
                     (dumps_json(execution_config), dumps_json(execution_snapshot or {}), conversation_id))
    return get_conversation(conn, conversation_id)  # type: ignore[return-value]


def bind_model_provider(conn: sqlite3.Connection, conversation_id: str, provider: str) -> None:
    """Resolve a legacy conversation once; never overwrite its established provider."""
    if not provider:
        raise ValueError("无法确定对话服务商")
    conn.execute(
        "UPDATE jira_agent_conversations SET model_provider = ? WHERE id = ? AND model_provider = ''",
        (provider, conversation_id),
    )
    conversation = get_conversation(conn, conversation_id)
    if conversation is None or conversation["model_provider"] != provider:
        raise ValueError("对话服务商不一致，切换服务商请新建对话")


def get_conversation(conn: sqlite3.Connection, conversation_id: str) -> dict | None:
    return _one(conn, "SELECT * FROM jira_agent_conversations WHERE id = ?", (conversation_id,))


def get_open_conversation(conn: sqlite3.Connection, issue_key: str) -> dict | None:
    return _one(
        conn,
        "SELECT * FROM jira_agent_conversations WHERE source_kind = 'jira' AND issue_key = ? AND status = 'open'",
        (issue_key,),
    )


def open_conversations_by_issue(conn: sqlite3.Connection, issue_keys: list[str]) -> dict[str, dict]:
    if not issue_keys:
        return {}
    marks = ",".join("?" * len(issue_keys))
    rows = _all(
        conn,
        f"SELECT * FROM jira_agent_conversations WHERE source_kind = 'jira' AND status = 'open' AND issue_key IN ({marks})",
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
    """All issues ever handed to the agent, most recent activity first."""
    total = conn.execute(
        "SELECT COUNT(DISTINCT issue_key) FROM jira_agent_conversations WHERE source_kind = 'jira'"
    ).fetchone()[0]
    rows = _all(
        conn,
        """
        SELECT issue_key, COUNT(*) AS conversation_count, MAX(updated_at) AS last_activity
        FROM jira_agent_conversations WHERE source_kind = 'jira'
        GROUP BY issue_key
        ORDER BY last_activity DESC, MAX(rowid) DESC
        """,
    )
    return int(total), rows


def has_owner_history(conn: sqlite3.Connection, issue_key: str, username: str) -> bool:
    return conn.execute(
        """SELECT 1 FROM jira_agent_conversations
           WHERE source_kind = 'jira' AND issue_key = ? AND (owner = ? COLLATE NOCASE OR created_by = ? COLLATE NOCASE)
           LIMIT 1""",
        (issue_key, username, username),
    ).fetchone() is not None


def handled_issue_keys(
    conn: sqlite3.Connection,
    agent_group: str,
    issue_keys: list[str],
) -> set[str]:
    """Return selected keys that have conversation history for this agent group."""
    result: set[str] = set()
    for start in range(0, len(issue_keys), 500):
        chunk = issue_keys[start:start + 500]
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"""SELECT DISTINCT issue_key FROM jira_agent_conversations
                WHERE source_kind = 'jira' AND agent_group = ? AND issue_key IN ({marks})""",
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


# ─────────────────────────────────────────────────────────────
# Turns
# ─────────────────────────────────────────────────────────────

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
        INSERT INTO jira_agent_turns
            (id, conversation_id, seq, trigger, created_by, input_text, post_comment, created_at, model, effort)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            turn_id, conversation_id, seq, trigger, created_by, input_text,
            int(post_comment), beijing_timestamp(), model, effort,
        ),
    )
    touch_conversation(conn, conversation_id)
    return get_turn(conn, turn_id)  # type: ignore[return-value]


def get_turn(conn: sqlite3.Connection, turn_id: str) -> dict | None:
    return _one(conn, "SELECT * FROM jira_agent_turns WHERE id = ?", (turn_id,))


def comment_publication(conn: sqlite3.Connection, turn_id: str) -> dict | None:
    return _one(conn, "SELECT * FROM jira_agent_comment_publications WHERE turn_id = ?", (turn_id,))


def prepare_comment(conn: sqlite3.Connection, turn_id: str, body: str, *, legacy: bool = False) -> dict:
    """Freeze the outgoing body before I/O, including its stable business-turn id."""
    if not legacy:
        body += f" _记录编号：{turn_id}_"
    conn.execute(
        "INSERT OR IGNORE INTO jira_agent_comment_publications (turn_id, body, state, updated_at) VALUES (?, ?, ?, ?)",
        (turn_id, body, "uncertain" if legacy else "ready", beijing_timestamp()),
    )
    publication = comment_publication(conn, turn_id)
    update_turn(conn, turn_id, comment_body=publication["body"])
    return publication


def set_comment_publication(conn: sqlite3.Connection, turn_id: str, state: str,
                            *, comment_id: str = "", error: str = "") -> None:
    conn.execute(
        "UPDATE jira_agent_comment_publications SET state = ?, comment_id = ?, error = ?, updated_at = ? WHERE turn_id = ?",
        (state, comment_id, error, beijing_timestamp(), turn_id),
    )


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


def append_turn_input(conn: sqlite3.Connection, turn_id: str, text: str) -> None:
    if not text:
        return
    conn.execute(
        """
        UPDATE jira_agent_turns
        SET input_text = CASE WHEN input_text = '' THEN ?
                              ELSE input_text || char(10) || char(10) || ? END
        WHERE id = ?
        """,
        (text, text, turn_id),
    )


def claim_turn(conn: sqlite3.Connection, turn_id: str) -> bool:
    cur = conn.execute(
        """
        UPDATE jira_agent_turns SET status = 'running', started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END
        WHERE id = ? AND status = 'queued'
        """,
        (beijing_timestamp(), turn_id),
    )
    return cur.rowcount == 1


def cancel_queued_turn(conn: sqlite3.Connection, turn_id: str, error: str) -> bool:
    cur = conn.execute(
        """
        UPDATE jira_agent_turns SET status = 'cancelled', error = ?, finished_at = ?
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
            record_risk_warning(conn, turn["conversation_id"], turn_id, fields["error"])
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
            FROM jira_agent_turns t JOIN jira_agent_conversations c ON c.id = t.conversation_id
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
    """Turns ahead of a queued turn in its group: running ones plus earlier queued."""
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
        FROM jira_agent_turns t JOIN jira_agent_conversations c ON c.id = t.conversation_id
        WHERE t.id = ?
        """,
        (turn_id,),
    ).fetchone()
    return int(row[0]) if row else 0


def set_machine_used(conn: sqlite3.Connection, conversation_id: str, machine: str) -> None:
    """Record the machine the agent works on, as soon as one of its commands shows it."""
    conn.execute(
        "UPDATE jira_agent_conversations SET machine_used = ? WHERE id = ?",
        (machine, conversation_id),
    )


def running_turns(conn: sqlite3.Connection) -> list[dict]:
    """Startup recovery: turns a previous process left running on the app-server."""
    return _all(conn, "SELECT * FROM jira_agent_turns WHERE status = 'running' ORDER BY rowid")


def requeue_turn(conn: sqlite3.Connection, turn_id: str) -> bool:
    """Put a turn that never reached the app-server back at its queue position."""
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
        """UPDATE jira_agent_turns SET delivery_status = 'collecting'
           WHERE id = ? AND status = 'completed' AND delivery_status = 'incomplete'""",
        (turn_id,),
    )
    return cursor.rowcount == 1


def collecting_deliveries(conn: sqlite3.Connection) -> list[dict]:
    return _all(conn, "SELECT * FROM jira_agent_turns WHERE delivery_status = 'collecting'")


def update_artifact(conn: sqlite3.Connection, file_id: str, *, local_path: str, size: int, sha256: str) -> dict:
    conn.execute(
        "UPDATE jira_agent_files SET local_path = ?, size = ?, sha256 = ? WHERE id = ? AND source = 'artifact'",
        (local_path, size, sha256, file_id),
    )
    return _one(conn, "SELECT * FROM jira_agent_files WHERE id = ?", (file_id,))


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


# ─────────────────────────────────────────────────────────────
# Timeline events
# ─────────────────────────────────────────────────────────────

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
        record_risk_warning(conn, conversation_id, turn_id, payload.get("text", ""))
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
            UPDATE jira_agent_events SET kind = ?, payload_json = ?, rev = ?, updated_at = ?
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
            INSERT INTO jira_agent_events
                (id, conversation_id, turn_id, seq, rev, item_id, kind, payload_json,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (event_id, conversation_id, turn_id, seq, rev, item_id, kind,
             dumps_json(payload), now, now),
        )
    touch_conversation(conn, conversation_id)
    return _event_view(_one(conn, "SELECT * FROM jira_agent_events WHERE id = ?", (event_id,)))  # type: ignore[arg-type]


def event_by_item_id(conn: sqlite3.Connection, conversation_id: str, item_id: str) -> dict | None:
    row = _one(conn, "SELECT * FROM jira_agent_events WHERE conversation_id = ? AND item_id = ?",
               (conversation_id, item_id))
    return _event_view(row) if row else None


def list_events(conn: sqlite3.Connection, conversation_id: str, *, after_rev: int = 0) -> list[dict]:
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


# ─────────────────────────────────────────────────────────────
# Files
# ─────────────────────────────────────────────────────────────

def add_file(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    turn_id: str,
    direction: str,
    source: str,
    name: str,
    size: int,
    sha256: str = "",
    source_ref: str = "",
    local_path: str = "",
    remote_path: str = "",
) -> dict:
    file_id = new_id("jaf")
    conn.execute(
        """
        INSERT INTO jira_agent_files
            (id, conversation_id, turn_id, direction, source, source_ref, name, size,
             sha256, local_path, remote_path, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (file_id, conversation_id, turn_id, direction, source, source_ref, name, size,
         sha256, local_path, remote_path, beijing_timestamp()),
    )
    return get_file(conn, file_id)  # type: ignore[return-value]


def get_file(conn: sqlite3.Connection, file_id: str) -> dict | None:
    return _one(conn, "SELECT * FROM jira_agent_files WHERE id = ?", (file_id,))


def list_files(conn: sqlite3.Connection, conversation_id: str) -> list[dict]:
    return _all(
        conn,
        "SELECT * FROM jira_agent_files WHERE conversation_id = ? ORDER BY rowid",
        (conversation_id,),
    )


def jira_attachment_paths(conn: sqlite3.Connection, conversation_id: str) -> dict[str, str]:
    """Already-synced JIRA attachments: attachment id → workspace-relative path."""
    return {
        row["source_ref"]: row["remote_path"]
        for row in _all(
            conn,
            """
            SELECT source_ref, remote_path FROM jira_agent_files
            WHERE conversation_id = ? AND source = 'jira' AND remote_path != ''
            """,
            (conversation_id,),
        )
    }


def remote_paths(conn: sqlite3.Connection, conversation_id: str) -> set[str]:
    return {
        row["remote_path"]
        for row in _all(
            conn,
            "SELECT remote_path FROM jira_agent_files WHERE conversation_id = ? AND remote_path != ''",
            (conversation_id,),
        )
    }


def pending_uploads(conn: sqlite3.Connection, conversation_id: str) -> list[dict]:
    return _all(
        conn,
        """
        SELECT * FROM jira_agent_files
        WHERE conversation_id = ? AND source = 'upload' AND remote_path = ''
        ORDER BY rowid
        """,
        (conversation_id,),
    )


def set_file_remote_path(conn: sqlite3.Connection, file_id: str, remote_path: str) -> None:
    conn.execute(
        "UPDATE jira_agent_files SET remote_path = ? WHERE id = ?",
        (remote_path, file_id),
    )


# ─────────────────────────────────────────────────────────────
# Execution machines
# ─────────────────────────────────────────────────────────────

def list_machines(conn: sqlite3.Connection, agent_group: str | None = None) -> list[dict]:
    if agent_group is None:
        return _all(conn, "SELECT * FROM jira_agent_machines ORDER BY agent_group, ssh_target")
    return _all(
        conn,
        "SELECT * FROM jira_agent_machines WHERE agent_group = ? ORDER BY ssh_target",
        (agent_group,),
    )


def get_machine(conn: sqlite3.Connection, machine_id: str) -> dict | None:
    return _one(conn, "SELECT * FROM jira_agent_machines WHERE id = ?", (machine_id,))


def create_machine(
    conn: sqlite3.Connection, *, agent_group: str, ssh_target: str, description: str, created_by: str,
) -> dict:
    machine_id = new_id("jam")
    now = beijing_timestamp()
    conn.execute(
        """
        INSERT INTO jira_agent_machines
            (id, agent_group, ssh_target, description, created_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (machine_id, agent_group, ssh_target, description, created_by, now, now),
    )
    return get_machine(conn, machine_id)  # type: ignore[return-value]


def update_machine(conn: sqlite3.Connection, machine_id: str, *, ssh_target: str, description: str) -> bool:
    cur = conn.execute(
        "UPDATE jira_agent_machines SET ssh_target = ?, description = ?, updated_at = ? WHERE id = ?",
        (ssh_target, description, beijing_timestamp(), machine_id),
    )
    return cur.rowcount == 1


def delete_machine(conn: sqlite3.Connection, machine_id: str) -> bool:
    cur = conn.execute("DELETE FROM jira_agent_machines WHERE id = ?", (machine_id,))
    return cur.rowcount == 1


_DELETABLE_CONVERSATION = """id=?
    AND NOT EXISTS (SELECT 1 FROM jira_agent_turns WHERE conversation_id=?
        AND (status IN ('queued', 'running') OR delivery_status='collecting' OR comment_status='pending'))"""


def can_delete_conversation(conn: sqlite3.Connection, conversation_id: str) -> bool:
    return conn.execute(
        f"SELECT 1 FROM jira_agent_conversations WHERE {_DELETABLE_CONVERSATION}",
        (conversation_id, conversation_id),
    ).fetchone() is not None


def delete_conversation(conn: sqlite3.Connection, conversation_id: str) -> bool:
    """Delete a conversation only after all execution and delivery work has stopped."""
    return conn.execute(
        f"DELETE FROM jira_agent_conversations WHERE {_DELETABLE_CONVERSATION}",
        (conversation_id, conversation_id),
    ).rowcount == 1


def issue_locked(conn: sqlite3.Connection, issue_key: str) -> bool:
    return conn.execute("SELECT 1 FROM jira_agent_issue_locks WHERE issue_key = ?", (issue_key,)).fetchone() is not None


def record_risk_warning(conn, conversation_id: str, turn_id: str, text: str) -> None:
    from app.domain.jira_agent import is_cybersecurity_risk_warning
    if not is_cybersecurity_risk_warning(text):
        return
    conn.execute("""INSERT OR IGNORE INTO jira_agent_issue_locks
        (issue_key, reason, conversation_id, turn_id, created_at)
        SELECT issue_key, 'cybersecurity_risk', id, ?, ? FROM jira_agent_conversations
        WHERE id = ? AND source_kind = 'jira'""", (turn_id, beijing_timestamp(), conversation_id))


def backfill_issue_locks(conn) -> None:
    # Preserve warnings from before this feature was deployed, even after later success.
    for row in conn.execute("""SELECT conversation_id, id, error FROM jira_agent_turns
                              WHERE lower(error) LIKE '%cyber%'""").fetchall():
        record_risk_warning(conn, row[0], row[1], row[2])
    for row in conn.execute("""SELECT conversation_id, turn_id, kind, payload_json FROM jira_agent_events
                              WHERE kind IN ('error', 'warning', 'status')
                              AND lower(payload_json) LIKE '%cyber%'""").fetchall():
        payload = loads_json(row[3], {})
        if row[2] in ('error', 'warning') or payload.get('status') == 'warning':
            record_risk_warning(conn, row[0], row[1], payload.get('text', ''))
