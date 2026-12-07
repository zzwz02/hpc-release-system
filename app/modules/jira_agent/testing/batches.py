"""Cross-case submission is atomic; preparation is a recoverable background step."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from app.core.api.errors import ApiError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import dumps_json, new_id, transaction
from app.core.timeutil import beijing_timestamp
from app.modules.jira_agent.conversations import conversation_service
from app.modules.jira_agent.conversations.repo import event_repo, turn_repo
from app.modules.jira_agent.learning import repo as learning_repo
from app.modules.jira_agent.shared import (
    connections_service,
    group_config,
    preflight_service,
)
from app.modules.jira_agent.skills import candidates_service
from app.modules.jira_agent.testing import evaluation_repo, service
from app.modules.jira_agent.testing import repo as testing_repo
from app.modules.jira_agent.testing.domain import scoring
from app.modules.jira_agent.testing.domain import testing as domain

if TYPE_CHECKING:
    from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner


def occupied(conn: Any, ids: list[str]) -> set[str]:
    return testing_repo.occupied_cases(conn, ids)


async def submit(user: dict, body: dict) -> dict:
    request = {key: value for key, value in body.items() if key != "ssh_key_session_id"}
    request["username"] = user["username"]
    digest = domain.digest(request)
    with open_jira_agent_db() as conn:
        previous = testing_repo.get_suite_by_request_id(conn, body["request_id"])
    if previous:
        if previous["request_hash"] != digest:
            raise ApiError(409, "请求标识已被其他批次使用")
        return detail(previous["id"])
    group = group_config.load_groups().get(body["agent_group"])
    if not group:
        raise ValueError("请选择有效的分析组")
    group = connections_service.execution_group(user, group, body.get("executor_backend", ""))
    candidate = candidates_service.get(body["candidate_id"]) if body.get("candidate_id") else None
    selection = await conversation_service.model_choice(
        user, group.name, body, selected_group=group
    )
    sid = new_id("jts")
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        previous = testing_repo.get_suite_by_request_id(conn, body["request_id"])
        if previous:
            if previous["request_hash"] != digest:
                raise ApiError(409, "请求标识已被其他批次使用")
            sid = previous["id"]
        else:
            cases = testing_repo.cases(conn)
            selected = body.get("case_ids") or [row["id"] for row in cases]
            if not selected or len(selected) != len(set(selected)) or len(selected) > 100:
                raise ValueError("请选择 1 至 100 个不重复的用例")
            versions = {row["id"]: row for row in cases}
            if set(selected) - versions.keys():
                raise ApiError(404, "所选用例已不存在")
            conflicts = occupied(conn, selected)
            if conflicts:
                raise ApiError(
                    409,
                    "以下用例已有测试排队或执行中："
                    + "、".join(versions[key]["title"] for key in selected if key in conflicts),
                )
            scope = preflight_service.test_scope(conn, "suite", body)
            receipt = preflight_service.resolve(conn, user, group, body, scope)
            config = service.run_config(group, receipt, selection)
            if candidate:
                candidates_service.check(conn, candidate, group.name)
                config["candidate_id"] = candidate["id"]
            testing_repo.insert_suite(
                conn,
                sid=sid,
                request_id=body["request_id"],
                request_hash=digest,
                status="preparing",
                config_json=dumps_json(config),
                user_json=dumps_json({"username": user["username"]}),
                error="",
                created_at=beijing_timestamp(),
            )
            preflight_service.consume(conn, user, body, receipt, sid)
            for ordinal, case_id in enumerate(selected):
                testing_repo.insert_suite_item(
                    conn,
                    sid=sid,
                    case_id=case_id,
                    version_id=versions[case_id]["version_id"],
                    batch_id="",
                    ordinal=ordinal,
                )
            if candidate:
                learning_repo.add_validation(
                    conn,
                    candidate["job_id"],
                    sid,
                    [p["id"] for p in candidate["proposals"]],
                    "other",
                    "候选 skill 验证",
                    user["username"],
                )
    return detail(sid)


def detail(sid: str) -> dict:
    with open_jira_agent_db() as conn:
        suite = testing_repo.get_suite_summary(conn, sid)
        legacy = (
            testing_repo.get_legacy_batch_suite(conn, sid.removeprefix("legacy:"))
            if sid.startswith("legacy:")
            else None
        )
        if legacy:
            suite = {
                "id": sid,
                "status": "ready",
                "error": "",
                "created_at": legacy["created_at"],
                "config_json": legacy["config_json"],
            }
        if not suite:
            raise ApiError(404, "测试批次不存在")
        config = json.loads(suite.pop("config_json"))
        suite["executor_backend"] = config.get("executor_backend", "")
        suite["candidate_id"] = config.get("candidate_id", "")
        entries = (
            testing_repo.list_suite_items_with_title(conn, sid)
            if not legacy
            else [
                {
                    "case_id": legacy["case_id"],
                    "version_id": legacy["version_id"],
                    "title": legacy["title"],
                    "batch_id": legacy["id"],
                }
            ]
        )
        for entry in entries:
            batches = (
                testing_repo.batches(conn, entry["case_id"], entry["batch_id"])
                if entry["batch_id"]
                else []
            )
            entry["batch"] = next(iter(batches), None)
        runs = [run for entry in entries if entry["batch"] for run in entry["batch"]["runs"]]
        missing = sum(not entry["batch"] or not entry["batch"]["runs"] for entry in entries)
        suite.update(
            entries=entries,
            counts=evaluation_repo.counts(runs),
            total=len(runs) + missing,
            finished=sum(
                run["status"] not in ("queued", "running")
                and run["delivery_status"] != "collecting"
                for run in runs
            ),
        )
        suite["scores"] = scoring.statistics(runs, suite["total"])
        suite["ai_counts"] = {}
        for run in runs:
            review = run["evaluation"]
            key = (
                review["result"]["decision"]
                if review and review["status"] == "completed"
                else "evaluation_failed"
                if review and review["status"] == "failed"
                else "skipped"
                if review and review["status"] == "skipped"
                else "pending"
            )
            suite["ai_counts"][key] = suite["ai_counts"].get(key, 0) + 1
        if suite["status"] == "stopped" and missing:
            suite["counts"]["cancelled"] = suite["counts"].get("cancelled", 0) + missing
            suite["finished"] += missing
        elif missing:
            key = "preparation_failed" if suite["status"] == "failed" else "preparing"
            suite["counts"][key] = missing
        suite["evaluated"] = sum(
            bool(
                run["evaluation"]
                and run["evaluation"]["status"] in ("completed", "failed", "skipped")
            )
            for run in runs
        )
        suite["reviewed"] = sum(run["current"]["source"] == "human" for run in runs)
        suite["active"] = suite["status"] == "preparing" or any(
            run["status"] in ("queued", "running")
            or run["delivery_status"] == "collecting"
            or (
                run["evaluation"]
                and run["evaluation"]["status"] in ("awaiting", "queued", "running")
            )
            for run in runs
        )
        suite["phase"] = (
            "preparing"
            if suite["status"] == "preparing"
            else "preparation_failed"
            if suite["status"] == "failed"
            else "running"
            if any(
                run["status"] in ("queued", "running") or run["delivery_status"] == "collecting"
                for run in runs
            )
            else "evaluating"
            if suite["active"]
            else "stopped"
            if suite["status"] == "stopped"
            else "completed"
        )
        return suite


def listing() -> dict:
    with open_jira_agent_db() as conn:
        ids = testing_repo.list_suite_ids(conn)
    return {"suites": [detail(sid) for sid in ids]}


def stop(sid: str, *, runner: JiraAgentRunner) -> dict:
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        if not testing_repo.get_suite_summary(conn, sid):
            raise ApiError(404, "批次不存在")
        testing_repo.mark_suite_stopped(conn, sid)
        for row in testing_repo.list_queued_turns_for_suite(conn, sid):
            if turn_repo.cancel_queued_turn(conn, row["id"], "已停止后续测试"):
                event_repo.add_event(
                    conn,
                    conversation_id=row["conversation_id"],
                    turn_id=row["id"],
                    kind="status",
                    payload={"status": "cancelled", "text": "已停止后续测试"},
                )
    runner.wake()
    return detail(sid)


def retry(sid: str) -> dict:
    with open_jira_agent_db() as conn, transaction(conn):
        suite = testing_repo.get_suite(conn, sid)
        if not suite or suite["status"] != "failed":
            raise ApiError(409, "只有准备失败的批次可重试")
        ids = testing_repo.list_suite_case_ids(conn, sid)
        if occupied(conn, ids):
            raise ApiError(409, "用例已有其他测试，请等待结束")
        testing_repo.set_suite_preparing(conn, sid)
    return detail(sid)
