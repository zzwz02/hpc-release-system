"""Weekly report JIRA issue activity history reader."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote

from app.integrations import jira

_ACTIVITY_FIELDS = "summary,status,assignee,reporter,created,updated,comment,worklog"


def _activity_time(value: object) -> datetime | None:
    """Parse a JIRA timestamp such as 2026-10-09T15:23:11.000+0800."""
    if not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _username(value: Mapping[str, Any] | None) -> str:
    if not isinstance(value, Mapping):
        return ""
    return str(value.get("name") or value.get("key") or "")


def _person(value: Mapping[str, Any] | None) -> dict[str, str] | None:
    if not isinstance(value, Mapping) or not value:
        return None
    name = str(value.get("name") or value.get("key") or "")
    return {"name": name, "display_name": str(value.get("displayName") or name)}


def _get_json(path: str) -> dict[str, Any]:
    data = jira.request_json("GET", path)
    return data if isinstance(data, dict) else {}


def get_issue_activity(issue_key: str, since: datetime) -> dict[str, Any]:
    """Return one issue's status, assignee and who touched it when."""
    path = f"/rest/api/2/issue/{quote(issue_key, safe='')}"
    raw = _get_json(f"{path}?fields={_ACTIVITY_FIELDS}&expand=changelog")
    fields = raw.get("fields") or {}
    embedded_comments = fields.get("comment") or {}
    raw_comments = embedded_comments.get("comments") or []
    if int(embedded_comments.get("total") or 0) > len(raw_comments):
        raw_comments = []
        seen_comment_ids: set[str] = set()
        for _ in range(100):
            offset = len(raw_comments)
            page = _get_json(f"{path}/comment?startAt={offset}&maxResults=100")
            rows = page.get("comments") or []
            total = page.get("total")
            ids = {str(comment.get("id") or "") for comment in rows}
            if (
                page.get("startAt") != offset
                or not isinstance(total, int)
                or total < offset + len(rows)
                or "" in ids
                or len(ids) != len(rows)
                or seen_comment_ids.intersection(ids)
            ):
                raise ValueError(f"JIRA {issue_key} 评论分页数据异常")
            raw_comments.extend(rows)
            seen_comment_ids.update(ids)
            if len(raw_comments) == total:
                break
            if not rows:
                raise ValueError(f"JIRA {issue_key} 评论分页不完整")
        else:
            raise ValueError(f"JIRA {issue_key} 评论分页超出上限")
    embedded = fields.get("worklog") or {}
    raw_worklogs = embedded.get("worklogs") or []
    if int(embedded.get("total") or 0) > len(raw_worklogs):
        raw_worklogs = _get_json(f"{path}/worklog").get("worklogs") or []

    events: list[dict[str, Any]] = []

    def touch(who: Mapping[str, Any] | None, when: object) -> datetime | None:
        moment = _activity_time(when)
        user = _username(who)
        if user and moment:
            events.append(
                {
                    "user": user,
                    "display": str((who or {}).get("displayName") or ""),
                    "time": moment,
                }
            )
        return moment

    touch(fields.get("reporter"), fields.get("created"))
    changes: list[dict[str, Any]] = []
    for history in (raw.get("changelog") or {}).get("histories") or []:
        moment = touch(history.get("author"), history.get("created"))
        if moment and moment >= since:
            changes.append(
                {
                    "user": _username(history.get("author")),
                    "time": moment,
                    "items": [
                        {
                            "field": item.get("field") or "",
                            "from": item.get("fromString") or "",
                            "to": item.get("toString") or "",
                        }
                        for item in history.get("items") or []
                    ],
                }
            )
    comments: list[dict[str, Any]] = []
    for comment in raw_comments:
        created = touch(comment.get("author"), comment.get("created"))
        if comment.get("updated") != comment.get("created"):
            touch(comment.get("updateAuthor"), comment.get("updated"))
        moment = _activity_time(comment.get("updated") or comment.get("created"))
        if moment and moment >= since:
            comments.append(
                {
                    "id": str(comment.get("id") or ""),
                    "created": created,
                    "author": _username(comment.get("author")),
                    "update_author": _username(comment.get("updateAuthor")),
                    "time": moment,
                    "body": comment.get("body") or "",
                }
            )
    worklogs: list[dict[str, Any]] = []
    for worklog in raw_worklogs:
        moment = touch(worklog.get("author"), worklog.get("created"))
        if moment and moment >= since:
            worklogs.append(
                {
                    "author": _username(worklog.get("author")),
                    "time": moment,
                    "time_spent": worklog.get("timeSpent") or "",
                    "comment": worklog.get("comment") or "",
                }
            )
    return {
        "key": raw.get("key") or issue_key,
        "summary": fields.get("summary") or "",
        "status": (fields.get("status") or {}).get("name", ""),
        "assignee": _person(fields.get("assignee")),
        "events": events,
        "changes": changes,
        "comments": comments,
        "worklogs": worklogs,
    }
