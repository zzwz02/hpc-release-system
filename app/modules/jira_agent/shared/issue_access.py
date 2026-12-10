"""Shared JIRA issue fetching, actor permissions, and cybersecurity risk locks."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import urllib.error

from app.core.api.errors import ApiError, AuthzError, DomainValidationError
from app.core.db.registries import open_jira_agent_db
from app.integrations import jira
from app.modules.jira_agent.shared import preflight_repo
from app.modules.platform.public import jira_username_for_user

_ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*-\d+$")
RISK_LOCK_MESSAGE = "该 JIRA 已触发 cybersecurity risk warning，owner 操作已锁定，仅 RM 可以处理"


def normalize_issue_key(issue_key: str) -> str:
    key = (issue_key or "").strip().upper()
    if not _ISSUE_KEY_RE.match(key):
        raise ValueError("请输入有效的 JIRA 编号，例如 MC3-7672")
    return key


async def fetch_issue(issue_key: str) -> dict:
    key = normalize_issue_key(issue_key)
    try:
        return await asyncio.to_thread(jira.get_issue, key)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise ApiError(404, f"JIRA 工单 {key} 不存在或无权访问") from exc
        raise ApiError(502, f"读取 JIRA 失败：HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ApiError(502, f"无法连接 JIRA：{exc.reason}") from exc
    except RuntimeError as exc:
        raise DomainValidationError(str(exc)) from exc


def same_user(a: str, b: str) -> bool:
    return bool(a) and bool(b) and a.casefold() == b.casefold()


def is_rm(user: dict) -> bool:
    return user.get("role") == "RM"


def assignee_name(issue: dict) -> str:
    return str((issue.get("assignee") or {}).get("name", ""))


def risk_locked(issue_key: str, conn: sqlite3.Connection | None = None) -> bool:
    if conn is not None:
        return preflight_repo.issue_locked(conn, issue_key)
    with open_jira_agent_db() as db_conn:
        return preflight_repo.issue_locked(db_conn, issue_key)


def check_risk_lock(user: dict, issue_key: str, conn: sqlite3.Connection | None = None) -> None:
    if not is_rm(user) and risk_locked(issue_key, conn):
        raise AuthzError(RISK_LOCK_MESSAGE)


def is_assignee_or_rm(user: dict, issue: dict) -> bool:
    return is_rm(user) or same_user(jira_username_for_user(user), assignee_name(issue))


def can_act(user: dict, issue: dict) -> bool:
    return is_assignee_or_rm(user, issue) and (is_rm(user) or not risk_locked(issue["key"]))


def check_actor(user: dict, issue: dict) -> None:
    check_risk_lock(user, issue["key"])
    if not can_act(user, issue):
        raise AuthzError("只有当前 JIRA assignee 或 RM 可以把工单交给 agent 或与 agent 对话")


def can_view_issue(user: dict) -> bool:
    return user.get("role") in ("RM", "Owner")
