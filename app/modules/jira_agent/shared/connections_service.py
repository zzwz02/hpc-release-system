"""Website-managed executor connections; credentials never enter task snapshots."""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import threading
from dataclasses import replace
from typing import Any, cast
from urllib.parse import urlsplit

from app.core import runtime_config
from app.core.api.errors import ApiError, AuthzError, DomainValidationError
from app.core.config import settings
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import new_id, transaction
from app.integrations.agent_runtime import EXECUTOR_NAMES, jira_executor
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError
from app.modules.jira_agent.shared import connections_repo, models_service
from app.modules.jira_agent.shared.domain.config import AgentGroup, groups_from_sections
from app.modules.jira_agent.shared.issue_access import is_rm
from app.modules.jira_agent.skills.knowledge import service as knowledge_service

_KEY_LOCK = threading.Lock()
_CONFIGURED = "configured-opencode"


def _db() -> Any:
    return open_jira_agent_db()


def _cipher(create: bool = False) -> Any:
    from cryptography.fernet import Fernet

    path = settings.jira_agent_data_dir / "credentials" / "opencode.key"
    with _KEY_LOCK:
        if create and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with os.fdopen(
                os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                "wb",
            ) as stream:
                stream.write(Fernet.generate_key())
                stream.flush()
                os.fsync(stream.fileno())
        try:
            return Fernet(path.read_bytes())
        except (OSError, ValueError) as exc:
            raise ApiError(
                503,
                "服务授权加密密钥不可用，请恢复网站数据目录中的 credentials/opencode.key",
            ) from exc


def _decrypt(row: dict) -> str:
    from cryptography.fernet import InvalidToken

    try:
        return str(_cipher().decrypt(row["token_ciphertext"].encode()).decode())
    except (InvalidToken, UnicodeError) as exc:
        raise ApiError(
            503,
            "服务授权无法解密，请恢复与数据库配套的 credentials/opencode.key",
        ) from exc


def configured_groups() -> dict[str, AgentGroup]:
    return groups_from_sections(*runtime_config.agent_execution_sections())


def authorize_rm(user: dict) -> None:
    if not is_rm(user):
        raise AuthzError("只有 RM 可以管理服务连接")


def _profile(base: AgentGroup, row: dict) -> AgentGroup:
    config = json.loads(row["config_json"])
    backend = config.pop("executor_backend", "opencode")
    config.pop("purpose", None)
    if backend == "codex":
        return replace(
            base,
            executor_backend=backend,
            connection_id="" if row["id"] == "configured-codex" else row["id"],
            ws_url=row["endpoint"],
            ws_token=_decrypt(row),
            executors=(),
            opencode_url="",
            opencode_token="",
            **config,
        )
    return replace(
        base,
        executor_backend="opencode",
        connection_id="" if row["id"] == _CONFIGURED else row["id"],
        ws_url="",
        ws_token="",
        model_catalogs=(),
        model_provider="",
        executors=(),
        opencode_url=row["endpoint"],
        opencode_token=_decrypt(row),
        opencode_auth_type="bearer",
        opencode_username="",
        opencode_password="",
        **config,
    )


def _rows(conn: Any, name: str, purpose: str) -> list[dict]:
    return [
        row
        for row in connections_repo.connections(conn, name)
        if row["id"] != "configured-antigravity"
        and json.loads(row["config_json"]).get("executor_backend") != "antigravity"
        and json.loads(row["config_json"]).get("purpose", "analysis") == purpose
    ]


def attach(groups: dict[str, AgentGroup]) -> dict[str, AgentGroup]:
    """Keep configured profiles and add stable, independently bound website connections."""
    with _db() as conn:
        for name, base in groups.items():
            profiles_list = list(base.executors or (base,))
            for row in _rows(conn, name, "analysis"):
                profile = _profile(base, row)
                if row["id"] in (_CONFIGURED, "configured-codex"):
                    profiles_list = [
                        p
                        for p in profiles_list
                        if p.executor_backend != profile.executor_backend or p.connection_id
                    ]
                    if base.executor_backend == profile.executor_backend and not base.connection_id:
                        base = profile
                    profiles_list.insert(0, profile)
                else:
                    profiles_list.append(profile)
            groups[name] = replace(base, executors=tuple(profiles_list))
    return groups


def execution_group(user: dict, group: AgentGroup, backend: str = "") -> AgentGroup:
    with _db() as conn:
        saved = connections_repo.model_defaults(conn, group.name)
    default = saved["executor_backend"] if saved else group.executor_backend
    if backend and backend != default and not is_rm(user):
        raise AuthzError("只有 RM 可以选择执行后端")
    conn_id = saved["connection_id"] if saved and (backend or default) == default else None
    return cast(AgentGroup, jira_executor.select(group, backend or default, conn_id))


def _view(profile: AgentGroup, row: dict | None = None) -> dict:
    default_label = {
        "configured-learning-codex": "知识学习 Codex",
        "configured-evaluation-codex": "AI 初评 Codex",
    }.get(profile.connection_id) or (
        EXECUTOR_NAMES[profile.executor_backend]
    )
    return {
        "id": (
            row["id"] if row else profile.connection_id or "configured-" + profile.executor_backend
        ),
        "connection_id": profile.connection_id,
        "executor_backend": profile.executor_backend,
        "name": row["name"] if row else f"{default_label}（配置文件）",
        "url": profile.endpoint,
        "agent": profile.opencode_agent,
        "workspace_root": profile.workspace_root,
        "ssh_key_path": profile.ssh_key_path,
        "has_token": bool(
            profile.ws_token if profile.executor_backend == "codex" else profile.opencode_token
        ),
        "has_custom_ca": bool(profile.opencode_ca_pem),
        "editable": profile.executor_backend == "codex" or (profile.executor_backend == "opencode" and profile.opencode_auth_type == "bearer"),
        "revision": row["revision"] if row else 0,
        "updated_by": row["updated_by"] if row else "",
        "updated_at": row["updated_at"] if row else "",
    }


def profiles(name: str, purpose: str = "analysis") -> tuple[AgentGroup, ...]:
    base = configured_groups().get(name)
    if base is None:
        has_review = any(
            runtime_config.section("jira_" + role + ":" + name)
            for role in ("learning", "evaluation")
        )
        if purpose != "review" or not has_review:
            raise ApiError(404, "数字员工组不存在")
        base = AgentGroup(name, name, "", "", "", (), "", 3600, 1)
    if purpose == "analysis":
        return attach({name: base})[name].executors
    if purpose != "review":
        raise ValueError("未知服务用途")
    values: list[AgentGroup] = []
    for role, prefix in [("learning", "jira_learning:"), ("evaluation", "jira_evaluation:")]:
        section = runtime_config.section(prefix + name)
        if section:
            values.append(
                replace(
                    base,
                    executors=(),
                    executor_backend="codex",
                    connection_id="configured-" + role + "-codex",
                    ws_url=section.get("CODEX_WS_URL", ""),
                    ws_token=section.get("CODEX_WS_TOKEN", ""),
                    workspace_root=section.get("WORKSPACE_ROOT", "").rstrip("/"),
                    model=section.get("MODEL", ""),
                    model_provider="",
                    model_catalogs=(),
                    ssh_key_path="",
                    opencode_url="",
                    opencode_token="",
                )
            )
    with _db() as conn:
        for row in _rows(conn, name, purpose):
            values = [value for value in values if value.connection_id != row["id"]]
            values.append(_profile(base, row))
    return tuple(values)


def list_connections(user: dict, name: str, purpose: str = "analysis") -> dict:
    authorize_rm(user)
    values = profiles(name, purpose)
    with _db() as conn:
        rows = {row["id"]: row for row in _rows(conn, name, purpose)}
    return {
        "connections": [
            _view(p, rows.get(p.connection_id or "configured-" + p.executor_backend))
            for p in values
        ]
    }


async def download_skill(user: dict, name: str, backend: str, connection_id: str) -> bytes:
    authorize_rm(user)
    groups = attach(configured_groups())
    if name not in groups:
        raise ApiError(404, "数字员工组不存在")
    profile = jira_executor.select(groups[name], backend, connection_id)
    try:
        return await knowledge_service.download(profile)
    except RuntimeError as exc:
        raise DomainValidationError(str(exc)) from exc


def _candidate(user: dict, name: str, body: dict, key: str) -> tuple[AgentGroup, str]:
    authorize_rm(user)
    if key == "configured-antigravity" or body.get("executor_backend") == "antigravity":
        raise AuthzError("Antigravity 的 SSH 连接由部署管理员按组固定")
    groups = configured_groups()
    if name not in groups:
        raise ApiError(404, "数字员工组不存在")
    base = groups[name]
    with _db() as conn:
        rows = _rows(conn, name, body.get("purpose", "analysis"))
    row = next((item for item in rows if item["id"] == key), None)
    configured = profiles(name, body.get("purpose", "analysis"))
    original = (
        next(
            (
                p
                for p in configured
                if (p.connection_id or "configured-" + p.executor_backend) == key
            ),
            None,
        )
        if key
        else None
    )
    backend = body.get("executor_backend", "opencode")
    if original and original.executor_backend != backend:
        raise ValueError("更换后端类型请添加新连接")
    if key and not original:
        raise ApiError(404, "服务连接不存在")
    if original and backend == "opencode" and original.opencode_auth_type != "bearer":
        raise ValueError("该连接使用账号密码授权，请继续在原配置文件中维护")
    if body["revision"] != (row["revision"] if row else 0):
        raise ApiError(409, "连接已被其他人修改，请重新打开后再保存")
    endpoint = body["url"].strip().rstrip("/")
    try:
        parsed = urlsplit(endpoint)
        valid = (
            parsed.scheme in (("ws", "wss") if backend == "codex" else ("https",))
            and bool(parsed.hostname)
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and "\\" not in endpoint
            and not any(c.isspace() or ord(c) < 32 for c in endpoint)
            and (parsed.port is None or 0 < parsed.port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        scheme_label = "ws/wss" if backend == "codex" else "HTTPS"
        raise ValueError(f"请填写不含账号、查询参数和片段的 {scheme_label} 服务地址")
    if original and endpoint != original.endpoint:
        raise ApiError(409, "更换服务地址请添加新连接，已有对话继续使用原服务")
    if not original and (
        any(r["endpoint"] == endpoint for r in rows)
        or any(p.endpoint == endpoint for p in configured)
    ):
        raise ApiError(409, "该地址已有连接，请编辑已有服务")
    token = body["token"] or (
        (original.ws_token if backend == "codex" else original.opencode_token) if original else ""
    )
    if not token or len(token) > 16384 or any(c.isspace() or ord(c) < 32 for c in token):
        raise ValueError("请填写有效的服务 Token")
    title = body["name"].strip()
    if not title:
        raise ValueError("请填写服务名称")
    workspace, ssh = body["workspace_root"].strip().rstrip("/"), body["ssh_key_path"].strip()
    for path in (workspace, ssh):
        if path and (not path.startswith("/") or any(ord(c) < 32 for c in path)):
            raise ValueError("任务目录和 SSH 密钥路径必须是服务上的绝对路径")
    agent = body["agent"].strip()
    ca = body.get("ca_pem")
    ca = original.opencode_ca_pem if ca is None and original else ca or ""
    if ca:
        if len(ca.encode()) > 128 * 1024 or "PRIVATE KEY" in ca:
            raise ValueError("请上传不含私钥、大小不超过 128 KiB 的 CA 证书")
        try:
            ssl.create_default_context(cadata=ca)
        except (ssl.SSLError, ValueError) as exc:
            raise ValueError("CA 证书格式不正确，请使用 PEM 格式证书") from exc
    if backend == "codex":
        if not workspace:
            raise ValueError("请填写 Codex 工作目录")
        if ca:
            raise ValueError("Codex 证书信任请在网站运行环境中配置")
        return (
            replace(
                base,
                executors=(),
                executor_backend="codex",
                connection_id=key,
                ws_url=endpoint,
                ws_token=token,
                workspace_root=workspace,
                ssh_key_path=ssh,
                model=original.model if original else "",
                model_provider=original.model_provider if original else "",
                model_catalogs=original.model_catalogs if original else (),
                opencode_url="",
                opencode_token="",
            ),
            title,
        )
    trust = original or next((p for p in configured if p.executor_backend == "opencode"), None)
    candidate = replace(
        base,
        executors=(),
        executor_backend="opencode",
        connection_id=key,
        ws_url="",
        ws_token="",
        model_catalogs=(),
        model_provider="",
        model="",
        opencode_url=endpoint,
        opencode_auth_type="bearer",
        opencode_token=token,
        opencode_username="",
        opencode_password="",
        opencode_provider="",
        opencode_agent=agent,
        workspace_root=workspace,
        ssh_key_path=ssh,
        opencode_ca_file=trust.opencode_ca_file if trust else "",
        opencode_ca_pem=ca,
    )
    return candidate, title


async def _inspect(profile: AgentGroup) -> tuple[AgentGroup, dict]:
    try:
        async with (
            asyncio.timeout(25),
            jira_executor.create_client(profile, request_timeout=10) as client,
        ):
            if profile.executor_backend == "codex":
                catalog = await models_service.read_catalog(client, profile)
                checked = await client.request(
                    "command/exec",
                    {"command": ["test", "-d", profile.workspace_root], "timeoutMs": 10000},
                )
                if checked.get("exitCode") != 0:
                    raise ValueError("Codex 工作目录不存在或不可访问")
                return (
                    profile,
                    {
                        "agents": [],
                        "agent": "",
                        "workspace_root": profile.workspace_root,
                        "catalog": catalog.view(),
                    },
                )
            info = await client.connection_info()
            workspace = profile.workspace_root or info["directory"]
            agent = profile.opencode_agent or (
                "hpc-jira"
                if "hpc-jira" in info["agents"]
                else (info["agents"][0] if len(info["agents"]) == 1 else "")
            )
            if agent and agent not in info["agents"]:
                raise ValueError("所选 Agent 在服务中不存在，请重新选择")
            profile = replace(
                profile,
                workspace_root=workspace,
                opencode_agent=agent,
                opencode_provider=info["provider"],
                model=info["model"],
            )
            client.provider, client.model = info["provider"], info["model"]
            catalog = await models_service.read_catalog(client, profile)
            return (
                profile,
                {
                    "agents": info["agents"],
                    "agent": agent,
                    "workspace_root": workspace,
                    "catalog": catalog.view(),
                },
            )
    except TimeoutError as exc:
        raise ApiError(502, "检查连接超时，请检查服务地址和网络后重试") from exc
    except CodexAppServerError as exc:
        raise ApiError(502, str(exc)) from exc


async def check(user: dict, name: str, body: dict, key: str = "") -> dict:
    profile, _ = _candidate(user, name, body, key)
    _, info = await _inspect(profile)
    return info


async def save(user: dict, name: str, body: dict, key: str = "") -> dict:
    profile, title = _candidate(user, name, body, key)
    profile, _ = await _inspect(profile)
    if (
        profile.executor_backend == "opencode" and not profile.opencode_agent
    ) or not profile.workspace_root.startswith("/"):
        raise ValueError("请选择 Agent 并填写任务目录")
    fields: tuple[str, ...] = (
        "workspace_root",
        "ssh_key_path",
        "opencode_agent",
        "opencode_provider",
        "model",
        "opencode_ca_file",
        "opencode_ca_pem",
    )
    if profile.executor_backend == "codex":
        fields = ("workspace_root", "ssh_key_path", "model", "model_provider", "model_catalogs")
    if body.get("purpose") == "review":
        validate_review(name, profile)
    secret = profile.ws_token if profile.executor_backend == "codex" else profile.opencode_token
    values = {
        "name": title,
        "endpoint": profile.endpoint,
        "config": {
            **{field: getattr(profile, field) for field in fields},
            "executor_backend": profile.executor_backend,
            "purpose": body.get("purpose", "analysis"),
        },
        "token_ciphertext": _cipher(create=True).encrypt(secret.encode()).decode(),
    }
    key = key or new_id("jec")
    with _db() as conn, transaction(conn):
        if not connections_repo.save_connection(
            conn, name, key, values, body["revision"], user["username"]
        ):
            raise ApiError(409, "连接已存在或已被其他人修改，请重新读取后再保存")
        row = next(r for r in connections_repo.connections(conn, name) if r["id"] == key)
    return _view(
        replace(
            profile,
            connection_id="" if key in (_CONFIGURED, "configured-codex") else key,
        ),
        row,
    )


def validate_review(name: str, profile: AgentGroup) -> None:
    analysis = attach(configured_groups())
    if any(
        profile.endpoint.rstrip("/") == p.endpoint.rstrip("/")
        for group in analysis.values()
        for p in (group.executors or (group,))
    ):
        raise ValueError("学习和 AI 初评须使用独立于问题分析的服务，请添加独立连接")
    if not profile.workspace_root.startswith("/") or not profile.endpoint:
        raise ValueError("服务地址和工作目录尚未配置")
    if profile.executor_backend == "codex" and (
        not profile.ws_url.startswith(("ws://", "wss://")) or not profile.ws_token
    ):
        raise ValueError("Codex 审阅服务需要 ws/wss 地址和访问 Token")
