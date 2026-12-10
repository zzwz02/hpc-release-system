"""JIRA issue preview, JQL search, and handled issues listing."""

from __future__ import annotations

import asyncio
import sqlite3
import urllib.error
from typing import TYPE_CHECKING

from app.core import runtime_config
from app.core.api.errors import ApiError, AuthzError, DomainValidationError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import loads_json
from app.integrations import jira
from app.modules.jira_agent.conversations import views
from app.modules.jira_agent.conversations.domain.schema import result_state
from app.modules.jira_agent.conversations.repo import conversation_repo, turn_repo
from app.modules.jira_agent.shared import group_config, issue_access
from app.modules.jira_agent.shared.domain import config as domain_config
from app.modules.platform.public import jira_username_for_user

if TYPE_CHECKING:
    from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner

MAX_UPLOAD_FILES = 10
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_SEARCH_RESULTS = 50
HANDLED_JQL_CHUNK = 100
DEFAULT_OWNER_QA_REPORTER_GROUP = "dl.sw_qa"


def owner_qa_reporter_group() -> str:
    """Return the Jira reporter group whose bugs appear in the RM default search."""
    return (
        str(runtime_config.section("jira").get("AGENT_OWNER_QA_REPORTER_GROUP") or "").strip()
        or DEFAULT_OWNER_QA_REPORTER_GROUP
    )


_SEARCH_ISSUE_FIELDS = (
    "key",
    "url",
    "summary",
    "issue_type",
    "status",
    "priority",
    "assignee",
    "reporter",
    "components",
    "created",
    "updated",
)


async def _jql_search(jql: str, *, max_results: int, validate: bool = True) -> dict:
    try:
        return await asyncio.to_thread(
            jira.search_issues, jql, max_results=max_results, validate=validate
        )
    except urllib.error.HTTPError as exc:
        raise ApiError(502, f"JIRA 查询失败：HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ApiError(502, f"无法连接 JIRA：{exc.reason}") from exc
    except RuntimeError as exc:
        raise DomainValidationError(str(exc)) from exc


def _search_item(
    conn: sqlite3.Connection,
    user: dict,
    issue: dict,
    conversation: dict | None,
) -> dict:
    assignee = issue_access.assignee_name(issue)
    reporter = (issue.get("reporter") or {}).get("name", "")
    visible = conversation and views.can_view(user, conversation, reporter)
    return {
        **{field: issue.get(field) for field in _SEARCH_ISSUE_FIELDS},
        "risk_locked": issue_access.risk_locked(issue["key"]),
        "can_handover": issue_access.can_act(user, issue) and bool(assignee),
        "open_conversation": (
            {
                "id": conversation["id"],
                "owner": conversation["owner"],
                "owner_is_assignee": issue_access.same_user(conversation["owner"], assignee),
                "state": views.conversation_state(
                    conversation, turn_repo.latest_turn(conn, conversation["id"])
                ),
            }
            if visible and conversation
            else None
        ),
    }


async def preview_issue(
    user: dict,
    issue_key: str,
    *,
    runner: JiraAgentRunner | None = None,
) -> dict:
    issue = await issue_access.fetch_issue(issue_key)
    with open_jira_agent_db() as conn:
        if not issue_access.can_view_issue(user):
            raise ApiError(404, "JIRA 工单不存在或无权访问")
        reporter = (issue.get("reporter") or {}).get("name", "")
        open_conversation = conversation_repo.get_open_conversation(conn, issue["key"])
        if open_conversation and not views.can_view(user, open_conversation, reporter):
            open_conversation = None
        history = [
            views.conversation_view(conn, user, row, runner=runner)
            for row in conversation_repo.list_conversations(conn, issue_key=issue["key"])
            if views.can_view(user, row, reporter)
        ]
    assignee = issue_access.assignee_name(issue)
    try:
        agent_group = domain_config.group_for_issue(
            group_config.load_groups(), issue["components"]
        ).name
    except (DomainValidationError, RuntimeError):
        agent_group = ""
    active = (
        runner.active_for_conversation(open_conversation["id"])
        if runner is not None and open_conversation
        else None
    )
    return {
        "agent_group": agent_group,
        "issue": {
            "key": issue["key"],
            "url": issue["url"],
            "summary": issue["summary"],
            "issue_type": issue["issue_type"],
            "status": issue["status"],
            "priority": issue["priority"],
            "assignee": issue["assignee"],
            "components": issue["components"],
            "attachment_count": len(issue["attachments"]),
            "comment_count": len(issue["comments"]),
        },
        "risk_locked": issue_access.risk_locked(issue["key"]),
        "can_handover": issue_access.can_act(user, issue) and bool(assignee),
        "open_conversation": (
            {
                "id": open_conversation["id"],
                "owner": open_conversation["owner"],
                "owner_is_assignee": issue_access.same_user(open_conversation["owner"], assignee),
                "recovering": active is not None and active.phase == "recovering",
            }
            if open_conversation
            else None
        ),
        "conversations": history,
        "upload_limits": {
            "max_files": MAX_UPLOAD_FILES,
            "max_file_bytes": MAX_UPLOAD_BYTES,
        },
    }


async def search_issues(user: dict, query: str) -> dict:
    if not issue_access.can_view_issue(user) and query.strip():
        raise AuthzError("只有 RM 或 Owner 可以搜索 JIRA 工单")
    mode, value = domain_config.parse_issue_query(query)
    missing: list[str] = []
    jql = ""
    if mode == "key":
        issues = []
        try:
            issues.append(await issue_access.fetch_issue(value))
        except ApiError as exc:
            if exc.status_code != 404:
                raise
            missing.append(value)
        total = len(issues)
    else:
        if mode == "jql":
            jql = value
        elif issue_access.is_rm(user):
            jql = domain_config.default_issue_jql(
                username=user["username"],
                is_rm=True,
                groups=group_config.load_groups(),
                reporter_group=owner_qa_reporter_group(),
            )
        else:
            jql = domain_config.owner_issue_jql(jira_username_for_user(user))
        validate = not (
            mode == "mine" and issue_access.is_rm(user) and "assignee was in membersOf(" in jql
        )
        found = await _jql_search(jql, max_results=MAX_SEARCH_RESULTS, validate=validate)
        issues, total = found["issues"], found["total"]

    with open_jira_agent_db() as conn:
        open_by_key = conversation_repo.open_conversations_by_issue(
            conn, [issue["key"] for issue in issues]
        )
        results = [
            _search_item(conn, user, issue, open_by_key.get(issue["key"])) for issue in issues
        ]
    return {
        "mode": mode,
        "jql": jql,
        "total": total,
        "missing": missing,
        "issues": results,
    }


async def list_handled_issues(user: dict) -> dict:
    """RM sees all handled issues; Owner sees own conversations and own reported issues."""
    with open_jira_agent_db() as conn:
        total, rows = conversation_repo.handled_issues(conn)

    keys = [row["issue_key"] for row in rows]
    jira_by_key: dict[str, dict] = {}
    for start in range(0, len(keys), HANDLED_JQL_CHUNK):
        chunk = keys[start : start + HANDLED_JQL_CHUNK]
        found = await _jql_search(
            f"key in ({', '.join(chunk)})", max_results=len(chunk), validate=False
        )
        jira_by_key.update({issue["key"]: issue for issue in found["issues"]})

    with open_jira_agent_db() as conn:
        open_by_key = conversation_repo.open_conversations_by_issue(conn, keys)
        results = []
        missing = []
        is_rm = issue_access.is_rm(user)
        for row in rows:
            key = row["issue_key"]
            issue = jira_by_key.get(key)
            if issue is None:
                if is_rm or any(
                    conversation_repo.has_owner_history(conn, key, name)
                    for name in {user["username"], jira_username_for_user(user)}
                ):
                    missing.append(key)
                continue
            reporter = (issue.get("reporter") or {}).get("name", "")
            history = conversation_repo.list_conversations(
                conn, issue_key=key, limit=1 if is_rm else 100000
            )
            visible = [item for item in history if views.can_view(user, item, reporter)]
            if not visible:
                continue
            latest = visible[0]
            latest_turn = turn_repo.latest_turn(conn, latest["id"])
            latest_result = loads_json(latest_turn["result_json"], {}) if latest_turn else {}
            if latest_turn and not latest_result.get("conclusion"):
                latest_result["conclusion"] = latest_turn["conclusion"]
            conclusion, action = result_state(latest_result)
            results.append(
                {
                    **_search_item(conn, user, issue, open_by_key.get(key)),
                    "agent": {
                        "conversation_count": (
                            row["conversation_count"] if is_rm else len(visible)
                        ),
                        "last_activity": (
                            row["last_activity"] if is_rm else visible[0]["updated_at"]
                        ),
                        "latest_conversation": {
                            "id": latest["id"],
                            "owner": latest["owner"],
                            "state": views.conversation_state(latest, latest_turn),
                            "conclusion": conclusion,
                            "action_required": action,
                        },
                    },
                }
            )
    return {
        "mode": "handled",
        "jql": "",
        "total": total if issue_access.is_rm(user) else len(results) + len(missing),
        "missing": missing,
        "issues": results,
    }
