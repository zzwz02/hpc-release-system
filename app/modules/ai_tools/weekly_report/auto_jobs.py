"""Background automatic reports. Completed reports persist; jobs are owned by AppContext."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import secrets
import sqlite3
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

from app.core.api.errors import ApiError, DomainValidationError
from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_now, beijing_timestamp, elapsed_seconds
from app.integrations import jira, llm
from app.modules.ai_tools.weekly_report import auto_repo as repo
from app.modules.ai_tools.weekly_report import auto_service as service
from app.modules.ai_tools.weekly_report.domain import auto_weekly_report as rules
from app.modules.ai_tools.weekly_report.domain import personal_weekly_report as personal_rules
from app.modules.platform.public import log_audit

logger = logging.getLogger(__name__)

JOB_TTL_SECONDS = 3600
MAX_RUNNING_JOBS = 2
MAX_PERSONAL_RUNNING_JOBS = 4
SCHEDULE_POLL_SECONDS = 30
SCHEDULER_USER = {"username": "scheduler", "role": "RM"}


def _format_ts(now: dt.datetime | None = None) -> str:
    return (now or beijing_now()).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


class AutoWeeklyReportRegistry:
    """Thread-safe registry for automatic weekly report generation jobs."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}
        self.personal_jobs: dict[str, dict[str, Any]] = {}
        self._scheduler_task: asyncio.Task[None] | None = None

    async def start_component(self) -> None:
        if self._scheduler_task is None or self._scheduler_task.done():
            self._scheduler_task = asyncio.create_task(self._schedule_loop())

    async def start(
        self, opts: dict | None = None, user: dict | None = None, db_path: Any = None
    ) -> Any:
        # BackgroundComponent compatibility: when called with no args from AppContext.start().
        if opts is None:
            await self.start_component()
            return None
        assert user is not None
        return self.start_job(opts, user, db_path)

    async def stop(self) -> None:
        task = self._scheduler_task
        self._scheduler_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        with self.lock:
            for job in self.jobs.values():
                if job["status"] == "running":
                    job["cancel"].cancel()
            for job in self.personal_jobs.values():
                if job["status"] == "running":
                    job["cancel"].cancel()
            self.jobs.clear()
            self.personal_jobs.clear()

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "running": len(self.running()),
            "scheduler_running": self._scheduler_task is not None
            and not self._scheduler_task.done(),
        }

    async def _schedule_loop(self) -> None:
        while True:
            await asyncio.sleep(SCHEDULE_POLL_SECONDS)
            try:
                await asyncio.to_thread(self.schedule_tick)
            except Exception:
                logger.exception("Auto weekly report schedule tick failed")

    def has_running_for_date(self, report_date: str) -> bool:
        with self.lock:
            return any(
                j["status"] == "running" and j["options"]["report_date"] == report_date
                for j in self.jobs.values()
            )

    def schedule_tick(
        self, *, now: dt.datetime | None = None, db_path: Any = None
    ) -> dict[str, Any] | None:
        target_db = settings.db_path if db_path is None else db_path
        conn = open_main_db(target_db)
        try:
            current = (now or beijing_now()).replace(microsecond=0)
            schedule = service.get_schedule(conn, now=current)
            active = rules.active_scheduled_slot(
                current,
                int(schedule["weekday"]),
                int(schedule["hour"]),
                int(schedule["minute"]),
            )
            active_run = self.has_running_for_date(active[1]) if active is not None else False
            due = rules.due_scheduled_run(schedule, now=current, active_run=active_run)
            if due is None:
                return None
            triggered_at = _format_ts(current)
            cp = repo.get_checkpoint(conn, due["report_date"])
            can_resume = bool(
                cp is not None
                and cp.get("jira_group") == due["group"]
                and cp.get("since") == due["since"]
                and cp.get("until") == due["until"]
                and cp.get("status") != "cancelled"
                and (cp.get("state") or {}).get("evidence_ready")
            )
            try:
                if can_resume:
                    return self.resume_job(
                        due["report_date"],
                        SCHEDULER_USER,
                        target_db,
                        scheduled=True,
                        triggered_at=triggered_at,
                    )
                return self.start_job(
                    due,
                    SCHEDULER_USER,
                    target_db,
                    scheduled=True,
                    triggered_at=triggered_at,
                )
            except ApiError as exc:
                with transaction(conn, immediate=True):
                    repo.record_schedule_trigger(
                        conn,
                        report_date=due["report_date"],
                        triggered_at=triggered_at,
                        job_id="",
                        status="skipped",
                        error=rules.mask(str(exc)),
                    )
                return None
            except (DomainValidationError, ValueError) as exc:
                with transaction(conn, immediate=True):
                    repo.record_schedule_trigger(
                        conn,
                        report_date=due["report_date"],
                        triggered_at=triggered_at,
                        job_id="",
                        status="failed",
                        error=rules.mask(str(exc)),
                    )
                return None
        finally:
            conn.close()

    def _require_integrations(self) -> None:
        try:
            jira._require_config()
            llm.require_config()
        except RuntimeError as exc:
            raise DomainValidationError(str(exc)) from exc

    def _launch_job(
        self,
        opts: dict[str, Any],
        user: dict[str, Any],
        db_path: Any,
        *,
        checkpoint: dict[str, Any] | None = None,
        scheduled: bool = False,
        before_start: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        resumed = checkpoint is not None
        prior_elapsed = int(checkpoint.get("elapsed_seconds") or 0) if checkpoint else 0
        initial_llm = checkpoint.get("llm") if checkpoint else None
        job: dict[str, Any] = {
            "id": secrets.token_urlsafe(12),
            "status": "running",
            "message": "恢复上次进度，检查模型服务连接" if resumed else "任务已提交",
            "error": "",
            "options": opts,
            "user": user["username"],
            "started_at": time.time(),
            "finished_at": 0,
            "prior_elapsed_seconds": prior_elapsed,
            "resumed": resumed,
            "scheduled": scheduled,
            "has_checkpoint": resumed,
            "checkpoint_state": checkpoint.get("state") if checkpoint else None,
            "report_id": "",
            "cancel": llm.CancelToken(),
            "meter": llm.LlmMeter(initial=initial_llm),
        }
        self.jobs[job["id"]] = job
        if before_start is not None:
            try:
                before_start(job["id"])
            except BaseException:
                self.jobs.pop(job["id"], None)
                raise
        view = self.view(job)
        threading.Thread(target=self.run, args=(job, user, db_path), daemon=True).start()
        return view

    def _ensure_can_launch(self, report_date: str) -> None:
        self.cleanup()
        running = [j for j in self.jobs.values() if j["status"] == "running"]
        if any(j["options"]["report_date"] == report_date for j in running):
            raise ApiError(409, "本周的自动周报正在生成，请等待或先中止")
        if len(running) >= MAX_RUNNING_JOBS:
            raise ApiError(409, "自动周报生成任务已满，请稍后重试")

    @staticmethod
    def _schedule_trigger_hook(
        conn: sqlite3.Connection, report_date: str, triggered_at: str | None
    ) -> Callable[[str], None]:
        def before_start(job_id: str) -> None:
            with transaction(conn, immediate=True):
                repo.record_schedule_trigger(
                    conn,
                    report_date=report_date,
                    triggered_at=triggered_at or beijing_timestamp(),
                    job_id=job_id,
                    status="running",
                    error="",
                )

        return before_start

    def start_job(
        self,
        opts: dict,
        user: dict,
        db_path: Any,
        *,
        scheduled: bool = False,
        triggered_at: str | None = None,
    ) -> dict[str, Any]:
        self._require_integrations()
        with self.lock:
            self._ensure_can_launch(opts["report_date"])
            conn = open_main_db(db_path)
            try:
                with transaction(conn, immediate=True):
                    repo.delete_checkpoint(conn, opts["report_date"])
                hook = (
                    self._schedule_trigger_hook(conn, opts["report_date"], triggered_at)
                    if scheduled
                    else None
                )
                return self._launch_job(
                    opts,
                    user,
                    db_path,
                    scheduled=scheduled,
                    before_start=hook,
                )
            finally:
                conn.close()

    def resume_job(
        self,
        report_date: str,
        user: dict,
        db_path: Any,
        *,
        scheduled: bool = False,
        triggered_at: str | None = None,
    ) -> dict[str, Any]:
        try:
            friday = dt.date.fromisoformat(report_date)
        except ValueError as exc:
            raise DomainValidationError("周报日期无效") from exc
        if friday.weekday() != 4:
            raise DomainValidationError("周报日期必须是周五")
        self._require_integrations()
        with self.lock:
            self._ensure_can_launch(report_date)
            conn = open_main_db(db_path)
            try:
                cp = repo.get_checkpoint(conn, report_date)
                if cp is None:
                    raise ApiError(404, "未找到该周的未完成进度")
                if not (cp.get("state") or {}).get("evidence_ready"):
                    raise DomainValidationError("该周的断点数据不完整，请清除后重新生成")
                with transaction(conn, immediate=True):
                    repo.update_checkpoint_status(
                        conn,
                        report_date,
                        status="running",
                        stage="恢复上次进度，检查模型服务连接",
                        error="",
                        updated_by=user["username"],
                        updated_at=beijing_timestamp(),
                        elapsed_seconds=int(cp.get("elapsed_seconds") or 0),
                        llm=cp.get("llm") or {},
                    )
                opts = {
                    "group": cp["jira_group"],
                    "since": cp["since"],
                    "until": cp["until"],
                    "report_date": cp["report_date"],
                }
                hook = (
                    self._schedule_trigger_hook(conn, report_date, triggered_at)
                    if scheduled
                    else None
                )
                return self._launch_job(
                    opts,
                    user,
                    db_path,
                    checkpoint=cp,
                    scheduled=scheduled,
                    before_start=hook,
                )
            finally:
                conn.close()

    def list_checkpoints(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        with self.lock:
            running_dates = {
                j["options"]["report_date"] for j in self.jobs.values() if j["status"] == "running"
            }
        return service.list_checkpoints(conn, running_dates)

    def clear_checkpoint(
        self, conn: sqlite3.Connection, report_date: str, user: dict
    ) -> dict[str, Any]:
        with self.lock:
            if any(
                j["status"] == "running" and j["options"]["report_date"] == report_date
                for j in self.jobs.values()
            ):
                raise ApiError(409, "本周的自动周报正在生成，请先中止后再清除进度")
        service.clear_checkpoint(conn, report_date, user)
        return {"deleted": True, "report_date": report_date}

    def view(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            **{
                k: job[k]
                for k in ("id", "status", "message", "error", "options", "user", "report_id")
            },
            "stopping": job["cancel"].cancelled and job["status"] == "running",
            "resumed": bool(job.get("resumed", False)),
            "elapsed_seconds": elapsed_seconds(job["started_at"], job["finished_at"])
            + int(job.get("prior_elapsed_seconds", 0)),
            "llm": job["meter"].snapshot(),
        }

    def cleanup(self) -> None:
        now = time.time()
        for key, job in list(self.jobs.items()):
            if job["status"] != "running" and now - job["finished_at"] > JOB_TTL_SECONDS:
                del self.jobs[key]
        for key, job in list(self.personal_jobs.items()):
            if job["status"] != "running" and now - job["finished_at"] > JOB_TTL_SECONDS:
                del self.personal_jobs[key]

    def get(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            self.cleanup()
            if job_id not in self.jobs:
                raise ApiError(404, "生成任务不存在或已过期")
            return self.view(self.jobs[job_id])

    def running(self) -> list[dict[str, Any]]:
        with self.lock:
            return [self.view(j) for j in self.jobs.values() if j["status"] == "running"]

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            self.get(job_id)
            job = self.jobs[job_id]
            if job["status"] != "running":
                raise ApiError(409, "生成任务已结束")
            job["cancel"].cancel()
            job["message"] = "正在中止，等待当前步骤结束"
            return self.view(job)

    def run(self, job: dict[str, Any], user: dict, db_path: Any) -> None:
        conn = None
        has_checkpoint = bool(job.get("has_checkpoint", False))
        prior_elapsed = int(job.get("prior_elapsed_seconds", 0))
        last_stage = job["message"]

        def progress(message: str) -> None:
            nonlocal last_stage
            with self.lock:
                if not job["cancel"].cancelled:
                    last_stage = message
                    job["message"] = message

        def save_checkpoint(state: dict[str, Any]) -> None:
            nonlocal has_checkpoint
            assert conn is not None
            now = beijing_timestamp()
            total_elapsed = elapsed_seconds(job["started_at"]) + prior_elapsed
            with transaction(conn, immediate=True):
                repo.save_checkpoint(
                    conn,
                    {
                        **job["options"],
                        "status": "running",
                        "stage": last_stage,
                        "error": "",
                        "created_by": user["username"],
                        "updated_by": user["username"],
                        "created_at": now,
                        "updated_at": now,
                        "elapsed_seconds": total_elapsed,
                        "llm": job["meter"].snapshot(),
                        "state": state,
                    },
                )
            has_checkpoint = True

        def update_terminal_checkpoint(
            status: str, stage: str, error: str, finished_at: float
        ) -> None:
            if not has_checkpoint or conn is None:
                return
            total_elapsed = elapsed_seconds(job["started_at"], finished_at) + prior_elapsed
            with transaction(conn, immediate=True):
                repo.update_checkpoint_status(
                    conn,
                    job["options"]["report_date"],
                    status=status,
                    stage=stage,
                    error=error,
                    updated_by=user["username"],
                    updated_at=beijing_timestamp(),
                    elapsed_seconds=total_elapsed,
                    llm=job["meter"].snapshot(),
                )

        def update_terminal_schedule(status: str, error: str) -> None:
            if not job.get("scheduled") or conn is None:
                return
            with transaction(conn, immediate=True):
                repo.update_schedule_job_outcome(conn, job_id=job["id"], status=status, error=error)

        try:
            conn = open_main_db(db_path)
            # Job status remains cached after completion, the recovered JIRA data must not.
            latest_checkpoint: dict[str, Any] = job.pop("checkpoint_state", None) or {}
            include_personal = bool(
                job.get("scheduled")
                or latest_checkpoint.get("overall_saved")
                or latest_checkpoint.get("include_personal")
            )
            week = rules.week_info(job["options"]["report_date"])["week_key"]

            def save_checkpoint_and_track(state: dict[str, Any]) -> None:
                nonlocal latest_checkpoint
                latest_checkpoint = {**state, "include_personal": include_personal}
                save_checkpoint(latest_checkpoint)

            overall_error: Exception | None = None
            try:
                if latest_checkpoint.get("overall_saved") and latest_checkpoint.get("report_id"):
                    report_id = str(latest_checkpoint["report_id"])
                    stored = repo.get(conn, report_id)
                    if stored is None:
                        raise ValueError("已保存的整体周报不存在，请清除进度后重新生成")
                    report_id = stored["id"]
                    stored_ev = stored.get("evidence") or {}
                    member_snapshots = list(latest_checkpoint.get("member_snapshots") or [])
                    member_roster = list(
                        latest_checkpoint.get("member_roster")
                        or stored_ev.get("member_roster")
                        or []
                    )
                    validation_warnings = list(stored_ev.get("validation_warnings") or [])
                else:
                    result = service.generate(
                        conn,
                        job["options"],
                        cancel=job["cancel"],
                        meter=job["meter"],
                        progress=progress,
                        checkpoint=latest_checkpoint or None,
                        on_checkpoint=save_checkpoint_and_track,
                    )
                    if job["cancel"].cancelled:
                        raise llm.LLMCancelled("自动周报已中止")
                    progress("保存自动周报")
                    report = {
                        **job["options"],
                        **result,
                        "id": week,
                        "created_by": user["username"],
                        "created_at": beijing_timestamp(),
                    }
                    ev = result.get("evidence") or {}
                    member_snapshots = list(latest_checkpoint.get("member_snapshots") or [])
                    member_roster = list(ev.get("member_roster") or [])
                    validation_warnings = list(ev.get("validation_warnings") or [])
                    with transaction(conn, immediate=True):
                        report["id"] = repo.replace(conn, report)
                        log_audit(
                            conn,
                            f"生成自动周报 {report['report_date']}",
                            ts=report["created_at"],
                            user=user["username"],
                            role=user["role"],
                            event="auto_weekly_report_generate",
                            detail={"id": report["id"], **job["options"]},
                        )
                        report_id = str(report["id"])
                        if include_personal:
                            # Commit the report and its resumable member phase together.
                            # Raw chunks, extracted facts, drafts and reviews are no longer needed.
                            save_checkpoint_and_track(
                                {
                                    "schema_version": 1,
                                    "evidence_ready": True,
                                    "overall_saved": True,
                                    "overall_progress": service.checkpoint_progress(
                                        latest_checkpoint
                                    ),
                                    "report_id": report_id,
                                    "member_snapshots": member_snapshots,
                                    "member_roster": member_roster,
                                }
                            )

            except llm.LLMCancelled:
                raise
            except Exception as exc:
                # An overall synthesis failure must not discard collected member work.
                if not include_personal or not latest_checkpoint.get("member_snapshots"):
                    raise
                overall_error = exc
                failed_stage = last_stage
                member_snapshots = latest_checkpoint["member_snapshots"]
                member_roster = latest_checkpoint["member_roster"]

            if include_personal and member_snapshots:
                failures = self._generate_missing_members(
                    conn, job, user, week, member_snapshots, member_roster, progress
                )
                if failures:
                    summary = "个人周报生成失败：" + "、".join(failures)
                    if overall_error:
                        summary = f"整体周报生成失败（{failed_stage}），{summary}"
                    raise RuntimeError(summary) from overall_error
            if overall_error:
                last_stage = failed_stage
                raise overall_error

            with self.lock:
                if job["cancel"].cancelled:
                    raise llm.LLMCancelled("自动周报已中止")
                with transaction(conn, immediate=True):
                    repo.delete_checkpoint(conn, job["options"]["report_date"])
                    if job.get("scheduled"):
                        repo.update_schedule_job_outcome(
                            conn, job_id=job["id"], status="completed", error=""
                        )
                job.update(
                    status="completed",
                    report_id=report_id,
                    message=(
                        f"自动周报已生成（含 {len(validation_warnings)} 项校验提示，请核对修改）"
                        if validation_warnings
                        else "自动周报已生成"
                    ),
                    finished_at=time.time(),
                )
        except llm.LLMCancelled:
            finished_at = time.time()
            try:
                update_terminal_checkpoint("cancelled", last_stage, "", finished_at)
                update_terminal_schedule("cancelled", "自动周报已中止")
            except Exception:
                logger.exception("Failed to update cancelled checkpoint for %s", job["id"])
            with self.lock:
                job.update(
                    status="cancelled",
                    message=(
                        "自动周报已中止，已保留进度（可继续或清除），已有周报不受影响"
                        if has_checkpoint
                        else "自动周报已中止，已有周报保留"
                    ),
                    finished_at=finished_at,
                )
        except Exception as exc:
            finished_at = time.time()
            with self.lock:
                cancelled = job["cancel"].cancelled
            if cancelled:
                try:
                    update_terminal_checkpoint("cancelled", last_stage, "", finished_at)
                    update_terminal_schedule("cancelled", "自动周报已中止")
                except Exception:
                    logger.exception("Failed to update cancelled checkpoint for %s", job["id"])
                with self.lock:
                    job.update(
                        status="cancelled",
                        message=(
                            "自动周报已中止，已保留进度（可继续或清除），已有周报不受影响"
                            if has_checkpoint
                            else "自动周报已中止，已有周报保留"
                        ),
                        finished_at=finished_at,
                    )
            else:
                stage = last_stage
                if isinstance(exc, (ValueError, RuntimeError)):
                    detail = rules.mask(str(exc))
                    if (
                        stage
                        and stage not in {"任务已提交", "恢复上次进度，检查模型服务连接"}
                        and not detail.startswith(f"在「{stage}」")
                    ):
                        message = f"在「{stage}」阶段失败：{detail}"
                    else:
                        message = detail
                    logger.warning(
                        "Auto weekly report job %s failed at %r: %s", job["id"], stage, detail
                    )
                else:
                    error_type = type(exc).__name__
                    logger.error(
                        "Auto weekly report job %s failed at %r (%s)\n%s",
                        job["id"],
                        stage,
                        error_type,
                        rules.mask("".join(traceback.format_exception(exc)).rstrip()),
                    )
                    message = f"在「{stage}」阶段失败（{error_type}），任务编号 {job['id']}"
                try:
                    update_terminal_checkpoint("failed", stage, message, finished_at)
                    update_terminal_schedule("failed", message)
                except Exception:
                    logger.exception("Failed to update failed checkpoint for %s", job["id"])
                with self.lock:
                    job.update(
                        status="failed",
                        error=message,
                        message=message,
                        finished_at=finished_at,
                    )
        finally:
            if conn is not None:
                conn.close()

    def _generate_missing_members(
        self,
        conn: sqlite3.Connection,
        job: dict[str, Any],
        user: dict[str, Any],
        week: str,
        snapshots: list[dict[str, Any]],
        roster: list[dict[str, Any]],
        progress: Callable[[str], None],
    ) -> list[str]:
        opts = job["options"]
        saved = {item["member_username"] for item in repo.list_member_reports(conn, week)}
        pending = [
            {**member, "key": member.get("display_name") or member["username"]}
            for member in roster
            if member.get("active_keys")
            and personal_rules.normalize_username(member["username"]) not in saved
        ]
        failures: list[str] = []

        def generate(member: dict[str, Any], cancel: llm.CancelToken) -> dict[str, Any] | Exception:
            try:
                return service.generate_personal_report(
                    opts,
                    member,
                    snapshots,
                    cancel=cancel,
                    meter=llm.LlmMeter(parent=job["meter"]),
                    progress=lambda _msg: None,
                )
            except llm.LLMCancelled:
                raise
            except Exception as exc:
                return exc

        def save(member: dict[str, Any], result: dict[str, Any] | Exception) -> None:
            norm = personal_rules.normalize_username(member["username"])
            try:
                if isinstance(result, Exception):
                    raise result
                with transaction(conn, immediate=True):
                    if job["cancel"].cancelled:
                        raise llm.LLMCancelled("自动周报已中止")
                    service.save_generated_member(
                        conn, opts, member, result, user, insert_only=True
                    )
            except llm.LLMCancelled:
                raise
            except Exception as exc:
                detail = (
                    rules.mask(str(exc))
                    if isinstance(exc, (ValueError, RuntimeError))
                    else type(exc).__name__
                )
                failures.append(f"{norm}（{detail}）")

        service.parallel_sources(
            pending,
            generate,
            label="生成个人周报",
            cancel=job["cancel"],
            progress=progress,
            on_done=save,
        )
        return failures

    def personal_view(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            **{
                k: job[k]
                for k in (
                    "id",
                    "status",
                    "message",
                    "error",
                    "report_id",
                    "member_username",
                    "user",
                )
            },
            "stopping": job["cancel"].cancelled and job["status"] == "running",
            "elapsed_seconds": elapsed_seconds(job["started_at"], job["finished_at"]),
            "llm": job["meter"].snapshot(),
        }

    def start_personal_job(
        self,
        report_id: str,
        member_username: str,
        user: dict[str, Any],
        db_path: Any,
        *,
        options: dict[str, str] | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        service.require_manage_personal_report(user, member_username)
        norm = personal_rules.normalize_username(member_username)
        if not norm or "/" in norm or norm in {".", ".."}:
            raise DomainValidationError("成员用户名无效")
        conn = open_main_db(db_path)
        try:
            resolved_id = repo.resolve_week(conn, report_id)
            saved = repo.get_member_report(conn, resolved_id, norm)
            if options is None:
                friday = rules.report_date_for_week_key(resolved_id)
                if not friday:
                    raise ApiError(404, "自动周报不存在")
                previous = saved or repo.get_by_report_date(conn, friday)
                group = previous["jira_group"] if previous else service.get_defaults(conn)["group"]
                options = rules.options(group, friday)
            current_revision = saved["revision"] if saved else 0
            if revision is not None and revision != current_revision:
                raise ApiError(409, "该个人周报已存在或已更新，请刷新后在周报详情中重新生成")
        finally:
            conn.close()
        self._require_integrations()
        with self.lock:
            self.cleanup()
            running = [j for j in self.personal_jobs.values() if j["status"] == "running"]
            if any(j["report_id"] == resolved_id and j["member_username"] == norm for j in running):
                raise ApiError(409, "该成员的个人周报正在生成，请等待或先中止")
            if len(running) >= MAX_PERSONAL_RUNNING_JOBS:
                raise ApiError(409, "个人周报生成任务已满，请稍后重试")
            job: dict[str, Any] = {
                "id": secrets.token_urlsafe(12),
                "status": "running",
                "message": "任务已提交",
                "error": "",
                "report_id": resolved_id,
                "options": options,
                "expected_revision": current_revision,
                "member_username": norm,
                "user": user["username"],
                "started_at": time.time(),
                "finished_at": 0,
                "cancel": llm.CancelToken(),
                "meter": llm.LlmMeter(),
            }
            self.personal_jobs[job["id"]] = job
            view = self.personal_view(job)
            threading.Thread(
                target=self.run_personal, args=(job, user, db_path), daemon=True
            ).start()
            return view

    def get_personal_job(self, job_id: str, user: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.cleanup()
            if job_id not in self.personal_jobs:
                raise ApiError(404, "个人周报生成任务不存在或已过期")
            job = self.personal_jobs[job_id]
            service.require_manage_personal_report(user, job["member_username"])
            return self.personal_view(job)

    def cancel_personal_job(self, job_id: str, user: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.get_personal_job(job_id, user)
            job = self.personal_jobs[job_id]
            if job["status"] != "running":
                raise ApiError(409, "生成任务已结束")
            job["cancel"].cancel()
            job["message"] = "正在中止，等待当前步骤结束"
            return self.personal_view(job)

    def run_personal(self, job: dict[str, Any], user: dict[str, Any], db_path: Any) -> None:
        conn = None
        last_stage = job["message"]

        def progress(message: str) -> None:
            nonlocal last_stage
            with self.lock:
                if not job["cancel"].cancelled:
                    last_stage = message
                    job["message"] = message

        try:
            conn = open_main_db(db_path)
            service.generate_personal_for_report(
                conn,
                job["options"],
                job["member_username"],
                expected_revision=job["expected_revision"],
                user=user,
                cancel=job["cancel"],
                meter=job["meter"],
                progress=progress,
            )
            with self.lock:
                if job["cancel"].cancelled:
                    raise llm.LLMCancelled("个人周报已中止")
                job.update(
                    status="completed",
                    message="个人周报已生成",
                    finished_at=time.time(),
                )
        except llm.LLMCancelled:
            with self.lock:
                job.update(
                    status="cancelled",
                    message="个人周报已中止，已有内容不受影响",
                    finished_at=time.time(),
                )
        except Exception as exc:
            finished_at = time.time()
            with self.lock:
                cancelled = job["cancel"].cancelled
            if cancelled:
                with self.lock:
                    job.update(
                        status="cancelled",
                        message="个人周报已中止，已有内容不受影响",
                        finished_at=finished_at,
                    )
            else:
                if isinstance(exc, (ValueError, RuntimeError, ApiError)):
                    detail = rules.mask(str(exc))
                    message = (
                        f"在「{last_stage}」阶段失败：{detail}"
                        if last_stage and last_stage != "任务已提交"
                        else detail
                    )
                else:
                    error_type = type(exc).__name__
                    logger.error(
                        "Personal weekly report job %s failed at %r (%s)\n%s",
                        job["id"],
                        last_stage,
                        error_type,
                        rules.mask("".join(traceback.format_exception(exc)).rstrip()),
                    )
                    message = f"在「{last_stage}」阶段失败（{error_type}），任务编号 {job['id']}"
                with self.lock:
                    job.update(
                        status="failed",
                        error=message,
                        message=message,
                        finished_at=finished_at,
                    )
        finally:
            if conn is not None:
                conn.close()


Registry = AutoWeeklyReportRegistry
