"""Persistence for JIRA comment drafts, revisions, uploads, and publication intents."""

from __future__ import annotations

import json
import sqlite3

from app.core.db.sqlite import row_to_dict
from app.core.timeutil import beijing_timestamp
from app.modules.jira_agent.conversations.repo import turn_repo


def _one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return row_to_dict(row) if row else None


def comment_publication(conn: sqlite3.Connection, turn_id: str) -> dict | None:
    return _one(
        conn,
        "SELECT * FROM jira_agent_comment_publications WHERE turn_id = ?",
        (turn_id,),
    )


def prepare_comment(
    conn: sqlite3.Connection,
    turn_id: str,
    body: str,
    *,
    legacy: bool = False,
) -> dict:
    if not legacy:
        body += f" _记录编号：{turn_id}_"
    conn.execute(
        """
        INSERT OR IGNORE INTO jira_agent_comment_publications
            (turn_id, body, state, updated_at)
        VALUES (?, ?, ?, ?)
        """,
        (turn_id, body, "uncertain" if legacy else "ready", beijing_timestamp()),
    )
    publication = comment_publication(conn, turn_id)
    assert publication is not None
    turn_repo.update_turn(conn, turn_id, comment_body=publication["body"])
    return publication


def set_comment_publication(
    conn: sqlite3.Connection,
    turn_id: str,
    state: str,
    *,
    comment_id: str = "",
    error: str = "",
) -> None:
    conn.execute(
        """
        UPDATE jira_agent_comment_publications
        SET state = ?, comment_id = ?, error = ?, updated_at = ?
        WHERE turn_id = ?
        """,
        (state, comment_id, error, beijing_timestamp(), turn_id),
    )


def set_publication_manual(conn: sqlite3.Connection, turn_id: str) -> None:
    conn.execute(
        "UPDATE jira_agent_comment_publications SET manual = 1 WHERE turn_id = ?",
        (turn_id,),
    )


def claim_comment_sending(conn: sqlite3.Connection, turn_id: str) -> bool:
    cur = conn.execute(
        """
        UPDATE jira_agent_comment_publications
        SET state = 'sending', updated_at = ?
        WHERE turn_id = ? AND state IN ('ready', 'rejected')
        """,
        (beijing_timestamp(), turn_id),
    )
    return cur.rowcount == 1


def get_draft(conn: sqlite3.Connection, turn_id: str) -> dict | None:
    return _one(
        conn,
        "SELECT * FROM jira_agent_comment_drafts WHERE turn_id = ?",
        (turn_id,),
    )


def ensure_draft(conn: sqlite3.Connection, turn_id: str) -> None:
    turn = turn_repo.get_turn(conn, turn_id)
    assert turn is not None
    now = beijing_timestamp()
    inserted = conn.execute(
        """
        INSERT OR IGNORE INTO jira_agent_comment_drafts
            (turn_id, body, created_by, updated_at)
        VALUES (?, ?, ?, ?)
        """,
        (turn_id, turn["comment_body"], turn["created_by"], now),
    ).rowcount
    if inserted:
        conn.execute(
            """
            INSERT INTO jira_agent_comment_revisions
            VALUES (?, 0, 'generated', ?, '[]', ?, ?)
            """,
            (turn_id, turn["comment_body"], turn["created_by"], now),
        )


def record_revision(
    conn: sqlite3.Connection,
    turn_id: str,
    body: str,
    file_ids: list[str],
    editor: str,
    source: str,
) -> None:
    row = conn.execute(
        "SELECT revision FROM jira_agent_comment_drafts WHERE turn_id = ?",
        (turn_id,),
    ).fetchone()
    revision = int(row["revision"]) + 1
    now = beijing_timestamp()
    encoded = json.dumps(list(dict.fromkeys(file_ids)))
    conn.execute(
        """
        UPDATE jira_agent_comment_drafts
        SET body = ?, selected_files_json = ?, revision = ?, updated_at = ?
        WHERE turn_id = ?
        """,
        (body, encoded, revision, now, turn_id),
    )
    conn.execute(
        "INSERT INTO jira_agent_comment_revisions VALUES (?, ?, ?, ?, ?, ?, ?)",
        (turn_id, revision, source, body, encoded, editor, now),
    )


def list_revisions(
    conn: sqlite3.Connection, turn_id: str, before: int = 0, limit: int = 101
) -> list[dict]:
    return [
        row_to_dict(row)
        for row in conn.execute(
            """
            SELECT * FROM jira_agent_comment_revisions
            WHERE turn_id = ? AND (? = 0 OR revision < ?)
            ORDER BY revision DESC
            LIMIT ?
            """,
            (turn_id, before, before, limit),
        ).fetchall()
    ]


def comment_edited_by(conn: sqlite3.Connection, turn_id: str) -> str:
    sent = conn.execute(
        """
        SELECT body, editor FROM jira_agent_comment_revisions
        WHERE turn_id = ? AND source = 'sent'
        ORDER BY revision DESC LIMIT 1
        """,
        (turn_id,),
    ).fetchone()
    original = conn.execute(
        """
        SELECT body FROM jira_agent_comment_revisions
        WHERE turn_id = ? AND source = 'generated'
        ORDER BY revision LIMIT 1
        """,
        (turn_id,),
    ).fetchone()
    if sent and original and sent["body"].strip() != original["body"].strip():
        return str(sent["editor"])
    return ""


def list_uploads_public(conn: sqlite3.Connection, turn_id: str) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            """
            SELECT file_id, name, state, attachment_id, error
            FROM jira_agent_comment_uploads
            WHERE turn_id = ?
            """,
            (turn_id,),
        )
    ]


def list_uploads(conn: sqlite3.Connection, turn_id: str) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM jira_agent_comment_uploads WHERE turn_id = ?",
            (turn_id,),
        )
    ]


def list_upload_file_ids(conn: sqlite3.Connection, turn_id: str) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute(
            "SELECT file_id FROM jira_agent_comment_uploads WHERE turn_id = ?",
            (turn_id,),
        )
    }


def has_unposted_uploads(conn: sqlite3.Connection, turn_id: str) -> bool:
    return (
        conn.execute(
            """
            SELECT 1 FROM jira_agent_comment_uploads
            WHERE turn_id = ? AND state != 'posted'
            """,
            (turn_id,),
        ).fetchone()
        is not None
    )


def insert_upload(
    conn: sqlite3.Connection,
    turn_id: str,
    file_id: str,
    name: str,
    digest: str,
) -> None:
    conn.execute(
        """
        INSERT INTO jira_agent_comment_uploads (turn_id, file_id, name, sha256)
        VALUES (?, ?, ?, ?)
        """,
        (turn_id, file_id, name, digest),
    )


def update_upload_state(
    conn: sqlite3.Connection,
    turn_id: str,
    file_id: str,
    *,
    state: str,
    error: str = "",
    attachment_id: str | None = None,
) -> None:
    if attachment_id is not None:
        conn.execute(
            """
            UPDATE jira_agent_comment_uploads
            SET state = ?, attachment_id = ?, error = ?
            WHERE turn_id = ? AND file_id = ?
            """,
            (state, attachment_id, error, turn_id, file_id),
        )
    else:
        conn.execute(
            """
            UPDATE jira_agent_comment_uploads
            SET state = ?, error = ?
            WHERE turn_id = ? AND file_id = ?
            """,
            (state, error, turn_id, file_id),
        )
