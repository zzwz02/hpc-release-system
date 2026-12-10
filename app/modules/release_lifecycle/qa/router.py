"""QA router — App verdicts, report failures, workbooks, and AI log analysis."""

from __future__ import annotations

import json
import sqlite3
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.core.api.errors import ApiError, NotFoundError
from app.core.config import settings
from app.core.context import AppContext
from app.modules.release_lifecycle.deps import (
    get_app_context,
    get_db,
    require_capability,
    require_tab_access,
)
from app.modules.release_lifecycle.qa import (
    commands_service,
    community_artifacts_service,
    report_service,
    results_service,
    verdict_service,
)

router = APIRouter(tags=["qa"])
require_qa_tab_access = require_tab_access("qa", message="无权访问 QA 页签")

require_qa_analysis_status = require_capability(
    "qa.edit",
    message="只有 QA 或 RM 可查看 AI 分析进度",
)
require_qa_status_edit = require_capability(
    "qa.edit",
    message="只有 QA 或 RM 可标注 QA 状态",
)
require_build_lock_edit = require_capability(
    "qa.build_lock", message="只有 QA 或 RM 可锁定或解锁构建"
)
require_qa_results_upload = require_capability("qa.edit", message="只有 QA 或 RM 可上传测试结果")
require_qa_analysis = require_capability(
    "qa.edit",
    message="只有 QA 或 RM 可使用 AI 分析 log",
)


@router.get("/api/qa/analyze-log/status")
def api_qa_analyze_log_status(
    job_id: str = Query(default=""),
    _user: dict = Depends(require_qa_analysis_status),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    """Poll an async LLM analysis job."""
    if not job_id:
        raise ValueError("job_id is required")
    job = verdict_service.get_qa_analysis_status(job_id, registry=ctx.qa_jobs)
    if not job:
        raise NotFoundError("AI 分析任务不存在或已过期")
    return job


@router.get("/api/qa/log/download")
def api_qa_log_download(
    release_id: str = Query(default=""),
    _user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    """Stream a QA log file for download."""
    if not release_id:
        raise ValueError("release_id is required")
    try:
        content, filename = verdict_service.get_qa_log_download(conn, release_id)
    except (NotFoundError, RuntimeError) as exc:
        raise NotFoundError(str(exc)) from exc
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/api/qa/release-report")
def api_qa_reports(
    release_id: str = Query(default=""),
    compare_release_id: str = Query(default=""),
    _user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Return QA release report and test-command tables."""
    return verdict_service.get_qa_reports(conn, release_id, compare_release_id)


@router.get("/api/qa/test-commands")
def version_test_commands(
    response: Response,
    release_id: str = Query(),
    hpc_version: str = Query(default="latest"),
    _user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return commands_service.query(conn, release_id=release_id, hpc_version=hpc_version)


@router.get("/api/qa/test-commands/export")
def export_version_test_commands(
    release_id: str = Query(),
    hpc_version: str = Query(default="latest"),
    template: bool = Query(default=False),
    _user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    content, filename = commands_service.export_csv(
        conn, release_id=release_id, hpc_version=hpc_version, template=template
    )
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/api/qa/community-artifacts")
def api_qa_community_artifacts(
    body: dict,
    _user: dict = Depends(require_qa_tab_access),
) -> dict:
    """Return developer-community artifact JSON filenames and contents."""
    return community_artifacts_service.fetch_community_artifacts(
        body.get("sdkversion", ""),
        category=body.get("category", "ai4s"),
    )


@router.post("/api/qa/status-batch")
def api_qa_status_batch(
    body: dict,
    user: dict = Depends(require_qa_status_edit),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """Apply QA status annotations in batch."""
    return verdict_service.set_qa_status_batch(
        conn,
        body["release_id"],
        body.get("items") or [],
        user=user["username"],
        role=user["role"],
    )


class BuildLockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    release_id: str = Field(min_length=1)
    app_id: str = Field(min_length=1)
    locked: StrictBool
    expected_revision: int = Field(strict=True, ge=0)


@router.post("/api/qa/build-lock")
def set_build_lock(
    body: BuildLockRequest,
    user: dict = Depends(require_build_lock_edit),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return verdict_service.set_build_lock(
        conn,
        body.release_id,
        body.app_id,
        locked=body.locked,
        expected_revision=body.expected_revision,
        user=user["username"],
        role=user["role"],
    )


class BuildLockBatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    app_id: str = Field(min_length=1)
    expected_revision: int = Field(strict=True, ge=0)


class BuildLockBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    release_id: str = Field(min_length=1)
    locked: StrictBool
    items: list[BuildLockBatchItem] = Field(min_length=1)


@router.post("/api/qa/build-lock-batch")
def set_build_locks_batch(
    body: BuildLockBatchRequest,
    user: dict = Depends(require_build_lock_edit),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return verdict_service.set_build_locks_batch(
        conn,
        body.release_id,
        locked=body.locked,
        items=[item.model_dump() for item in body.items],
        user=user["username"],
        role=user["role"],
    )


@router.get("/api/qa/report")
def qa_report(
    response: Response,
    release_id: str = Query(default=""),
    user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return report_service.get_report(conn, user=user, release_id=release_id)


@router.get("/api/qa/failure-summary")
def qa_failure_summary(
    response: Response,
    release_id: str = Query(),
    _user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return results_service.failure_summary(conn, release_id)


@router.get("/api/qa/delivery-images")
def qa_delivery_images(
    response: Response,
    release_id: str = Query(),
    _user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return verdict_service.delivery_images_view(conn, release_id)


@router.get("/api/qa/analyze-log/current")
def api_qa_analyze_log_current(
    release_id: str = Query(default=""),
    _user: dict = Depends(require_qa_analysis_status),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    """Let a reopened QA page pick up an analysis still running for the release."""
    if not release_id:
        raise ValueError("release_id is required")
    return {"job": verdict_service.get_running_qa_analysis(release_id, registry=ctx.qa_jobs)}


@router.post("/api/qa/analyze-log/cancel")
def api_qa_analyze_log_cancel(
    body: dict,
    _user: dict = Depends(require_qa_analysis),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    job_id = body.get("job_id", "")
    if not job_id:
        raise ValueError("job_id is required")
    job = verdict_service.cancel_qa_analysis(job_id, registry=ctx.qa_jobs)
    if job is None:
        raise NotFoundError("AI 分析任务不存在或已过期")
    return job


@router.get("/api/qa/ai-suggestions")
def api_qa_ai_suggestions(
    release_id: str = Query(default=""),
    _user: dict = Depends(require_qa_analysis_status),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """The release's last AI analysis still waiting for review; null when none."""
    if not release_id:
        raise ValueError("release_id is required")
    return {"suggestions": verdict_service.get_ai_suggestions(conn, release_id)}


@router.post("/api/qa/ai-suggestions/discard")
def api_qa_ai_suggestions_discard(
    body: dict,
    user: dict = Depends(require_qa_analysis),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    release_id = body.get("release_id", "")
    if not release_id:
        raise ValueError("release_id is required")
    return verdict_service.discard_ai_suggestions(
        conn, release_id, user=user["username"], role=user["role"]
    )


@router.post("/api/qa/analyze-log")
def api_qa_analyze_log(
    body: dict,
    user: dict = Depends(require_qa_analysis),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    """Run LLM analysis on the uploaded QA log synchronously."""
    return verdict_service.analyze_qa_log_sync(
        conn, body["release_id"], user=user["username"], registry=ctx.qa_jobs
    )


@router.post("/api/qa/analyze-log/start")
def api_qa_analyze_log_start(
    body: dict,
    user: dict = Depends(require_qa_analysis),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    """Start an async LLM analysis job and return the initial job snapshot."""
    release_id = body.get("release_id", "")
    if not release_id:
        raise ValueError("release_id is required")
    return verdict_service.start_qa_analysis_job(
        release_id,
        user=user["username"],
        role=user["role"],
        db_path=settings.db_path,
        registry=ctx.qa_jobs,
    )


@router.post("/api/qa/test-results/upload")
def upload_test_results(
    body: dict,
    user: dict = Depends(require_qa_results_upload),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return results_service.upload(
        conn,
        filename=body.get("filename", ""),
        content_b64=body.get("content_base64", ""),
        user=user["username"],
        role=user["role"],
        release_id=body.get("release_id", ""),
        revision=body.get("revision"),
    )


def result_filters(
    release_id: str = Query(),
    search: str = Query(default=""),
    table_filter: str = Query(default="", alias="filter"),
    column_filters: str = Query(default="{}"),
    sort_by: str = Query(default=""),
    sort_direction: Literal["asc", "desc"] = Query(default="asc"),
) -> dict:
    try:
        columns = json.loads(column_filters)
    except ValueError as exc:
        raise ApiError(400, "列筛选须为 JSON 对象") from exc
    if not isinstance(columns, dict):
        raise ApiError(400, "列筛选须为 JSON 对象")
    return {
        "release_id": release_id,
        "search": search,
        "table_filter": table_filter,
        "column_filters": columns,
        "sort_by": sort_by,
        "sort_direction": sort_direction,
    }


@router.get("/api/qa/test-results")
def test_results(
    response: Response,
    filters: dict = Depends(result_filters),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    all_rows: bool = Query(default=False),
    user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return results_service.query(
        conn,
        **filters,
        offset=0 if all_rows else offset,
        limit=None if all_rows else limit,
    )


@router.get("/api/qa/test-results/export")
def export_test_results(
    filters: dict = Depends(result_filters),
    user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    return Response(
        results_service.export_csv(conn, **filters),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="qa_test_results.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/qa/test-results/{report_id}/download")
def download_test_results(
    report_id: int,
    user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    content, filename = results_service.download(conn, report_id)
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename),
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/qa/test-results/{report_id}/environment")
def preview_test_environment(
    report_id: int,
    response: Response,
    name: str = Query(min_length=1),
    user: dict = Depends(require_qa_tab_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return results_service.environment_preview(conn, report_id, name)
