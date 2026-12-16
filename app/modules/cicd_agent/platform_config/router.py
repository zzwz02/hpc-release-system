"""Thin router for CICD Agent repro nodes/agents, known-fault rules, and notifications."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query
from datetime import date
from fastapi.responses import JSONResponse

from app.modules.cicd_agent.deps import (
    require_jenkins_access,
    require_known_fault_manager,
    require_node_manager,
    require_repro_manager,
    require_operations_manager,
)
from app.modules.cicd_agent.platform_config import service
from app.modules.cicd_agent.platform_config.domain import (
    DingTalkBindingAction,
    DingTalkBindingCodeRequest,
    FailureNotificationPreferenceUpdate,
)

router = APIRouter(prefix="/api/cicd-agent", tags=["cicd-agent"])


@router.get("/operations/status")
def operations_status(user: dict = Depends(require_operations_manager)) -> JSONResponse:
    return service.operations_status(user)


@router.get("/operations/notifications")
def notification_records(date_from: date | None = None, date_to: date | None = None,
                         kind: str = Query(default="", max_length=30), status: str = Query(default="", max_length=30),
                         account: str = Query(default="", max_length=255), page: int = Query(default=1, ge=1),
                         page_size: int = Query(default=20, ge=1, le=100),
                         user: dict = Depends(require_operations_manager)) -> JSONResponse:
    return service.notification_records(dict(date_from=date_from, date_to=date_to, kind=kind, status=status,
                                             account=account, page=page, page_size=page_size), user)


@router.get("/operations/notifications/{kind}/{key}")
def notification_detail(kind: str, key: str, user: dict = Depends(require_operations_manager)) -> JSONResponse:
    return service.notification_detail(kind, key, user)


@router.post("/operations/notifications/{kind}/{key}/retry")
def notification_retry(kind: str, key: str, payload: dict,
                       user: dict = Depends(require_operations_manager)) -> JSONResponse:
    return service.notification_retry(kind, key, payload, user)


@router.get("/repro-nodes")
def list_repro_nodes(user: dict = Depends(require_node_manager)) -> JSONResponse:
    return service.list_repro_nodes(user)


@router.put("/repro-nodes")
def save_repro_nodes(
    payload: Any = Body(...),
    user: dict = Depends(require_node_manager),
) -> JSONResponse:
    return service.save_repro_nodes(payload, user)


@router.post("/repro-nodes/check")
def check_repro_node(
    payload: Any = Body(...),
    user: dict = Depends(require_node_manager),
) -> JSONResponse:
    return service.check_repro_node(payload, user)


@router.get("/repro-nodes/history")
def repro_node_history(user: dict = Depends(require_node_manager)) -> JSONResponse:
    return service.repro_node_history(user)


@router.get("/repro-agents")
def list_repro_agents(user: dict = Depends(require_repro_manager)) -> JSONResponse:
    return service.list_repro_agents(user)


@router.post("/repro-agents")
def create_repro_agent(
    payload: dict,
    user: dict = Depends(require_repro_manager),
) -> JSONResponse:
    return service.create_repro_agent(payload, user)


@router.post("/repro-agents/discover-models")
def discover_repro_agent_models(
    payload: Any = Body(...),
    user: dict = Depends(require_repro_manager),
) -> JSONResponse:
    return service.discover_repro_agent_models(payload, user)


@router.put("/repro-agents/{agent_id}")
def update_repro_agent(
    agent_id: str,
    payload: dict,
    user: dict = Depends(require_repro_manager),
) -> JSONResponse:
    return service.update_repro_agent(agent_id, payload, user)


@router.delete("/repro-agents/{agent_id}")
def delete_repro_agent(
    agent_id: str,
    payload: Any = Body(...),
    user: dict = Depends(require_repro_manager),
) -> JSONResponse:
    return service.delete_repro_agent(agent_id, payload, user)


@router.post("/repro-agents/{agent_id}/{action}")
def repro_agent_action(
    agent_id: str,
    action: str,
    payload: dict,
    user: dict = Depends(require_repro_manager),
) -> JSONResponse:
    return service.repro_agent_action(agent_id, action, payload, user)


@router.get("/repro-agents/{agent_id}/history")
def repro_agent_history(
    agent_id: str,
    user: dict = Depends(require_repro_manager),
) -> JSONResponse:
    return service.repro_agent_history(agent_id, user)


@router.get("/known-fault-rules")
def known_fault_rules(
    include_deleted: bool = False,
    user: dict = Depends(require_known_fault_manager),
) -> JSONResponse:
    return service.known_fault_rules(include_deleted, user)


@router.post("/known-fault-rules")
def create_known_fault_rule(
    payload: dict,
    user: dict = Depends(require_known_fault_manager),
) -> JSONResponse:
    return service.create_known_fault_rule(payload, user)


@router.post("/known-fault-rules/scope-options")
def known_fault_scope_options(
    payload: dict,
    user: dict = Depends(require_known_fault_manager),
) -> JSONResponse:
    return service.known_fault_scope_options(payload, user)


@router.put("/known-fault-rules/{rule_id}")
def update_known_fault_rule(
    rule_id: int,
    payload: dict,
    user: dict = Depends(require_known_fault_manager),
) -> JSONResponse:
    return service.update_known_fault_rule(rule_id, payload, user)


@router.get("/known-fault-rules/{rule_id}/history")
def known_fault_rule_history(
    rule_id: int,
    user: dict = Depends(require_known_fault_manager),
) -> JSONResponse:
    return service.known_fault_rule_history(rule_id, user)


@router.delete("/known-fault-rules/{rule_id}")
def delete_known_fault_rule(
    rule_id: int,
    payload: dict,
    user: dict = Depends(require_known_fault_manager),
) -> JSONResponse:
    return service.delete_known_fault_rule(rule_id, payload, user)


@router.post("/known-fault-rules/{rule_id}/{action}")
def apply_known_fault_rule(
    rule_id: int,
    action: Literal["preview", "apply"],
    payload: dict,
    user: dict = Depends(require_known_fault_manager),
) -> JSONResponse:
    return service.apply_known_fault_rule(rule_id, action, payload, user)


@router.get("/failure-notifications/dingtalk")
def dingtalk_binding(user: dict = Depends(require_jenkins_access)) -> JSONResponse:
    return service.dingtalk_binding(user)


@router.post("/failure-notifications/dingtalk/code")
def dingtalk_binding_code(
    payload: DingTalkBindingCodeRequest,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    del payload
    return service.dingtalk_binding_code(user)


@router.post("/failure-notifications/dingtalk")
def change_dingtalk_binding(
    payload: DingTalkBindingAction,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.change_dingtalk_binding(payload, user)


@router.get("/failure-notifications/preferences")
def failure_notification_preference(
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.failure_notification_preference(user)


@router.post("/failure-notifications/preferences")
def update_failure_notification_preference(
    payload: FailureNotificationPreferenceUpdate,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return service.update_failure_notification_preference(payload, user)


@router.get("/operations/build-interceptions")
def build_interceptions(date_from: date | None = None, date_to: date | None = None,
                        job: str = Query(default="", max_length=255), app: str = Query(default="", max_length=255),
                        version: str = Query(default="", max_length=255), reason: str = Query(default="", max_length=30),
                        page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100),
                        user: dict = Depends(require_operations_manager)) -> JSONResponse:
    return service.build_records(dict(date_from=date_from, date_to=date_to, job=job, app=app, version=version,
                                      reason=reason, page=page, page_size=page_size), user)


@router.get("/operations/build-retention")
def build_retention(user: dict = Depends(require_operations_manager)) -> JSONResponse:
    return service.build_retention(user)


@router.post("/operations/build-retention")
def save_build_retention(payload: dict, user: dict = Depends(require_operations_manager)) -> JSONResponse:
    return service.build_retention(user, payload)
