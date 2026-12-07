"""Repository helpers for executor connections, model defaults, and machine pool."""

from __future__ import annotations

import sqlite3

from app.core.db.sqlite import dumps_json, row_to_dict
from app.core.timeutil import beijing_timestamp


def model_defaults(conn: sqlite3.Connection, group: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM jira_agent_model_defaults WHERE agent_group = ?",
        (group,),
    ).fetchone()
    return row_to_dict(row) if row else None


def save_model_defaults(
    conn: sqlite3.Connection,
    group: str,
    values: dict,
    revision: int,
    actor: str,
) -> bool:
    params = (
        values["executor_backend"],
        values["model_provider"],
        values["model"],
        values["effort"],
        values.get("connection_id", ""),
        actor,
        beijing_timestamp(),
    )
    if revision == 0:
        cursor = conn.execute(
            """
            INSERT INTO jira_agent_model_defaults (
                agent_group, executor_backend, model_provider, model, effort,
                connection_id, updated_by, updated_at, revision
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(agent_group) DO NOTHING
            """,
            (group, *params),
        )
    else:
        cursor = conn.execute(
            """
            UPDATE jira_agent_model_defaults
            SET executor_backend = ?, model_provider = ?, model = ?, effort = ?,
                connection_id = ?, updated_by = ?, updated_at = ?, revision = revision + 1
            WHERE agent_group = ? AND revision = ?
            """,
            (*params, group, revision),
        )
    return cursor.rowcount == 1


def connections(conn: sqlite3.Connection, group: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM jira_agent_connections WHERE agent_group = ? ORDER BY rowid",
            (group,),
        )
    ]


def save_connection(
    conn: sqlite3.Connection,
    group: str,
    key: str,
    values: dict,
    revision: int,
    actor: str,
) -> bool:
    params = (
        values["name"],
        values["endpoint"],
        dumps_json(values["config"]),
        values["token_ciphertext"],
        actor,
        beijing_timestamp(),
    )
    if revision == 0:
        cursor = conn.execute(
            """
            INSERT INTO jira_agent_connections (
                name, endpoint, config_json, token_ciphertext, updated_by,
                updated_at, revision, agent_group, id
            )
            VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT DO NOTHING
            """,
            (*params, group, key),
        )
    else:
        cursor = conn.execute(
            """
            UPDATE jira_agent_connections
            SET name = ?, endpoint = ?, config_json = ?, token_ciphertext = ?,
                updated_by = ?, updated_at = ?, revision = revision + 1
            WHERE agent_group = ? AND id = ? AND revision = ?
            """,
            (*params, group, key, revision),
        )
    return cursor.rowcount == 1


def list_machines(conn: sqlite3.Connection, agent_group: str | None = None) -> list[dict]:
    if agent_group is None:
        return [
            row_to_dict(row)
            for row in conn.execute(
                "SELECT * FROM jira_agent_machines ORDER BY agent_group, ssh_target"
            ).fetchall()
        ]
    return [
        row_to_dict(row)
        for row in conn.execute(
            "SELECT * FROM jira_agent_machines WHERE agent_group = ? ORDER BY ssh_target",
            (agent_group,),
        ).fetchall()
    ]
