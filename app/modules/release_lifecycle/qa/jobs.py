"""Per-AppContext QA LLM analysis job registry."""

from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path
from typing import Any

from app.core.db.registries import open_main_db
from app.core.timeutil import elapsed_seconds
from app.integrations import llm
from app.modules.release_lifecycle.qa.analysis_service import analyze_qa_log


class QaJobRegistry:
    """Thread-safe registry for async QA analysis jobs."""

    _TTL_SECONDS = 3600

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._threads: list[threading.Thread] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        with self._lock:
            for job in self._jobs.values():
                if job.get("status") == "running" and job.get("stop"):
                    job["stop"].cancel()
            threads = [thread for thread in self._threads if thread.is_alive()]
        for thread in threads:
            thread.join(timeout=5.0)
        with self._lock:
            self._jobs.clear()
            self._threads.clear()

    def health(self) -> dict[str, Any]:
        with self._lock:
            running = sum(1 for job in self._jobs.values() if job.get("status") == "running")
        return {"ok": True, "running": running}

    def start_job(
        self,
        release_id: str,
        *,
        user: str,
        role: str,
        db_path: Path,
    ) -> dict:
        """Launch a background LLM analysis thread and return initial snapshot."""
        self.cleanup_stale()
        job_id = secrets.token_urlsafe(12)
        now = self._now()
        stop = llm.CancelToken()
        job: dict = {
            "job_id": job_id,
            "stop": stop,
            "release_id": release_id,
            "user": user,
            "role": role,
            "status": "running",
            "stage": "queued",
            "message": "AI 分析任务已提交",
            "started_at": now,
            "updated_at": now,
            "finished_at": 0,
            "llm": None,
            "result": None,
            "error": "",
        }
        with self._lock:
            busy = self._running(release_id)
            if busy:
                raise ValueError(
                    f"该发布周期的 AI 分析正在进行中（{busy['user']} 发起），可查看进度或中止"
                )
            self._jobs[job_id] = job
            self._threads = [t for t in self._threads if t.is_alive()]
        thread = threading.Thread(
            target=self._run_job,
            args=(job_id, release_id, db_path, stop),
            daemon=True,
        )
        with self._lock:
            self._threads.append(thread)
        thread.start()
        return self._snapshot(job)

    def poll_job(self, job_id: str) -> dict | None:
        """Return a job snapshot or None if unknown/expired."""
        self.cleanup_stale()
        with self._lock:
            job = self._jobs.get(job_id)
            return self._snapshot(job) if job else None

    def running_job(self, release_id: str) -> dict | None:
        """The release's analysis still running, if any."""
        self.cleanup_stale()
        with self._lock:
            job = self._running(release_id)
            return self._snapshot(job) if job else None

    def cancel_job(self, job_id: str) -> dict | None:
        """Stop a running analysis: its LLM connection is cut and it ends right away."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job["status"] != "running":
                raise ValueError("AI 分析已经结束，无需中止")
            job["stop"].cancel()
            job.update(message="正在中止：断开 LLM 请求", updated_at=self._now())
            return self._snapshot(job)

    def _running(self, release_id: str) -> dict | None:
        return next(
            (
                job
                for job in self._jobs.values()
                if job["release_id"] == release_id and job["status"] == "running"
            ),
            None,
        )

    def cleanup_stale(self) -> None:
        """Remove completed/failed jobs older than TTL."""
        cutoff = self._now() - self._TTL_SECONDS
        with self._lock:
            stale = [
                jid
                for jid, job in self._jobs.items()
                if job.get("status") != "running" and float(job.get("updated_at") or 0) < cutoff
            ]
            for jid in stale:
                self._jobs.pop(jid, None)

    @staticmethod
    def _now() -> float:
        return time.time()

    def _update(self, job_id: str, **updates: object) -> None:
        updates["updated_at"] = self._now()
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.update(updates)

    @staticmethod
    def _snapshot(job: dict) -> dict:
        payload: dict = {
            "job_id": job["job_id"],
            "release_id": job["release_id"],
            "status": job["status"],
            "stage": job.get("stage", ""),
            "message": job.get("message", ""),
            "started_at": job.get("started_at", 0),
            "updated_at": job.get("updated_at", 0),
            "finished_at": job.get("finished_at", 0),
            "elapsed_seconds": elapsed_seconds(job.get("started_at", 0), job.get("finished_at", 0)),
            "user": job.get("user", ""),
            "stopping": bool(
                job.get("stop") and job["stop"].cancelled and job["status"] == "running"
            ),
        }
        if job.get("error"):
            payload["error"] = job["error"]
        if job.get("llm") is not None:
            payload["llm"] = job["llm"]
        if job.get("result") is not None:
            payload["result"] = job["result"]
        return payload

    def _run_job(self, job_id: str, release_id: str, db_path: Path, stop: llm.CancelToken) -> None:
        conn = None
        try:
            conn = open_main_db(db_path)

            def progress(stage: str, message: str, **extra: object) -> None:
                self._update(job_id, stage=stage, message=message, **extra)

            with self._lock:
                started_by = self._jobs[job_id]["user"]
            result = analyze_qa_log(
                conn,
                release_id,
                progress=progress,
                cancel=stop,
                analyzed_by=started_by,
            )
            self._update(
                job_id,
                status="completed",
                stage="completed",
                message="AI 分析完成",
                result=result,
                finished_at=self._now(),
            )
        except llm.LLMCancelled:
            self._update(
                job_id,
                status="cancelled",
                stage="cancelled",
                message="AI 分析已中止",
                finished_at=self._now(),
            )
        except Exception as exc:  # noqa: BLE001
            if stop.cancelled:
                self._update(
                    job_id,
                    status="cancelled",
                    stage="cancelled",
                    message="AI 分析已中止",
                    finished_at=self._now(),
                )
                return
            self._update(
                job_id,
                status="failed",
                stage="failed",
                message=f"AI 分析失败：{exc}",
                error=str(exc),
                finished_at=self._now(),
            )
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
