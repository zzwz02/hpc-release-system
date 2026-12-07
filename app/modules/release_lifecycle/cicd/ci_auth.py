"""Opt-in authentication helpers for CI endpoints; never added to require_login()."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Header

from app.modules.platform.public import authenticate_api_token
from app.modules.release_lifecycle.deps import get_db, get_session_token, require_login


def owner_lookup_identity(
    authorization: str = Header(default=""),
    session_token: str | None = Depends(get_session_token),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    if authorization:
        return dict(authenticate_api_token(conn, authorization, "owner_lookup"))
    return dict(require_login(session_token=session_token, conn=conn))


def require_ci_release_check(
    authorization: str = Header(default=""),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    return dict(authenticate_api_token(conn, authorization, "release_check"))
