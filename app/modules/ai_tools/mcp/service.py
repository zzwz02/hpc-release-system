"""MCP service — personal access tokens, call logging, statistics, and tickets."""

from __future__ import annotations

import datetime as dt
import json
import logging
import secrets
import sqlite3
import time
import urllib.error
from collections.abc import Callable
from typing import Any

from app.core.api.errors import ApiError, AuthzError
from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.db.sqlite import transaction
from app.core.security.tokens import generate_token, hash_token, token_prefix
from app.core.timeutil import beijing_now, beijing_timestamp
from app.integrations import jira
from app.modules.ai_tools.mcp import access_service, repo
from app.modules.ai_tools.mcp.jira_access import JiraReadAccess
from app.modules.ai_tools.mcp.state import (
    DOWNLOAD_TICKET_SECONDS,
    SETUP_LOCK_SECONDS,
    SETUP_MAX_FAILURES,
    UPLOAD_MAX_BYTES,
    UPLOAD_TICKET_SECONDS,
    DownloadTicket,
    McpCaller,
    McpRuntimeState,
    UploadTicket,
)
from app.modules.platform.public import (
    display_name_map,
    roles_for_capability,
    roles_for_tab,
    verify_local_or_ldap_credentials,
)

logger = logging.getLogger(__name__)

TOKEN_PREFIX = "rsmcp_"
TOKEN_NAME_MAX = 60
STATS_MAX_DAYS = 366
STATS_EXCLUDED_USERNAME = "zhawu"
LOG_PAGE_MAX = 200
SETUP_ACTIONS = ("status", "regenerate")

__all__ = [
    "DOWNLOAD_TICKET_SECONDS",
    "DownloadTicket",
    "LOG_PAGE_MAX",
    "McpCaller",
    "McpRuntimeState",
    "SETUP_ACTIONS",
    "SETUP_LOCK_SECONDS",
    "SETUP_MAX_FAILURES",
    "STATS_EXCLUDED_USERNAME",
    "STATS_MAX_DAYS",
    "TOKEN_NAME_MAX",
    "TOKEN_PREFIX",
    "UPLOAD_MAX_BYTES",
    "UPLOAD_TICKET_SECONDS",
    "UploadTicket",
    "account_action",
    "active_token",
    "authenticate",
    "build_mcp_info",
    "can_use",
    "can_view_all",
    "claim_upload",
    "create_token",
    "download_ticket_attachment",
    "end_session",
    "finish_upload",
    "issue_ticket",
    "issue_upload_ticket",
    "list_tokens",
    "logs",
    "record",
    "redeem_ticket",
    "refresh_session",
    "revoke_token",
    "run_account_action",
    "run_authenticated_action",
    "session_client",
    "start_session",
    "stats",
    "upload_ticket_attachment",
    "verify_credentials",
]


def _state(mcp_state: McpRuntimeState | None) -> McpRuntimeState:
    return mcp_state if mcp_state is not None else McpRuntimeState()


def can_use(role: str) -> bool:
    return role in roles_for_tab("mcp")


def can_view_all(role: str) -> bool:
    return role in roles_for_capability("mcp.logs.view.all")


# ─────────────────────────────────────────────────────────────
# Tokens
# ─────────────────────────────────────────────────────────────


def list_tokens(conn: sqlite3.Connection, user: dict) -> list[dict]:
    return repo.list_tokens(conn, user["username"])


def active_token(conn: sqlite3.Connection, username: str) -> dict | None:
    """The user's one active token (prefix only) with when and from what it was last used."""
    return repo.active_token(conn, username)


def create_token(conn: sqlite3.Connection, user: dict, name: str) -> dict:
    """(Re)generate the user's token; the previous active token stops working at once."""
    name = (name or "").strip()[:TOKEN_NAME_MAX] or "default"
    token = generate_token(TOKEN_PREFIX)
    with transaction(conn):
        repo.revoke_active_tokens(conn, user["username"], beijing_timestamp())
        token_id = repo.insert_token(
            conn,
            username=user["username"],
            name=name,
            token_hash=hash_token(token),
            token_prefix=token_prefix(token, TOKEN_PREFIX),
            created_at=beijing_timestamp(),
        )
    created = repo.get_token(conn, token_id)
    assert created is not None
    return {**created, "token": token}


def revoke_token(conn: sqlite3.Connection, user: dict, token_id: int) -> dict:
    with transaction(conn):
        token = repo.get_token(conn, token_id)
        if not token or token["username"] != user["username"]:
            raise ApiError(404, "token 不存在")
        repo.revoke_token(conn, token_id, beijing_timestamp())
    updated = repo.get_token(conn, token_id)
    assert updated is not None
    return updated


def verify_credentials(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    mcp_state: McpRuntimeState | None = None,
) -> dict:
    """Check website credentials without opening a website session; return the user."""
    state = _state(mcp_state)
    clean_username = (username or "").strip()
    if not clean_username or not password:
        raise PermissionError("用户名和密码不能为空")
    key = clean_username.casefold()
    state.check_setup_throttle(key)
    try:
        user = verify_local_or_ldap_credentials(conn, clean_username, password)
    except PermissionError:
        state.record_setup_failure(key, True)
        raise
    state.record_setup_failure(key, False)
    if not can_use(user["role"]):
        raise AuthzError(f"当前角色 {user['role']} 无权使用 MCP，请联系管理员")
    return user


def account_action(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    action: str,
    name: str,
    mcp_state: McpRuntimeState | None = None,
) -> dict:
    """Password-authenticated token management for the setup script."""
    if action not in SETUP_ACTIONS:
        raise ValueError(f"未知操作：{action}")
    user = verify_credentials(
        conn,
        username=username,
        password=password,
        mcp_state=mcp_state,
    )
    public_user = {k: user.get(k, "") for k in ("username", "role", "display_name")}
    if action == "status":
        return {"user": public_user, "active": active_token(conn, user["username"])}
    created = create_token(conn, user, name)
    record(
        caller=McpCaller(token_id=created["id"], user=user),
        session={},
        kind="token",
        status="ok",
        tool="regenerate_token",
        summary=f"{created['token_prefix']}… {created['name']}",
    )
    return {
        "user": public_user,
        "active": active_token(conn, user["username"]),
        "token": created["token"],
    }


def run_account_action(
    *,
    username: str,
    password: str,
    action: str,
    name: str,
    mcp_state: McpRuntimeState | None = None,
) -> dict:
    """Open main DB, execute account_action, and close."""
    conn = open_main_db(settings.db_path)
    try:
        return account_action(
            conn,
            username=username,
            password=password,
            action=action,
            name=name,
            mcp_state=mcp_state,
        )
    finally:
        conn.close()


def authenticate(conn: sqlite3.Connection, authorization: str) -> McpCaller:
    """Resolve ``Authorization: Bearer <token>``; PermissionError -> 401, AuthzError -> 403."""
    scheme, _, token = (authorization or "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token.startswith(TOKEN_PREFIX):
        raise PermissionError("缺少 MCP token：请求头需要 Authorization: Bearer rsmcp_...")
    row = repo.find_active_token_user(conn, hash_token(token))
    if not row:
        raise PermissionError("MCP token 无效或已吊销")
    if not can_use(row["role"]):
        raise AuthzError(f"当前角色 {row['role']} 无权使用 MCP")
    with transaction(conn):
        repo.touch_token(conn, row["token_id"], beijing_timestamp())
    return McpCaller(
        token_id=row["token_id"],
        user={key: row[key] for key in ("username", "role", "display_name", "auth_source")},
    )


def run_authenticated_action(
    authorization: str,
    fn: Callable[[sqlite3.Connection, McpCaller], Any],
) -> Any:
    """Open main DB, authenticate MCP bearer token, and run *fn(conn, caller)*."""
    conn = open_main_db(settings.db_path)
    try:
        caller = authenticate(conn, authorization)
        return fn(conn, caller)
    finally:
        conn.close()


def _current_caller(row: dict | None, caller: McpCaller) -> McpCaller:
    if not row or row["username"] != caller.user["username"]:
        raise ApiError(401, "MCP token 无效或已吊销，请重新连接")
    if not can_use(row["role"]):
        raise ApiError(403, f"当前角色 {row['role']} 无权使用 MCP")
    return McpCaller(
        row["token_id"],
        {key: row[key] for key in ("username", "role", "display_name", "auth_source")},
    )


# ─────────────────────────────────────────────────────────────
# Sessions and logging
# ─────────────────────────────────────────────────────────────


def start_session(
    conn: sqlite3.Connection,
    caller: McpCaller,
    client: dict,
    protocol_version: str,
    capabilities: dict | None = None,
) -> str:
    session_id = secrets.token_hex(16)
    with transaction(conn):
        repo.insert_session(
            conn,
            session_id=session_id,
            token_id=caller.token_id,
            username=caller.user["username"],
            client_name=str(client.get("name") or "")[:100],
            client_version=str(client.get("version") or "")[:50],
            protocol_version=protocol_version,
            client_capabilities=json.dumps(capabilities or {}, ensure_ascii=False)[:4000],
            created_at=beijing_timestamp(),
        )
    return session_id


def session_client(conn: sqlite3.Connection, caller: McpCaller, session_id: str) -> dict:
    """The client a session belongs to; empty for an unknown or foreign session."""
    session = repo.get_session(conn, session_id) if session_id else None
    if (
        not session
        or session["token_id"] != caller.token_id
        or session["ended_at"]
        or session["username"] != caller.user["username"]
    ):
        return {"session_id": "", "client_name": "", "client_version": "", "can_confirm": False}
    try:
        capabilities = json.loads(session["client_capabilities"] or "{}")
    except ValueError:
        capabilities = {}
    elicitation = capabilities.get("elicitation") if isinstance(capabilities, dict) else None
    return {
        "session_id": session_id,
        "client_name": session["client_name"],
        "client_version": session["client_version"],
        "can_confirm": isinstance(elicitation, dict)
        and (not elicitation or isinstance(elicitation.get("form"), dict)),
    }


def refresh_session(caller: McpCaller, session_id: str) -> tuple[McpCaller, dict]:
    """Resolve a deferred action against fresh token and session state."""
    conn = open_main_db(settings.db_path)
    try:
        current = _current_caller(
            repo.find_active_token_user(conn, token_id=caller.token_id),
            caller,
        )
        return current, session_client(conn, current, session_id)
    finally:
        conn.close()


def end_session(conn: sqlite3.Connection, caller: McpCaller, session_id: str) -> None:
    with transaction(conn):
        repo.end_session(conn, session_id, caller.token_id, beijing_timestamp())


def record(
    *,
    caller: McpCaller,
    session: dict,
    kind: str,
    status: str,
    category: str = "",
    tool: str = "",
    target_type: str = "",
    target: str = "",
    args_json: str = "",
    extra: dict | None = None,
    error: str = "",
    summary: str = "",
    duration_ms: int = 0,
) -> None:
    """Write one log row on its own connection; logging never fails the call."""
    entry = {
        "created_at": beijing_timestamp(),
        "username": caller.user["username"],
        "token_id": caller.token_id,
        "session_id": session.get("session_id", ""),
        "client_name": session.get("client_name", ""),
        "client_version": session.get("client_version", ""),
        "kind": kind,
        "category": category,
        "tool": tool,
        "target_type": target_type,
        "target": target[:200],
        "args_json": args_json,
        "extra_json": json.dumps(extra, ensure_ascii=False, sort_keys=True) if extra else "",
        "status": status,
        "error": error[:1000],
        "result_summary": summary[:500],
        "duration_ms": int(duration_ms),
    }
    try:
        conn = open_main_db(settings.db_path)
        try:
            with transaction(conn):
                repo.insert_log(conn, entry)
        finally:
            conn.close()
    except sqlite3.Error:
        logger.exception("MCP call log write failed")


# ─────────────────────────────────────────────────────────────
# Statistics (AI助手 → MCP)
# ─────────────────────────────────────────────────────────────


def _filters(
    user: dict,
    *,
    days: int,
    username: str,
    include_zhawu: bool,
    **extra: str,
) -> dict[str, str]:
    days = max(1, min(int(days or 30), STATS_MAX_DAYS))
    since = (beijing_now() - dt.timedelta(days=days - 1)).strftime("%Y-%m-%d 00:00:00")
    if not can_view_all(user["role"]):
        username = user["username"]
    return {
        "since": since,
        "username": (username or "").strip(),
        "exclude_username": "" if include_zhawu else STATS_EXCLUDED_USERNAME,
        **{k: (v or "").strip() for k, v in extra.items()},
    }


def _with_names(conn: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    names = display_name_map(conn)
    return [{**row, "display_name": names.get(row["username"], "")} for row in rows]


def stats(
    conn: sqlite3.Connection,
    user: dict,
    *,
    days: int = 30,
    username: str = "",
    token_id: str = "",
    include_zhawu: bool = False,
) -> dict:
    filters = _filters(
        user,
        days=days,
        username=username,
        token_id=token_id,
        include_zhawu=include_zhawu,
    )
    result = repo.stats(conn, filters)
    result["by_user"] = _with_names(conn, result["by_user"])
    result["by_token"] = _with_names(conn, result["by_token"])
    result.update(since=filters["since"], scope="all" if can_view_all(user["role"]) else "mine")
    return result


def logs(
    conn: sqlite3.Connection,
    user: dict,
    *,
    days: int = 30,
    username: str = "",
    category: str = "",
    tool: str = "",
    status: str = "",
    kind: str = "",
    target: str = "",
    token_id: str = "",
    limit: int = 50,
    offset: int = 0,
    include_zhawu: bool = False,
) -> dict:
    filters = _filters(
        user,
        days=days,
        username=username,
        category=category,
        tool=tool,
        status=status,
        kind=kind,
        target=target,
        token_id=token_id,
        include_zhawu=include_zhawu,
    )
    page = repo.list_logs(
        conn,
        filters,
        limit=max(1, min(limit, LOG_PAGE_MAX)),
        offset=max(0, offset),
    )
    page["items"] = _with_names(conn, page["items"])
    return page


def build_mcp_info(
    conn: sqlite3.Connection,
    user: dict,
    *,
    endpoint: str,
    server_name: str,
) -> dict:
    access = access_service.ToolAccess(conn, user)
    tools, warning = access.list_tools()
    return {
        "endpoint": endpoint,
        "server_name": server_name,
        "tools": [
            {
                "name": t.name,
                "title": t.title,
                "category": t.category,
                "read_only": t.read_only,
                "description": t.description,
            }
            for t in tools
        ],
        "access_warnings": [warning] if warning else [],
        "can_view_all": can_view_all(user["role"]),
        "guest_jira_write_all": access.guest_can_write_all_jira,
    }


# ─────────────────────────────────────────────────────────────
# Tickets & attachment transfers
# ─────────────────────────────────────────────────────────────


def issue_ticket(
    caller: McpCaller,
    session: dict,
    *,
    issue_key: str,
    filename: str,
    content_url: str,
    mcp_state: McpRuntimeState | None = None,
) -> str:
    return _state(mcp_state).issue_ticket(
        caller,
        session,
        issue_key=issue_key,
        filename=filename,
        content_url=content_url,
    )


def redeem_ticket(ticket: str, *, mcp_state: McpRuntimeState | None = None) -> DownloadTicket:
    return _state(mcp_state).redeem_ticket(ticket)


def issue_upload_ticket(
    caller: McpCaller,
    session: dict,
    *,
    issue_key: str,
    filename: str,
    mcp_state: McpRuntimeState | None = None,
) -> str:
    return _state(mcp_state).issue_upload_ticket(
        caller,
        session,
        issue_key=issue_key,
        filename=filename,
    )


def claim_upload(ticket: str, *, mcp_state: McpRuntimeState | None = None) -> UploadTicket:
    return _state(mcp_state).claim_upload(ticket)


def finish_upload(
    ticket: str,
    *,
    succeeded: bool,
    mcp_state: McpRuntimeState | None = None,
) -> None:
    _state(mcp_state).finish_upload(ticket, succeeded=succeeded)


def download_ticket_attachment(
    ticket: str,
    *,
    mcp_state: McpRuntimeState | None = None,
) -> tuple[str, bytes]:
    """Validate download ticket + permissions, download from JIRA, and record log."""
    entry = redeem_ticket(ticket, mcp_state=mcp_state)
    caller, session = refresh_session(entry.caller, entry.session.get("session_id", ""))
    if entry.session.get("session_id") and not session["session_id"]:
        raise ApiError(403, "签发下载链接的 MCP 会话已失效")
    access_service.require_tool_access(caller.user, "jira_pull_issue")
    access = JiraReadAccess(caller.user)
    access.require_issue(entry.issue_key)
    try:
        issue = jira.get_issue(entry.issue_key)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise ApiError(403, "附件工单已不可访问，请重新查询") from exc
        raise ApiError(502, "无法核对附件工单") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise ApiError(502, "无法核对附件工单") from exc
    access.require_issue(issue["key"])
    if not any(a["content_url"] == entry.content_url for a in issue["attachments"]):
        raise ApiError(403, "附件已不属于此工单，请重新查询")
    started = time.monotonic()
    log_kw: dict[str, Any] = dict(
        caller=caller,
        session=entry.session,
        kind="download",
        category="jira",
        tool="jira_attachment",
        target_type="jira_issue",
        target=entry.issue_key,
        extra={"filename": entry.filename},
    )
    try:
        data = jira.download_attachment(entry.content_url)
    except (OSError, ValueError, RuntimeError) as exc:
        message = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else str(exc)
        record(
            **log_kw,
            status="error",
            error=message,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise ApiError(502, f"下载 JIRA 附件失败：{message}") from exc
    record(
        **log_kw,
        status="ok",
        summary=f"{len(data)} bytes",
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return entry.filename, data


def upload_ticket_attachment(
    entry: UploadTicket,
    data: bytes,
    *,
    started: float,
) -> tuple[str, str]:
    """Validate upload permissions, upload bytes to JIRA, record log, and return confirmation."""
    from app.modules.ai_tools.mcp.tools.jira import (
        ToolError,
        attachment_reference,
        check_can_write,
    )

    log_kw: dict[str, Any] = dict(
        caller=entry.caller,
        session=entry.session,
        kind="upload",
        category="jira",
        tool="jira_attachment_upload",
        target_type="jira_issue",
        target=entry.issue_key,
    )
    try:
        caller, session = refresh_session(entry.caller, entry.session["session_id"])
        if not session["session_id"]:
            raise ApiError(403, "签发上传链接的 MCP 会话已失效")
        log_kw["caller"] = caller
        scope = access_service.require_tool_access(caller.user, "jira_upload_attachment")
        issue = check_can_write(
            caller.user,
            JiraReadAccess(caller.user),
            entry.issue_key,
            "上传附件",
            all_issues=scope,
        )
        attachment_id = jira.upload_agent_attachment(issue["key"], entry.filename, data)
    except (ApiError, ToolError, ValueError, OSError, RuntimeError) as exc:
        message = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else str(exc)
        record(
            **log_kw,
            status="error",
            error=message,
            extra={"filename": entry.filename},
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    record(
        **log_kw,
        status="ok",
        summary=f"{entry.filename} {len(data)} bytes",
        extra={"filename": entry.filename, "bytes": len(data), "attachment_id": attachment_id},
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return attachment_id, attachment_reference(entry.filename, attachment_id)
