"""Artifacts router — release artifact generation and download."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request, Response

from app.core.api.errors import DomainValidationError, NotFoundError
from app.modules.release_lifecycle.artifacts import service as artifact_service
from app.modules.release_lifecycle.deps import get_db, require_capability, require_tab_access

router = APIRouter(tags=["artifacts"])
require_artifacts_tab_access = require_tab_access(
    "artifacts",
    message="无权访问发布文档",
)
require_artifact_generation = require_capability(
    "artifact.generate",
    message="只有 RM、Owner 可刷新发布文档",
)
require_test_scope_export = require_capability(
    "artifact.export.test_scope",
    message="RM role required",
)
require_manager_review = require_capability(
    "artifact.generate.manager_review",
    message="RM role required",
)


def get_artifact(
    kind: str,
    release_id: str = "",
    user: dict = Depends(require_artifacts_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    """Download one artifact as plain text (or CSV)."""
    try:
        row = artifact_service.get_artifact(conn, release_id, kind, role=user["role"])
    except KeyError as exc:
        raise NotFoundError("artifact not found") from exc

    name: str = row["name"]
    content: str = row["content"]
    generated_at: str = row["generated_at"]

    if name.lower().endswith(".csv"):
        media_type = "text/csv; charset=utf-8-sig"
        body = "\ufeff".encode() + content.encode()
    else:
        media_type = "text/plain; charset=utf-8"
        body = content.encode()

    headers = {
        "Content-Disposition": f'attachment; filename="{name}"',
        "X-Artifact-Name": name,
        "X-Artifact-Generated-At": generated_at,
    }
    return Response(content=body, media_type=media_type, headers=headers)


def get_test_scope_csv(
    release_id: str = "",
    _user: dict = Depends(require_test_scope_export),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    """Download the test-scope CSV for a release."""
    if not release_id:
        raise ValueError("release_id is required")
    csv_text, filename = artifact_service.get_test_scope_csv(conn, release_id)
    body = "\ufeff".encode() + csv_text.encode()
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return Response(content=body, media_type="text/csv; charset=utf-8-sig", headers=headers)


router.add_api_route("/api/artifacts/test-scope.csv", get_test_scope_csv, methods=["GET"])
router.add_api_route("/api/artifacts/{kind}", get_artifact, methods=["GET"])


async def post_generate_artifacts(
    request: Request,
    user: dict = Depends(require_artifact_generation),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Regenerate draft artifacts for a release."""
    body = await request.json()
    if body.get("final"):
        raise DomainValidationError("Final artifacts 只能通过最终 lock 生成")
    artifacts = artifact_service.generate_artifacts(
        conn,
        body["release_id"],
        user=user["username"],
        role=user["role"],
    )
    return {"artifacts": list(artifacts)}


router.add_api_route("/api/artifacts/generate", post_generate_artifacts, methods=["POST"])


async def post_manager_review(
    request: Request,
    user: dict = Depends(require_manager_review),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Generate the manager-review CSV and persist it."""
    body = await request.json()
    content = artifact_service.generate_manager_review(
        conn,
        body["release_id"],
        body.get("fields") or None,
        user=user["username"],
        role=user["role"],
    )
    return {"artifact": "manager_review", "bytes": len(content.encode())}


router.add_api_route("/api/artifacts/manager-review", post_manager_review, methods=["POST"])
