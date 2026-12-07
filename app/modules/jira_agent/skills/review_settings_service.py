"""Independent, website-managed learning and evaluation defaults."""

from __future__ import annotations

import json
from dataclasses import replace

from app.core import runtime_config
from app.core.api.errors import ApiError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.integrations.agent_runtime import jira_executor
from app.modules.jira_agent.shared import connections_service, models_service
from app.modules.jira_agent.skills import repo as skills_repo

PURPOSES = ("learning", "evaluation")


def _check(purpose: str) -> None:
    if purpose not in PURPOSES:
        raise ValueError("未知服务用途")


def get_row(name: str, purpose: str) -> dict | None:
    _check(purpose)
    with open_jira_agent_db() as conn:
        return skills_repo.get_review_default(conn, name, purpose)


def resolve(name: str, purpose: str, saved: dict | None = None) -> tuple:
    """Resolve credentials separately from the immutable, secret-free task binding."""
    _check(purpose)
    row = get_row(name, purpose) if saved is None else None
    section = runtime_config.section("jira_" + purpose + ":" + name)
    if saved is not None:
        values = saved
    elif row:
        values = json.loads(row["config_json"])
    else:
        timeout = (
            runtime_config.required_int(
                "jira_" + purpose + ":" + name, section, "TURN_TIMEOUT_SECONDS"
            )
            if section
            else 3600
        )
        if section and timeout < 60:
            raise runtime_config.ConfigError(
                f"release_system.conf [jira_{purpose}:{name}] TURN_TIMEOUT_SECONDS 至少为 60"
            )
        values = {
            "connection_id": "configured-" + purpose + "-codex",
            "backend": "codex",
            "model": section.get("MODEL", ""),
            "model_provider": "",
            "effort": section.get("REASONING_EFFORT", ""),
            "timeout": timeout,
        }
    if values["timeout"] < 60:
        raise ValueError("任务超时至少为 60 秒")
    if purpose == "evaluation" and (not values.get("model") or not values.get("effort")):
        raise ValueError("请在平台配置中设置 AI 初评的模型和思考深度")
    key = values.get("connection_id", "configured-" + purpose + "-codex")
    profile = next(
        (p for p in connections_service.profiles(name, "review") if p.connection_id == key),
        None,
    )
    if profile is None:
        label = "知识学习" if purpose == "learning" else "AI 初评"
        raise ValueError(f"尚未配置{label}服务，请在平台配置中设置")
    connections_service.validate_review(name, profile)
    if saved and (
        (values.get("endpoint") and profile.endpoint != values["endpoint"])
        or profile.executor_backend != values.get("backend", "codex")
    ):
        raise ValueError("本任务绑定的服务已改变，不能将原会话发送到另一实例")
    profile = replace(
        profile,
        model=values["model"],
        model_provider=values.get("model_provider", ""),
        workspace_root=values.get("root") or profile.workspace_root,
        opencode_agent=values.get("opencode_agent", profile.opencode_agent),
        opencode_provider=values.get("opencode_provider", profile.opencode_provider),
    )
    config = {
        **values,
        "backend": profile.executor_backend,
        "connection_id": profile.connection_id,
        "endpoint": profile.endpoint,
        "root": profile.workspace_root,
        "opencode_agent": profile.opencode_agent,
        "opencode_provider": profile.opencode_provider,
    }
    return profile, config


def view(user: dict, name: str, purpose: str) -> dict:
    connections_service.authorize_rm(user)
    row = get_row(name, purpose)
    try:
        _, config = resolve(name, purpose)
    except (ValueError, runtime_config.ConfigError) as exc:
        if row:
            config = json.loads(row["config_json"])
        else:
            config = {
                "backend": "codex",
                "connection_id": "",
                "model": "",
                "model_provider": "",
                "effort": "",
                "timeout": 3600,
            }
        return {**config, "revision": row["revision"] if row else 0, "error": str(exc)}
    return {**config, "revision": row["revision"] if row else 0, "error": ""}


async def catalog(user: dict, name: str, connection_id: str) -> dict:
    connections_service.authorize_rm(user)
    profile = next(
        (
            p
            for p in connections_service.profiles(name, "review")
            if p.connection_id == connection_id
        ),
        None,
    )
    if profile is None:
        raise ApiError(404, "服务连接不存在")
    connections_service.validate_review(name, profile)
    async with jira_executor.create_client(profile) as client:
        return (await models_service.read_catalog(client, replace(profile, model=""))).view()


async def save(user: dict, name: str, purpose: str, body: dict) -> dict:
    connections_service.authorize_rm(user)
    _check(purpose)
    profile = next(
        (
            p
            for p in connections_service.profiles(name, "review")
            if p.connection_id == body["connection_id"]
        ),
        None,
    )
    if profile is None or profile.executor_backend != body["backend"]:
        raise ValueError("请选择有效的服务连接")
    connections_service.validate_review(name, profile)
    async with jira_executor.create_client(profile) as client:
        models = await models_service.read_catalog(client, replace(profile, model=""))
    provider = body["model_provider"] or models.default_provider
    model, effort = models.select(provider, body["model"], body["effort"])
    config = {
        "backend": profile.executor_backend,
        "connection_id": profile.connection_id,
        "model_provider": provider,
        "model": model,
        "effort": effort,
        "timeout": body["timeout"],
    }
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        current_revision = skills_repo.get_review_default_revision(conn, name, purpose)
        if current_revision != body["revision"]:
            raise ApiError(409, "设置已被修改，请重新读取后保存")
        skills_repo.upsert_review_default(
            conn,
            agent_group=name,
            purpose=purpose,
            config_json=json.dumps(config),
            revision=body["revision"] + 1,
            updated_by=user["username"],
            updated_at=beijing_timestamp(),
        )
    return view(user, name, purpose)
