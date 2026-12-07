"""Dynamic runtime loading of configured JIRA agent groups and public site URLs."""

from __future__ import annotations

from app.core import runtime_config
from app.modules.jira_agent.shared import connections_service
from app.modules.jira_agent.shared.domain.config import AgentGroup, groups_from_sections


def load_groups() -> dict[str, AgentGroup]:
    return connections_service.attach(
        groups_from_sections(*runtime_config.agent_execution_sections())
    )


def conversation_url(conversation_id: str) -> str:
    base = runtime_config.section("site").get("PUBLIC_BASE_URL", "").rstrip("/")
    return f"{base}/jira-agent?conversation={conversation_id}" if base else ""
