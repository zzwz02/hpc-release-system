"""Auth router — /api/login, /api/login/ldap, /api/logout, /api/me, /api/ldap/status.

Faithful port of server.py do_GET:327-335 and do_POST:540-555.
Response shapes match the old server byte-for-byte.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app import runtime_config
from app.deps import get_db, get_session_token
from app.integrations import ldap as ldap_integration
from app.services import auth_service

router = APIRouter(prefix="/api", tags=["auth"])


# ---------------------------------------------------------------------------
# GET /api/me
# ---------------------------------------------------------------------------

@router.get("/me")
def get_me(
    session_token: str | None = Depends(get_session_token),
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    """Return user info for the current session, or null if not logged in.

    Public endpoint — no auth required (mirrors server.py:327-329).
    Response: {"user": {username, role, display_name}} or {"user": null}
    """
    user = auth_service.whoami(conn, session_token)
    if user:
        # Match the old server's response shape: username, role, display_name only
        return JSONResponse({"user": {
            "username": user["username"],
            "role": user["role"],
            "display_name": user.get("display_name", ""),
        }})
    return JSONResponse({"user": None})


# ---------------------------------------------------------------------------
# GET /api/ldap/status
# ---------------------------------------------------------------------------

@router.get("/ldap/status")
def get_ldap_status() -> JSONResponse:
    """Return LDAP enabled flag and URI.

    Public endpoint — no auth required (mirrors server.py:331-334).
    Response: {"enabled": bool, "uri": str}
    """
    return JSONResponse(ldap_integration.ldap_status())


# ---------------------------------------------------------------------------
# POST /api/login
# ---------------------------------------------------------------------------

@router.post("/login")
async def post_login(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
    cookie_name: str = Depends(runtime_config.session_cookie_name),
) -> JSONResponse:
    """Local username/password login.

    Sets this deployment's session cookie on success.
    Raises PermissionError (→ 401) on bad credentials.

    Mirrors server.py:540-546:
        token = core.authenticate(...)
        if not token: raise PermissionError("Invalid username or password")
        send_json({"ok": True}, cookies=[f"hpc_session={token}; ..."])
    """
    body = await request.json()
    result = auth_service.login(
        conn,
        username=body.get("username", ""),
        password=body.get("password", ""),
    )
    if not result.get("ok"):
        raise PermissionError("Invalid username or password")
    token = result["token"]
    response = JSONResponse({"ok": True})
    response.set_cookie(
        cookie_name,
        token,
        httponly=True,
        samesite="strict",
        path="/",
    )
    return response


# ---------------------------------------------------------------------------
# POST /api/login/ldap
# ---------------------------------------------------------------------------

@router.post("/login/ldap")
async def post_login_ldap(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
    cookie_name: str = Depends(runtime_config.session_cookie_name),
) -> JSONResponse:
    """LDAP username/password login.

    Sets this deployment's session cookie on success.
    Raises PermissionError (→ 401) or RuntimeError (→ 400) on failure.

    Mirrors server.py:547-551:
        uname, display, groups = ldap_authenticate(...)
        token = core.ldap_login_or_create(...)
        send_json({"ok": True}, cookies=[...])
    """
    body = await request.json()
    uname, display, groups = ldap_integration.authenticate(
        body.get("username", ""),
        body.get("password", ""),
        ldap_config=ldap_integration.current_ldap_config(),
    )
    token = auth_service.login_ldap(conn, uname, display, groups)
    response = JSONResponse({"ok": True})
    response.set_cookie(
        cookie_name,
        token,
        httponly=True,
        samesite="strict",
        path="/",
    )
    return response


# ---------------------------------------------------------------------------
# POST /api/logout
# ---------------------------------------------------------------------------

@router.post("/logout")
async def post_logout(
    session_token: str | None = Depends(get_session_token),
    conn: sqlite3.Connection = Depends(get_db),
    cookie_name: str = Depends(runtime_config.session_cookie_name),
) -> JSONResponse:
    """Invalidate the current session.

    Clears only this deployment's cookie regardless of whether session existed.

    Mirrors server.py:553-555:
        core.logout_session(self.conn(), self.session_token())
        send_json({"ok": True}, cookies=["hpc_session=; ...; Max-Age=0"])
    """
    if session_token:
        auth_service.logout(conn, session_token)
    response = JSONResponse({"ok": True})
    response.set_cookie(
        cookie_name,
        "",
        httponly=True,
        samesite="strict",
        path="/",
        max_age=0,
    )
    return response
