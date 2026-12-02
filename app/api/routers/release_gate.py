"""RM manages admission; a scoped CI credential can only perform checks."""
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.deps import get_db, require_capability, require_tab_access
from app.repositories import release_gate_repo, releases_repo
from app.services import release_gate_service
from app.services import api_token_service

router = APIRouter(prefix="/api/cicd/release-gate", tags=["release-gate"])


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


def require_ci(authorization: str = Header(default=""), conn=Depends(get_db)):
    return api_token_service.authenticate(conn, authorization, "release_check")


@router.get("/versions")
def versions(user=Depends(require_tab_access("cicd")), conn=Depends(get_db)):
    return {"versions": release_gate_repo.list_versions(conn),
            "releases": [{"id": r["id"], "name": r["name"], "released_locked": r["released_locked"]}
                         for r in releases_repo.list_release_rows(conn)]}


@router.post("/versions")
def save_version(body: VersionWrite, user=Depends(require_capability("release.manage")), conn=Depends(get_db)):
    return release_gate_service.save_version(conn, body, user)


@router.post("/check", dependencies=[Depends(require_ci)])
def check(body: GateCheck, conn=Depends(get_db)):
    return release_gate_service.check(conn, body)


@router.delete("/versions/{version}")
def delete_version(version: str, body: VersionDelete,
                   user=Depends(require_capability("release.manage")), conn=Depends(get_db)):
    return release_gate_service.delete_version(conn, version, body, user)
