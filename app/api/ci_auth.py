"""Opt-in authentication for CI endpoints; never added to require_login()."""
from fastapi import Depends, Header

from app.deps import get_db, get_session_token, require_login
from app.services import api_token_service


def owner_lookup_identity(authorization: str = Header(default=""), session_token: str | None = Depends(get_session_token),
                          conn=Depends(get_db)):
    if authorization:
        return api_token_service.authenticate(conn, authorization, "owner_lookup")
    return require_login(session_token=session_token, conn=conn)
