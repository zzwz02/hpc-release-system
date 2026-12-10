"""JIRA agent group configuration, execution targets, paths, and issue queries."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import posixpath
import re
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import urlsplit

from app.core import runtime_config
from app.core.api.errors import DomainValidationError
from app.integrations.agent_runtime import EXECUTOR_NAMES

OWNER_QA_REPORTER_GROUP = "dl.sw_qa"

# JIRA keys are "<PROJECT>-<number>".
ISSUE_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*-\d+$")

# user@host only: no port, spaces or leading "-", so it cannot become an ssh option.
SSH_TARGET_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")


@dataclass(frozen=True)
class AgentGroup:
    name: str
    display_name: str
    ws_url: str
    ws_token: str
    workspace_root: str
    components: tuple[str, ...]
    model: str
    turn_timeout_seconds: int
    max_concurrent: int
    jira_members_group: str = ""
    ssh_key_path: str = ""
    model_catalogs: tuple[tuple[str, str], ...] = ()
    dataset_policy: dict = field(default_factory=dict)
    executor_backend: str = "codex"
    opencode_url: str = ""
    opencode_agent: str = ""
    opencode_provider: str = ""
    opencode_auth_type: str = ""
    opencode_token: str = field(default="", repr=False)
    opencode_username: str = ""
    opencode_password: str = field(default="", repr=False)
    opencode_ca_file: str = ""
    executors: tuple[AgentGroup, ...] = field(default=(), repr=False, compare=False)
    model_provider: str = ""
    connection_id: str = ""
    opencode_ca_pem: str = field(default="", repr=False)

    antigravity_url: str = ""
    antigravity_credential: str = ""

    @property
    def endpoint(self) -> str:
        if self.executor_backend == "antigravity":
            return self.antigravity_url
        return self.opencode_url if self.executor_backend == "opencode" else self.ws_url


def dataset_policy(values: dict) -> dict:
    path = values.get("DATASET_PATH", "").strip()
    probe = values.get("DATASET_PROBE_RELATIVE_PATH", "").strip()
    expected = values.get("DATASET_PROBE_EXPECTED_VALUE", "").strip()
    try:
        sources = json.loads(values.get("DATASET_EXPECTED_SOURCES", "[]") or "[]")
    except ValueError as exc:
        raise ValueError("DATASET_EXPECTED_SOURCES 必须是 JSON 字符串数组") from exc
    if not isinstance(sources, list) or any(
        not isinstance(s, str) or not s.strip() for s in sources
    ):
        raise ValueError("DATASET_EXPECTED_SOURCES 必须是非空来源的 JSON 数组")
    if path and (not path.startswith("/") or "\x00" in path):
        raise ValueError("DATASET_PATH 必须是绝对路径")
    if probe and (probe.startswith("/") or ".." in probe.split("/") or "\x00" in probe):
        raise ValueError("DATASET_PROBE_RELATIVE_PATH 必须是数据目录内的相对路径")
    if not path and (sources or probe or expected):
        raise ValueError("配置数据检查前必须填写 DATASET_PATH")
    if len(expected.encode()) > 4096:
        raise ValueError("DATASET_PROBE_EXPECTED_VALUE 不能超过 4096 字节")
    if expected and not probe:
        raise ValueError("DATASET_PROBE_EXPECTED_VALUE 需要探测文件路径")
    return {
        "path": posixpath.normpath(path) if path else "",
        "sources": sources,
        "probe": probe,
        "expected": expected,
    }


def validate_ws_url(value: str, where: str) -> None:
    """Reject deterministic configuration errors before creating any task."""
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme in {"ws", "wss"}
            and bool(parsed.hostname)
            and not any(c.isspace() for c in value)
            and not parsed.username
            and not parsed.password
            and not parsed.fragment
            and (parsed.port is None or 0 < parsed.port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        raise runtime_config.ConfigError(
            f"release_system.conf [{where}] CODEX_WS_URL 必须是有效的 ws:// 或 wss:// 地址"
            "（包含主机、合法端口，不含用户名、密码或片段）；请修正配置后再交单"
        )


def _validate_opencode_section(where: str, values: dict[str, str], catalogs: dict) -> dict:
    endpoint = runtime_config.required(where, values, "OPENCODE_URL")
    try:
        parsed = urlsplit(endpoint)
        valid = (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and not any(c.isspace() for c in endpoint)
            and (parsed.port is None or 0 < parsed.port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        raise runtime_config.ConfigError(
            f"release_system.conf [{where}] OPENCODE_URL 必须是 HTTPS 地址且不含凭据、查询或片段"
        )
    auth = runtime_config.required(where, values, "OPENCODE_AUTH_TYPE")
    if auth not in {"basic", "bearer"}:
        raise runtime_config.ConfigError(
            f"release_system.conf [{where}] OPENCODE_AUTH_TYPE 必须是 basic 或 bearer"
        )
    opencode = {
        "opencode_url": endpoint.rstrip("/"),
        "opencode_auth_type": auth,
        "opencode_agent": runtime_config.required(where, values, "OPENCODE_AGENT"),
        "opencode_provider": runtime_config.required(where, values, "OPENCODE_PROVIDER"),
        "opencode_token": (
            runtime_config.required(where, values, "OPENCODE_TOKEN") if auth == "bearer" else ""
        ),
        "opencode_username": (
            runtime_config.required(where, values, "OPENCODE_USERNAME") if auth == "basic" else ""
        ),
        "opencode_password": (
            runtime_config.required(where, values, "OPENCODE_PASSWORD") if auth == "basic" else ""
        ),
        "opencode_ca_file": values.get("OPENCODE_CA_FILE", ""),
    }
    runtime_config.required(where, values, "MODEL")
    if catalogs:
        raise runtime_config.ConfigError(
            f"release_system.conf [{where}] OpenCode 使用原生模型目录，不能配置 MODEL_CATALOGS"
        )
    return opencode


def groups_from_sections(
    sections: dict[str, dict[str, str]],
    executor_sections: dict[str, dict[str, str]] | None = None,
) -> dict[str, AgentGroup]:
    """Build groups from ``[jira_agent:<group>]`` and optional ``[jira_executor:*]`` sections."""
    if executor_sections:
        execution_keys = {
            "EXECUTOR_BACKEND",
            "CODEX_WS_URL",
            "CODEX_WS_TOKEN",
            "WORKSPACE_ROOT",
            "SSH_KEY_PATH",
            "MODEL_PROVIDER",
            "MODEL",
            "MODEL_CATALOGS",
            "OPENCODE_URL",
            "OPENCODE_AGENT",
            "OPENCODE_PROVIDER",
            "OPENCODE_AUTH_TYPE",
            "OPENCODE_TOKEN",
            "OPENCODE_USERNAME",
            "OPENCODE_PASSWORD",
            "OPENCODE_CA_FILE",
            "ANTIGRAVITY_SSH_URL",
            "ANTIGRAVITY_CREDENTIAL",
        }
        profiles: dict[str, dict[str, AgentGroup]] = {}
        for profile, values in executor_sections.items():
            group_name, separator, backend = profile.rpartition(":")
            where = runtime_config.EXECUTOR_PREFIX + profile
            if not separator or group_name not in sections or backend not in EXECUTOR_NAMES:
                raise runtime_config.ConfigError(f"无效执行配置 [{where}]")
            if set(values) - (execution_keys - {"EXECUTOR_BACKEND"}):
                raise runtime_config.ConfigError(
                    f"[{where}] 只能配置连接、工作目录、SSH 和模型字段"
                )
            runtime_config.required(where, values, "WORKSPACE_ROOT")
            common = {k: v for k, v in sections[group_name].items() if k not in execution_keys}
            try:
                configured = groups_from_sections(
                    {group_name: {**common, **values, "EXECUTOR_BACKEND": backend}}
                )[group_name]
            except runtime_config.ConfigError as exc:
                raise runtime_config.ConfigError(
                    str(exc).replace(runtime_config.AGENT_GROUP_PREFIX + group_name, where)
                ) from exc
            profiles.setdefault(group_name, {})[backend] = configured
        result: dict[str, AgentGroup] = {}
        for name, values in sections.items():
            default = values.get("EXECUTOR_BACKEND") or "codex"
            available = profiles.get(name, {})
            if default not in available:
                available[default] = groups_from_sections({name: values})[name]
            primary = available[default]
            result[name] = replace(primary, executors=tuple(available.values()))
        return result

    groups: dict[str, AgentGroup] = {}
    for name, values in sections.items():
        where = f"{runtime_config.AGENT_GROUP_PREFIX}{name}"
        root = runtime_config.required(where, values, "WORKSPACE_ROOT").rstrip("/")
        if not root.startswith("/"):
            raise runtime_config.ConfigError(
                f"release_system.conf [{where}] WORKSPACE_ROOT 必须是绝对路径"
            )
        ssh_key_path = values.get("SSH_KEY_PATH", "")
        if ssh_key_path and not ssh_key_path.startswith("/"):
            raise runtime_config.ConfigError(
                f"release_system.conf [{where}] SSH_KEY_PATH 必须是服务器 B 上的绝对路径"
            )
        max_concurrent = runtime_config.required_int(where, values, "MAX_CONCURRENT")
        if max_concurrent < 1:
            raise runtime_config.ConfigError(
                f"release_system.conf [{where}] MAX_CONCURRENT 至少为 1"
            )
        try:
            catalogs = json.loads(values.get("MODEL_CATALOGS") or "{}")
            if not isinstance(catalogs, dict) or any(
                not isinstance(provider, str)
                or not provider.strip()
                or not isinstance(path, str)
                or not path.startswith("/")
                for provider, path in catalogs.items()
            ):
                raise ValueError()
        except (ValueError, TypeError) as exc:
            raise runtime_config.ConfigError(
                f"release_system.conf [{where}] MODEL_CATALOGS "
                "必须是 provider 到 B 上绝对路径的 JSON 对象"
            ) from exc
        backend = values.get("EXECUTOR_BACKEND") or "codex"
        if backend not in EXECUTOR_NAMES:
            raise runtime_config.ConfigError(
                f"release_system.conf [{where}] 未知 EXECUTOR_BACKEND"
            )
        ws_url = values.get("CODEX_WS_URL", "")
        ws_token = values.get("CODEX_WS_TOKEN", "")
        connection: dict[str, Any] = {}
        if backend == "codex":
            ws_url = runtime_config.required(where, values, "CODEX_WS_URL")
            ws_token = runtime_config.required(where, values, "CODEX_WS_TOKEN")
        elif backend == "antigravity":
            endpoint = runtime_config.required(where, values, "ANTIGRAVITY_SSH_URL").rstrip("/")
            credential = runtime_config.required(where, values, "ANTIGRAVITY_CREDENTIAL")
            try:
                runtime_config.validate_antigravity_connection(endpoint, credential)
            except ValueError as exc:
                raise runtime_config.ConfigError(f"[{where}] {exc}") from exc
            if catalogs or values.get("MODEL_PROVIDER") not in ("", None, "google"):
                raise runtime_config.ConfigError(
                    f"[{where}] Antigravity 使用 ACP 公布的模型目录和 google 服务商"
                )
            ws_url = ws_token = ""
            connection = dict(antigravity_url=endpoint, antigravity_credential=credential)
        else:
            connection = _validate_opencode_section(where, values, catalogs)
        if ws_url:
            validate_ws_url(ws_url, where)
        timeout = runtime_config.required_int(where, values, "TURN_TIMEOUT_SECONDS")
        if timeout <= 0:
            raise runtime_config.ConfigError(
                f"release_system.conf [{where}] TURN_TIMEOUT_SECONDS 必须大于 0"
            )
        groups[name] = AgentGroup(
            name=name,
            display_name=runtime_config.required(where, values, "DISPLAY_NAME"),
            ws_url=ws_url,
            ws_token=ws_token,
            executor_backend=backend,
            **connection,
            workspace_root=root,
            components=tuple(
                c.strip() for c in values.get("COMPONENTS", "").split(",") if c.strip()
            ),
            model=values.get("MODEL", ""),
            turn_timeout_seconds=timeout,
            max_concurrent=max_concurrent,
            jira_members_group=values.get("JIRA_MEMBERS_GROUP", ""),
            ssh_key_path=ssh_key_path,
            model_catalogs=tuple(catalogs.items()),
            dataset_policy=dataset_policy(values),
            model_provider=values.get("MODEL_PROVIDER", ""),
        )
    return groups


def group_for_issue(groups: dict[str, AgentGroup], components: list[str]) -> AgentGroup:
    """Pick the digital employee whose components match; else the first group."""
    if not groups:
        raise DomainValidationError(
            "未配置 JIRA agent（release_system.conf 中没有任何 [jira_agent:<组>]）"
        )
    wanted = {c.casefold() for c in components}
    for group in groups.values():
        if wanted & {c.casefold() for c in group.components}:
            return group
    return next(iter(groups.values()))


def parse_issue_query(text: str) -> tuple[str, str]:
    raw = (text or "").strip()
    if not raw:
        return "mine", ""
    tokens = [token for token in re.split(r"[\s,，;；]+", raw) if token]
    if not all(ISSUE_KEY_RE.match(token) for token in tokens):
        return "jql", raw
    if len({token.upper() for token in tokens}) > 1:
        raise ValueError("一次只能查询一个 JIRA 编号")
    return "key", tokens[0].upper()


def jql_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def owner_issue_jql(username: str) -> str:
    return (
        f"assignee = {jql_string(username)} AND status not in (Resolved, Closed) "
        "ORDER BY updated DESC"
    )


def default_issue_jql(
    *,
    username: str,
    is_rm: bool,
    groups: dict[str, AgentGroup],
    reporter_group: str = OWNER_QA_REPORTER_GROUP,
) -> str:
    member_groups = [g.jira_members_group for g in groups.values() if g.jira_members_group]
    if is_rm and member_groups:
        scope = " OR ".join(
            f"assignee in membersOf({jql_string(m)}) OR assignee was in membersOf({jql_string(m)})"
            for m in member_groups
        )
        return (
            f"type = Bug AND reporter in membersOf({jql_string(reporter_group)}) "
            f"AND ({scope}) AND status not in (Resolved, Closed) ORDER BY created DESC"
        )
    return f"assignee = {jql_string(username)} AND status != Closed ORDER BY updated DESC"


def parse_ssh_target(text: str) -> str:
    target = (text or "").strip()
    if not SSH_TARGET_RE.match(target):
        raise ValueError("机器请填写 user@host，例如 hpctest@10.2.118.80（不带端口）")
    return target


def ssh_public_key_info(line: str) -> dict:
    parts = (line or "").strip().split()
    if len(parts) < 2:
        raise ValueError("SSH 公钥格式无效")
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("SSH 公钥格式无效") from exc
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    return {"type": parts[0], "fingerprint": f"SHA256:{digest}", "comment": " ".join(parts[2:])}


def detect_machine(command: str, targets: tuple[str, ...] | list[str]) -> str:
    text = command or ""
    return next(
        (
            target
            for target in targets
            if target
            and re.search(
                r"(?<![A-Za-z0-9_.@-])" + re.escape(target) + r"(?![A-Za-z0-9_.@-])",
                text,
            )
        ),
        "",
    )


def _table_cell(text: str) -> str:
    return " ".join((text or "").split()).replace("|", "\\|") or "—"


def machine_instructions(machine: str, machines: list[dict]) -> str:
    services = (
        "已授权源码和制品服务的只读访问遵守项目根 AGENTS.md；"
        "服务主机不能作为实验执行机，也不填写到结论的 machine 字段。"
    )
    if machine:
        return (
            (
                f"执行机器：本对话使用用户指定的机器 `ssh {machine}`。"
                "不要使用其他机器或账号执行实验，"
                "也不要在本对话之外使用这台机器；结论的 machine 字段写这台机器（没有使用时留空）。"
            )
            + "\n"
            + services
        )
    if not machines:
        return (
            "执行机器：系统机器列表为空，不要登录任何测试机器；需要执行机时保留当前最深的技术结论，"
            "将 action_required 设为 needs_help，并在 assistance 中写明所需执行机。\n" + services
        )
    rows = "\n".join(f"| `{m['ssh_target']}` | {_table_cell(m['description'])} |" for m in machines)
    return (
        "执行机器：按工单需要从下列系统机器中选择一台，实验只能使用列表中的机器与账号；"
        "在结论的 machine 字段写实际使用的 user@host（没有使用时留空），并说明选择依据。\n\n"
        f"| 机器 | 说明 |\n| --- | --- |\n{rows}\n\n{services}"
    )


def safe_filename(name: str, fallback: str = "file") -> str:
    base = posixpath.basename(str(name).replace("\\", "/")).strip()
    base = re.sub(r"[^\w.\-+]+", "_", base).strip("._")
    return base[:120] or fallback


def workspace_path(group: AgentGroup, issue_key: str, conversation_id: str) -> str:
    return f"{group.workspace_root}/{safe_filename(issue_key)}-{conversation_id}"


def workspace_for_deletion(group: AgentGroup, conversation: dict) -> str:
    root = group.workspace_root
    cid = conversation["id"]
    expected = workspace_path(group, conversation["issue_key"], cid)
    if (
        root == "/"
        or not root.startswith("/")
        or posixpath.normpath(root) != root
        or not re.fullmatch(r"jac_[A-Za-z0-9]+", cid)
        or conversation["workspace"] != expected
        or posixpath.dirname(expected) != root
    ):
        raise ValueError("B 上工作目录与当前组及对话不匹配，未删除；请确认原服务器和工作目录配置")
    return expected


def resolve_workspace_path(workspace: str, path: str) -> str | None:
    text = (path or "").strip()
    if not text:
        return None
    root = workspace.rstrip("/")
    full = posixpath.normpath(text if text.startswith("/") else posixpath.join(root, text))
    if not full.startswith(root + "/"):
        return None
    return full


def is_cybersecurity_risk_warning(text: str) -> bool:
    return bool(re.search(r"cyber[\s_-]*security[\s_-]+risk", text, re.IGNORECASE))


def is_model_capacity_error(error: str) -> bool:
    error = error.casefold()
    return "model" in error and any(word in error for word in ("capacity", "overloaded"))


def failure_reason_label(error: str) -> str:
    if is_cybersecurity_risk_warning(error):
        return "cybersecurity"
    if is_model_capacity_error(error):
        return "model capacity"
    lowered = error.casefold()
    if any(word in lowered for word in ("超时", "限时", "timeout", "timed out")):
        return "执行超时"
    if any(word in lowered for word in ("rate limit", "rate_limit", "too many requests", "429")):
        return "请求限流"
    if any(word in lowered for word in ("unauthorized", "authentication", "401", "403")):
        return "认证或权限错误"
    if "stream disconnected" in lowered or (
        "codex" in lowered
        and any(
            word in lowered
            for word in (
                "disconnected",
                "connection closed",
                "connection reset",
                "connection refused",
                "连接已断开",
                "连接中断",
                "连接已关闭",
                "无法连接",
                "读取失败",
            )
        )
    ):
        return "codex disconnected"
    if "未能重新接管" in error:
        return "Codex 轮次恢复失败"
    return "原因未分类，请查看对话详情" if error.strip() else "未返回失败原因，请查看对话详情"
