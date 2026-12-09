"""Background automatic reports. Completed reports persist; jobs are owned by AppContext."""

from __future__ import annotations

import logging
import secrets
import threading
import time
import traceback
from typing import Any

from app.core.api.errors import ApiError, DomainValidationError
from app.core.db.registries import open_main_db
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp, elapsed_seconds
from app.integrations import jira, llm
from app.modules.ai_tools.weekly_report import auto_repo as repo
from app.modules.ai_tools.weekly_report import auto_service as service
from app.modules.ai_tools.weekly_report.domain import auto_weekly_report as rules
from app.modules.platform.public import log_audit

logger = logging.getLogger(__name__)

JOB_TTL_SECONDS = 3600
MAX_RUNNING_JOBS = 2


class AutoWeeklyReportRegistry:
    """Thread-safe registry for automatic weekly report generation jobs."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}

    async def start_component(self) -> None:
        return None

    async def start(
        self, opts: dict | None = None, user: dict | None = None, db_path: Any = None
    ) -> Any:
        # BackgroundComponent compatibility: when called with no args from AppContext.start().
        if opts is None:
            return None
        assert user is not None
        try:
            jira._require_config()
            llm.require_config()
        except RuntimeError as exc:
            raise DomainValidationError(str(exc)) from exc
        with self.lock:
            self.cleanup()
            running = [j for j in self.jobs.values() if j["status"] == "running"]
            if any(j["options"]["report_date"] == opts["report_date"] for j in running):
                raise ApiError(409, "本周的自动周报正在生成，请等待或先中止")
            if len(running) >= MAX_RUNNING_JOBS:
                raise ApiError(409, "自动周报生成任务已满，请稍后重试")
            job: dict[str, Any] = {
                "id": secrets.token_urlsafe(12),
                "status": "running",
                "message": "任务已提交",
                "error": "",
                "options": opts,
                "user": user["username"],
                "started_at": time.time(),
                "finished_at": 0,
                "report_id": "",
                "cancel": llm.CancelToken(),
                "meter": llm.LlmMeter(),
            }
            self.jobs[job["id"]] = job
            view = self.view(job)
        threading.Thread(target=self.run, args=(job, user, db_path), daemon=True).start()
        return view

    async def stop(self) -> None:
        with self.lock:
            for job in self.jobs.values():
                if job["status"] == "running":
                    job["cancel"].cancel()
            self.jobs.clear()

    def health(self) -> dict[str, Any]:
        return {"ok": True, "running": len(self.running())}

    def start_job(self, opts: dict, user: dict, db_path: Any) -> dict[str, Any]:
        try:
            jira._require_config()
            llm.require_config()
        except RuntimeError as exc:
            raise DomainValidationError(str(exc)) from exc
        with self.lock:
            self.cleanup()
            running = [j for j in self.jobs.values() if j["status"] == "running"]
            if any(j["options"]["report_date"] == opts["report_date"] for j in running):
                raise ApiError(409, "本周的自动周报正在生成，请等待或先中止")
            if len(running) >= MAX_RUNNING_JOBS:
                raise ApiError(409, "自动周报生成任务已满，请稍后重试")
            job: dict[str, Any] = {
                "id": secrets.token_urlsafe(12),
                "status": "running",
                "message": "任务已提交",
                "error": "",
                "options": opts,
                "user": user["username"],
                "started_at": time.time(),
                "finished_at": 0,
                "report_id": "",
                "cancel": llm.CancelToken(),
                "meter": llm.LlmMeter(),
            }
            self.jobs[job["id"]] = job
            view = self.view(job)
        threading.Thread(target=self.run, args=(job, user, db_path), daemon=True).start()
        return view

    def view(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            **{
                k: job[k]
                for k in ("id", "status", "message", "error", "options", "user", "report_id")
            },
            "stopping": job["cancel"].cancelled and job["status"] == "running",
            "elapsed_seconds": elapsed_seconds(job["started_at"], job["finished_at"]),
            "llm": job["meter"].snapshot(),
        }

    def cleanup(self) -> None:
        for key, job in list(self.jobs.items()):
            if job["status"] != "running" and time.time() - job["finished_at"] > JOB_TTL_SECONDS:
                del self.jobs[key]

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
            job["message"] = "正在中止，等待当前 JIRA 读取结束"
            return self.view(job)

    def run(self, job: dict[str, Any], user: dict, db_path: Any) -> None:
        conn = None

        def progress(message: str) -> None:
            with self.lock:
                if not job["cancel"].cancelled:
                    job["message"] = message

        try:
            conn = open_main_db(db_path)
            result = service.generate(
                conn,
                job["options"],
                cancel=job["cancel"],
                meter=job["meter"],
                progress=progress,
            )
            with self.lock:
                if job["cancel"].cancelled:
                    raise llm.LLMCancelled("自动周报已中止")
                job["message"] = "保存自动周报"
                report = {
                    **job["options"],
                    **result,
                    "id": secrets.token_urlsafe(12),
                    "created_by": user["username"],
                    "created_at": beijing_timestamp(),
                }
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
                job.update(
                    status="completed",
                    report_id=report["id"],
                    message="自动周报已生成",
                    finished_at=time.time(),
                )
        except llm.LLMCancelled:
            with self.lock:
                job.update(
                    status="cancelled",
                    message="自动周报已中止，已有周报保留",
                    finished_at=time.time(),
                )
        except Exception as exc:
            with self.lock:
                if job["cancel"].cancelled:
                    job.update(
                        status="cancelled",
                        message="自动周报已中止，已有周报保留",
                        finished_at=time.time(),
                    )
                else:
                    if isinstance(exc, (ValueError, RuntimeError)):
                        message = rules.mask(str(exc))
                    else:
                        error_type = type(exc).__name__
                        stage = job["message"]
                        logger.error(
                            "Auto weekly report job %s failed at %r (%s)\n%s",
                            job["id"],
                            stage,
                            error_type,
                            rules.mask("".join(traceback.format_exception(exc)).rstrip()),
                        )
                        message = f"在「{stage}」阶段失败（{error_type}），任务编号 {job['id']}"
                    job.update(
                        status="failed",
                        error=message,
                        message=message,
                        finished_at=time.time(),
                    )
        finally:
            if conn is not None:
                conn.close()


Registry = AutoWeeklyReportRegistry
