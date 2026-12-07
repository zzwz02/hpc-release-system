"""MCP tool registry — the extension point for new MCP features."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from app.modules.ai_tools.mcp.domain import (
    MCP_LDAP_PATTERNS,
    MCP_ROLES,
    can_use_jenkins,
    can_use_tool,
)
from app.modules.ai_tools.mcp.jira_access import JiraReadAccess
from app.modules.ai_tools.mcp.state import McpRuntimeState
from app.modules.platform.public import LDAP_GROUP_GRANTS, ldap_group_matches

LOG_ARG_MAX_CHARS = 500


class ToolError(Exception):
    """A failure the calling agent should read and may act on."""


@dataclass
class ToolLog:
    """What a call acted on, for the log row and the statistics page."""

    target_type: str = ""
    target: str = ""
    summary: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolResult:
    content: list[dict[str, Any]]
    log: ToolLog = field(default_factory=ToolLog)
    is_error: bool = False

    @classmethod
    def text(cls, *texts: str, log: ToolLog | None = None) -> ToolResult:
        return cls([{"type": "text", "text": text} for text in texts], log or ToolLog())


@dataclass
class ToolContext:
    """Who is calling and from where; handed to every handler."""

    caller: Any
    session: dict[str, Any]
    base_url: str
    log: ToolLog = field(default_factory=ToolLog)
    jira_write_all: bool = False
    mcp_state: McpRuntimeState | None = None

    @property
    def user(self) -> dict[str, Any]:
        return dict(self.caller.user)

    @cached_property
    def jira_read(self) -> JiraReadAccess:
        return JiraReadAccess(self.user)

    @property
    def client_name(self) -> str:
        return self.session.get("client_name") or "MCP 客户端"

    @property
    def actor(self) -> str:
        name = self.user.get("display_name") or self.user.get("username", "")
        return (
            f"{name}（{self.user.get('username', '')}）"
            if name != self.user.get("username")
            else name
        )


@dataclass(frozen=True)
class Tool:
    name: str
    category: str
    title: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[ToolContext, dict[str, Any]], ToolResult]
    roles: tuple[str, ...] = ()
    read_only: bool = True
    destructive: bool = True
    log_args: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    confirm: Callable[[ToolContext, dict[str, Any]], str] | None = None
    prepare: Callable[[ToolContext, dict[str, Any]], dict[str, Any]] | None = None
    jenkins_site: str = ""
    available: Callable[[], bool] | None = None
    ldap_group_grant: str = ""
    requires_identity_verification: bool = False

    @property
    def requires_confirmation(self) -> bool:
        return not self.read_only and self.destructive

    def confirmation_message(self, ctx: ToolContext, arguments: dict[str, Any]) -> str:
        if self.confirm:
            return self.confirm(ctx, arguments)
        return (
            f"即将执行「{self.title}」（{self.name}）。"
            "请核对操作参数，确认后执行。\n\n"
            f"操作参数：\n{json.dumps(arguments, ensure_ascii=False, indent=2)}"
        )

    def definition(self) -> dict[str, Any]:
        annotations: dict[str, Any] = {"title": self.title, "readOnlyHint": self.read_only}
        if not self.read_only:
            annotations["destructiveHint"] = self.destructive
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": annotations,
        }

    @property
    def enabled(self) -> bool:
        return self.available is None or self.available()

    def default_grants(self) -> tuple[str, ...]:
        if self.jenkins_site:
            roles = tuple(role for role in MCP_ROLES if can_use_jenkins(role, self.jenkins_site))
            return roles + LDAP_GROUP_GRANTS.get(f"mcp.jenkins.{self.jenkins_site}", ())
        roles = tuple(
            role
            for role in MCP_ROLES
            if can_use_tool(role, self.name) and (not self.roles or role in self.roles)
        )
        return roles + (LDAP_GROUP_GRANTS.get(self.ldap_group_grant, ()) if self.read_only else ())

    def allowed(
        self,
        role: str,
        *,
        groups: tuple[str, ...] = (),
        grants: Sequence[str] | None = None,
    ) -> bool:
        selected = self.default_grants() if grants is None else grants
        return (
            self.enabled
            and role in MCP_ROLES
            and (
                role in selected
                or any(
                    ldap_group_matches(group, pattern)
                    for pattern in MCP_LDAP_PATTERNS
                    if pattern in selected
                    for group in groups
                )
            )
        )

    def logged_args(self, arguments: dict[str, Any]) -> str:
        values = self.log_args(arguments) if self.log_args else arguments
        trimmed = {
            key: (
                value[:LOG_ARG_MAX_CHARS] + "…"
                if isinstance(value, str) and len(value) > LOG_ARG_MAX_CHARS
                else value
            )
            for key, value in values.items()
        }
        return json.dumps(trimmed, ensure_ascii=False, sort_keys=True)


_REGISTRY: dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    if tool.name in _REGISTRY and _REGISTRY[tool.name] is not tool:
        raise RuntimeError(f"MCP tool {tool.name} registered twice")
    _REGISTRY[tool.name] = tool
    return tool


def load_tools() -> None:
    """Import every feature module so its tools register (idempotent)."""
    from app.modules.ai_tools.mcp.tools import (  # noqa: F401
        jenkins,
        jenkins_discovery,
        jira,
        jira_attachments,
        skill,
        wiki,
    )


def registered_tools() -> list[Tool]:
    load_tools()
    return list(_REGISTRY.values())


def get_tool(name: str) -> Tool | None:
    load_tools()
    return _REGISTRY.get(name)
