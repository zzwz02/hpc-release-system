"""AI助手 → 周报 → 自动周报. Same view/run permissions as the Excel check."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.context import AppContext
from app.modules.ai_tools.weekly_report import auto_service as service
from app.modules.ai_tools.weekly_report.auto_jobs import AutoWeeklyReportRegistry
from app.modules.ai_tools.weekly_report.domain import auto_weekly_report as rules
from app.modules.ai_tools.weekly_report.router import require_run, require_view
from app.modules.platform.public import get_app_context, get_db

router = APIRouter(prefix="/api/weekly-report/auto", tags=["weekly-report"])


class GenerateBody(BaseModel):
    group: str = Field(max_length=100)
    report_date: str = Field(max_length=10)


class PersonalGenerateBody(GenerateBody):
    username: str = Field(min_length=1, max_length=255)
    revision: int = Field(default=0, ge=0)


class ScheduleBody(BaseModel):
    enabled: bool
    jira_group: str = Field(max_length=100)
    weekday: int = Field(ge=0, le=6)
    hour: int = Field(ge=0, le=23)
    minute: int = Field(ge=0, le=59)


class EditBody(BaseModel):
    markdown: str = Field(min_length=1, max_length=200000)
    notes: str = Field(max_length=200000)
    revision: int = Field(ge=1)


def _registry(ctx: AppContext) -> AutoWeeklyReportRegistry:
    reg = ctx.auto_weekly_report_jobs
    if not isinstance(reg, AutoWeeklyReportRegistry):
        raise RuntimeError("AutoWeeklyReportRegistry is not initialized in AppContext")
    return reg


@router.get("/defaults")
def defaults(
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.generation_defaults(conn, user)


@router.get("/schedule")
def get_schedule(
    _user: dict = Depends(require_run),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.get_schedule(conn)


@router.post("/schedule/save")
def save_schedule(
    body: ScheduleBody,
    user: dict = Depends(require_run),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.save_schedule(
        conn,
        enabled=body.enabled,
        jira_group=body.jira_group,
        weekday=body.weekday,
        hour=body.hour,
        minute=body.minute,
        user=user,
    )


@router.post("/generate")
def generate(
    body: GenerateBody,
    user: dict = Depends(require_run),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return _registry(ctx).start_job(
        rules.options(group=body.group, report_date=body.report_date),
        user,
        ctx.settings.db_path,
    )


@router.get("/jobs")
def running(
    _user: dict = Depends(require_run),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return {"jobs": _registry(ctx).running()}


@router.get("/jobs/{job_id}")
def status(
    job_id: str,
    _user: dict = Depends(require_run),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return _registry(ctx).get(job_id)


@router.post("/jobs/{job_id}/watch")
async def watch(
    job_id: str,
    request: Request,
    _user: dict = Depends(require_run),
    ctx: AppContext = Depends(get_app_context),
) -> StreamingResponse:
    registry = _registry(ctx)
    registry.get(job_id)

    async def events() -> Any:
        while not await request.is_disconnected():
            job = registry.get(job_id)
            yield json.dumps(job, ensure_ascii=False) + "\n"
            if job["status"] != "running":
                return
            await asyncio.sleep(1)

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/jobs/{job_id}/cancel")
def cancel(
    job_id: str,
    _user: dict = Depends(require_run),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return _registry(ctx).cancel(job_id)


@router.get("/checkpoints")
def list_checkpoints(
    _user: dict = Depends(require_run),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return {"checkpoints": _registry(ctx).list_checkpoints(conn)}


@router.post("/checkpoints/{report_date}/resume")
def resume_checkpoint(
    report_date: str,
    user: dict = Depends(require_run),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return _registry(ctx).resume_job(report_date, user, ctx.settings.db_path)


@router.delete("/checkpoints/{report_date}")
def clear_checkpoint(
    report_date: str,
    user: dict = Depends(require_run),
    conn: sqlite3.Connection = Depends(get_db),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return _registry(ctx).clear_checkpoint(conn, report_date, user)


@router.get("/reports")
def list_reports(
    _user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {"reports": service.list_reports(conn)}


@router.get("/reports/{report_id}")
def detail(
    report_id: str,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.get_report_or_404(conn, report_id, user=user)


@router.get("/reports/{report_id}/members/{username}")
def member_detail(
    report_id: str,
    username: str,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.get_member_report_or_404(conn, report_id, username, user=user)


@router.put("/reports/{report_id}/members/{username}")
def edit_member(
    report_id: str,
    username: str,
    body: EditBody,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.edit_member_report(
        conn,
        report_id,
        username,
        markdown=body.markdown,
        notes=body.notes,
        revision=body.revision,
        user=user,
    )


@router.get("/reports/{report_id}/members/{username}/export")
def export_member(
    report_id: str,
    username: str,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    report = service.get_member_report_or_404(conn, report_id, username, user=user)
    content = report["markdown"] + "\n---\n\n# 交付说明\n\n" + report["notes"]
    display = str(report.get("member_display_name") or report["member_username"])
    filename = f"个人周报_{report['report_date']}_{display}.md"
    return Response(
        content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.post("/reports/{report_id}/members/{username}/generate")
def generate_member(
    report_id: str,
    username: str,
    user: dict = Depends(require_view),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return _registry(ctx).start_personal_job(report_id, username, user, ctx.settings.db_path)


@router.post("/personal-generate")
def generate_personal(
    body: PersonalGenerateBody,
    user: dict = Depends(require_view),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    opts = rules.options(group=body.group, report_date=body.report_date)
    return _registry(ctx).start_personal_job(
        rules.week_info(body.report_date)["week_key"],
        body.username,
        user,
        ctx.settings.db_path,
        options=opts,
        revision=body.revision,
    )


@router.get("/personal-jobs/{job_id}")
def personal_job_status(
    job_id: str,
    user: dict = Depends(require_view),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return _registry(ctx).get_personal_job(job_id, user)


@router.post("/personal-jobs/{job_id}/watch")
async def watch_personal_job(
    job_id: str,
    request: Request,
    user: dict = Depends(require_view),
    ctx: AppContext = Depends(get_app_context),
) -> StreamingResponse:
    registry = _registry(ctx)
    registry.get_personal_job(job_id, user)

    async def events() -> Any:
        while not await request.is_disconnected():
            job = registry.get_personal_job(job_id, user)
            yield json.dumps(job, ensure_ascii=False) + "\n"
            if job["status"] != "running":
                return
            await asyncio.sleep(1)

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/personal-jobs/{job_id}/cancel")
def cancel_personal_job(
    job_id: str,
    user: dict = Depends(require_view),
    ctx: AppContext = Depends(get_app_context),
) -> dict:
    return _registry(ctx).cancel_personal_job(job_id, user)


@router.put("/reports/{report_id}")
def edit(
    report_id: str,
    body: EditBody,
    user: dict = Depends(require_run),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return service.edit_report(
        conn,
        report_id,
        markdown=body.markdown,
        notes=body.notes,
        revision=body.revision,
        user=user,
    )


@router.get("/reports/{report_id}/export")
def export(
    report_id: str,
    _user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    report = service.get_overall_or_404(conn, report_id)
    content = report["markdown"] + "\n---\n\n# 交付说明\n\n" + report["notes"]
    filename = f"周报_{report['report_date']}_简洁版.md"
    return Response(
        content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )
