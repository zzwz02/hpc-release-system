"""Bounded B->execution-host probes and transactionally consumed submission receipts."""

from __future__ import annotations

import asyncio
import base64
import json
import shlex
import sqlite3
import time
from typing import Any

from app.core.api.errors import ApiError, AuthzError
from app.core.config import PROJECT_ROOT
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import dumps_json, new_id, transaction
from app.core.timeutil import beijing_timestamp
from app.integrations.agent_runtime import jira_executor
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError
from app.modules.jira_agent.shared import (
    connections_repo,
    connections_service,
    group_config,
    issue_access,
    preflight_repo,
)
from app.modules.jira_agent.shared.domain import config as domain_config
from app.modules.jira_agent.shared.domain import execution as domain_execution
from app.modules.jira_agent.shared.ssh_key_service import KeySessionManager

PROBE_TIMEOUT_MS = 20_000
PROBE_CONCURRENCY = 4
RECEIPT_SECONDS = 600
PROBE_SCRIPT = (PROJECT_ROOT / "app/resources/jira_agent/check_dataset.py").read_text(
    encoding="utf-8"
)


def policy_hash(group: domain_config.AgentGroup) -> str:
    return domain_execution.digest(
        {
            "backend": group.executor_backend,
            "endpoint": group.endpoint,
            "workspace": group.workspace_root,
            "agent": group.opencode_agent,
            "key": group.ssh_key_path,
            "dataset": group.dataset_policy,
        }
    )


def test_scope(conn: sqlite3.Connection, kind: str, body: dict) -> dict:
    if kind == "test":
        case_id = preflight_repo.get_test_version_case_id(conn, body["version_id"])
        if case_id is None or case_id != body["case_id"]:
            raise ApiError(404, "测试用例版本不存在")
        return {"kind": kind, "versions": [[body["case_id"], body["version_id"]]]}
    cases = preflight_repo.list_latest_test_cases(conn)
    selected = body.get("case_ids") or [row["id"] for row in cases]
    available = {row["id"]: row["version_id"] for row in cases}
    if not selected or len(selected) > 100 or len(selected) != len(set(selected)):
        raise ValueError("请选择 1 至 100 个不重复用例")
    if set(selected) - available.keys():
        raise ApiError(404, "所选测试用例不存在")
    return {"kind": "suite", "versions": [[key, available[key]] for key in selected]}


async def prepare(
    user: dict,
    body: dict,
    *,
    ssh_sessions: KeySessionManager,
) -> tuple:
    context = body["context"]
    kind = context.get("kind")
    group = group_config.load_groups().get(body["agent_group"])
    if not group:
        raise ApiError(404, "数字员工组不存在")
    group = connections_service.execution_group(user, group, body.get("executor_backend", ""))
    with open_jira_agent_db() as conn:
        if kind == "jira":
            issue = await issue_access.fetch_issue(context.get("issue_key", ""))
            if not issue_access.can_view_issue(user):
                raise ApiError(404, "JIRA 工单不存在或无权访问")
            issue_access.check_actor(user, issue)
            owner = issue_access.assignee_name(issue)
            if not owner:
                raise ApiError(409, "工单没有 assignee")
            if (
                domain_config.group_for_issue(group_config.load_groups(), issue["components"]).name
                != group.name
            ):
                raise ApiError(409, "工单所属分析组已变化")
            scope = {"kind": "jira", "issue_key": issue["key"], "owner": owner.casefold()}
        elif kind in ("test", "suite"):
            if not issue_access.is_rm(user):
                raise AuthzError("只有 RM 可以启动测试")
            scope = test_scope(conn, kind, context)
        else:
            raise ValueError("无效的预检查用途")

        config = domain_execution.normalize(body["execution"])
        targets = (
            config["targets"]
            if config["mode"] == "custom"
            else [
                {"target": m["ssh_target"], "purpose": m["description"]}
                for m in connections_repo.list_machines(conn, group.name)
            ]
        )
        if not targets:
            raise ApiError(409, "系统机器列表为空，请联系 RM 添加机器，或自填 user@host")
        key_ids = body.get("key_sessions") or {}
        proofs = {}
        for item in config["targets"]:
            target = item["target"]
            session_id = key_ids.get(target, "")
            session = ssh_sessions.validate(user, session_id, group, target)
            if preflight_repo.key_claim_exists(conn, session_id):
                raise ApiError(409, f"{target} 的公钥验证已用于其他交单，请重新验证")
            proofs[target] = {
                "id": session_id,
                "expires_at": time.time()
                + max(0.0, RECEIPT_SECONDS - (time.monotonic() - session.finished)),
            }
    return group, scope, config, targets, proofs


async def probe(group: domain_config.AgentGroup, target: str) -> dict:
    failed = {
        "status": "fail",
        "code": "ssh_failed",
        "message": "无法从服务器 B 免密登录",
    }
    unknown = {
        "status": "unknown",
        "code": "not_checked",
        "message": "SSH 未通过，未检查数据",
    }
    result: dict = {
        "target": target,
        "ssh": failed,
        "dataset": unknown,
        "checked_at": beijing_timestamp(),
    }
    argv = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if group.ssh_key_path:
        argv += ["-i", group.ssh_key_path]
    argv += [target]
    try:
        async with jira_executor.create_client(group, open_timeout=5, request_timeout=30) as client:
            login = await client.exec_command([*argv, "true"], timeout_ms=PROBE_TIMEOUT_MS)
            if login.get("exitCode") != 0:
                result["ssh"] = {
                    **failed,
                    "message": (login.get("stderr") or failed["message"])[:500],
                }
                return result
            result["ssh"] = {"status": "pass", "code": "connected", "message": "免密登录通过"}
            policy = group.dataset_policy or domain_execution.dataset_policy({})
            if not policy["path"]:
                result["dataset"] = {
                    "status": "unknown",
                    "code": "not_configured",
                    "message": "未配置共享数据目录及检查标准",
                }
                return result
            encoded = base64.b64encode(json.dumps(policy).encode()).decode()
            remote = shlex.join(["python3", "-c", PROBE_SCRIPT, encoded])
            output = await client.exec_command([*argv, remote], timeout_ms=PROBE_TIMEOUT_MS)
            if output.get("exitCode") == 0:
                data = json.loads(output.get("stdout", "")[:65536])
                if (
                    not isinstance(data, dict)
                    or data.get("status") not in ("pass", "fail", "unknown")
                    or not isinstance(data.get("message"), str)
                ):
                    raise ValueError("invalid probe output")
                result["dataset"] = data
            else:
                result["dataset"] = {
                    "status": "unknown",
                    "code": "probe_failed",
                    "message": "数据检查超时或探测工具不可用",
                }
    except (TimeoutError, CodexAppServerError, ValueError, OSError):
        if result["ssh"]["status"] == "pass":
            result["dataset"] = {
                "status": "unknown",
                "code": "probe_failed",
                "message": "数据检查未完成，请重试",
            }
    return result


async def inspect(
    group: domain_config.AgentGroup,
    config: dict,
    targets: list[dict],
    on_result: Any = None,
) -> dict:
    semaphore = asyncio.Semaphore(PROBE_CONCURRENCY)

    async def one(item: dict) -> dict:
        async with semaphore:
            result = await probe(group, item["target"])
            result["purpose"] = item.get("purpose", "")
            if on_result:
                on_result(result)
            return result

    tasks = [asyncio.create_task(one(item)) for item in targets]
    try:
        results = await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return {
        "results": results,
        "dataset_path": group.dataset_policy.get("path", ""),
        "checked_at": beijing_timestamp(),
        **domain_execution.verdict(config, results),
    }


async def create(user: dict, prepared: tuple, on_result: Any = None) -> dict:
    group, scope, config, targets, proofs = prepared
    snapshot = (
        domain_execution.system_snapshot(targets)
        if config["mode"] == "auto"
        else await inspect(group, config, targets, on_result)
    )
    expires = min([time.time() + RECEIPT_SECONDS, *[p["expires_at"] for p in proofs.values()]])
    pid = new_id("jpf")
    with open_jira_agent_db() as conn, transaction(conn):
        preflight_repo.insert_preflight(
            conn,
            preflight_id=pid,
            username=user["username"].casefold(),
            agent_group=group.name,
            scope=scope,
            execution=config,
            snapshot=snapshot,
            proofs=proofs,
            policy_hash=policy_hash(group),
            expires_at=expires,
            created_at=beijing_timestamp(),
        )
    return {"id": pid, "execution": config, "snapshot": snapshot, "expires_at": expires}


def _submission_hash(body: dict) -> str:
    return domain_execution.digest({k: v for k, v in body.items() if k != "ssh_key_session_id"})


def previous(conn: sqlite3.Connection, user: dict, body: dict) -> dict | None:
    request_id = body.get("request_id", "")
    if not request_id:
        return None
    row = preflight_repo.get_preflight_by_request(conn, user["username"].casefold(), request_id)
    if row and row["submission_hash"] != _submission_hash(body):
        raise ApiError(409, "请求标识已用于不同内容，请重新提交")
    return row


def resolve(
    conn: sqlite3.Connection,
    user: dict,
    group: domain_config.AgentGroup,
    body: dict,
    scope: dict,
) -> dict:
    if not body.get("request_id"):
        raise ValueError("提交需要 request_id")
    if not body.get("preflight_id"):
        if (
            body.get("machine")
            or body.get("ssh_key_session_id")
            or body.get("acknowledged_issue_ids")
        ):
            raise ApiError(409, "请先完成执行机器与数据检查；旧页面请刷新")
        snapshot = domain_execution.system_snapshot(
            [
                {"target": m["ssh_target"], "purpose": m["description"]}
                for m in connections_repo.list_machines(conn, group.name)
            ]
        )
        if not snapshot["available_targets"]:
            raise ApiError(409, "系统机器列表为空，请联系 RM 添加机器，或自填 user@host")
        return {
            "id": new_id("jpf"),
            "agent_group": group.name,
            "scope_json": dumps_json(scope),
            "execution": domain_execution.normalize(),
            "snapshot": snapshot,
        }
    row = preflight_repo.get_preflight(
        conn, body.get("preflight_id", ""), user["username"].casefold()
    )
    if not row:
        raise ApiError(409, "请先完成执行机器与数据检查；旧页面请刷新")
    if row["consumed_by"] or row["expires_at"] <= time.time():
        raise ApiError(409, "预检查已使用或过期，请重新检查")
    if row["agent_group"] != group.name or json.loads(row["scope_json"]) != scope:
        raise ApiError(409, "预检查对应的工单、负责人或测试版本已变化，请重新检查")
    if row["policy_hash"] != policy_hash(group):
        raise ApiError(409, "服务器或数据检查配置已变化，请重新检查")
    config, snapshot = (
        json.loads(row["execution_json"]),
        json.loads(row["snapshot_json"]),
    )
    if body.get("machine") and body["machine"] != domain_execution.legacy_machine(config):
        raise ApiError(409, "提交机器与预检查清单不一致")
    for proof in json.loads(row["key_sessions_json"]).values():
        if preflight_repo.key_claim_exists(conn, proof["id"]):
            raise ApiError(409, "公钥验证已用于其他交单，请重新验证")
    if not snapshot["can_submit"]:
        raise ApiError(409, "必要机器的 SSH 检查未通过，请修改机器或重试")
    if snapshot["warning_ids"] and set(body.get("acknowledged_issue_ids", [])) != set(
        snapshot["warning_ids"]
    ):
        raise ApiError(409, "请确认本次检查的异常及执行限制")
    row.update(
        execution=config,
        snapshot={
            **snapshot,
            "acknowledged_issue_ids": body.get("acknowledged_issue_ids", []),
        },
    )
    return row


def consume(
    conn: sqlite3.Connection,
    user: dict,
    body: dict,
    receipt: dict,
    resource_id: str,
) -> None:
    if not body.get("preflight_id"):
        preflight_repo.insert_consumed_auto_preflight(
            conn,
            preflight_id=receipt["id"],
            username=user["username"].casefold(),
            agent_group=receipt["agent_group"],
            scope_json=receipt["scope_json"],
            execution=receipt["execution"],
            snapshot=receipt["snapshot"],
            created_at=beijing_timestamp(),
            consumed_by=resource_id,
            request_id=body["request_id"],
            submission_hash=_submission_hash(body),
        )
        return
    if not preflight_repo.consume_preflight(
        conn,
        consumed_by=resource_id,
        request_id=body["request_id"],
        submission_hash=_submission_hash(body),
        preflight_id=receipt["id"],
        now_ts=time.time(),
    ):
        raise ApiError(409, "预检查已使用或过期，请重新检查")
    try:
        for proof in json.loads(receipt["key_sessions_json"]).values():
            preflight_repo.insert_key_claim(conn, proof["id"], receipt["id"])
    except sqlite3.IntegrityError as exc:
        raise ApiError(409, "公钥验证已用于其他交单，请重新验证") from exc


async def refresh(
    group: domain_config.AgentGroup,
    conversation: dict,
    *,
    first_turn: bool,
) -> dict:
    config = domain_execution.configuration(conversation)
    old = json.loads(conversation.get("execution_snapshot_json") or "{}")
    if config["mode"] == "auto":
        with open_jira_agent_db() as conn:
            machines = connections_repo.list_machines(conn, group.name)
        if first_turn and old:
            machines = [m for m in machines if m["ssh_target"] in old.get("available_targets", [])]
        return domain_execution.system_snapshot(
            [{"target": m["ssh_target"], "purpose": m["description"]} for m in machines]
        )
    snapshot = await inspect(group, config, config["targets"])
    snapshot["acknowledged_issue_ids"] = old.get("acknowledged_issue_ids", [])
    return snapshot
