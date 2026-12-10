"""Explicit RM updates, separate from learning review and Git publication."""

from __future__ import annotations

import asyncio
import json
import sqlite3

from app.core.api.errors import ApiError, DomainValidationError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import new_id, transaction
from app.core.timeutil import beijing_timestamp
from app.integrations.agent_runtime import jira_executor
from app.integrations.agent_runtime.codex_app_server import (
    CodexAppServerError,
    CodexTransportError,
)
from app.modules.jira_agent.learning import repo as learning_repo
from app.modules.jira_agent.shared import connections_service
from app.modules.jira_agent.skills import (
    candidates_service,
    packages_service,
)
from app.modules.jira_agent.skills import (
    repo as skills_repo,
)
from app.modules.jira_agent.skills.knowledge import (
    pack as packs,
)
from app.modules.jira_agent.skills.knowledge import (
    repository as knowledge_repository,
)
from app.modules.jira_agent.skills.knowledge import (
    runtime as knowledge_runtime,
)
from app.modules.jira_agent.skills.knowledge import (
    update as knowledge_update,
)


def selected(user: dict, group: str, upload_id: str = "", candidate_id: str = "") -> dict:
    if bool(upload_id) == bool(candidate_id):
        raise ValueError("请选择上传包或已审核的候选包")
    if upload_id:
        row = packages_service.get(user, upload_id, group)
        loaded: dict = packs.load(row["pack_id"])
        return loaded
    candidate = candidates_service.get(candidate_id, include_pack=True)
    with open_jira_agent_db() as conn:
        candidates_service.check(conn, candidate, group, approved=True)
    pack: dict = candidate["pack"]
    return pack


def identity(endpoint: str) -> str:
    return skills_repo.update_target_id(endpoint)


def busy(conn: sqlite3.Connection, endpoint: str) -> bool:
    return skills_repo.is_update_busy(conn, endpoint)


def proposal_updates(conn: sqlite3.Connection, job_id: str = "", group: str = "") -> dict:
    """Check each proposal against the latest recorded service package."""
    result: dict = {}
    cache: dict = {}
    for row in learning_repo.skill_updates(conn, job_id, group):
        pack = json.loads(row["pack_json"])
        key = row["latest_pack"] if row["latest_status"] == "succeeded" else ""
        if key and key not in cache:
            try:
                cache[key] = packs.load(key)
            except (OSError, ValueError):
                cache[key] = {}
        actual = cache.get(key, {})
        for version in json.loads(row["proposals_json"]):
            proposal = learning_repo.get_proposal(conn, version["id"])
            if not proposal or candidates_service.versions([proposal])[0] != version:
                continue
            paths = {item["path"] for item in proposal["files"]} | proposal["dependencies"].keys()
            paths = {
                path.removeprefix(knowledge_repository.prefix(pack.get("source"))) for path in paths
            }
            current = (
                row["status"] == "succeeded"
                and bool(actual)
                and all(
                    actual["hashes"].get(p) == pack["hashes"][p]
                    and actual["modes"].get(p)
                    == pack.get("modes", {}).get(
                        p, 0o755 if p in pack.get("executable", []) else 0o644
                    )
                    for p in paths
                )
            )
            result.setdefault(proposal["id"], []).append(
                {
                    **{
                        k: row[k]
                        for k in (
                            "id",
                            "status",
                            "target_name",
                            "created_by",
                            "created_at",
                            "error",
                        )
                    },
                    "current": current,
                }
            )
    return result


async def preview(
    user: dict,
    group: str,
    backend: str,
    connection_id: str,
    upload_id: str = "",
    candidate_id: str = "",
) -> dict:
    config = packages_service.profile(user, group, backend, connection_id)
    if config.executor_backend == "antigravity":
        raise ApiError(409, "Antigravity 使用容器挂载的只读知识包，请在部署端更新")
    after = selected(user, group, upload_id, candidate_id)
    before, _ = await packages_service.actual(config)
    return {
        "before_id": await asyncio.to_thread(packs.save, before),
        "after_id": await asyncio.to_thread(packs.save, after),
        "target": packages_service.target(config),
        "changes": await asyncio.to_thread(packs.compare, before, after),
    }


async def apply(
    user: dict,
    group: str,
    backend: str,
    connection_id: str,
    upload_id: str,
    candidate_id: str,
    before_id: str,
    after_id: str,
    expected_target: dict,
) -> dict:
    config = packages_service.profile(user, group, backend, connection_id)
    if config.executor_backend == "antigravity":
        raise ApiError(409, "Antigravity 使用容器挂载的只读知识包，请在部署端更新")
    if packages_service.target(config) != expected_target:
        raise ApiError(409, "服务连接已改变，请重新预览")
    after = selected(user, group, upload_id, candidate_id)
    if packs.digest(after) != after_id:
        raise ApiError(409, "待更新内容已改变，请重新预览")
    backend = config.executor_backend
    connection_id = config.connection_id
    connections = connections_service.list_connections(user, group)["connections"]
    label = next(
        (
            row["name"]
            for row in connections
            if row["executor_backend"] == backend and row["connection_id"] == connection_id
        ),
        backend,
    )
    uid = new_id("jsd")
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        if busy(conn, config.endpoint):
            raise ApiError(409, "该服务正在更新或有待核对的更新，请先查看更新记录")
        running = skills_repo.running_conversation_bindings(conn)
        if any(
            json.loads(raw or "{}").get("endpoint") in (None, "", config.endpoint)
            for raw in running
        ):
            raise ApiError(409, "执行服务仍有任务运行，请在任务结束后更新")
        skills_repo.insert_skill_update(
            conn,
            uid=uid,
            target=identity(config.endpoint),
            agent_group=group,
            backend=backend,
            connection_id=connection_id,
            before_id=before_id,
            after_id=after_id,
            status="updating",
            created_by=user["username"],
            created_at=beijing_timestamp(),
            error="",
            candidate_id=candidate_id,
            target_name=label,
        )
    status, error, changed = "failed", "", False
    try:
        async with jira_executor.create_client(config, client_name="skill_update") as client:
            parent_root = config.workspace_root.rstrip("/").rsplit("/", 1)[0]
            await knowledge_update.idle(client, backend, parent_root)
            before, data = await packages_service.actual(config)
            if packs.digest(before) != before_id:
                raise ApiError(409, "部署 Skill 已在预览后改变，请重新预览")
            root = data["root"]
            await knowledge_update.stage(client, root, uid, before, after)
            await knowledge_update.idle(client, backend, root)
            changed = True
            await knowledge_update.run_operation(client, root, uid, "apply")
            try:
                await knowledge_runtime.check_loaded(client, parent_root, backend, root, after)
                actual, _ = await packages_service.actual(config)
                if packs.digest(actual) != after_id:
                    raise ValueError("更新后内容校验不一致")
            except BaseException:
                await knowledge_update.run_operation(client, root, uid, "rollback")
                await knowledge_runtime.check_loaded(client, parent_root, backend, root, before)
                changed = False
                raise
            await knowledge_update.run_operation(client, root, uid, "finalize")
            status = "succeeded"
    except BaseException as exc:
        if isinstance(exc, CodexTransportError):
            error = "连接中断或加载校验失败，请读取当前 Skill 核对更新结果"
        elif isinstance(exc, (ValueError, ApiError, CodexAppServerError, RuntimeError)):
            error = str(exc)
        else:
            error = "连接中断或加载校验失败，请读取当前 Skill 核对更新结果"
        if changed:
            status = "uncertain"
        if isinstance(exc, RuntimeError):
            raise DomainValidationError(error) from exc
        raise
    finally:
        with open_jira_agent_db() as conn, transaction(conn):
            skills_repo.set_skill_update_status(conn, uid, status, error)
    return {"id": uid, "status": status, "skill_sha256": after_id}


def history(user: dict, group: str, backend: str, connection_id: str) -> dict:
    config = packages_service.profile(user, group, backend, connection_id)
    with open_jira_agent_db() as conn:
        return {"updates": skills_repo.list_skill_updates(conn, identity(config.endpoint))}


async def reconcile(user: dict, group: str, backend: str, connection_id: str, uid: str) -> dict:
    config = packages_service.profile(user, group, backend, connection_id)
    with open_jira_agent_db() as conn:
        row = skills_repo.get_skill_update(conn, uid, identity(config.endpoint))
    if not row or row["status"] != "uncertain":
        raise ApiError(409, "该记录不需要核对")
    async with jira_executor.create_client(config, client_name="skill_update_check") as client:
        parent_root = config.workspace_root.rstrip("/").rsplit("/", 1)[0]
        await knowledge_update.idle(client, config.executor_backend, parent_root)
        actual, data = await packages_service.actual(config)
        key = packs.digest(actual)
        if key not in (row["before_id"], row["after_id"]):
            raise ApiError(409, "当前内容与更新前后都不一致，请下载核对并人工恢复")
        await knowledge_runtime.check_loaded(
            client, parent_root, config.executor_backend, data["root"], actual
        )
        await knowledge_update.run_operation(client, data["root"], uid, "finalize")
    with open_jira_agent_db() as conn, transaction(conn):
        skills_repo.finalize_uncertain_update(
            conn, uid, "succeeded" if key == row["after_id"] else "failed"
        )
    return history(user, group, backend, connection_id)


def backup_zip(uid: str) -> bytes:
    with open_jira_agent_db() as conn:
        row = skills_repo.get_skill_update(conn, uid)
    if not row:
        raise ValueError("更新记录不存在")
    return bytes(packs.download(packs.load(row["before_id"])))
