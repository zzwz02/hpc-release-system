"""Runtime service configuration — one sectioned INI file, release_system.conf.

Sections: [auth] [ldap] [jira] [llm] [cicd_agent] [jenkins_<site>] [xwiki] [hpc_manifest_archive] [dingtalk] [proxy] [site] and one
[jira_agent:<group>] per JIRA agent and [jira_learning:<group>] per learning service and [jira_evaluation:<group>] per evaluator;
release_system.conf.example documents every
key.  Accessors re-read the file on every call (it is a few KB), so an edit
applies on the next use without a restart.

Code never substitutes a value for a missing key: an absent section means the
integration is not configured, and a missing required key is a ConfigError
naming it.  Optional keys left empty only switch their feature off.
"""
from __future__ import annotations

import configparser
import re
from urllib.parse import urlsplit

from app.config import settings

AGENT_GROUP_PREFIX = "jira_agent:"
EXECUTOR_PREFIX = "jira_executor:"
LEARNING_GROUP_PREFIX = "jira_learning:"


class ConfigError(RuntimeError):
    """A required key of release_system.conf is missing or malformed."""


def _parser() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # keep key case: JIRA_TOKEN, uri, ...
    return parser


def _read() -> configparser.ConfigParser:
    parser = _parser()
    path = settings.runtime_conf_path
    if path.exists():
        parser.read(path, encoding="utf-8")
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
    """Distinguish an explicitly empty section from an absent legacy replacement."""
    return _read().has_section(name)


def agent_group_sections() -> dict[str, dict[str, str]]:
    """Return every [jira_agent:<group>] section, keyed by group name."""
    parser = _read()
    return {
        name[len(AGENT_GROUP_PREFIX):]: _values(parser, name)
        for name in parser.sections()
        if name.startswith(AGENT_GROUP_PREFIX)
    }


def agent_execution_sections() -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """Read group policy and executor profiles from one configuration snapshot."""
    parser = _read()
    def sections(prefix):
        return {name[len(prefix):]: _values(parser, name)
                for name in parser.sections() if name.startswith(prefix)}
    return sections(AGENT_GROUP_PREFIX), sections(EXECUTOR_PREFIX)


def learning_group_sections() -> dict[str, dict[str, str]]:
    """Return independently configured learning servers by group name."""
    parser = _read()
    return {
        name[len(LEARNING_GROUP_PREFIX):]: _values(parser, name)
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
        raise ConfigError(f"release_system.conf [{section_name}] {key} 必须是整数，当前为 {raw!r}") from exc


def session_cookie_name() -> str:
    """Opt into deployment-specific cookies; absent [auth] keeps legacy behavior.

    Once configured, the name is required and no legacy cookie is accepted.
    Cookie scope does not include ports, so deployments on one host need
    distinct names. Re-read on use, like the other runtime settings.
    """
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
        parsed.port  # Validate without exposing credentials in error messages.
    except ValueError:
        valid = False
    if not valid:
        raise ConfigError("release_system.conf [proxy] URL 必须是有效的 HTTP/HTTPS 代理地址")
    return proxy
