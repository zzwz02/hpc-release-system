"""Application runtime context and background component lifecycle management."""

from __future__ import annotations

import inspect
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.core.config import Settings

logger = logging.getLogger(__name__)


@runtime_checkable
class BackgroundComponent(Protocol):
    """Lifecycle protocol implemented by runners/pollers managed by AppContext."""

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def health(self) -> dict[str, Any]: ...


@dataclass
class AppContext:
    """Process-scoped application context attached to ``app.state.context``."""

    settings: Settings
    business_clear_hooks: list[Callable[[sqlite3.Connection], None]] = field(default_factory=list)
    notification_jobs: list[Any] = field(default_factory=list)
    notification_poller: Any = None
    mcp_state: Any = None
    weekly_report_jobs: Any = None
    auto_weekly_report_jobs: Any = None
    qa_jobs: Any = None
    app_info_sync_jobs: Any = None
    compat_preview_cache: Any = None
    jira_agent_runner: Any = None
    jira_learning_runner: Any = None
    jira_testing_runner: Any = None
    ssh_key_sessions: Any = None
    learning_worker_pool: Any = None
    db_registries: dict[str, Any] = field(default_factory=dict)
    components: dict[str, BackgroundComponent] = field(default_factory=dict)
    startup_hooks: list[Callable[[AppContext], Awaitable[None] | None]] = field(
        default_factory=list
    )
    shutdown_hooks: list[Callable[[AppContext], Awaitable[None] | None]] = field(
        default_factory=list
    )
    state: dict[str, Any] = field(default_factory=dict)
    _started_components: list[tuple[str, BackgroundComponent]] = field(
        default_factory=list, init=False, repr=False
    )
    _started: bool = field(default=False, init=False, repr=False)

    def register_component(self, name: str, component: BackgroundComponent) -> None:
        self.components[name] = component

    def register_startup_hook(self, hook: Callable[[AppContext], Awaitable[None] | None]) -> None:
        self.startup_hooks.append(hook)

    def register_shutdown_hook(self, hook: Callable[[AppContext], Awaitable[None] | None]) -> None:
        self.shutdown_hooks.append(hook)

    def register_business_clear_hook(self, hook: Callable[[sqlite3.Connection], None]) -> None:
        self.business_clear_hooks.append(hook)

    async def start(self) -> None:
        if self._started:
            return
        for hook in self.startup_hooks:
            result = hook(self)
            if inspect.isawaitable(result):
                await result
        self._started_components.clear()
        try:
            for name, component in self.components.items():
                await component.start()
                self._started_components.append((name, component))
        except Exception:
            await self.stop()
            raise
        self._started = True

    async def stop(self) -> None:
        started = list(reversed(self._started_components))
        self._started_components.clear()
        self._started = False
        first_error: Exception | None = None
        for name, component in started:
            try:
                await component.stop()
            except Exception as exc:
                logger.exception("Error stopping background component %s", name)
                if first_error is None:
                    first_error = exc
        for hook in reversed(self.shutdown_hooks):
            try:
                result = hook(self)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logger.exception("Error running shutdown hook %s", hook)
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    def health(self) -> dict[str, Any]:
        details: dict[str, Any] = {}
        for name, component in self.components.items():
            try:
                details[name] = component.health()
            except Exception as exc:
                details[name] = {"ok": False, "error": str(exc)}
        return {
            "ok": all(item.get("ok", True) for item in details.values()),
            "started": self._started,
            "components": details,
        }
