"""Execution machine CRUD for JIRA agent groups."""

from __future__ import annotations

import sqlite3

from app.core.api.errors import ApiError, AuthzError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.modules.jira_agent.conversations.repo import machine_repo
from app.modules.jira_agent.shared import group_config, issue_access
from app.modules.jira_agent.shared.domain import config as domain_config

MAX_MACHINE_DESCRIPTION = 500


def _check_rm(user: dict) -> None:
    if not issue_access.is_rm(user):
        raise AuthzError("只有 RM 可以维护系统机器列表")


def _machine_fields(body: dict) -> tuple[str, str]:
    target = domain_config.parse_ssh_target(body.get("ssh_target") or "")
    description = (body.get("description") or "").strip()
    if len(description) > MAX_MACHINE_DESCRIPTION:
        raise ValueError(f"说明不能超过 {MAX_MACHINE_DESCRIPTION} 字")
    return target, description


def list_machines(user: dict, group: str = "") -> dict:
    groups = group_config.load_groups()
    with open_jira_agent_db() as conn:
        machines = machine_repo.list_machines(conn, group or None)
    return {
        "groups": [{"name": g.name, "display_name": g.display_name} for g in groups.values()],
        "machines": machines,
        "can_manage": issue_access.is_rm(user),
    }


def create_machine(user: dict, body: dict) -> dict:
    _check_rm(user)
    group = (body.get("agent_group") or "").strip()
    if group not in group_config.load_groups():
        raise ValueError("请选择已配置的数字员工组")
    target, description = _machine_fields(body)
    with open_jira_agent_db() as conn:
        try:
            with transaction(conn):
                machine = machine_repo.create_machine(
                    conn,
                    agent_group=group,
                    ssh_target=target,
                    description=description,
                    created_by=user["username"],
                )
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, f"{group} 已有机器 {target}") from exc
        return {"machine": machine}


def update_machine(user: dict, machine_id: str, body: dict) -> dict:
    _check_rm(user)
    target, description = _machine_fields(body)
    with open_jira_agent_db() as conn:
        try:
            with transaction(conn):
                if not machine_repo.update_machine(
                    conn, machine_id, ssh_target=target, description=description
                ):
                    raise ApiError(404, "机器不存在")
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, f"已有机器 {target}") from exc
        return {"machine": machine_repo.get_machine(conn, machine_id)}


def delete_machine(user: dict, machine_id: str) -> dict:
    _check_rm(user)
    with open_jira_agent_db() as conn:
        with transaction(conn):
            if not machine_repo.delete_machine(conn, machine_id):
                raise ApiError(404, "机器不存在")
        return {"ok": True}
