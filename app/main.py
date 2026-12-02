"""FastAPI application factory.

create_app():
  - lifespan: loads LDAP config into app.state, initialises DB via connect()
  - includes all routers
  - registers exception handlers via api/errors.py
  - mounts Vite build output as StaticFiles LAST (guarded so missing web_dist
    doesn't crash startup)
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from app.api.errors import register_error_handlers
from app.api.routers import (
    api_tokens,
    admin,
    auto_weekly_report,
    apps,
    artifacts,
    auth,
    cicd,
    cicd_agent,
    component_compatibility,
    entries,
    jira_agent,
    notifications,
    jira_learning, jira_skills,
    jira_testing,
    lookup,
    mcp,
    qa,
    releases,
    release_gate,
    state,
    weekly_report,
    wiki,
)
from app.config import settings
from app.db.connection import connect
from app.services import auth_service, jira_agent_ssh_key, jira_testing_builtins
from app.services.jira_agent_runner import runner as jira_agent_runner
from app.services.notification_service import poller as notification_poller
from app.services.jira_learning_runner import runner as jira_learning_runner
from app.services.jira_testing_runner import runner as jira_testing_runner


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Initialise the DB (creates schema if it doesn't exist; idempotent).
    conn = connect(settings.db_path)
    auth_service.ensure_admin_user(
        conn,
        password_file=settings.admin_password_file,
    )
    conn.close()

    app.state.jira_testing_warning = await run_in_threadpool(jira_testing_builtins.initialize)

    # JIRA agent queue runner (in-process; keep uvicorn at a single worker).
    # Stop exactly the runners started here, even if the flags change meanwhile.
    agent_runner = settings.jira_agent_runner_enabled
    learning_runner = settings.jira_learning_runner_enabled
    testing_runner = settings.jira_testing_runner_enabled
    if agent_runner:
        await jira_agent_runner.start()
    await notification_poller.start()
    if learning_runner:
        await jira_learning_runner.start()
    if testing_runner:
        await jira_testing_runner.start()
    try:
        yield
    finally:
        await notification_poller.stop()
        await jira_agent_ssh_key.sessions.stop()
        if testing_runner:
            await jira_testing_runner.stop()
        if learning_runner:
            await jira_learning_runner.stop()
        if agent_runner:
            await jira_agent_runner.stop()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(title="HPC App 发布系统", lifespan=_lifespan)

    # Register exception handlers (AuthzError→403, PermissionError→401, etc.)
    register_error_handlers(app)

    # Include all routers — auth first so /api/login etc. are available
    app.include_router(auth.router)
    app.include_router(api_tokens.router)
    app.include_router(state.router)
    app.include_router(apps.router)
    app.include_router(entries.router)
    app.include_router(lookup.router)
    app.include_router(component_compatibility.router)
    app.include_router(cicd.router)
    app.include_router(release_gate.router)
    app.include_router(cicd_agent.router)
    app.include_router(jira_agent.router)
    app.include_router(notifications.router)
    app.include_router(jira_learning.router)
    app.include_router(jira_skills.router)
    app.include_router(jira_testing.router)
    app.include_router(mcp.router)
    app.include_router(qa.router)
    app.include_router(releases.router)
    app.include_router(weekly_report.router)
    app.include_router(auto_weekly_report.router)
    app.include_router(wiki.router)
    app.include_router(artifacts.router)
    app.include_router(admin.router)

    # Mount Vite build output LAST so /api/* takes priority.
    # Guard against missing web_dist to avoid crashing startup in dev/CI.
    _mount_static(app)

    return app


def _mount_static(app: FastAPI) -> None:
    """Mount the React build output as StaticFiles if the directory exists.

    Uses an SPA-aware static handler: real files (index.html, /assets/*) are
    served normally, but any *unknown* non-/api path falls back to index.html so
    that client-side routes (e.g. /apps, /cicd) survive a hard refresh / direct
    nav instead of returning a 404.  Unknown /api/* paths keep their JSON 404.
    """
    from pathlib import Path

    web_dist = Path(__file__).resolve().parents[1] / "web_dist"
    if not web_dist.exists():
        return

    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.exceptions import HTTPException as StarletteHTTPException

    index_file = web_dist / "index.html"

    def with_cache_headers(response, path: str):
        """Cache fingerprinted assets forever, revalidate everything else.

        Vite puts a content hash in every filename under /assets, so those are
        safe to cache indefinitely.  index.html must NOT be cached: without an
        explicit Cache-Control browsers fall back to heuristic caching, keep
        serving the previous index.html after a deploy, and with it the old
        bundle — the page looks unchanged until a hard refresh.
        """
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
                # Missing file: rewrite client-side routes to index.html, but
                # never mask API paths (those should 404 as JSON via the router)
                # nor /assets/* — a deploy deletes the previous hashed chunks,
                # and answering a stale tab's chunk request with HTML turns a
                # clean 404 into an unreadable module-parse error.
                if exc.status_code == 404 and not path.startswith(("api", "assets/")):
                    return with_cache_headers(FileResponse(index_file), path)
                raise
            return with_cache_headers(response, path)

    # Mounted LAST so /api/* routers take priority; html=True serves index.html
    # at "/" and the subclass handles SPA deep-link fallback for everything else.
    app.mount("/", SPAStaticFiles(directory=str(web_dist), html=True), name="static")


app = create_app()
