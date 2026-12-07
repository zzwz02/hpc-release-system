"""Jira issue reads, snapshots, JQL search, permissions, and activity history."""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

from .client import _person
from .client import _request as _client_request
from .client import _require_config as _client_require_config

_ISSUE_FIELDS = (
    "summary,issuetype,status,priority,project,assignee,reporter,components,"
    "labels,description,attachment,comment,created,updated"
)
_SEARCH_FIELDS = [
    "summary",
    "status",
    "assignee",
    "reporter",
    "priority",
    "issuetype",
    "components",
    "created",
    "updated",
]
_ACTIVITY_FIELDS = "summary,status,assignee,reporter,created,updated,comment,worklog"


class JiraQueryError(ValueError):
    """JQL rejected by JIRA (HTTP 400); message carries JIRA's explanation."""


def _pkg_request():
    pkg = sys.modules.get(__package__ or "")
    return getattr(pkg, "_request", _client_request) if pkg is not None else _client_request


def _require_config():
    pkg = sys.modules.get(__package__ or "")
    fn = (
        getattr(pkg, "_require_config", _client_require_config)
        if pkg is not None
        else _client_require_config
    )
    return fn()


_ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*-\d+$")


def normalize_issue_key(issue_key: str) -> str:
    key = (issue_key or "").strip().upper()
    if not _ISSUE_KEY_RE.match(key):
        raise ValueError("请输入有效的 JIRA 编号，例如 MC3-7672")
    return key


def assignee_name(issue: dict) -> str:
    assignee = issue.get("assignee")
    if not isinstance(assignee, dict):
        return ""
    return str(assignee.get("name") or "").strip()


def get_issue(issue_key: str) -> dict:
    """Return a normalised snapshot of one issue."""
    cfg = _require_config()
    raw = _pkg_request()(
        cfg["BASE_URL"],
        cfg["TOKEN"],
        "GET",
        f"/rest/api/2/issue/{quote(issue_key)}?fields={_ISSUE_FIELDS}",
    )
    return _issue_data(raw, cfg["BASE_URL"], issue_key)


def visible_project_keys() -> tuple[str, ...]:
    cfg = _require_config()
    projects = _pkg_request()(cfg["BASE_URL"], cfg["TOKEN"], "GET", "/rest/api/2/project")
    if not isinstance(projects, list):
        raise RuntimeError("JIRA 返回的项目列表无效")
    keys = []
    for project in projects:
        key = project.get("key") if isinstance(project, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise RuntimeError("JIRA 返回了无效的项目编号")
        keys.append(key)
    return tuple(sorted(set(keys)))


def account_can_browse(username: str, *, project_key: str = "", issue_key: str = "") -> bool:
    """Check a named Jira user, independent of the service account's own permissions."""
    if bool(project_key) == bool(issue_key):
        raise ValueError("JIRA 权限核验需要指定一个项目或工单")
    cfg = _require_config()
    params = {"username": username, "maxResults": 50}
    params["projectKey" if project_key else "issueKey"] = project_key or issue_key
    try:
        users = _pkg_request()(
            cfg["BASE_URL"],
            cfg["TOKEN"],
            "GET",
            f"/rest/api/2/user/viewissue/search?{urlencode(params)}",
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise
    if not isinstance(users, list):
        raise RuntimeError("JIRA 返回的账号权限结果无效")
    return any(
        isinstance(user, dict)
        and user.get("active") is True
        and isinstance(user.get("name"), str)
        and user["name"].casefold() == username.casefold()
        for user in users
    )


def _issue_data(raw: dict, base_url: str, issue_key: str) -> dict:
    fields = raw.get("fields") or {}
    key = raw.get("key") or issue_key
    comments = (fields.get("comment") or {}).get("comments") or []
    return {
        "key": key,
        "url": f"{base_url}/browse/{key}",
        "summary": fields.get("summary") or "",
        "issue_type": (fields.get("issuetype") or {}).get("name", ""),
        "status": (fields.get("status") or {}).get("name", ""),
        "priority": (fields.get("priority") or {}).get("name", ""),
        "project": (fields.get("project") or {}).get("name", ""),
        "assignee": _person(fields.get("assignee")),
        "reporter": _person(fields.get("reporter")),
        "components": [c.get("name", "") for c in fields.get("components") or []],
        "labels": list(fields.get("labels") or []),
        "description": fields.get("description") or "",
        "created": fields.get("created") or "",
        "updated": fields.get("updated") or "",
        "comments": [
            {
                "id": str(c.get("id", "")),
                "author": (_person(c.get("author")) or {}).get("display_name", ""),
                "created": c.get("created") or "",
                "body": c.get("body") or "",
            }
            for c in comments
        ],
        "attachments": [
            {
                "id": str(a.get("id", "")),
                "filename": a.get("filename") or "",
                "size": int(a.get("size") or 0),
                "mime_type": a.get("mimeType") or "",
                "content_url": a.get("content") or "",
            }
            for a in fields.get("attachment") or []
        ],
    }


def get_issue_snapshot(issue_key: str, *, timeout_seconds: float = 120) -> dict:
    """Collect visible fields and all comment pages for one agent turn."""
    cfg = _require_config()
    started = datetime.now(UTC).isoformat()
    deadline = time.monotonic() + min(120, max(0, timeout_seconds))
    req_fn = _pkg_request()

    def fetch(path: str):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Snapshot collection deadline exceeded")
        return req_fn(
            cfg["BASE_URL"],
            cfg["TOKEN"],
            "GET",
            path,
            timeout=min(20, remaining),
            max_bytes=8 * 1024 * 1024,
        )

    class Incomplete(ValueError):
        pass

    def failure(exc: Exception) -> str:
        if isinstance(exc, Incomplete):
            return str(exc)
        if isinstance(exc, urllib.error.HTTPError):
            return f"http_{exc.code}"
        if isinstance(exc, TimeoutError):
            return "collection_timeout"
        return "invalid_response" if isinstance(exc, (ValueError, TypeError)) else "request_failed"

    raw = fetch(f"/rest/api/2/issue/{quote(issue_key, safe='')}")
    if (
        not isinstance(raw, dict)
        or raw.get("key") != issue_key
        or not isinstance(raw.get("fields"), dict)
    ):
        raise ValueError("Jira snapshot identity or fields are invalid")
    fields = raw["fields"]
    parts: dict[str, dict[str, Any]] = {
        "issue": {"status": "complete"},
        "description": {"status": "complete" if "description" in fields else "unavailable"},
        "custom_fields": {"status": "complete"},
        "attachment_metadata": {
            "status": "complete" if isinstance(fields.get("attachment"), list) else "unavailable"
        },
    }
    definitions = []
    try:
        definitions = fetch("/rest/api/2/field")
        if not isinstance(definitions, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("id"), str)
            for item in definitions
        ):
            raise Incomplete("invalid_field_definitions")
        parts["field_definitions"] = {"status": "complete"}
    except (OSError, ValueError, TypeError) as exc:
        definitions = []
        parts["field_definitions"] = {"status": "unavailable", "error_code": failure(exc)}
    names = {item["id"]: item for item in definitions}
    custom = {
        key: {
            "name": names.get(key, {}).get("name") or key,
            "value": value,
            "raw": value,
            "schema": names.get(key, {}).get("schema"),
        }
        for key, value in fields.items()
        if key.startswith("customfield_")
    }
    parts["custom_fields"]["collected"] = len(custom)
    comments: list[dict[str, Any]] = []
    seen: set[str] = set()
    pages = []
    total = None
    size = 0
    try:
        for _ in range(100):
            offset = len(comments)
            page = fetch(
                f"/rest/api/2/issue/{quote(issue_key, safe='')}/comment?startAt={offset}"
                "&maxResults=100"
            )
            if not isinstance(page, dict) or not isinstance(page.get("comments"), list):
                raise Incomplete("invalid_comment_page")
            items = page["comments"]
            reported = page.get("total")
            if (
                type(reported) is not int
                or type(page.get("startAt")) is not int
                or page.get("startAt") != offset
                or reported < offset + len(items)
            ):
                raise Incomplete("invalid_comment_offset_or_total")
            if total is not None and reported != total:
                raise Incomplete("comment_total_changed")
            total = reported
            ids = [
                str(item["id"])
                for item in items
                if isinstance(item, dict) and type(item.get("id")) in (str, int) and str(item["id"])
            ]
            if len(ids) != len(items) or len(set(ids)) != len(ids) or seen.intersection(ids):
                raise Incomplete("comment_ids_missing_or_repeated")
            size += len(json.dumps(items, ensure_ascii=False).encode("utf-8"))
            if size > 8 * 1024 * 1024:
                raise Incomplete("comment_size_budget_exceeded")
            seen.update(ids)
            comments.extend(items)
            pages.append({"startAt": offset, "count": len(items), "total": total})
            if len(comments) == total:
                parts["comments"] = {"status": "complete"}
                break
            if not items:
                raise Incomplete("comment_page_ended_early")
        else:
            raise Incomplete("comment_page_budget_exceeded")
    except (OSError, ValueError, TypeError) as exc:
        parts["comments"] = {
            "status": "partial" if comments else "unavailable",
            "error_code": failure(exc),
        }
        embedded = fields.get("comment") or {}
        fallback = embedded.get("comments") if isinstance(embedded, dict) else None
        if not comments and isinstance(fallback, list):
            for item in fallback:
                if (
                    isinstance(item, dict)
                    and type(item.get("id")) in (str, int)
                    and str(item["id"])
                    and str(item["id"]) not in seen
                ):
                    seen.add(str(item["id"]))
                    comments.append(item)
            if comments:
                parts["comments"].update(status="partial", fallback="issue_embedded_page")
            if total is None and type(embedded.get("total")) is int:
                total = embedded["total"]
    parts["comments"].update(pages=pages, collected=len(comments), reported_total=total)
    collected = {**raw, "fields": {**fields, "comment": {"comments": comments}}}
    issue = _issue_data(collected, cfg["BASE_URL"], issue_key)
    issue["comments"] = [
        {
            **comment,
            "updated": original.get("updated"),
            "visibility": original.get("visibility"),
            "author_name": (_person(original.get("author")) or {}).get("name", ""),
            "body_raw": original.get("body"),
        }
        for comment, original in zip(issue["comments"], comments, strict=True)
    ]
    issue["comments"].sort(key=lambda item: (item.get("created") or "", item["id"]))
    issue.update(raw_fields=fields, custom_fields=custom, field_definitions=definitions)
    issue["acquisition"] = {
        "status": "complete"
        if all(part["status"] == "complete" for part in parts.values())
        else "partial",
        "source": "website_jira_api",
        "scope": "currently_visible_api_data_not_an_atomic_snapshot",
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        "parts": parts,
        "conflicts": [],
    }
    return issue


def search_issues(
    jql: str,
    *,
    max_results: int = 50,
    validate: bool = True,
    start_at: int | None = None,
) -> dict:
    """Fetch one JQL search page with its total and normalized issue summaries."""
    cfg = _require_config()
    body = {
        "jql": jql,
        "maxResults": max_results,
        "fields": _SEARCH_FIELDS,
        "validateQuery": validate,
    }
    if start_at is not None:
        body["startAt"] = start_at
    try:
        raw = _pkg_request()(
            cfg["BASE_URL"],
            cfg["TOKEN"],
            "POST",
            "/rest/api/2/search",
            body,
        )
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        try:
            messages = json.loads(exc.read() or b"{}").get("errorMessages") or []
        except ValueError:
            messages = []
        raise JiraQueryError("；".join(messages) or "JQL 查询无效") from exc
    if start_at is not None and (
        type(raw.get("startAt")) is not int
        or raw["startAt"] != start_at
        or type(raw.get("total")) is not int
        or raw["total"] < 0
        or not isinstance(raw.get("issues"), list)
    ):
        raise RuntimeError("JIRA 返回的分页信息无效")
    issues = []
    for item in raw.get("issues") or []:
        fields = item.get("fields") or {}
        issues.append(
            {
                "key": item.get("key") or "",
                "url": f"{cfg['BASE_URL']}/browse/{item.get('key') or ''}",
                "summary": fields.get("summary") or "",
                "issue_type": (fields.get("issuetype") or {}).get("name", ""),
                "status": (fields.get("status") or {}).get("name", ""),
                "priority": (fields.get("priority") or {}).get("name", ""),
                "assignee": _person(fields.get("assignee")),
                "reporter": _person(fields.get("reporter")),
                "components": [c.get("name", "") for c in fields.get("components") or []],
                "created": fields.get("created") or "",
                "updated": fields.get("updated") or "",
            }
        )
    return {"total": int(raw.get("total") or 0), "issues": issues}


def _activity_time(value: object) -> datetime | None:
    """Parse a JIRA timestamp such as 2026-10-09T15:23:11.000+0800."""
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    return None


def _username(value: dict | None) -> str:
    return (value or {}).get("name") or (value or {}).get("key") or ""


def get_issue_activity(issue_key: str, since: datetime) -> dict:
    """Return one issue's status, assignee and who touched it when."""
    cfg = _require_config()
    req_fn = _pkg_request()
    path = f"/rest/api/2/issue/{quote(issue_key, safe='')}"
    raw = req_fn(
        cfg["BASE_URL"],
        cfg["TOKEN"],
        "GET",
        f"{path}?fields={_ACTIVITY_FIELDS}&expand=changelog",
    )
    fields = raw.get("fields") or {}
    embedded_comments = fields.get("comment") or {}
    raw_comments = embedded_comments.get("comments") or []
    if int(embedded_comments.get("total") or 0) > len(raw_comments):
        raw_comments = []
        seen_comment_ids: set[str] = set()
        for _ in range(100):
            offset = len(raw_comments)
            page = req_fn(
                cfg["BASE_URL"],
                cfg["TOKEN"],
                "GET",
                f"{path}/comment?startAt={offset}&maxResults=100",
            )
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
        raw_worklogs = (
            req_fn(cfg["BASE_URL"], cfg["TOKEN"], "GET", f"{path}/worklog").get("worklogs") or []
        )

    events: list[dict] = []

    def touch(who: dict | None, when: object) -> datetime | None:
        moment = _activity_time(when)
        user = _username(who)
        if user and moment:
            events.append(
                {"user": user, "display": (who or {}).get("displayName") or "", "time": moment}
            )
        return moment

    touch(fields.get("reporter"), fields.get("created"))
    changes: list[dict] = []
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
    comments: list[dict] = []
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
    worklogs: list[dict] = []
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
