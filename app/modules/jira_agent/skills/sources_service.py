"""Read the baseline frozen for a learning job, including legacy Git snapshots."""

from __future__ import annotations

import json

from app.core.db.registries import open_jira_agent_db
from app.integrations.agent_runtime import (
    knowledge_pack as packs,
)
from app.integrations.agent_runtime import (
    knowledge_repository as repository,
)
from app.modules.jira_agent.learning import repo as learning_repo


def frozen(job: dict) -> dict | None:
    """Never fall back to today's website configuration for an old job."""
    return json.loads(job.get("repository_json") or "{}") or None


def for_job(job_id: str) -> dict | None:
    with open_jira_agent_db() as conn:
        job = learning_repo.get_job(conn, job_id)
    return frozen(job) if job else None


def current(job: dict, fallback: str) -> dict:
    source = frozen(job)
    ref = (
        source["commit"]
        if source and source.get("kind") == "upload"
        else "refs/heads/" + source["branch"]
        if source
        else fallback
    )
    return repository.snapshot(ref, source=source)


def download_baseline(job_id: str) -> bytes:
    source = for_job(job_id)
    if not source or source.get("kind") != "upload":
        raise ValueError("该历史任务没有上传包")
    return bytes(
        packs.download(repository.snapshot(source["commit"], source=source, complete=True))
    )
