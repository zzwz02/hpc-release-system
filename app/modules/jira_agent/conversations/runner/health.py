"""Connectivity health checks for configured JIRA agent groups."""

from __future__ import annotations

from typing import Any

from app.integrations.agent_runtime import jira_executor
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError
from app.modules.jira_agent.shared import connections_service, group_config


async def check_health(runner: Any) -> list[dict]:
    """Connect + initialize against every configured group's app-server."""
    report = []
    for group in group_config.load_groups().values():
        entry = {
            "group": group.name,
            "display_name": group.display_name,
            "ws_url": group.endpoint,
            "executor_backend": group.executor_backend,
            "max_concurrent": group.max_concurrent,
            "running": runner.running_count(group.name),
            "ok": False,
            "error": "",
        }
        try:
            group = connections_service.execution_group({"role": "RM"}, group)
            entry.update(ws_url=group.endpoint, executor_backend=group.executor_backend)
            async with jira_executor.create_client(group, open_timeout=5, request_timeout=10) as client:
                if group.executor_backend == "antigravity":
                    await client.check_ready()
                entry["ok"] = True
        except (CodexAppServerError, ValueError) as exc:
            entry["error"] = str(exc)
        report.append(entry)
    return report
