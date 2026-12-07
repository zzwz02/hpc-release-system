"""Platform auth repository — users, sessions, and api_tokens CRUD.

SQL only, no business rules.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import row_to_dict

# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


def get_user(conn: sqlite3.Connection, username: str) -> dict[str, Any] | None:
    """Return a user row or None."""
    row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return row_to_dict(row) if row else None


def get_password_hash(conn: sqlite3.Connection, username: str) -> str | None:
    """Return the stored password hash for *username*, or None if user missing."""
    row = conn.execute(
        "SELECT password_hash FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    return str(row["password_hash"]) if row else None


def list_users(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all users ordered by auth_source, role, username."""
    return [
        row_to_dict(row)
        for row in conn.execute(
            "SELECT username, role, auth_source, display_name "
            "FROM users ORDER BY auth_source, role, username"
        )
    ]


def insert_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password_hash: str,
    role: str,
    auth_source: str = "local",
    display_name: str = "",
) -> None:
    """Insert a new user (ignores conflict — use upsert_ldap_user for LDAP)."""
    conn.execute(
        "INSERT OR IGNORE INTO users(username, password_hash, role, auth_source, display_name) "
        "VALUES (?, ?, ?, ?, ?)",
        (username, password_hash, role, auth_source, display_name),
    )


def insert_default_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password_hash: str,
    role: str,
) -> None:
    """Insert a built-in user if absent (ON CONFLICT DO NOTHING)."""
    conn.execute(
        "INSERT INTO users(username, password_hash, role) VALUES (?, ?, ?) "
        "ON CONFLICT(username) DO NOTHING",
        (username, password_hash, role),
    )


def upsert_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password_hash: str,
    role: str,
) -> None:
    """Insert or overwrite password_hash and role for a local user."""
    conn.execute(
        "INSERT INTO users(username, password_hash, role) VALUES (?, ?, ?) "
        "ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash, "
        "role=excluded.role",
        (username, password_hash, role),
    )


def upsert_ldap_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    role: str,
    display_name: str,
) -> None:
    """Insert or update an LDAP user (first-login auto-create)."""
    conn.execute(
        "INSERT INTO users(username, password_hash, role, auth_source, display_name) "
        "VALUES (?, '', ?, 'ldap', ?) "
        "ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name",
        (username, role, display_name),
    )


def update_display_name(
    conn: sqlite3.Connection,
    username: str,
    *,
    display_name: str,
) -> None:
    """Update a user's display_name (e.g. refreshed from LDAP)."""
    conn.execute(
        "UPDATE users SET display_name = ? WHERE username = ?",
        (display_name, username),
    )


def update_user_role(
    conn: sqlite3.Connection,
    username: str,
    *,
    role: str,
) -> None:
    """Update a user's role."""
    conn.execute("UPDATE users SET role = ? WHERE username = ?", (role, username))


def update_password_hash(
    conn: sqlite3.Connection,
    username: str,
    *,
    password_hash: str,
) -> None:
    """Update a user's password hash."""
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE username = ?",
        (password_hash, username),
    )


def delete_user(conn: sqlite3.Connection, username: str) -> None:
    """Delete a user (cascades sessions via FK)."""
    conn.execute("DELETE FROM users WHERE username = ?", (username,))


def display_name_map(conn: sqlite3.Connection) -> dict[str, str]:
    """Return {username: display_name} for all users with a non-empty name."""
    return {
        row["username"]: str(row["display_name"] or "").strip()
        for row in conn.execute("SELECT username, display_name FROM users WHERE display_name != ''")
        if str(row["display_name"] or "").strip()
    }


def display_names_for(
    conn: sqlite3.Connection,
    usernames: list[str],
) -> dict[str, str]:
    """Return {username: display_name} for a list of usernames (batch load)."""
    if not usernames:
        return {}
    rows = conn.execute(
        "SELECT username, display_name FROM users WHERE username IN ({})".format(
            ",".join("?" * len(usernames))
        ),
        usernames,
    ).fetchall()
    return {r["username"]: r["display_name"] for r in rows}


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


def get_session(conn: sqlite3.Connection, token: str) -> dict[str, Any] | None:
    """Return the session joined with user info, or None if not found."""
    row = conn.execute(
        """
        SELECT sessions.token, sessions.username, sessions.created_at,
               users.role, users.display_name, users.auth_source
        FROM sessions
        JOIN users ON users.username = sessions.username
        WHERE sessions.token = ?
        """,
        (token,),
    ).fetchone()
    return row_to_dict(row) if row else None


def create_session(
    conn: sqlite3.Connection,
    *,
    token: str,
    username: str,
    created_at: str,
) -> None:
    """Insert a new session row."""
    conn.execute(
        "INSERT INTO sessions(token, username, created_at) VALUES (?, ?, ?)",
        (token, username, created_at),
    )


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    """Delete a session row (logout)."""
    conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def delete_all_sessions_for_user(conn: sqlite3.Connection, username: str) -> None:
    """Delete all sessions for a user (e.g. on user delete / role change)."""
    conn.execute("DELETE FROM sessions WHERE username = ?", (username,))


# ---------------------------------------------------------------------------
# Platform API Tokens
# ---------------------------------------------------------------------------

PUBLIC_COLUMNS = (
    "id, username, name, token_hint, created_at, last_used_at, last_operation, revoked_at"
)


def list_tokens(conn: sqlite3.Connection, username: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            f"SELECT {PUBLIC_COLUMNS} FROM api_tokens "
            "WHERE username = ? ORDER BY (revoked_at = '') DESC, id DESC LIMIT 50",
            (username,),
        )
    ]


def get_token(conn: sqlite3.Connection, token_id: int, username: str) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {PUBLIC_COLUMNS} FROM api_tokens WHERE id = ? AND username = ?",
        (token_id, username),
    ).fetchone()
    return dict(row) if row else None


def active_count(conn: sqlite3.Connection, username: str) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM api_tokens WHERE username = ? AND revoked_at = ''",
            (username,),
        ).fetchone()[0]
    )


def insert_token(
    conn: sqlite3.Connection,
    username: str,
    name: str,
    digest: str,
    hint: str,
    now: str,
) -> int:
    cur = conn.execute(
        "INSERT INTO api_tokens(username, name, token_hash, token_hint, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (username, name, digest, hint, now),
    )
    return int(cur.lastrowid or 0)


def revoke_token(conn: sqlite3.Connection, token_id: int, username: str, now: str) -> None:
    conn.execute(
        "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND username = ? AND revoked_at = ''",
        (now, token_id, username),
    )


def delete_revoked_token(conn: sqlite3.Connection, token_id: int, username: str) -> None:
    conn.execute(
        "DELETE FROM api_tokens WHERE id = ? AND username = ? AND revoked_at <> ''",
        (token_id, username),
    )


def authenticate_token(conn: sqlite3.Connection, digest: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT t.id AS token_id, u.username, u.role "
        "FROM api_tokens t "
        "JOIN users u ON u.username = t.username "
        "WHERE t.token_hash = ? AND t.revoked_at = ''",
        (digest,),
    ).fetchone()
    return dict(row) if row else None


def touch_token(conn: sqlite3.Connection, token_id: int, now: str, operation: str) -> None:
    conn.execute(
        "UPDATE api_tokens SET last_used_at = ?, last_operation = ? WHERE id = ?",
        (now, operation, token_id),
    )


# Compatibility aliases matching old api_tokens_repo.py names
insert = insert_token
revoke = revoke_token
delete_revoked = delete_revoked_token
authenticate = authenticate_token
touch = touch_token
