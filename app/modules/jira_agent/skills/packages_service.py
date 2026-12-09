"""Upload, compare and freeze the knowledge used by a learning task."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sqlite3
from pathlib import PurePosixPath
from typing import Any

from app.core.api.errors import ApiError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import new_id, transaction
from app.core.timeutil import beijing_timestamp
from app.integrations.agent_runtime import jira_executor
from app.modules.jira_agent.shared import connections_repo, connections_service
from app.modules.jira_agent.skills import repo as skills_repo
from app.modules.jira_agent.skills.knowledge import pack as packs
from app.modules.jira_agent.skills.knowledge import service as knowledge_service


def profile(user: dict, group: str, backend: str = "", connection_id: str = "") -> Any:
    connections_service.authorize_rm(user)
    groups = connections_service.attach(connections_service.configured_groups())
    if group not in groups:
        raise ApiError(404, "数字员工组不存在")
    if not backend:
        with open_jira_agent_db() as conn:
            saved = connections_repo.model_defaults(conn, group)
        backend = saved["executor_backend"] if saved else groups[group].executor_backend
        connection_id = saved["connection_id"] if saved else groups[group].connection_id
    return jira_executor.select(groups[group], backend, connection_id)


def target(config: Any) -> dict:
    return {
        "backend": config.executor_backend,
        "connection_id": config.connection_id,
        "endpoint": config.endpoint,
        "workspace_root": config.workspace_root,
    }


def upload(user: dict, group: str, filename: str, data: bytes) -> dict:
    connections_service.authorize_rm(user)
    profile(user, group)
    pack = packs.read_zip(data)
    key = packs.save(pack)
    uid = new_id("jsu")
    clean_name = PurePosixPath(filename or "skill.zip").name
    with open_jira_agent_db() as conn, transaction(conn):
        skills_repo.insert_upload(
            conn,
            upload_id=uid,
            agent_group=group,
            created_by=user["username"],
            created_at=beijing_timestamp(),
            filename=clean_name[:200],
            pack_id=key,
        )
    return {
        "id": uid,
        "pack_id": key,
        "filename": clean_name,
        "files": len(pack["hashes"]),
    }


def get(
    user: dict,
    uid: str,
    group: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict:
    if conn is None:
        with open_jira_agent_db() as db:
            return get(user, uid, group, db)
    row = skills_repo.get_upload(conn, uid)
    if not row or row["created_by"] != user["username"] or (group and row["agent_group"] != group):
        raise ApiError(404, "上传的 Skill 包不存在，请重新上传")
    return row


async def actual(config: Any) -> tuple[dict, dict]:
    data = await knowledge_service._read(config, "archive")
    pack = packs.from_bytes(
        {p: base64.b64decode(v, validate=True) for p, v in data["files"].items()},
        data["modes"],
    )
    return pack, data


async def compare(user: dict, uid: str, backend: str = "", connection_id: str = "") -> dict:
    row = get(user, uid)
    config = profile(user, row["agent_group"], backend, connection_id)
    record: dict = {
        "target": target(config),
        "captured_at": beijing_timestamp(),
        "actual_id": "",
        "error": "",
        "changes": [],
    }
    try:
        pack, _ = await actual(config)
        record["actual_id"] = await asyncio.to_thread(packs.save, pack)
        record["changes"] = await asyncio.to_thread(packs.compare, pack, packs.load(row["pack_id"]))
    except (ValueError, RuntimeError, OSError, TimeoutError):
        record["error"] = "未能读取分析服务当前 Skill，请重试，或明确选择仅使用上传包。"
    with open_jira_agent_db() as conn, transaction(conn):
        if get(user, uid, conn=conn)["job_id"]:
            raise ApiError(409, "该包已用于学习，请重新上传以开始新任务")
        skills_repo.set_upload_comparison(conn, uid, json.dumps(record, ensure_ascii=False))
    return {
        **record,
        "pack_id": row["pack_id"],
        "matched": bool(record["actual_id"] == row["pack_id"]),
        "comparison_id": fingerprint(record),
    }


def fingerprint(record: dict) -> str:
    return hashlib.sha256(
        json.dumps(record, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def freeze(
    conn: sqlite3.Connection,
    user: dict,
    group: str,
    uid: str,
    comparison_id: str,
    choice: str,
) -> dict:
    row = get(user, uid, group, conn)
    if row["job_id"]:
        raise ApiError(409, "每次新建学习任务都需要重新上传 Skill 包")
    record = json.loads(row["comparison_json"])
    if not record or fingerprint(record) != comparison_id:
        raise ApiError(409, "请先比对上传包与分析服务的 Skill")
    chosen = record["target"]
    config = profile(user, group, chosen["backend"], chosen["connection_id"])
    if target(config) != chosen:
        raise ApiError(409, "分析服务连接已改变，请重新比对")
    if record["error"] and choice != "upload_only":
        raise ApiError(409, "请重试读取，或明确选择仅使用上传包")
    if record["changes"] and choice != "uploaded":
        raise ApiError(409, "上传包与部署内容不同，请确认以上传包为学习基线")
    return {
        "kind": "upload",
        "pack_id": row["pack_id"],
        "commit": "upload:" + row["pack_id"],
        "name": row["filename"],
        "scope": ".agents/skills/hpc-jira-agent",
        "directory": "",
        "upload_id": uid,
        "comparison": {
            **record,
            "changes": [{k: c[k] for k in ("path", "status")} for c in record["changes"]],
        },
        "choice": choice,
    }


def learning(source: dict) -> dict:
    target_pack = packs.snapshot(source)
    record = source["comparison"]
    actual_pack = (
        packs.load(record["actual_id"]) if record["actual_id"] else {"files": {}, "hashes": {}}
    )

    def reference(pack: dict, key: str) -> dict:
        return {
            **{k: v for k, v in pack.items() if k != "binary"},
            "pack_id": key,
            "binary_files": {p: pack["hashes"][p] for p in pack.get("binary", {})},
        }

    return {
        "repository": reference(target_pack, source["pack_id"]),
        "analysis": reference(actual_pack, record["actual_id"]),
        "repository_only": not bool(record["actual_id"]),
        "differences": [c["path"] for c in record["changes"]],
        "captured_at": record["captured_at"],
    }
