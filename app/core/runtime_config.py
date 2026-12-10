"""Runtime service configuration — one sectioned INI file, release_system.conf.

Sections: [auth] [ldap] [jira] [jira_agent_users] [cicd_agent]
[jenkins:<site>] [xwiki] [gerrit] [hpc_manifest_archive] [proxy] [site] and per-group
[jira_agent:<group>], [jira_executor:<group>:<backend>],
[jira_learning:<group>], [jira_evaluation:<group>].

Accessors re-read the file on every call (it is a few KB), so an edit
applies on the next use without a restart.

This module also provides declarative Pydantic normalized schema models and
``validate_normalized()`` / ``detect_legacy_config_issues()`` for strict
config verification and migration.
"""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.core.config import settings

AGENT_GROUP_PREFIX = "jira_agent:"
EXECUTOR_PREFIX = "jira_executor:"
LEARNING_GROUP_PREFIX = "jira_learning:"
EVALUATION_GROUP_PREFIX = "jira_evaluation:"
JENKINS_SITE_PREFIX = "jenkins:"
LEGACY_JENKINS_SITE_PREFIX = "jenkins_"


class ConfigError(RuntimeError):
    """A required key of release_system.conf is missing, legacy, or malformed."""


def _parser() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    cast(Any, parser).optionxform = str  # keep key case: TOKEN, uri, ...
    return parser


def _read() -> configparser.ConfigParser:
    parser = _parser()
    path = settings.runtime_conf_path
    if path.exists():
        try:
            parser.read(path, encoding="utf-8")
        except configparser.Error as exc:
            raise ConfigError(f"release_system.conf 格式错误：{exc}") from exc
    legacy_issues = detect_legacy_config_issues(parser)
    if legacy_issues:
        raise ConfigError("\n".join(legacy_issues))
    return parser


def _value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
        value = value[1:-1]
    # Accept an escaped URL scheme colon without decoding paths or secrets.
    return re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*)\\:(?=//)", r"\1:", value)


def _values(parser: configparser.ConfigParser, name: str) -> dict[str, str]:
    return {key: _value(value) for key, value in parser[name].items()}


def section(name: str) -> dict[str, str]:
    """Return one section's unquoted string values; {} when absent."""
    parser = _read()
    return _values(parser, name) if parser.has_section(name) else {}


def has_section(name: str) -> bool:
    """Distinguish an explicitly empty section from an absent section."""
    return _read().has_section(name)


def agent_group_sections() -> dict[str, dict[str, str]]:
    """Return every [jira_agent:<group>] section, keyed by group name."""
    parser = _read()
    return {
        name[len(AGENT_GROUP_PREFIX) :]: _values(parser, name)
        for name in parser.sections()
        if name.startswith(AGENT_GROUP_PREFIX)
    }


def agent_execution_sections() -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """Read group policy and executor profiles from one configuration snapshot."""
    parser = _read()

    def sections(prefix: str) -> dict[str, dict[str, str]]:
        return {
            name[len(prefix) :]: _values(parser, name)
            for name in parser.sections()
            if name.startswith(prefix)
        }

    return sections(AGENT_GROUP_PREFIX), sections(EXECUTOR_PREFIX)


def learning_group_sections() -> dict[str, dict[str, str]]:
    """Return independently configured learning servers by group name."""
    parser = _read()
    return {
        name[len(LEARNING_GROUP_PREFIX) :]: _values(parser, name)
        for name in parser.sections()
        if name.startswith(LEARNING_GROUP_PREFIX)
    }


def required(section_name: str, values: dict[str, str], key: str) -> str:
    value = values.get(key, "")
    if not value:
        raise ConfigError(f"release_system.conf [{section_name}] 缺少 {key}")
    return value


def required_int(section_name: str, values: dict[str, str], key: str) -> int:
    raw = required(section_name, values, key)
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(
            f"release_system.conf [{section_name}] {key} 必须是整数，当前为 {raw!r}"
        ) from exc


def session_cookie_name() -> str:
    """Opt into deployment-specific cookies; absent [auth] keeps legacy behavior."""
    parser = _read()
    if not parser.has_section("auth"):
        return "hpc_session"
    name = required("auth", _values(parser, "auth"), "SESSION_COOKIE_NAME")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name):
        raise ConfigError(
            "release_system.conf [auth] SESSION_COOKIE_NAME 必须以英文字母开头，"
            "且只包含英文字母、数字、下划线或连字符"
        )
    return name


def proxy_url() -> str | None:
    """Shared opt-in HTTP proxy; reread on use, never change process environment."""
    proxy = section("proxy").get("URL", "")
    if not proxy:
        return None
    try:
        parsed = urlsplit(proxy)
        valid = parsed.scheme in ("http", "https") and bool(parsed.hostname)
        _ = parsed.port  # Validate without exposing credentials in error messages.
    except ValueError:
        valid = False
    if not valid:
        raise ConfigError("release_system.conf [proxy] URL 必须是有效的 HTTP/HTTPS 代理地址")
    return proxy


def gerrit_config() -> dict[str, str] | None:
    """Read optional [gerrit] repository path overrides; None when section is absent."""
    parser = _read()
    if not parser.has_section("gerrit"):
        return None
    values = _values(parser, "gerrit")
    for key in ("SSH_BASE_URL", "HPC_PROJECT", "MANIFEST_PROJECT", "MANIFEST_BRANCH"):
        required("gerrit", values, key)
    try:
        cfg = GerritSectionConfig.model_validate(values)
    except ValidationError as exc:
        messages = [str(err.get("msg", "")) for err in exc.errors()]
        raise ConfigError("release_system.conf [gerrit] 配置无效：" + "；".join(messages)) from exc
    return {
        "ssh_base_url": cfg.SSH_BASE_URL,
        "hpc_project": cfg.HPC_PROJECT,
        "manifest_project": cfg.MANIFEST_PROJECT,
        "manifest_branch": cfg.MANIFEST_BRANCH,
    }


# ---------------------------------------------------------------------------
# Normalized declarative schema & legacy configuration detection (§4.4)
# ---------------------------------------------------------------------------

_LEGACY_JIRA_KEYS = (
    "JIRA_BASE_URL",
    "JIRA_TOKEN",
    "JIRA_AGENT_OWNER_QA_REPORTER_GROUP",
    "JIRA_ASSIGNEE",
    "JIRA_PARENT_ISSUE",
)
_EXECUTOR_KEYS = {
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


def _valid_http_url(value: str, *, https_only: bool = False, no_auth: bool = False) -> bool:
    try:
        parsed = urlsplit(value)
        schemes = ("https",) if https_only else ("http", "https")
        if parsed.scheme not in schemes or not parsed.netloc or not parsed.hostname:
            return False
        if any(c.isspace() for c in value):
            return False
        if no_auth and (parsed.username or parsed.password or parsed.query or parsed.fragment):
            return False
        _ = parsed.port
        return True
    except ValueError:
        return False


def _valid_ws_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme in {"ws", "wss"}
            and bool(parsed.hostname)
            and not any(c.isspace() for c in value)
            and not parsed.username
            and not parsed.password
            and not parsed.fragment
            and (parsed.port is None or 0 < parsed.port <= 65535)
        )
    except ValueError:
        return False


def _valid_gerrit_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme in {"ssh", "http", "https"}
            and bool(parsed.hostname)
            and not any(c.isspace() for c in value)
            and not parsed.query
            and not parsed.fragment
            and (parsed.port is None or 0 < parsed.port <= 65535)
        )
    except ValueError:
        return False


class _StrictSectionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuthSectionConfig(_StrictSectionModel):
    SESSION_COOKIE_NAME: str

    @field_validator("SESSION_COOKIE_NAME")
    @classmethod
    def _validate_cookie(cls, value: str) -> str:
        if not value or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", value):
            raise ValueError(
                "[auth] SESSION_COOKIE_NAME 必须以英文字母开头，且只包含英文字母、数字、"
                "下划线或连字符"
            )
        return value


class LdapSectionConfig(_StrictSectionModel):
    ENABLED: bool
    URI: str = ""
    BASE: str = ""
    BINDDN: str = ""
    BINDPW: str = ""
    USER_FILTER: str = ""
    UID_ATTR: str = ""
    NAME_ATTR: str = ""
    TIMEOUT: int | str = 10

    @field_validator("ENABLED", mode="before")
    @classmethod
    def _parse_bool(cls, value: object) -> bool:
        if isinstance(value, bool):
            return value
        raw = str(value or "").strip().lower()
        if raw in {"true", "1", "yes"}:
            return True
        if raw in {"false", "0", "no", ""}:
            return False
        raise ValueError(f"[ldap] ENABLED 必须是布尔值，当前为 {value!r}")

    @model_validator(mode="after")
    def _check_enabled(self) -> LdapSectionConfig:
        if self.ENABLED:
            for key in ("URI", "BASE", "BINDDN", "BINDPW", "USER_FILTER", "UID_ATTR", "NAME_ATTR"):
                if not getattr(self, key):
                    raise ValueError(f"[ldap] 缺少 {key}")
            try:
                timeout = int(self.TIMEOUT)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"[ldap] TIMEOUT 必须是整数，当前为 {self.TIMEOUT!r}") from exc
            if timeout <= 0:
                raise ValueError("[ldap] TIMEOUT 必须大于 0")
            self.TIMEOUT = timeout
        return self


class JiraSectionConfig(_StrictSectionModel):
    BASE_URL: str
    TOKEN: str
    AGENT_OWNER_QA_REPORTER_GROUP: str = ""
    ASSIGNEE: str = ""
    PARENT_ISSUE: str = ""

    @field_validator("BASE_URL")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        if not value or not _valid_http_url(value):
            raise ValueError("[jira] BASE_URL 必须是有效的 HTTP/HTTPS 地址")
        return value.rstrip("/")

    @field_validator("TOKEN")
    @classmethod
    def _check_token(cls, value: str) -> str:
        if not value:
            raise ValueError("[jira] 缺少 TOKEN")
        return value


class CicdAgentSectionConfig(_StrictSectionModel):
    BASE_URL: str
    TIMEOUT_SECONDS: int
    REPRO_GATEWAY_TOKEN: str = ""

    @field_validator("BASE_URL")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        if not value or not _valid_http_url(value):
            raise ValueError("[cicd_agent] BASE_URL 必须是有效的 HTTP/HTTPS 地址")
        return value.rstrip("/")

    @field_validator("TIMEOUT_SECONDS")
    @classmethod
    def _check_timeout(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("[cicd_agent] TIMEOUT_SECONDS 必须大于 0")
        return value


class JenkinsSiteSectionConfig(_StrictSectionModel):
    BASE_URL: str
    USERNAME: str
    API_TOKEN: str = ""
    TIMEOUT_SECONDS: int

    @field_validator("BASE_URL")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        if not value or not _valid_http_url(value, no_auth=True):
            raise ValueError("[jenkins:<site>] BASE_URL 必须是有效的 HTTP/HTTPS 地址且不含凭据")
        return value

    @field_validator("USERNAME")
    @classmethod
    def _check_username(cls, value: str) -> str:
        if not value:
            raise ValueError("[jenkins:<site>] 缺少 USERNAME")
        return value

    @field_validator("TIMEOUT_SECONDS")
    @classmethod
    def _check_timeout(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("[jenkins:<site>] TIMEOUT_SECONDS 必须大于 0")
        return value


class XwikiSectionConfig(_StrictSectionModel):
    BASE_URL: str
    USERNAME: str = ""
    PASSWORD: str = ""
    TIMEOUT_SECONDS: int = 10

    @field_validator("BASE_URL")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        if not value or not _valid_http_url(value, https_only=True, no_auth=True):
            raise ValueError("[xwiki] BASE_URL 必须是 HTTPS 站点根地址")
        return value

    @field_validator("TIMEOUT_SECONDS")
    @classmethod
    def _check_timeout(cls, value: int) -> int:
        if not 1 <= value <= 60:
            raise ValueError("[xwiki] TIMEOUT_SECONDS 必须在 1 至 60 秒之间")
        return value


class GerritSectionConfig(_StrictSectionModel):
    SSH_BASE_URL: str
    HPC_PROJECT: str
    MANIFEST_PROJECT: str
    MANIFEST_BRANCH: str

    @field_validator("SSH_BASE_URL")
    @classmethod
    def _check_ssh_base_url(cls, value: str) -> str:
        if not value or not _valid_gerrit_url(value):
            raise ValueError("[gerrit] SSH_BASE_URL 必须是有效的 ssh:// 或 HTTP/HTTPS 地址")
        return value.rstrip("/")

    @field_validator("HPC_PROJECT", "MANIFEST_PROJECT")
    @classmethod
    def _check_project(cls, value: str) -> str:
        cleaned = value.strip().strip("/")
        if not cleaned:
            raise ValueError("[gerrit] 项目路径不能为空")
        return cleaned

    @field_validator("MANIFEST_BRANCH")
    @classmethod
    def _check_branch(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("[gerrit] MANIFEST_BRANCH 不能为空")
        return cleaned


class ManifestArchiveSectionConfig(_StrictSectionModel):
    BASE_URL: str

    @field_validator("BASE_URL")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        if not value or not _valid_http_url(value, https_only=True, no_auth=True):
            raise ValueError("[hpc_manifest_archive] BASE_URL 必须是无账号、查询参数的 HTTPS 地址")
        return value.rstrip("/")


class SiteSectionConfig(_StrictSectionModel):
    PUBLIC_BASE_URL: str = ""

    @field_validator("PUBLIC_BASE_URL")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if value and not _valid_http_url(value):
            raise ValueError("[site] PUBLIC_BASE_URL 必须是有效的 HTTP/HTTPS 地址")
        return value


class ProxySectionConfig(_StrictSectionModel):
    URL: str = ""

    @field_validator("URL")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if value and not _valid_http_url(value):
            raise ValueError("[proxy] URL 必须是有效的 HTTP/HTTPS 代理地址")
        return value


def _validate_catalogs(raw: str, where: str) -> None:
    try:
        catalogs = json.loads(raw or "{}")
    except ValueError as exc:
        raise ValueError(f"[{where}] MODEL_CATALOGS 必须是合法 JSON 对象") from exc
    if not isinstance(catalogs, dict) or any(
        not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.startswith("/")
        for k, v in catalogs.items()
    ):
        raise ValueError(f"[{where}] MODEL_CATALOGS 必须是 provider 到 B 上绝对路径的 JSON 对象")


def validate_antigravity_connection(endpoint: str, credential: str) -> None:
    try:
        address = urlsplit(endpoint)
        valid = (
            address.scheme == "ssh"
            and address.hostname
            and address.username
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", address.username)
            and address.password is None
            and address.port != 0
            and not address.path
            and not address.query
            and not address.fragment
            and "\\" not in endpoint
            and not any(c.isspace() or ord(c) < 32 for c in endpoint)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Antigravity 地址应为 ssh://用户@主机:端口")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", credential):
        raise ValueError("SSH 凭据目录名只能包含字母、数字、下划线和连字符")


def _validate_backend_fields(
    backend: str,
    values: dict[str, str],
    where: str,
) -> None:
    if backend not in {"codex", "opencode", "antigravity"}:
        raise ValueError(f"[{where}] EXECUTOR_BACKEND 必须是 codex、opencode 或 antigravity")
    ws_url = values.get("CODEX_WS_URL", "")
    ws_token = values.get("CODEX_WS_TOKEN", "")
    if backend == "codex":
        if not ws_url:
            raise ValueError(f"[{where}] 缺少 CODEX_WS_URL")
        if not ws_token:
            raise ValueError(f"[{where}] 缺少 CODEX_WS_TOKEN")
    elif backend == "antigravity":
        validate_antigravity_connection(
            values.get("ANTIGRAVITY_SSH_URL", "").rstrip("/"),
            values.get("ANTIGRAVITY_CREDENTIAL", ""),
        )
        if json.loads(values.get("MODEL_CATALOGS") or "{}") or values.get("MODEL_PROVIDER") not in (
            "", None, "google"
        ):
            raise ValueError(f"[{where}] Antigravity 使用 ACP 公布的模型目录和 google 服务商")
        return
    else:
        endpoint = values.get("OPENCODE_URL", "")
        if not endpoint or not _valid_http_url(endpoint, https_only=True, no_auth=True):
            raise ValueError(f"[{where}] OPENCODE_URL 必须是 HTTPS 地址且不含凭据、查询或片段")
        auth = values.get("OPENCODE_AUTH_TYPE", "")
        if auth not in {"basic", "bearer"}:
            raise ValueError(f"[{where}] OPENCODE_AUTH_TYPE 必须是 basic 或 bearer")
        for key in ("OPENCODE_AGENT", "OPENCODE_PROVIDER", "MODEL"):
            if not values.get(key):
                raise ValueError(f"[{where}] 缺少 {key}")
        if auth == "bearer" and not values.get("OPENCODE_TOKEN"):
            raise ValueError(f"[{where}] 缺少 OPENCODE_TOKEN")
        if auth == "basic" and (
            not values.get("OPENCODE_USERNAME") or not values.get("OPENCODE_PASSWORD")
        ):
            raise ValueError(f"[{where}] 缺少 OPENCODE_USERNAME 或 OPENCODE_PASSWORD")
        if json.loads(values.get("MODEL_CATALOGS") or "{}"):
            raise ValueError(f"[{where}] OpenCode 使用原生模型目录，不能配置 MODEL_CATALOGS")
    if ws_url and not _valid_ws_url(ws_url):
        raise ValueError(f"[{where}] CODEX_WS_URL 必须是有效的 ws:// 或 wss:// 地址")


class JiraAgentGroupSectionConfig(_StrictSectionModel):
    DISPLAY_NAME: str
    EXECUTOR_BACKEND: Literal["codex", "opencode", "antigravity"] = "codex"
    WORKSPACE_ROOT: str = ""
    COMPONENTS: str = ""
    JIRA_MEMBERS_GROUP: str = ""
    SSH_KEY_PATH: str = ""
    DATASET_PATH: str = ""
    DATASET_EXPECTED_SOURCES: str = "[]"
    DATASET_PROBE_RELATIVE_PATH: str = ""
    DATASET_PROBE_EXPECTED_VALUE: str = ""
    MODEL_PROVIDER: str = ""
    MODEL: str = ""
    MODEL_CATALOGS: str = ""
    TURN_TIMEOUT_SECONDS: int
    MAX_CONCURRENT: int = Field(ge=1)
    CODEX_WS_URL: str = ""
    CODEX_WS_TOKEN: str = ""
    OPENCODE_URL: str = ""
    OPENCODE_AGENT: str = ""
    OPENCODE_PROVIDER: str = ""
    OPENCODE_AUTH_TYPE: str = ""
    OPENCODE_TOKEN: str = ""
    OPENCODE_USERNAME: str = ""
    OPENCODE_PASSWORD: str = ""
    OPENCODE_CA_FILE: str = ""
    ANTIGRAVITY_SSH_URL: str = ""
    ANTIGRAVITY_CREDENTIAL: str = ""

    @field_validator("TURN_TIMEOUT_SECONDS")
    @classmethod
    def _check_timeout(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("TURN_TIMEOUT_SECONDS 必须大于 0")
        return value

    @field_validator("SSH_KEY_PATH")
    @classmethod
    def _check_ssh_key(cls, value: str) -> str:
        if value and not value.startswith("/"):
            raise ValueError("SSH_KEY_PATH 必须是服务器 B 上的绝对路径")
        return value

    @model_validator(mode="after")
    def _check_dataset_and_catalogs(self) -> JiraAgentGroupSectionConfig:
        if self.WORKSPACE_ROOT and not self.WORKSPACE_ROOT.startswith("/"):
            raise ValueError("WORKSPACE_ROOT 必须是绝对路径")
        _validate_catalogs(self.MODEL_CATALOGS, "jira_agent")
        try:
            sources = json.loads(self.DATASET_EXPECTED_SOURCES or "[]")
        except ValueError as exc:
            raise ValueError("DATASET_EXPECTED_SOURCES 必须是 JSON 字符串数组") from exc
        if not isinstance(sources, list) or any(
            not isinstance(s, str) or not s.strip() for s in sources
        ):
            raise ValueError("DATASET_EXPECTED_SOURCES 必须是非空来源的 JSON 数组")
        if self.DATASET_PATH and (
            not self.DATASET_PATH.startswith("/") or "\x00" in self.DATASET_PATH
        ):
            raise ValueError("DATASET_PATH 必须是绝对路径")
        if self.DATASET_PROBE_RELATIVE_PATH and (
            self.DATASET_PROBE_RELATIVE_PATH.startswith("/")
            or ".." in self.DATASET_PROBE_RELATIVE_PATH.split("/")
            or "\x00" in self.DATASET_PROBE_RELATIVE_PATH
        ):
            raise ValueError("DATASET_PROBE_RELATIVE_PATH 必须是数据目录内的相对路径")
        if not self.DATASET_PATH and (
            sources or self.DATASET_PROBE_RELATIVE_PATH or self.DATASET_PROBE_EXPECTED_VALUE
        ):
            raise ValueError("配置数据检查前必须填写 DATASET_PATH")
        if len(self.DATASET_PROBE_EXPECTED_VALUE.encode()) > 4096:
            raise ValueError("DATASET_PROBE_EXPECTED_VALUE 不能超过 4096 字节")
        if self.DATASET_PROBE_EXPECTED_VALUE and not self.DATASET_PROBE_RELATIVE_PATH:
            raise ValueError("DATASET_PROBE_EXPECTED_VALUE 需要探测文件路径")
        return self


class JiraExecutorSectionConfig(_StrictSectionModel):
    WORKSPACE_ROOT: str
    SSH_KEY_PATH: str = ""
    MODEL_PROVIDER: str = ""
    MODEL: str = ""
    MODEL_CATALOGS: str = ""
    CODEX_WS_URL: str = ""
    CODEX_WS_TOKEN: str = ""
    OPENCODE_URL: str = ""
    OPENCODE_AGENT: str = ""
    OPENCODE_PROVIDER: str = ""
    OPENCODE_AUTH_TYPE: str = ""
    OPENCODE_TOKEN: str = ""
    OPENCODE_USERNAME: str = ""
    OPENCODE_PASSWORD: str = ""
    OPENCODE_CA_FILE: str = ""
    ANTIGRAVITY_SSH_URL: str = ""
    ANTIGRAVITY_CREDENTIAL: str = ""

    @field_validator("WORKSPACE_ROOT")
    @classmethod
    def _check_root(cls, value: str) -> str:
        if not value or not value.startswith("/"):
            raise ValueError("WORKSPACE_ROOT 必须是绝对路径")
        return value

    @field_validator("SSH_KEY_PATH")
    @classmethod
    def _check_ssh_key(cls, value: str) -> str:
        if value and not value.startswith("/"):
            raise ValueError("SSH_KEY_PATH 必须是服务器 B 上的绝对路径")
        return value


class JiraReviewSectionConfig(_StrictSectionModel):
    CODEX_WS_URL: str
    CODEX_WS_TOKEN: str
    WORKSPACE_ROOT: str
    MODEL: str = ""
    REASONING_EFFORT: str = ""
    TURN_TIMEOUT_SECONDS: int
    REPOSITORY_REF: str = ""

    @field_validator("CODEX_WS_URL")
    @classmethod
    def _check_ws(cls, value: str) -> str:
        if not value or not _valid_ws_url(value):
            raise ValueError("CODEX_WS_URL 必须是有效的 ws:// 或 wss:// 地址")
        return value

    @field_validator("CODEX_WS_TOKEN")
    @classmethod
    def _check_token(cls, value: str) -> str:
        if not value:
            raise ValueError("缺少 CODEX_WS_TOKEN")
        return value

    @field_validator("WORKSPACE_ROOT")
    @classmethod
    def _check_root(cls, value: str) -> str:
        if not value or not value.startswith("/"):
            raise ValueError("WORKSPACE_ROOT 必须是绝对路径")
        return value

    @field_validator("TURN_TIMEOUT_SECONDS")
    @classmethod
    def _check_timeout(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("TURN_TIMEOUT_SECONDS 必须大于 0")
        return value


class NormalizedRuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auth: AuthSectionConfig | None = None
    ldap: LdapSectionConfig | None = None
    jira: JiraSectionConfig | None = None
    jira_agent_users: dict[str, str] = Field(default_factory=dict)
    cicd_agent: CicdAgentSectionConfig | None = None
    jenkins: dict[str, JenkinsSiteSectionConfig] = Field(default_factory=dict)
    xwiki: XwikiSectionConfig | None = None
    gerrit: GerritSectionConfig | None = None
    hpc_manifest_archive: ManifestArchiveSectionConfig | None = None
    site: SiteSectionConfig | None = None
    proxy: ProxySectionConfig | None = None
    jira_agent: dict[str, JiraAgentGroupSectionConfig] = Field(default_factory=dict)
    jira_executor: dict[str, JiraExecutorSectionConfig] = Field(default_factory=dict)
    jira_learning: dict[str, JiraReviewSectionConfig] = Field(default_factory=dict)
    jira_evaluation: dict[str, JiraReviewSectionConfig] = Field(default_factory=dict)


def detect_legacy_config_issues(parser: configparser.ConfigParser) -> list[str]:
    """Return human-readable Chinese migration hints for any legacy sections or keys."""
    issues: list[str] = []
    for sec in parser.sections():
        if sec.startswith(LEGACY_JENKINS_SITE_PREFIX):
            site = sec[len(LEGACY_JENKINS_SITE_PREFIX) :]
            issues.append(
                f"检测到旧版节 [{sec}]：请迁移为 [jenkins:{site}]"
                "（可用 python tools/migrate_runtime_conf.py --write 自动迁移）"
            )
    if parser.has_section("jira"):
        jira_vals = _values(parser, "jira")
        legacy_jira = [k for k in _LEGACY_JIRA_KEYS if k in jira_vals]
        if legacy_jira:
            issues.append(
                f"检测到旧版 [jira] 键名 {', '.join(legacy_jira)}：请去掉 JIRA_ 前缀"
                "（改为 BASE_URL、TOKEN 等），可用 python tools/migrate_runtime_conf.py --"
                "write 自动迁移"
            )
    for legacy_llm_sec in ("llm", "qa_llm"):
        if parser.has_section(legacy_llm_sec):
            issues.append(
                f"检测到已废弃的 [{legacy_llm_sec}] 节：通用大模型已由「平台配置 → 通用大模型」"
                "管理，请删除或注释该节"
                "（可用 python tools/migrate_runtime_conf.py --write 自动处理）"
            )
    if parser.has_section("cicd_agent"):
        agent_vals = _values(parser, "cicd_agent")
        legacy_agent = sorted(k for k in agent_vals if k.startswith("JENKINS_"))
        if legacy_agent:
            issues.append(
                f"检测到旧版 [cicd_agent] 键名 {', '.join(legacy_agent)}：请将 Jenkins "
                "配置迁移到 [jenkins:pde]"
                "（可用 python tools/migrate_runtime_conf.py --write 自动迁移）"
            )
    if parser.has_section("dingtalk"):
        issues.append(
            "检测到已废弃的 [dingtalk] 节：钉钉机器人已由「平台配置 → 通知设置」管理，"
            "请删除或注释该节"
            "（可用 python tools/migrate_runtime_conf.py --write 自动处理）"
        )
    return issues


def validate_normalized(path_or_text: str | Path) -> NormalizedRuntimeConfig:
    """Parse and strictly validate a normalized runtime configuration file or INI text."""
    parser = _parser()
    try:
        if isinstance(path_or_text, Path):
            if not path_or_text.exists():
                raise ConfigError(f"配置文件不存在：{path_or_text}")
            parser.read_string(path_or_text.read_text(encoding="utf-8"), source=str(path_or_text))
        elif "\n" not in path_or_text and "[" not in path_or_text and Path(path_or_text).exists():
            path = Path(path_or_text)
            parser.read_string(path.read_text(encoding="utf-8"), source=str(path))
        else:
            parser.read_string(path_or_text, source="<string>")
    except configparser.Error as exc:
        raise ConfigError(f"release_system.conf 格式错误：{exc}") from exc

    legacy_issues = detect_legacy_config_issues(parser)
    if legacy_issues:
        raise ConfigError("\n".join(legacy_issues))

    payload: dict[str, object] = {
        "jenkins": {},
        "jira_agent": {},
        "jira_executor": {},
        "jira_learning": {},
        "jira_evaluation": {},
    }
    raw_sections: dict[str, dict[str, str]] = {}
    for sec in parser.sections():
        vals = _values(parser, sec)
        raw_sections[sec] = vals
        if sec in {
            "auth",
            "ldap",
            "jira",
            "jira_agent_users",
            "cicd_agent",
            "xwiki",
            "gerrit",
            "hpc_manifest_archive",
            "site",
            "proxy",
        }:
            payload[sec] = vals
        elif sec.startswith(JENKINS_SITE_PREFIX):
            site = sec[len(JENKINS_SITE_PREFIX) :]
            if not re.fullmatch(r"[a-z][a-z0-9_]*", site):
                raise ConfigError(f"release_system.conf 未知或无效的 Jenkins 站点节 [{sec}]")
            payload["jenkins"][site] = vals  # type: ignore[index]
        elif sec.startswith(AGENT_GROUP_PREFIX):
            group = sec[len(AGENT_GROUP_PREFIX) :]
            if not group:
                raise ConfigError(f"release_system.conf 无效的节名 [{sec}]")
            payload["jira_agent"][group] = vals  # type: ignore[index]
        elif sec.startswith(EXECUTOR_PREFIX):
            profile = sec[len(EXECUTOR_PREFIX) :]
            group_name, sep, backend = profile.rpartition(":")
            if not sep or not group_name or backend not in {"codex", "opencode", "antigravity"}:
                raise ConfigError(f"release_system.conf 无效的执行配置节 [{sec}]")
            payload["jira_executor"][profile] = vals  # type: ignore[index]
        elif sec.startswith(LEARNING_GROUP_PREFIX):
            group = sec[len(LEARNING_GROUP_PREFIX) :]
            if not group:
                raise ConfigError(f"release_system.conf 无效的节名 [{sec}]")
            payload["jira_learning"][group] = vals  # type: ignore[index]
        elif sec.startswith(EVALUATION_GROUP_PREFIX):
            group = sec[len(EVALUATION_GROUP_PREFIX) :]
            if not group:
                raise ConfigError(f"release_system.conf 无效的节名 [{sec}]")
            payload["jira_evaluation"][group] = vals  # type: ignore[index]
        else:
            raise ConfigError(f"release_system.conf 包含未知配置节 [{sec}]")

    try:
        model = NormalizedRuntimeConfig.model_validate(payload)
    except ValidationError as exc:
        messages = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", ()))
            messages.append(f"{loc}: {err.get('msg')}")
        raise ConfigError("release_system.conf 校验失败：\n" + "\n".join(messages)) from exc

    # Cross-check jira_executor profiles and single-backend jira_agent groups.
    for profile, exec_cfg in model.jira_executor.items():
        group_name, _, backend = profile.rpartition(":")
        if group_name not in model.jira_agent:
            raise ConfigError(
                f"release_system.conf [{EXECUTOR_PREFIX}{profile}] 缺少对应的 [jira_agent:"
                f"{group_name}]"
            )
        exec_vals = raw_sections[f"{EXECUTOR_PREFIX}{profile}"]
        try:
            _validate_catalogs(exec_cfg.MODEL_CATALOGS, f"{EXECUTOR_PREFIX}{profile}")
            _validate_backend_fields(backend, exec_vals, f"{EXECUTOR_PREFIX}{profile}")
        except ValueError as exc:
            raise ConfigError(f"release_system.conf {exc}") from exc

    for group_name, group_cfg in model.jira_agent.items():
        default_profile = f"{group_name}:{group_cfg.EXECUTOR_BACKEND}"
        if default_profile not in model.jira_executor:
            group_vals = raw_sections[f"{AGENT_GROUP_PREFIX}{group_name}"]
            if not group_cfg.WORKSPACE_ROOT:
                raise ConfigError(
                    f"release_system.conf [{AGENT_GROUP_PREFIX}{group_name}] 缺少 WORKSPACE_ROOT"
                )
            try:
                _validate_backend_fields(
                    group_cfg.EXECUTOR_BACKEND,
                    group_vals,
                    f"{AGENT_GROUP_PREFIX}{group_name}",
                )
            except ValueError as exc:
                raise ConfigError(f"release_system.conf {exc}") from exc

    return model
