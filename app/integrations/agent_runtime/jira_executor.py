"""Select the native executor and keep existing conversations on their host."""

import base64
import json
import re
from dataclasses import replace
from urllib.parse import urlsplit

from app.core.config import settings
from app.integrations.agent_runtime import EXECUTOR_NAMES
from app.integrations.agent_runtime.antigravity import AntigravityClient
from app.integrations.agent_runtime.codex_app_server import CodexAppServerClient, CodexAppServerError
from app.integrations.agent_runtime.opencode import OpenCodeClient


def choices(group):
    return [
        {
            "id": item.executor_backend,
            "name": EXECUTOR_NAMES[item.executor_backend],
        }
        for item in {item.executor_backend: item for item in (group.executors or (group,))}.values()
    ]


def select(group, backend="", connection_id=None):
    backend = backend or group.executor_backend
    if backend == group.executor_backend and connection_id in (None, group.connection_id):
        return group
    candidate = next(
        (
            item
            for item in group.executors
            if item.executor_backend == backend
            and (connection_id is None or item.connection_id == connection_id)
        ),
        None,
    )
    if candidate is None:
        raise ValueError("所选执行后端尚未配置，请刷新后重试")
    return replace(candidate, executors=group.executors)


def binding(group):
    return {
        **({"connection_id": group.connection_id} if group.connection_id else {}),
        "backend": group.executor_backend,
        "endpoint": group.endpoint,
        "workspace_root": group.workspace_root,
        "ssh_key_path": group.ssh_key_path,
        "model_catalogs": list(group.model_catalogs),
        "model": group.model,
        "model_provider": group.model_provider,
        "opencode_agent": group.opencode_agent,
        "opencode_provider": group.opencode_provider,
    }


def opencode_session_url(conversation):
    """Link to the saved native instance; never put backend credentials in a URL."""
    try:
        saved = json.loads(conversation.get("executor_binding_json") or "{}")
    except (ValueError, TypeError):
        return ""
    if not isinstance(saved, dict) or saved.get("backend") != "opencode":
        return ""
    endpoint = saved.get("endpoint")
    workspace = conversation.get("workspace")
    session = conversation.get("thread_id")
    if not all(isinstance(value, str) and value for value in (endpoint, workspace, session)):
        return ""
    if not workspace.startswith("/") or not re.fullmatch(r"ses_[A-Za-z0-9_-]+", session):
        return ""
    if any(char.isspace() or ord(char) < 32 for char in endpoint):
        return ""
    try:
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme not in ("https", "http")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or "\\" in endpoint
        ):
            return ""
        _ = parsed.port  # Reject malformed ports without exposing the configured value.
    except ValueError:
        return ""
    directory = base64.urlsafe_b64encode(workspace.encode("utf-8")).decode("ascii").rstrip("=")
    return f"{endpoint.rstrip('/')}/{directory}/session/{session}"


def for_conversation(group, conversation):
    saved = json.loads(conversation.get("executor_binding_json") or "{}")
    if not saved:
        if group.executor_backend != "codex":
            raise CodexAppServerError("旧对话尚未绑定执行后端；请先迁移绑定信息或新建对话")
        return group
    backend = saved.get("backend")
    if group.executors:
        group = select(
            group, backend, "" if backend == "antigravity" else saved.get("connection_id", "")
        )
    endpoint = {
        "codex": group.ws_url,
        "opencode": group.opencode_url,
        "antigravity": group.antigravity_url,
    }.get(backend)
    if not endpoint or endpoint != saved.get("endpoint"):
        raise CodexAppServerError("本对话绑定的执行服务已改变；不能将旧会话发送到另一实例")
    if backend == "antigravity":
        if group.executor_backend != backend or saved.get("workspace_root") != group.workspace_root:
            raise CodexAppServerError("本对话与本组授权的 Antigravity 工作目录不一致")
        return group
    return replace(
        group,
        executor_backend=backend,
        workspace_root=saved["workspace_root"],
        model=saved.get("model", group.model),
        model_provider=saved.get("model_provider", ""),
        opencode_agent=saved.get("opencode_agent", group.opencode_agent),
        opencode_provider=saved.get("opencode_provider", group.opencode_provider),
        ssh_key_path=saved.get("ssh_key_path", group.ssh_key_path),
        model_catalogs=tuple(
            tuple(item) for item in saved.get("model_catalogs", group.model_catalogs)
        ),
    )


def create_client(
    group, *, workspace="", conversation_id="", website_turn_id="", test_workspace=False, **kwargs
):
    if group.executor_backend == "codex":
        return CodexAppServerClient(group.ws_url, group.ws_token, **kwargs)
    if group.executor_backend == "antigravity":
        data = settings.jira_agent_data_dir
        return AntigravityClient(
            group,
            data / "credentials" / group.antigravity_credential,
            workspace=workspace,
            state_path=data / conversation_id / "antigravity.json" if conversation_id else None,
            website_turn_id=website_turn_id,
            test_workspace=test_workspace,
            **kwargs,
        )
    if group.executor_backend != "opencode":
        raise ValueError("未知 JIRA 执行后端")
    return OpenCodeClient(
        group.opencode_url,
        directory=group.workspace_root,
        file_root=workspace,
        agent=group.opencode_agent,
        provider=group.opencode_provider,
        model=group.model,
        auth_type=group.opencode_auth_type,
        token=group.opencode_token,
        username=group.opencode_username,
        password=group.opencode_password,
        ca_file=group.opencode_ca_file,
        ca_pem=group.opencode_ca_pem,
        public_key_path=group.ssh_key_path + ".pub" if group.ssh_key_path else "",
        **kwargs,
    )
