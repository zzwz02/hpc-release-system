"""Release gate router (admission checks and CI check endpoints)."""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.modules.release_lifecycle.cicd import gate_service
from app.modules.release_lifecycle.cicd.ci_auth import require_ci_release_check
from app.modules.release_lifecycle.deps import get_db, require_capability, require_tab_access

router = APIRouter(tags=["release-gate"])


class VersionWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    maca_version: str = Field(min_length=1, max_length=100)
    release_id: str = Field(min_length=1, max_length=100)
    enabled: StrictBool = True
    note: str = Field(default="", max_length=1000)
    expected_revision: int = Field(default=-1, ge=-1)


class GateCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    build_type: str = Field(max_length=30)
    maca_version: str = Field(min_length=1, max_length=100)
    git_url: str = Field(min_length=1, max_length=1024)
    git_branch: str = Field(min_length=1, max_length=255)
    phase: Literal["preflight", "verify"] = "preflight"
    actual_commit: str = Field(default="", max_length=40, pattern=r"^(?:[a-fA-F0-9]{40})?$")
    baseline_commit: str = Field(default="", max_length=40)
    resolved_expected_commit: str = Field(default="", max_length=40)
    source_project: str = Field(default="", max_length=512)


class VersionDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_version: str = Field(min_length=1, max_length=100)
    expected_revision: int = Field(ge=0)


@router.get("/api/cicd/release-gate/versions")
def versions(
    user: dict = Depends(require_tab_access("cicd")),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return gate_service.list_versions_payload(conn)


@router.post("/api/cicd/release-gate/versions")
def save_version(
    body: VersionWrite,
    user: dict = Depends(require_capability("release.manage")),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return gate_service.save_version(conn, body, user)


@router.post("/api/cicd/release-gate/check", dependencies=[Depends(require_ci_release_check)])
@router.post("/api/release-gate/check", dependencies=[Depends(require_ci_release_check)])
def check(
    body: GateCheck,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return gate_service.check(conn, body)


@router.delete("/api/cicd/release-gate/versions/{version}")
def delete_version(
    version: str,
    body: VersionDelete,
    user: dict = Depends(require_capability("release.manage")),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return gate_service.delete_version(conn, version, body, user)
