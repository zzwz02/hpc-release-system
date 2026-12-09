"""Compare repository knowledge with the deployed analysis service."""

from __future__ import annotations

import asyncio
from typing import Any

from app.core.db.registries import open_jira_agent_db
from app.core.timeutil import beijing_timestamp
from app.integrations.agent_runtime import jira_executor
from app.modules.jira_agent.shared import connections_repo, group_config
from app.modules.jira_agent.skills import packages_service
from app.modules.jira_agent.skills.knowledge import repository
from app.modules.jira_agent.skills.knowledge import service as knowledge_service


async def capture(group: str) -> dict:
    config = group_config.load_groups().get(group)
    if config is None:
        raise ValueError("未配置对应分析服务，无法采集实际 skill")
    with open_jira_agent_db() as conn:
        saved = connections_repo.model_defaults(conn, group)
    if saved:
        config = jira_executor.select(config, saved["executor_backend"], saved["connection_id"])
    return await knowledge_service.capture(config)


async def collect(
    group: str,
    ref: str,
    repository_only: bool,
    source: dict | None = None,
) -> dict:
    if source and source.get("kind") == "upload":
        return await asyncio.to_thread(packages_service.learning, source)
    target = await asyncio.to_thread(
        repository.snapshot,
        source["commit"] if source else ref,
        source=source,
    )
    actual: dict[str, Any] = {
        "files": {},
        "hashes": {},
        "server": "",
        "captured_at": "",
        "deployed_commit": "",
    }
    if not repository_only:
        actual = await capture(group)
    packaged = repository.package(target)["files"]
    differences = (
        [
            path
            for path in sorted(set(packaged) | set(actual["files"]))
            if packaged.get(path) != actual["files"].get(path)
        ]
        if not repository_only
        else []
    )
    return {
        "repository": target,
        "analysis": actual,
        "repository_only": repository_only,
        "differences": differences,
        "captured_at": beijing_timestamp(),
    }
