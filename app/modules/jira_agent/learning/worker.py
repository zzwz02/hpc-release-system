"""Bounded CPU workers for material preparation and reading; no model calls here."""

from __future__ import annotations

import asyncio
import fcntl
import json
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.modules.jira_agent.learning import domain as learning_domain
from app.modules.jira_agent.learning import repo as learning_repo
from app.modules.jira_agent.learning.archive import LearningArchive
from app.modules.jira_agent.learning.materials import (
    MaterialStore,
    catalog,
    gerrit_catalog,
)


def work(action: str, directory: str, config: str, database: str, args: tuple) -> Any:
    settings.runtime_conf_path = Path(config)
    root = Path(directory)
    archive = LearningArchive(root)
    if action == "local":
        key, group = args
        messages, results, files = learning_repo.load_local_case_materials(database, key, group)
        source = learning_domain.build_source({"key": key}, messages, set())
        source["sources"] = [s for s in source["sources"] if s["id"] != "jira:description"]
        source["sources"].extend(
            {
                "id": "agent:result:" + r["turn_id"],
                "kind": "agent_result",
                "name": f"第 {r['turn_seq']} 轮结果",
                "text": json.dumps(r["result"], ensure_ascii=False),
                "independent": False,
                **{
                    k: r[k]
                    for k in (
                        "conversation_id",
                        "turn_id",
                        "turn_seq",
                        "turn_status",
                        "created_at",
                    )
                },
            }
            for r in results
        )
        source["_materials"] = catalog({"key": key}, messages, files) + gerrit_catalog(
            source["sources"], key
        )
        archive.put_case(key, source, local=True)
        return archive.progress()
    if action == "jira":
        key, issue, comments = args
        source = learning_domain.build_source(issue, [], set(comments))
        source["_materials"] = catalog(issue, [], []) + gerrit_catalog(source["sources"], key)
        archive.put_case(key, source)
        return archive.progress()
    if action == "read":
        arguments, call_id, agent = args[:3]
        lock = root / "materials" / "read.lock"
        lock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            store = MaterialStore(root)
            return store.request(arguments, call_id, record=agent)
    if action == "inherit":
        aliases: dict[str, str] = {}
        for item in args[0]:
            aliases.update(
                archive.inherit(
                    root.parent / item["job_id"],
                    item.get("prefix", ""),
                    item.get("manifest", ""),
                    item.get("sha256", ""),
                )
            )
        return aliases
    if action == "validation":
        return archive.validation()
    raise ValueError("未知材料操作")


class LearningWorkerPool:
    """AppContext-owned ProcessPoolExecutor for CPU-bound material reading."""

    def __init__(self, max_workers: int = 2) -> None:
        self._max_workers = max_workers
        self._pool: ProcessPoolExecutor | None = None

    def shutdown(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None

    async def run_task(self, action: str, directory: Path, *args: Any) -> Any:
        if self._pool is None:
            self._pool = ProcessPoolExecutor(
                max_workers=self._max_workers,
                mp_context=multiprocessing.get_context("spawn"),
            )
        return await asyncio.get_running_loop().run_in_executor(
            self._pool,
            work,
            action,
            str(directory),
            str(settings.runtime_conf_path),
            settings.jira_agent_database_url,
            args,
        )
