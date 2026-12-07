"""Persistence for JIRA agent execution machines and conversation files."""

from __future__ import annotations

import sqlite3

from app.core.db.sqlite import new_id, row_to_dict
from app.core.timeutil import beijing_timestamp


def _one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return row_to_dict(row) if row else None


def _all(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [row_to_dict(row) for row in conn.execute(sql, params).fetchall()]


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
        INSERT INTO jira_agent_files (
            id, conversation_id, turn_id, direction, source, source_ref, name, size,
            sha256, local_path, remote_path, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            file_id,
            conversation_id,
            turn_id,
            direction,
            source,
            source_ref,
            name,
            size,
            sha256,
            local_path,
            remote_path,
            beijing_timestamp(),
        ),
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
            "SELECT remote_path FROM jira_agent_files WHERE conversation_id = ? AND "
            "remote_path != ''",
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


def update_artifact(
    conn: sqlite3.Connection,
    file_id: str,
    *,
    local_path: str,
    size: int,
    sha256: str,
) -> dict:
    conn.execute(
        """
        UPDATE jira_agent_files
        SET local_path = ?, size = ?, sha256 = ?
        WHERE id = ? AND source = 'artifact'
        """,
        (local_path, size, sha256, file_id),
    )
    return get_file(conn, file_id)  # type: ignore[return-value]


def list_machines(conn: sqlite3.Connection, agent_group: str | None = None) -> list[dict]:
    if agent_group is None:
        return _all(
            conn,
            "SELECT * FROM jira_agent_machines ORDER BY agent_group, ssh_target",
        )
    return _all(
        conn,
        "SELECT * FROM jira_agent_machines WHERE agent_group = ? ORDER BY ssh_target",
        (agent_group,),
    )


def get_machine(conn: sqlite3.Connection, machine_id: str) -> dict | None:
    return _one(conn, "SELECT * FROM jira_agent_machines WHERE id = ?", (machine_id,))


def create_machine(
    conn: sqlite3.Connection,
    *,
    agent_group: str,
    ssh_target: str,
    description: str,
    created_by: str,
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


def update_machine(
    conn: sqlite3.Connection,
    machine_id: str,
    *,
    ssh_target: str,
    description: str,
) -> bool:
    cur = conn.execute(
        """
        UPDATE jira_agent_machines
        SET ssh_target = ?, description = ?, updated_at = ?
        WHERE id = ?
        """,
        (ssh_target, description, beijing_timestamp(), machine_id),
    )
    return cur.rowcount == 1


def delete_machine(conn: sqlite3.Connection, machine_id: str) -> bool:
    cur = conn.execute("DELETE FROM jira_agent_machines WHERE id = ?", (machine_id,))
    return cur.rowcount == 1
