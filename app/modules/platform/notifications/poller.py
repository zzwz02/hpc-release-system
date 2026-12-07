"""Single-worker notification polling with durable success receipts and retries."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core import runtime_config
from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.timeutil import beijing_timestamp
from app.integrations import dingtalk, gerrit
from app.modules.platform.notifications import repo
from app.modules.platform.notifications import service as notification_channels

logger = logging.getLogger(__name__)

# Background checks do not depend on an open browser. Keep upstream traffic low.
POLL_SECONDS = 60

# Daily Gerrit monitor for white-label keyword replacer rules (Beijing time).
REPLACER_NOTIFICATION_KIND = "jenkinslib_replacer_changes"
REPLACER_GERRIT_REPO = "hpc_jenkinslib"
REPLACER_GERRIT_BRANCH = "master"
REPLACER_GERRIT_PATH = "replacer"
REPLACER_CHECK_HOUR = 9
REPLACER_REMINDER_HOUR = 10
REPLACER_REMINDER_DAYS = 3
REPLACER_REMINDER_MESSAGE = (
    "白牌关键字替换规则发生变化，请及时查看了解。"
    "详见 Gerrit hpc_jenkinslib 仓库 master 分支 replacer 文件夹"
)

POLLED_KINDS = (
    "jira_agent_turn",
    "jenkins_failures",
    "release_deadlines",
    REPLACER_NOTIFICATION_KIND,
)

NotificationJobFn = Callable[
    [dict[str, Any], Callable[[dict[str, Any], str, str], Awaitable[None]]],
    Awaitable[None],
]


@dataclass(frozen=True)
class _RegisteredJob:
    kind: str
    fn: NotificationJobFn
    error_key: str
    hourly_range: tuple[int, int] | None = None


class NotificationPoller:
    """Process-scoped background notification scheduler owned by AppContext."""

    def __init__(self) -> None:
        self.task: asyncio.Task[None] | None = None
        self.errors: dict[str, str] = {}
        self.last_check = ""
        self._next_jenkins: datetime | None = None
        self._jobs: dict[str, _RegisteredJob] = {}

    def register_job(
        self,
        kind: str,
        fn: NotificationJobFn,
        *,
        error_key: str | None = None,
        hourly_range: tuple[int, int] | None = None,
    ) -> None:
        """Register a domain poll job for notification channel *kind*."""
        self._jobs[kind] = _RegisteredJob(
            kind=kind,
            fn=fn,
            error_key=error_key or kind,
            hourly_range=hourly_range,
        )

    def _poller_channels(self) -> dict[str, dict[str, Any] | None]:
        """Enabled robots for the polled kinds, read from the main DB."""
        kinds = tuple(dict.fromkeys([*POLLED_KINDS, *self._jobs.keys()]))
        main = open_main_db(settings.db_path)
        try:
            return {kind: notification_channels.enabled_channel(main, kind) for kind in kinds}
        finally:
            main.close()

    def status(self) -> dict[str, Any]:
        channels = self._poller_channels()
        return {
            "enabled": any(channels.values()),
            "last_check": self.last_check,
            "errors": dict(self.errors),
        }

    def health(self) -> dict[str, Any]:
        return {
            "ok": not self.errors,
            "running": self.task is not None and not self.task.done(),
            "last_check": self.last_check,
            "errors": dict(self.errors),
        }

    async def start(self) -> None:
        self.errors.clear()
        self.last_check = ""
        self._next_jenkins = None
        self.task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None

    async def _run(self) -> None:
        while True:
            await self.tick()
            now = datetime.strptime(beijing_timestamp(), "%Y-%m-%d %H:%M:%S")
            boundary = now.replace(minute=0, second=0) + timedelta(hours=1)
            await asyncio.sleep(min(POLL_SECONDS, (boundary - now).total_seconds()))

    async def send_once(
        self,
        conn: sqlite3.Connection,
        channel: dict[str, Any],
        key: str,
        message: str,
    ) -> None:
        """Send *message* once using *conn*'s ``notification_receipts`` table."""
        if repo.has_receipt(conn, key):
            return
        await dingtalk.send_text(channel, message)
        with conn:
            repo.insert_receipt(conn, key, beijing_timestamp())

    async def _send_once_main(
        self,
        channel: dict[str, Any],
        key: str,
        message: str,
    ) -> None:
        with closing(open_main_db(settings.db_path)) as main:
            if repo.has_receipt(main, key):
                return
        await dingtalk.send_text(channel, message)
        with closing(open_main_db(settings.db_path)) as main:
            with main:
                repo.insert_receipt(main, key, beijing_timestamp(), ignore=True)

    async def _replacer_changes(self, channel: dict[str, Any]) -> None:
        now = datetime.strptime(beijing_timestamp(), "%Y-%m-%d %H:%M:%S")
        today = now.date().isoformat()
        with closing(open_main_db(settings.db_path)) as main:
            state = repo.get_repo_watch(main, REPLACER_NOTIFICATION_KIND)
        check_error = None
        send_error = None

        should_check = now.hour >= REPLACER_CHECK_HOUR and (
            state is None or state["last_checked_date"] < today
        )
        if should_check:
            cache_dir = (
                Path(settings.jira_agent_data_dir) / "gerrit_monitor" / REPLACER_NOTIFICATION_KIND
            )
            try:
                repo_head, path_commit = await asyncio.to_thread(
                    gerrit.latest_path_commit,
                    REPLACER_GERRIT_REPO,
                    REPLACER_GERRIT_BRANCH,
                    REPLACER_GERRIT_PATH,
                    cache_dir=cache_dir,
                    project_root=settings.db_path.parent,
                    known_head=state["repo_head_commit"] if state else "",
                    known_path_commit=state["path_commit"] if state else "",
                )
            except Exception as exc:  # noqa: BLE001 - keep any active 10:00 reminder running
                check_error = exc
            else:
                prev_commit = state["path_commit"] if state else ""
                alert_start_date = state["alert_start_date"] if state else ""
                alert_commit = state["alert_commit"] if state else ""
                last_notified_date = state["last_notified_date"] if state else ""
                if prev_commit and path_commit != prev_commit:
                    alert_start_date = today
                    alert_commit = path_commit
                elif not prev_commit:
                    alert_start_date = ""
                    alert_commit = ""
                updated_at = beijing_timestamp()
                with closing(open_main_db(settings.db_path)) as main:
                    with main:
                        repo.upsert_repo_watch(
                            main,
                            watch_key=REPLACER_NOTIFICATION_KIND,
                            repo_head_commit=repo_head,
                            path_commit=path_commit,
                            last_checked_date=today,
                            alert_start_date=alert_start_date,
                            alert_commit=alert_commit,
                            last_notified_date=last_notified_date,
                            updated_at=updated_at,
                        )
                state = {
                    "watch_key": REPLACER_NOTIFICATION_KIND,
                    "repo_head_commit": repo_head,
                    "path_commit": path_commit,
                    "last_checked_date": today,
                    "alert_start_date": alert_start_date,
                    "alert_commit": alert_commit,
                    "last_notified_date": last_notified_date,
                    "updated_at": updated_at,
                }

        if (
            now.hour >= REPLACER_REMINDER_HOUR
            and state
            and state["alert_start_date"]
            and state["last_notified_date"] != today
        ):
            elapsed = (now.date() - date.fromisoformat(state["alert_start_date"])).days
            if 0 <= elapsed < REPLACER_REMINDER_DAYS:
                try:
                    await dingtalk.send_text(channel, REPLACER_REMINDER_MESSAGE)
                except Exception as exc:  # noqa: BLE001 - report error after check_error handling
                    send_error = exc
                else:
                    notified_at = beijing_timestamp()
                    with closing(open_main_db(settings.db_path)) as main:
                        with main:
                            repo.update_repo_watch_notified(
                                main,
                                REPLACER_NOTIFICATION_KIND,
                                last_notified_date=today,
                                updated_at=notified_at,
                            )

        if send_error is not None:
            raise send_error
        if check_error is not None:
            raise check_error

    async def tick(self) -> None:
        try:
            channels = self._poller_channels()
            if not any(channels.values()):
                self.errors.clear()
                self._next_jenkins = None
                return

            jobs: list[tuple[str, Callable[[], Awaitable[None]]]] = []
            if channels.get(REPLACER_NOTIFICATION_KIND):
                replacer_channel = channels[REPLACER_NOTIFICATION_KIND]
                assert replacer_channel is not None

                def _make_replacer_job(
                    ch: dict[str, Any],
                ) -> Callable[[], Awaitable[None]]:
                    return lambda: self._replacer_changes(ch)

                jobs.append((REPLACER_NOTIFICATION_KIND, _make_replacer_job(replacer_channel)))

            now = datetime.strptime(beijing_timestamp(), "%Y-%m-%d %H:%M:%S")
            hour = now.replace(minute=0, second=0)
            if self._next_jenkins is None:
                self._next_jenkins = hour if now == hour else hour + timedelta(hours=1)
            run_hourly = now >= self._next_jenkins
            if run_hourly:
                self._next_jenkins = hour + timedelta(hours=1)

            def _make_registered_job(
                reg: _RegisteredJob,
                ch: dict[str, Any],
            ) -> Callable[[], Awaitable[None]]:
                return lambda: reg.fn(ch, self._send_once_main)

            for registered in self._jobs.values():
                channel = channels.get(registered.kind)
                if not channel:
                    continue
                if registered.hourly_range is not None:
                    start_hour, end_hour = registered.hourly_range
                    if not (run_hourly and start_hour <= now.hour <= end_hour):
                        continue
                jobs.append((registered.error_key, _make_registered_job(registered, channel)))

            for name, runner in jobs:
                try:
                    await runner()
                    self.errors.pop(name, None)
                except Exception as exc:
                    self.errors[name] = (
                        str(exc)
                        if isinstance(exc, (dingtalk.DingTalkError, runtime_config.ConfigError))
                        else f"{name} 通知检查失败"
                    )
                    logger.warning("%s", self.errors[name])
            self.last_check = beijing_timestamp()
        except Exception as exc:
            self.errors["config"] = (
                str(exc) if isinstance(exc, runtime_config.ConfigError) else "通知服务初始化失败"
            )
            logger.warning("%s", self.errors["config"])
