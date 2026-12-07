"""Application service for CICD Agent repro nodes/agents, rules, and notifications."""

from __future__ import annotations

import urllib.parse
from typing import Any

from fastapi.responses import JSONResponse

from app.core.api.errors import NotFoundError
from app.modules.cicd_agent import proxy
from app.modules.cicd_agent.platform_config.domain import (
    DingTalkBindingAction,
    FailureNotificationPreferenceUpdate,
)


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
