"""FastAPI dependency providers.

Key dependencies:
  - get_db: yields one ManagedConnection per request, closes in finally (no pooling)
  - require_login: extracts session from cookie, raises 401 if missing
  - require_roles(...): role gate, raises 403 if role not in allowed set
"""
from __future__ import annotations

import sqlite3
from collections.abc import Generator

from fastapi import Depends, Request

from app import runtime_config
from app.api.errors import AuthzError
from app.config import settings
from app.db.assistant_connection import connect_assistant
from app.db.connection import connect
from app.domain.permissions import roles_for_capability, roles_for_tab
from app.repositories import sessions_repo


def get_db() -> Generator[sqlite3.Connection, None, None]:
    """Yield one SQLite connection per request; always close in finally.

    No connection pooling — one connection per request as in the original
    server.py.  The connection is closed even if the request handler raises.

    check_same_thread=False is required because FastAPI's async event loop
    may resolve Depends() in a different OS thread from where the endpoint
    coroutine runs.  SQLite itself is thread-safe in WAL mode; we ensure
    correctness by never sharing a connection across concurrent requests.
    """
    conn = connect(settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def get_assistant_db() -> Generator[sqlite3.Connection, None, None]:
    """Yield one connection to the independent CICD assistant conversation DB."""
    conn = connect_assistant(settings.assistant_database_url)
    try:
        yield conn
    finally:
        conn.close()


def get_session_token(
    request: Request,
    cookie_name: str = Depends(runtime_config.session_cookie_name),
) -> str | None:
    """Read only this deployment's cookie; never fall back to another name."""
    return request.cookies.get(cookie_name)


def require_login(
    session_token: str | None = Depends(get_session_token),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Return the session user dict or raise 401.

    Mirrors server.py current_user(required=True): reads cookie →
    sessions_repo.get_session → raises PermissionError (→ 401) if no match.
    """
    if session_token:
        user = sessions_repo.get_session(conn, session_token)
        if user:
            return user
    raise PermissionError("Login required")


def require_roles(*roles: str, message: str | None = None):
    """Return a dependency that raises 403 if the user's role is not in *roles*.

    *message*: optional custom AuthzError message to match the old server's
    verbatim text (e.g. "RM role required").  Defaults to a generic English
    string when not specified.

    Usage:
        Depends(require_roles("RM", message="RM role required"))
        Depends(require_roles("RM", "Admin"))
    """
    _msg = message or f"Role required: {', '.join(roles)}"

    def _check(user: dict = Depends(require_login)) -> dict:
        if user.get("role") not in roles:
            raise AuthzError(_msg)
        return user
    return _check


def require_tab_access(view: str, *, message: str | None = None):
    """Return a role dependency backed by the shared top-level tab matrix."""
    return require_roles(
        *roles_for_tab(view),
        message=message or f"No access to tab: {view}",
    )


def require_capability(capability: str, *, message: str | None = None):
    """Return a role dependency backed by the shared capability matrix."""
    return require_roles(
        *roles_for_capability(capability),
        message=message or f"Missing capability: {capability}",
    )
