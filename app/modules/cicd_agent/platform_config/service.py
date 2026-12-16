"""Application service for CICD Agent repro nodes/agents, rules, and notifications."""

from __future__ import annotations

import urllib.parse
import subprocess
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

from fastapi.responses import JSONResponse

from app.core.api.errors import NotFoundError
from app.modules.cicd_agent import proxy
from app.modules.cicd_agent.platform_config.domain import (
    DingTalkBindingAction,
    FailureNotificationPreferenceUpdate,
)


def _workbench_version() -> str:
    try:
        root = Path(__file__).resolve().parents[4]
        version = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"],
            cwd=root, timeout=2, stderr=subprocess.DEVNULL).decode().strip()
        dirty = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", "."], cwd=root,
            timeout=2, stderr=subprocess.DEVNULL).returncode
        return version + ("（有本地修改）" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return "未知（部署目录无 Git 信息）"


WORKBENCH_VERSION = _workbench_version()


def operations_status(user: dict[str, Any]) -> JSONResponse:
    status_code, payload = proxy.request_agent_payload("GET", "/api/v1/cicd-operations/status", actor=user)
    if status_code != 200 or not isinstance(payload, dict) or not isinstance(payload.get("components"), list):
        payload = {"components": [{"key": "backend", "label": "CICD backend", "state": "unknown",
            "detail": f"状态接口不可用（HTTP {status_code}），请核对 backend 版本、服务和网关配置"}],
            "notification_issues": {}, "notes": ["backend 状态未读取成功，其他组件状态未知。"]}
    payload["components"].insert(0, {"key": "workbench", "label": "工作台 Python 服务", "state": "online",
        "detail": "当前工作台服务响应正常", "version": WORKBENCH_VERSION})
    payload.setdefault("checked_at", datetime.now(ZoneInfo("Asia/Shanghai")).isoformat())
    return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})


def notification_records(filters: dict[str, Any], user: dict[str, Any]) -> JSONResponse:
    query = urllib.parse.urlencode({k: str(v) for k, v in filters.items() if v is not None and v != ""})
    response = proxy.request_agent("GET", "/api/v1/cicd-operations/notifications", query=query, actor=user)
    response.headers["Cache-Control"] = "no-store"
    return response


def notification_detail(kind: str, key: str, user: dict[str, Any]) -> JSONResponse:
    response = proxy.request_agent("GET", "/api/v1/cicd-operations/notifications/" +
        urllib.parse.quote(kind, safe="") + "/" + urllib.parse.quote(key, safe=""), actor=user)
    response.headers["Cache-Control"] = "no-store"
    return response


def notification_retry(kind: str, key: str, payload: dict[str, Any], user: dict[str, Any]) -> JSONResponse:
    response = proxy.request_agent("POST", "/api/v1/cicd-operations/notifications/" +
        urllib.parse.quote(kind, safe="") + "/" + urllib.parse.quote(key, safe="") + "/retry", body=payload, actor=user)
    response.headers["Cache-Control"] = "no-store"
    return response


def list_repro_nodes(user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent("GET", "/api/v1/repro-nodes", actor=user)


def save_repro_nodes(payload: Any, user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent("PUT", "/api/v1/repro-nodes", body=payload, actor=user)


def check_repro_node(payload: Any, user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent("POST", "/api/v1/repro-nodes/check", body=payload, actor=user)


def repro_node_history(user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent("GET", "/api/v1/repro-nodes/history", actor=user)


def list_repro_agents(user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent("GET", "/api/v1/repro-agents", actor=user)


def create_repro_agent(payload: dict[str, Any], user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent("POST", "/api/v1/repro-agents", body=payload, actor=user)


def discover_repro_agent_models(payload: Any, user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent(
        "POST",
        "/api/v1/repro-agents/discover-models",
        body=payload,
        actor=user,
    )


def update_repro_agent(
    agent_id: str,
    payload: dict[str, Any],
    user: dict[str, Any],
) -> JSONResponse:
    return proxy.request_agent(
        "PUT",
        f"/api/v1/repro-agents/{urllib.parse.quote(agent_id, safe='')}",
        body=payload,
        actor=user,
    )


def delete_repro_agent(
    agent_id: str,
    payload: Any,
    user: dict[str, Any],
) -> JSONResponse:
    return proxy.request_agent(
        "DELETE",
        f"/api/v1/repro-agents/{urllib.parse.quote(agent_id, safe='')}",
        body=payload,
        actor=user,
    )


def repro_agent_action(
    agent_id: str,
    action: str,
    payload: dict[str, Any],
    user: dict[str, Any],
) -> JSONResponse:
    if action not in {"check", "select"}:
        raise NotFoundError("未知操作")
    return proxy.request_agent(
        "POST",
        f"/api/v1/repro-agents/{urllib.parse.quote(agent_id, safe='')}/{action}",
        body=payload,
        actor=user,
    )


def repro_agent_history(agent_id: str, user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent(
        "GET",
        f"/api/v1/repro-agents/{urllib.parse.quote(agent_id, safe='')}/history",
        actor=user,
    )


def known_fault_rules(include_deleted: bool, user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent(
        "GET",
        "/api/v1/known-fault-rules",
        query="include_deleted=true" if include_deleted else "",
        actor=user,
    )


def create_known_fault_rule(payload: dict[str, Any], user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent("POST", "/api/v1/known-fault-rules", body=payload, actor=user)


def known_fault_scope_options(payload: dict[str, Any], user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent(
        "POST",
        "/api/v1/known-fault-rules/scope-options",
        body=payload,
        actor=user,
    )


def update_known_fault_rule(
    rule_id: int,
    payload: dict[str, Any],
    user: dict[str, Any],
) -> JSONResponse:
    return proxy.request_agent(
        "PUT",
        f"/api/v1/known-fault-rules/{rule_id}",
        body=payload,
        actor=user,
    )


def known_fault_rule_history(rule_id: int, user: dict[str, Any]) -> JSONResponse:
    return proxy.request_agent(
        "GET",
        f"/api/v1/known-fault-rules/{rule_id}/history",
        actor=user,
    )


def delete_known_fault_rule(
    rule_id: int,
    payload: dict[str, Any],
    user: dict[str, Any],
) -> JSONResponse:
    return proxy.request_agent(
        "DELETE",
        f"/api/v1/known-fault-rules/{rule_id}",
        body=payload,
        actor=user,
    )


def apply_known_fault_rule(
    rule_id: int,
    action: str,
    payload: dict[str, Any],
    user: dict[str, Any],
) -> JSONResponse:
    return proxy.request_agent(
        "POST",
        f"/api/v1/known-fault-rules/{rule_id}/{action}",
        body=payload,
        actor=user,
    )


def dingtalk_binding(user: dict[str, Any]) -> JSONResponse:
    response = proxy.request_agent(
        "GET",
        "/api/v1/failure-notifications/dingtalk",
        query=urllib.parse.urlencode({"actor_user": user["username"]}),
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def dingtalk_binding_code(user: dict[str, Any]) -> JSONResponse:
    response = proxy.request_agent(
        "POST",
        "/api/v1/failure-notifications/dingtalk/code",
        body={"actor_user": user["username"]},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def change_dingtalk_binding(
    payload: DingTalkBindingAction,
    user: dict[str, Any],
) -> JSONResponse:
    response = proxy.request_agent(
        "POST",
        "/api/v1/failure-notifications/dingtalk",
        body={"actor_user": user["username"], "action": payload.action},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def failure_notification_preference(user: dict[str, Any]) -> JSONResponse:
    response = proxy.request_agent(
        "GET",
        "/api/v1/failure-notifications/preferences",
        query=urllib.parse.urlencode({"actor_user": user["username"]}),
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def update_failure_notification_preference(
    payload: FailureNotificationPreferenceUpdate,
    user: dict[str, Any],
) -> JSONResponse:
    response = proxy.request_agent(
        "POST",
        "/api/v1/failure-notifications/preferences",
        body={"actor_user": user["username"], "enabled": payload.enabled},
    )
    response.headers["Cache-Control"] = "no-store"
    return response



def build_records(filters: dict, user: dict) -> JSONResponse:
    query = urllib.parse.urlencode({k: str(v) for k, v in filters.items() if v is not None and v != ""})
    response = proxy.request_agent("GET", "/api/v1/cicd-operations/build-interceptions", query=query, actor=user)
    response.headers["Cache-Control"] = "no-store"
    return response


def build_retention(user: dict, payload: dict | None = None) -> JSONResponse:
    response = proxy.request_agent("GET" if payload is None else "POST", "/api/v1/cicd-operations/build-retention",
                                   body=payload, actor=user)
    response.headers["Cache-Control"] = "no-store"
    return response
