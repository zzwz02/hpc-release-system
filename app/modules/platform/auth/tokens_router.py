"""Account token management uses browser login; CI validation uses bearer token."""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.core.api.errors import AuthzError
from app.core.security.http_guards import private_response, same_origin
from app.modules.platform.auth import token_service
from app.modules.platform.deps import get_db, require_login

router = APIRouter(tags=["account-api-tokens"])


def _private_cache_headers(response: Response) -> None:
    private_response(response)
    response.headers["Pragma"] = "no-cache"


def _require_same_origin(request: Request) -> None:
    if not same_origin(request):
        raise AuthzError("Cross-origin token management is not allowed")


class TokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)


class TokenCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["failure_report", "test_results", "release_gate_failure", "build_dedup", "coverage_event"]


@router.get("/api/platform/account/tokens", dependencies=[Depends(_private_cache_headers)])
def list_tokens(
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return token_service.list_tokens_for_user(conn, user)


@router.post(
    "/api/platform/account/tokens",
    dependencies=[Depends(_private_cache_headers), Depends(_require_same_origin)],
)
def create_token(
    body: TokenCreate,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {"token": token_service.create(conn, user, body.name)}


@router.post(
    "/api/platform/account/tokens/{token_id}/revoke",
    dependencies=[Depends(_private_cache_headers), Depends(_require_same_origin)],
)
def revoke_token(
    token_id: int,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {"token": token_service.revoke(conn, user, token_id)}


@router.delete(
    "/api/platform/account/tokens/{token_id}",
    dependencies=[Depends(_private_cache_headers), Depends(_require_same_origin)],
)
def delete_token(
    token_id: int,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    token_service.delete(conn, user, token_id)
    return {"ok": True}


@router.post("/api/ci/authenticate", dependencies=[Depends(_private_cache_headers)])
def authenticate(
    body: TokenCheck,
    authorization: str = Header(default=""),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {
        "identity": token_service.authenticate(conn, authorization, body.operation),
        "authorized": True,
        "operation": body.operation,
    }
