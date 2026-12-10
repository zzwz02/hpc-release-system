"""Shared read projections and visibility checks for JIRA agent conversations."""

from __future__ import annotations

import sqlite3
import urllib.error
from pathlib import Path
from typing import TYPE_CHECKING

from app.core.api.errors import ApiError
from app.core.db.sqlite import loads_json
from app.integrations import jira
from app.integrations.agent_runtime import jira_executor
from app.modules.jira_agent.conversations.repo import (
    comment_repo,
    conversation_repo,
    turn_repo,
)
from app.modules.jira_agent.shared import issue_access
from app.modules.jira_agent.shared.domain import execution as domain_execution
from app.modules.platform.public import jira_username_for_user

if TYPE_CHECKING:
    from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner


def can_view(user: dict, conversation: dict, reporter: str = "") -> bool:
    username = user.get("username", "")
    identity = jira_username_for_user(user)
    return (
        issue_access.is_rm(user)
        or issue_access.same_user(identity, conversation["owner"])
        or issue_access.same_user(username, conversation["created_by"])
        or issue_access.same_user(identity, conversation["created_by"])
        or (user.get("role") == "Owner" and issue_access.same_user(identity, reporter))
    )


def get_visible(conn: sqlite3.Connection, user: dict, conversation_id: str) -> dict:
    conversation = conversation_repo.get_conversation(conn, conversation_id)
    if conversation is None:
        raise ApiError(404, "对话不存在或无权访问")
    if conversation["source_kind"] == "test":
        if not issue_access.is_rm(user):
            raise ApiError(404, "对话不存在或无权访问")
        return conversation
    if can_view(user, conversation):
        return conversation
    if user.get("role") == "Owner":
        try:
            issue = jira.get_issue(conversation["issue_key"])
        except (urllib.error.HTTPError, urllib.error.URLError):
            raise ApiError(404, "对话不存在或无权访问") from None
        if can_view(user, conversation, (issue.get("reporter") or {}).get("name", "")):
            return conversation
    raise ApiError(404, "对话不存在或无权访问")


def turn_view(conn: sqlite3.Connection, turn: dict | None) -> dict | None:
    if turn is None:
        return None
    view = dict(turn)
    view["result"] = loads_json(view.pop("result_json"), None)
    view["post_comment"] = bool(view["post_comment"])
    view["execution_snapshot"] = loads_json(view.pop("execution_snapshot_json", ""), {})
    view["machines_used"] = loads_json(view.pop("machines_used_json", "[]"), [])
    view["delivery_errors"] = loads_json(view.pop("delivery_errors_json"), [])
    publication = comment_repo.comment_publication(conn, turn["id"])
    view["comment_publication_state"] = publication["state"] if publication else ""
    view["comment_edited_by"] = (
        comment_repo.comment_edited_by(conn, turn["id"])
        if turn["comment_status"] == "posted"
        else ""
    )
    view["queue_position"] = (
        turn_repo.queue_position(conn, turn["id"]) if turn["status"] == "queued" else None
    )
    return view


def conversation_state(conversation: dict, latest: dict | None) -> str:
    if conversation["status"] != "open":
        return "closed"
    if latest is None:
        return "idle"
    if latest["status"] == "completed":
        if latest["delivery_status"] == "collecting":
            return "delivering"
        if latest["delivery_status"] == "incomplete":
            return "delivery_incomplete"
        return "waiting_review"
    return str(latest["status"])


def conversation_view(
    conn: sqlite3.Connection,
    user: dict,
    conversation: dict,
    *,
    runner: JiraAgentRunner | None = None,
) -> dict:
    latest = turn_repo.latest_turn(conn, conversation["id"])
    active = runner.active_for_conversation(conversation["id"]) if runner is not None else None
    locked = conversation["source_kind"] == "jira" and issue_access.risk_locked(
        conversation["issue_key"], conn
    )
    can_write = (
        (not locked or issue_access.is_rm(user))
        and conversation["status"] == "open"
        and (
            issue_access.is_rm(user)
            or issue_access.same_user(jira_username_for_user(user), conversation["owner"])
        )
    )
    browse = (
        (jira.browse_url() + conversation["issue_key"] if jira.browse_url() else "")
        if conversation["source_kind"] == "jira"
        else ""
    )
    return {
        **{
            k: v
            for k, v in conversation.items()
            if k not in ("execution_config_json", "execution_snapshot_json")
        },
        "execution": domain_execution.configuration(conversation),
        "executor_backend": loads_json(conversation.get("executor_binding_json") or "{}", {}).get(
            "backend", "codex"
        ),
        "execution_snapshot": loads_json(conversation.get("execution_snapshot_json", ""), {}),
        "machines_used": (loads_json(latest.get("machines_used_json", "[]"), []) if latest else []),
        "state": conversation_state(conversation, latest),
        "phase": active.phase if active else "",
        "latest_turn": turn_view(conn, latest),
        "risk_locked": locked,
        "read_only": not can_write or conversation["source_kind"] == "test",
        "can_write": can_write and conversation["source_kind"] != "test",
        "opencode_session_url": jira_executor.opencode_session_url(conversation),
        "browse_url": browse,
    }


def file_view(record: dict) -> dict:
    view = {k: v for k, v in record.items() if k != "local_path"}
    view["downloadable"] = bool(record["local_path"])
    view["preview"] = ""
    view["preview_truncated"] = False
    name = (record["remote_path"] or record["name"]).lower()
    if record["local_path"] and name.endswith((".patch", ".diff")):
        path = Path(record["local_path"])
        if path.is_file():
            with path.open("rb") as stream:
                data = stream.read(64 * 1024 + 1)
            view["preview"] = data[: 64 * 1024].decode("utf-8", errors="replace")
            view["preview_truncated"] = len(data) > 64 * 1024
    return view
