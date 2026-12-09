"""Auth router — /api/login, /api/login/ldap, and /api/platform/auth/* endpoints."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.core import runtime_config
from app.core.config import settings
from app.core.security.http_guards import clear_session_cookie, set_session_cookie
from app.modules.platform.auth import service
from app.modules.platform.deps import get_db, get_session_token

router = APIRouter(prefix="/api", tags=["auth"])


@router.get("/platform/auth/me")
def get_me(
    session_token: str | None = Depends(get_session_token),
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    """Return user info for the current session, or null if not logged in."""
    user = service.whoami(conn, session_token)
    if user:
        return JSONResponse(
            {
                "user": {
                    "username": user["username"],
                    "role": user["role"],
                    "display_name": user.get("display_name", ""),
                },
                "gerrit": settings.gerrit_config(),
            }
        )
    return JSONResponse({"user": None})


@router.get("/platform/auth/ldap-status")
def get_ldap_status() -> JSONResponse:
    """Return LDAP enabled flag and URI."""
    return JSONResponse(service.ldap_status())


@router.post("/login")
async def post_login(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
    cookie_name: str = Depends(runtime_config.session_cookie_name),
) -> Response:
    """Local username/password login."""
    body = await request.json()
    result = service.login(
        conn,
        username=body.get("username", ""),
        password=body.get("password", ""),
    )
    if not result.get("ok"):
        raise PermissionError("Invalid username or password")
    response = JSONResponse({"ok": True})
    return set_session_cookie(response, cookie_name, result["token"])


@router.post("/login/ldap")
async def post_login_ldap(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
    cookie_name: str = Depends(runtime_config.session_cookie_name),
) -> Response:
    """LDAP username/password login."""
    body = await request.json()
    token = service.authenticate_ldap(
        conn,
        body.get("username", ""),
        body.get("password", ""),
    )
    response = JSONResponse({"ok": True})
    return set_session_cookie(response, cookie_name, token)


@router.post("/platform/auth/logout")
async def post_logout(
    session_token: str | None = Depends(get_session_token),
    conn: sqlite3.Connection = Depends(get_db),
    cookie_name: str = Depends(runtime_config.session_cookie_name),
) -> Response:
    """Invalidate the current session."""
    if session_token:
        service.logout(conn, session_token)
    response = JSONResponse({"ok": True})
    return clear_session_cookie(response, cookie_name)
