"""FastAPI application factory.

create_app():
  - lifespan: initialises DB registries, runs startup hooks, starts AppContext components
  - includes all subsystem routers via public.get_routers()
  - registers exception handlers via core/api/errors.py
  - mounts Vite build output as StaticFiles LAST (guarded so missing web_dist
    doesn't crash startup)
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta
from typing import Any

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from app.core import runtime_config
from app.core.api.errors import RequestIdMiddleware, register_error_handlers
from app.core.config import settings
from app.core.context import AppContext
from app.core.db.registries import open_main_db
from app.core.identity import register_manifest_transport
from app.core.timeutil import beijing_timestamp
from app.db_registries import register_all_db_connectors
from app.integrations import dingtalk
from app.integrations import xwiki as xwiki_integration
from app.integrations.read_session import current_session
from app.modules.ai_tools import public as ai_tools_public
from app.modules.cicd_agent import public as cicd_agent_public
from app.modules.jira_agent import public as jira_agent_public
from app.modules.jira_agent.public import jira_notification_message  # noqa: F401
from app.modules.platform import public as platform_public
from app.modules.release_lifecycle import public as release_lifecycle_public


class _RunnerComponent:
    """Lifecycle adapter for runners controlled by runtime settings flags."""

    def __init__(
        self,
        name: str,
        target: Any,
        *,
        enabled_fn: Callable[[], bool] | None = None,
    ) -> None:
        self._name = name
        self._target = target
        self._enabled_fn = enabled_fn
        self._started = False

    async def start(self) -> None:
        if self._enabled_fn is not None and not self._enabled_fn():
            self._started = False
            return
        await self._target.start()
        self._started = True

    async def stop(self) -> None:
        if self._started:
            self._started = False
            await self._target.stop()

    def health(self) -> dict[str, Any]:
        return {"ok": True, "enabled": self._started}


class _SshKeySessionsComponent:
    """Lifecycle adapter ensuring SSH key upload sessions stop on shutdown."""

    def __init__(self, sessions: jira_agent_public.KeySessionManager) -> None:
        self._sessions = sessions

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        await self._sessions.stop()

    def health(self) -> dict[str, Any]:
        return self._sessions.health()


class _WorkerPoolComponent:
    """Lifecycle adapter ensuring ProcessPoolExecutor shuts down on exit."""

    def __init__(self, pool: jira_agent_public.LearningWorkerPool) -> None:
        self._pool = pool

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        self._pool.shutdown()

    def health(self) -> dict[str, Any]:
        return {"ok": True}


def _fetch_gerrit_files(
    remote: str, branch: str, paths: list[str], project_root
) -> dict[str, bytes]:
    from app.integrations import gerrit

    return gerrit.fetch_files_at(remote, branch, paths, project_root=project_root)


_JENKINS_THRESHOLDS = {"Code Owner": 20, "SPD": 30}
_JENKINS_START_HOUR = 10
_JENKINS_END_HOUR = 20
_RELEASE_REMINDER_HOUR = 10
_RELEASE_REMINDER_DAYS = (5, 1)
_RELEASE_MILESTONES = {
    "signup_deadline": "报名截止",
    "qa_deadline": "QA 截止",
    "release_date": "发布日",
}


def jenkins_notification_counts(payload: dict) -> dict[str, int]:
    if payload.get("group_by") != "owner_role" or not isinstance(payload.get("groups"), list):
        raise ValueError("Jenkins 汇总响应格式错误")
    counts = dict.fromkeys(_JENKINS_THRESHOLDS, 0)
    for group in payload["groups"]:
        role = group["group"]
        if role == "DevOps":
            role = "SPD"
        count = group["failure_count"]
        if type(count) is not int or count < 0:
            raise ValueError("Jenkins 错误数无效")
        if role in counts:
            counts[role] += count
    return counts


def register_default_notification_jobs(
    poller: platform_public.NotificationPoller,
) -> None:
    """Register domain notification jobs onto *poller*."""

    async def _release_deadlines(channel: dict[str, Any], send_once_main: Any) -> None:
        now = datetime.fromisoformat(beijing_timestamp())
        if now.hour < _RELEASE_REMINDER_HOUR:
            return
        days_until = {
            (now.date() + timedelta(days=days)).isoformat(): days for days in _RELEASE_REMINDER_DAYS
        }
        with closing(open_main_db(settings.db_path)) as main:
            releases_rows = release_lifecycle_public.list_release_rows(main)
        failure = None
        for release in releases_rows:
            if release["released_locked"]:
                continue
            for field, label in _RELEASE_MILESTONES.items():
                target_date = release[field].strip()[:10]
                days = days_until.get(target_date)
                if days is None:
                    continue
                key = f"release_deadlines:{release['id']}:{field}:{target_date}:{days}"
                message = (
                    f"【版本截止日期提醒】{release['name']} 版本距离 {label}"
                    f"还有 {days} 天（{target_date}）"
                )
                try:
                    await send_once_main(channel, key, message)
                except dingtalk.DingTalkError as exc:
                    failure = exc
        if failure is not None:
            raise failure

    async def _jenkins_failures(channel: dict[str, Any], send_once_main: Any) -> None:
        if not runtime_config.section("cicd_agent"):
            return
        today = beijing_timestamp()[:10]
        payload = await asyncio.to_thread(
            cicd_agent_public.fetch_daily_failure_summary,
            today,
        )
        counts = jenkins_notification_counts(payload)
        if any(counts[role] > limit for role, limit in _JENKINS_THRESHOLDS.items()):
            await send_once_main(
                channel,
                f"jenkins:{today}",
                f"{today} Jenkins 当天错误：Code Owner {counts['Code Owner']} 个（阈值 20），"
                f"SPD / DevOps {counts['SPD']} 个（阈值 30）；已触发超限提醒",
            )

    async def _jira_agent_turn(channel: dict[str, Any], _send_once_main: Any) -> None:
        await jira_agent_public.poll_completed_turns_for_notification(channel, poller)

    poller.register_job("release_deadlines", _release_deadlines)
    poller.register_job(
        "jenkins_failures",
        _jenkins_failures,
        error_key="jenkins",
        hourly_range=(_JENKINS_START_HOUR, _JENKINS_END_HOUR),
    )
    poller.register_job("jira_agent_turn", _jira_agent_turn, error_key="jira")


def _build_app_context(app: FastAPI) -> AppContext:
    registries = register_all_db_connectors()
    ctx = AppContext(settings=settings, db_registries=registries)
    notification_poller = platform_public.NotificationPoller()
    register_default_notification_jobs(notification_poller)
    ctx.notification_poller = notification_poller
    ctx.mcp_state = ai_tools_public.McpRuntimeState()
    ctx.weekly_report_jobs = ai_tools_public.WeeklyReportRegistry()
    ctx.auto_weekly_report_jobs = ai_tools_public.AutoWeeklyReportRegistry()
    ctx.qa_jobs = release_lifecycle_public.QaJobRegistry()
    ctx.app_info_sync_jobs = release_lifecycle_public.AppInfoSyncJobRegistry()
    ctx.compat_preview_cache = release_lifecycle_public.CompatPreviewCache()

    ctx.ssh_key_sessions = jira_agent_public.KeySessionManager()
    ctx.learning_worker_pool = jira_agent_public.LearningWorkerPool()
    ctx.jira_agent_runner = jira_agent_public.JiraAgentRunner()
    ctx.jira_learning_runner = jira_agent_public.JiraLearningRunner(
        worker_pool=ctx.learning_worker_pool
    )
    ctx.jira_testing_runner = jira_agent_public.TestingRunner(
        agent_runner=ctx.jira_agent_runner,
        worker_pool=ctx.learning_worker_pool,
    )

    ctx.register_business_clear_hook(release_lifecycle_public.clear_release_tables)

    async def _bootstrap_storage(context: AppContext) -> None:
        conn = open_main_db(context.settings.db_path)
        try:
            platform_public.ensure_admin_user(
                conn,
                password_file=context.settings.admin_password_file,
            )
        finally:
            conn.close()
        warning = await run_in_threadpool(jira_agent_public.initialize_testing_builtins)
        context.state["jira_testing_warning"] = warning
        app.state.jira_testing_warning = warning

    ctx.register_startup_hook(_bootstrap_storage)
    # Register shared runtime pools before runners so stop() shuts down runners first.
    ctx.register_component("jira_ssh_key_sessions", _SshKeySessionsComponent(ctx.ssh_key_sessions))
    ctx.register_component("learning_worker_pool", _WorkerPoolComponent(ctx.learning_worker_pool))
    ctx.register_component(
        "jira_agent_runner",
        _RunnerComponent(
            "jira_agent_runner",
            ctx.jira_agent_runner,
            enabled_fn=lambda: ctx.settings.jira_agent_runner_enabled,
        ),
    )
    ctx.register_component(
        "jira_learning_runner",
        _RunnerComponent(
            "jira_learning_runner",
            ctx.jira_learning_runner,
            enabled_fn=lambda: ctx.settings.jira_learning_runner_enabled,
        ),
    )
    ctx.register_component(
        "jira_testing_runner",
        _RunnerComponent(
            "jira_testing_runner",
            ctx.jira_testing_runner,
            enabled_fn=lambda: ctx.settings.jira_testing_runner_enabled,
        ),
    )
    ctx.register_component("notification_poller", notification_poller)
    ctx.register_component("mcp_state", ctx.mcp_state)
    ctx.register_component("weekly_report_jobs", ctx.weekly_report_jobs)
    ctx.register_component("auto_weekly_report_jobs", ctx.auto_weekly_report_jobs)
    ctx.register_component("qa_jobs", ctx.qa_jobs)
    ctx.register_component("app_info_sync_jobs", ctx.app_info_sync_jobs)
    ctx.register_component("compat_preview_cache", ctx.compat_preview_cache)
    ctx.register_shutdown_hook(lambda _ctx: xwiki_integration.close_client())
    return ctx


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    ctx: AppContext = app.state.context
    await ctx.start()
    try:
        yield
    finally:
        await ctx.stop()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    register_manifest_transport(current_session, _fetch_gerrit_files)
    app = FastAPI(title="HPC App 发布系统", lifespan=_lifespan)
    app.state.context = _build_app_context(app)

    app.add_middleware(RequestIdMiddleware)
    register_error_handlers(app)

    for _router in platform_public.get_routers():
        app.include_router(_router)
    for _router in release_lifecycle_public.get_routers():
        app.include_router(_router)
    for _router in cicd_agent_public.get_routers():
        app.include_router(_router)
    for _router in jira_agent_public.get_routers():
        app.include_router(_router)
    for _router in ai_tools_public.get_routers():
        app.include_router(_router)

    _mount_static(app)

    return app


def _mount_static(app: FastAPI) -> None:
    """Mount the React build output as StaticFiles if the directory exists."""
    from pathlib import Path

    web_dist = Path(__file__).resolve().parents[1] / "web_dist"
    if not web_dist.exists():
        return

    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.exceptions import HTTPException as StarletteHTTPException

    index_file = web_dist / "index.html"

    def with_cache_headers(response, path: str):
        if path.startswith("assets/") and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

    class SPAStaticFiles(StaticFiles):
        async def get_response(self, path, scope):
            try:
                response = await super().get_response(path, scope)
            except StarletteHTTPException as exc:
                if exc.status_code == 404 and not path.startswith(("api", "assets/")):
                    return with_cache_headers(FileResponse(index_file), path)
                raise
            return with_cache_headers(response, path)

    app.mount("/", SPAStaticFiles(directory=str(web_dist), html=True), name="static")


app = create_app()
