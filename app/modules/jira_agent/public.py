"""Public interface of the jira_agent subsystem."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from app.core.config import settings
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.modules.jira_agent.conversations.domain.schema import (
    ACTIONS_REQUIRED,
    CONCLUSIONS,
    parse_stored_result,
    result_state,
)
from app.modules.jira_agent.conversations.repo import turn_repo
from app.modules.jira_agent.conversations.router import router as conversations_router
from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner
from app.modules.jira_agent.learning.router import router as learning_router
from app.modules.jira_agent.learning.runner import JiraLearningRunner
from app.modules.jira_agent.learning.worker import LearningWorkerPool
from app.modules.jira_agent.shared.domain.config import (
    failure_reason_label,
    groups_from_sections,
)
from app.modules.jira_agent.shared.domain.result import validate_assistance
from app.modules.jira_agent.shared.ssh_key_service import KeySessionManager
from app.modules.jira_agent.skills.knowledge.runtime import opencode_files
from app.modules.jira_agent.skills.router import router as skills_router
from app.modules.jira_agent.testing.builtins import (
    initialize as initialize_testing_builtins,
)
from app.modules.jira_agent.testing.router import router as testing_router
from app.modules.jira_agent.testing.runner import TestingRunner
from app.modules.platform import public as platform_public


def get_routers() -> tuple[APIRouter, ...]:
    return (
        conversations_router,
        learning_router,
        skills_router,
        testing_router,
    )


def jira_notification_message(turn: Any, submitter_name: str = "") -> str:
    name = " ".join(submitter_name.split()) or turn["created_by"]
    prefix = f"{turn['issue_key']}（交单：{name}）jira agent"
    if turn["status"] in ("failed", "interrupted"):
        status = "失败" if turn["status"] == "failed" else "已中断"
        return prefix + status + "：" + failure_reason_label(turn["error"])
    if turn["delivery_status"] == "incomplete":
        return prefix + " 分析已完成，交付不完整"
    result = parse_stored_result(turn["result_json"])
    conclusion, action = result_state(result)
    label = CONCLUSIONS[conclusion]
    extra = ACTIONS_REQUIRED[action]
    if extra:
        label += " · " + extra
    return prefix + " " + label


async def poll_completed_turns_for_notification(
    channel: dict[str, Any],
    poller: platform_public.NotificationPoller,
) -> None:
    conn = open_jira_agent_db()
    try:
        with transaction(conn):
            since = turn_repo.ensure_notification_activation(conn)
        turns = turn_repo.list_unnotified_completed_turns(conn, since)
        if not turns:
            return
        usernames = list({turn["created_by"] for turn in turns})
        with closing(
            sqlite3.connect(Path(settings.db_path).resolve().as_uri() + "?mode=ro", uri=True)
        ) as users:
            users.row_factory = sqlite3.Row
            names = platform_public.display_names_for(users, usernames)
        for turn in turns:
            name = (names.get(turn["created_by"]) or "").strip()
            await poller.send_once(
                conn,
                channel,
                "jira:" + turn["id"],
                jira_notification_message(turn, name),
            )
    finally:
        conn.close()


__all__ = [
    "JiraAgentRunner",
    "JiraLearningRunner",
    "KeySessionManager",
    "LearningWorkerPool",
    "TestingRunner",
    "get_routers",
    "groups_from_sections",
    "initialize_testing_builtins",
    "jira_notification_message",
    "opencode_files",
    "poll_completed_turns_for_notification",
    "validate_assistance",
]
