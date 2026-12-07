"""Core FastAPI dependency factories and AppContext accessors."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator, Iterable
from typing import cast

from fastapi import Depends, Request

from app.core import runtime_config
from app.core.api.errors import AuthzError
from app.core.config import Settings
from app.core.config import settings as default_settings
from app.core.context import AppContext


def get_app_context(request: Request) -> AppContext:
    """Return the AppContext attached to ``app.state.context``."""
    ctx = getattr(request.app.state, "context", None)
    if ctx is None:
        return AppContext(settings=default_settings)
    return cast(AppContext, ctx)


def get_settings(request: Request) -> Settings:
    return get_app_context(request).settings


def get_session_token(
    request: Request,
    cookie_name: str = Depends(runtime_config.session_cookie_name),
) -> str | None:
    """Read only this deployment's cookie; never fall back to another name."""
    return request.cookies.get(cookie_name)


def make_db_dep(
    connector: Callable[[], sqlite3.Connection],
) -> Callable[[], Generator[sqlite3.Connection, None, None]]:
    """Create a per-request SQLite dependency that always closes in finally."""

    def _get_db() -> Generator[sqlite3.Connection, None, None]:
        conn = connector()
        try:
            yield conn
        finally:
            conn.close()

    return _get_db


def make_require_login(
    session_loader: Callable[[sqlite3.Connection, str], dict | None],
    db_dep: Callable[..., Generator[sqlite3.Connection, None, None]],
    token_dep: Callable[..., str | None] = get_session_token,
) -> Callable[..., dict]:
    """Create a ``require_login`` dependency backed by *session_loader*."""

    def _require_login(
        session_token: str | None = Depends(token_dep),
        conn: sqlite3.Connection = Depends(db_dep),
    ) -> dict:
        if session_token:
            user = session_loader(conn, session_token)
            if user:
                return user
        raise PermissionError("Login required")

    return _require_login


def make_require_roles(
    login_dep: Callable[..., dict],
) -> Callable[..., Callable[..., dict]]:
    """Create a ``require_roles(*roles, message=...)`` dependency factory."""

    def _require_roles(*roles: str, message: str | None = None) -> Callable[..., dict]:
        _msg = message or f"Role required: {', '.join(roles)}"

        def _check(user: dict = Depends(login_dep)) -> dict:
            if user.get("role") not in roles:
                raise AuthzError(_msg)
            return user

        return _check

    return _require_roles


def make_require_tab_access(
    roles_for_tab_fn: Callable[[str], Iterable[str]],
    require_roles_fn: Callable[..., Callable[..., dict]],
) -> Callable[..., Callable[..., dict]]:
    def _require_tab_access(view: str, *, message: str | None = None) -> Callable[..., dict]:
        return require_roles_fn(
            *roles_for_tab_fn(view),
            message=message or f"No access to tab: {view}",
        )

    return _require_tab_access


def make_require_capability(
    roles_for_capability_fn: Callable[[str], Iterable[str]],
    require_roles_fn: Callable[..., Callable[..., dict]],
) -> Callable[..., Callable[..., dict]]:
    def _require_capability(capability: str, *, message: str | None = None) -> Callable[..., dict]:
        return require_roles_fn(
            *roles_for_capability_fn(capability),
            message=message or f"Missing capability: {capability}",
        )

    return _require_capability
