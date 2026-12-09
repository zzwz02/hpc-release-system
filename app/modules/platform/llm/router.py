"""Platform shared LLM settings router (/api/platform/llm)."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.modules.platform.deps import get_db, require_capability
from app.modules.platform.llm import service

router = APIRouter(prefix="/api/platform/llm", tags=["llm"])
require_manage = require_capability("llm.manage", message="RM role required")


class LlmSettingsPayload(BaseModel):
    base_url: str = ""
    model: str = ""
    api_key: str | None = None
    clear_api_key: bool = False


@router.get("")
def get_llm_settings(
    _user: dict = Depends(require_manage),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.get_settings(conn)


@router.post("/save")
def save_llm_settings(
    body: LlmSettingsPayload,
    user: dict = Depends(require_manage),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.save_settings(
        conn,
        base_url=body.base_url,
        model=body.model,
        api_key=body.api_key,
        clear_api_key=body.clear_api_key,
        user=user["username"],
        role=user["role"],
    )


@router.post("/test")
def test_llm_settings(
    body: LlmSettingsPayload,
    _user: dict = Depends(require_manage),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.test_settings(
        conn,
        base_url=body.base_url,
        model=body.model,
        api_key=body.api_key,
        clear_api_key=body.clear_api_key,
    )
