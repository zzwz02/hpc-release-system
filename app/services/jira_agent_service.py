"""JIRA agent use cases: hand-over, follow-up messages, cancel and views.

Rules:
  - only the current JIRA assignee or RM may hand an issue to the agent or
    talk to it; checked against live JIRA on every such write
  - a conversation (one Codex thread + one workspace) belongs to the assignee
    at hand-over time; an assignee change, or an explicit "new conversation",
    closes the old one read-only — even if the issue later returns to them
  - the agent only comments on JIRA; people decide what happens next
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import re
import sqlite3
import shutil
import logging
import urllib.error
from urllib.parse import urlsplit
from pathlib import Path

from app.api.errors import ApiError, AuthzError
from app.config import settings
from app.runtime_config import ConfigError
from app.db.connection import transaction
from app.domain import jira_agent as domain, jira_execution
from app.integrations import jira
from app.integrations import jira_executor
from app.integrations.codex_app_server import CodexAppServerError
from app.repositories import jira_agent_repo as repo
from app.repositories.base import loads_json, new_id
from app.services import jira_agent_runner as runner_module
from app.services import jira_agent_models
from app.services import jira_agent_preflight as preflight
from app.services.jira_agent_runner import open_db, runner

MAX_UPLOAD_FILES = 10
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_SEARCH_RESULTS = 50
HANDLED_JQL_CHUNK = 100
_ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*-\d+$")
# The application is single-worker. Protect remote deletion across awaits
# without holding a SQLite write transaction; failed/crashed attempts can retry
# because fs/remove ignores a missing workspace.
_DELETING_CONVERSATIONS: set[str] = set()

_CLOSE_TEXT = {
    "superseded": "JIRA assignee 已变更，本对话已结束（只读）",
    "new_conversation": "已新建对话，本对话已结束（只读）",
}


# ─────────────────────────────────────────────────────────────
# JIRA and permissions
# ─────────────────────────────────────────────────────────────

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


def _same_user(a: str, b: str) -> bool:
    return bool(a) and bool(b) and a.casefold() == b.casefold()


def _is_rm(user: dict) -> bool:
    return user.get("role") == "RM"


def assignee_name(issue: dict) -> str:
    return (issue.get("assignee") or {}).get("name", "")


RISK_LOCK_MESSAGE = "该 JIRA 已触发 cybersecurity risk warning，owner 操作已锁定，仅 RM 可以处理"


def risk_locked(issue_key: str, conn=None) -> bool:
    if conn is not None:
        return repo.issue_locked(conn, issue_key)
    conn = open_db()
    try:
        return repo.issue_locked(conn, issue_key)
    finally:
        conn.close()


def check_risk_lock(user: dict, issue_key: str, conn=None) -> None:
    if not _is_rm(user) and risk_locked(issue_key, conn):
        raise AuthzError(RISK_LOCK_MESSAGE)


def is_assignee_or_rm(user: dict, issue: dict) -> bool:
    """Issue authority, independent of whether the agent may execute on it."""
    return _is_rm(user) or _same_user(jira.agent_username(user), assignee_name(issue))


def can_act(user: dict, issue: dict) -> bool:
    return is_assignee_or_rm(user, issue) and (_is_rm(user) or not risk_locked(issue["key"]))


def check_actor(user: dict, issue: dict) -> None:
    check_risk_lock(user, issue["key"])
    if not can_act(user, issue):
        raise AuthzError("只有当前 JIRA assignee 或 RM 可以把工单交给 agent 或与 agent 对话")


def can_view(user: dict, conversation: dict, reporter: str = "") -> bool:
    username = user.get("username", "")
    identity = jira.agent_username(user)
    return (
        _is_rm(user)
        or _same_user(identity, conversation["owner"])
        or _same_user(username, conversation["created_by"])
        or _same_user(identity, conversation["created_by"])
        or (user.get("role") == "Owner" and _same_user(identity, reporter))
    )


def _get_visible(conn: sqlite3.Connection, user: dict, conversation_id: str) -> dict:
    conversation = repo.get_conversation(conn, conversation_id)
    if conversation is None:
        raise ApiError(404, "对话不存在或无权访问")
    if conversation["source_kind"] == "test":
        if not _is_rm(user):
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


def can_view_issue(user: dict) -> bool:
    """RM and Owner may read any JIRA issue; acting on it is still gated by check_actor."""
    return user.get("role") in ("RM", "Owner")


# ─────────────────────────────────────────────────────────────
# Uploads
# ─────────────────────────────────────────────────────────────

def _decode_uploads(files: list[dict] | None) -> list[tuple[str, bytes]]:
    files = files or []
    if len(files) > MAX_UPLOAD_FILES:
        raise ValueError(f"一次最多上传 {MAX_UPLOAD_FILES} 个文件")
    decoded = []
    for item in files:
        name = domain.safe_filename(item.get("filename") or "")
        try:
            data = base64.b64decode(item.get("content_base64") or "", validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"文件 {name} 内容不是有效的 base64") from exc
        if len(data) > MAX_UPLOAD_BYTES:
            raise ValueError(f"文件 {name} 超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB")
        decoded.append((name, data))
    return decoded


def _store_upload(
    conn: sqlite3.Connection, conversation_id: str, turn_id: str, name: str, data: bytes,
    *, remote_path: str = "",
) -> dict:
    folder = Path(settings.jira_agent_data_dir) / conversation_id / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    local = folder / name
    index = 1
    while local.exists():
        local = folder / f"{index}-{name}"
        index += 1
    local.write_bytes(data)
    return repo.add_file(
        conn, conversation_id=conversation_id, turn_id=turn_id, direction="input",
        source="upload", name=name, size=len(data), local_path=str(local),
        remote_path=remote_path,
    )


# ─────────────────────────────────────────────────────────────
# Views
# ─────────────────────────────────────────────────────────────

def _turn_view(conn: sqlite3.Connection, turn: dict | None) -> dict | None:
    if turn is None:
        return None
    view = dict(turn)
    view["result"] = loads_json(view.pop("result_json"), None)
    view["post_comment"] = bool(view["post_comment"])
    view["execution_snapshot"] = loads_json(view.pop("execution_snapshot_json", ""), {})
    view["machines_used"] = loads_json(view.pop("machines_used_json", "[]"), [])
    view["delivery_errors"] = loads_json(view.pop("delivery_errors_json"), [])
    publication = repo.comment_publication(conn, turn["id"])
    view["comment_publication_state"] = publication["state"] if publication else ""
    view["comment_edited_by"] = ""
    if turn["comment_status"] == "posted":
        sent = conn.execute("SELECT body,editor FROM jira_agent_comment_revisions WHERE turn_id=? AND source='sent' ORDER BY revision DESC LIMIT 1", (turn["id"],)).fetchone()
        original = conn.execute("SELECT body FROM jira_agent_comment_revisions WHERE turn_id=? AND source='generated' ORDER BY revision LIMIT 1", (turn["id"],)).fetchone()
        if sent and original and sent["body"].strip() != original["body"].strip():
            view["comment_edited_by"] = sent["editor"]
    view["queue_position"] = (
        repo.queue_position(conn, turn["id"]) if turn["status"] == "queued" else None
    )
    return view


def _state(conversation: dict, latest: dict | None) -> str:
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
    return latest["status"]


def conversation_view(conn: sqlite3.Connection, user: dict, conversation: dict) -> dict:
    latest = repo.latest_turn(conn, conversation["id"])
    active = runner.active_for_conversation(conversation["id"])
    locked = conversation["source_kind"] == "jira" and risk_locked(conversation["issue_key"], conn)
    can_write = (not locked or _is_rm(user)) and conversation["status"] == "open" and (
        _is_rm(user) or _same_user(jira.agent_username(user), conversation["owner"])
    )
    return {
        **{k: v for k, v in conversation.items() if k not in ("execution_config_json", "execution_snapshot_json")},
        "execution": jira_execution.configuration(conversation),
        "executor_backend": loads_json(conversation.get('executor_binding_json') or '{}', {}).get('backend', 'codex'),
        "execution_snapshot": loads_json(conversation.get("execution_snapshot_json", ""), {}),
        "machines_used": loads_json(latest.get("machines_used_json", "[]"), []) if latest else [],
        "state": _state(conversation, latest),
        "phase": active.phase if active else "",
        "latest_turn": _turn_view(conn, latest),
        "risk_locked": locked,
        "read_only": not can_write or conversation["source_kind"] == "test",
        "can_write": can_write and conversation["source_kind"] != "test",
        "opencode_session_url": jira_executor.opencode_session_url(conversation),
        "browse_url": (jira.browse_url() + conversation["issue_key"] if jira.browse_url() else "") if conversation["source_kind"] == "jira" else "",
    }


def _file_view(record: dict) -> dict:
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
            view["preview"] = data[:64 * 1024].decode("utf-8", errors="replace")
            view["preview_truncated"] = len(data) > 64 * 1024
    return view


def list_conversations(user: dict) -> dict:
    conn = open_db()
    try:
        rows = repo.list_conversations(conn, username=None if _is_rm(user) else user["username"])
        return {"conversations": [conversation_view(conn, user, row) for row in rows]}
    finally:
        conn.close()


def get_conversation_detail(user: dict, conversation_id: str) -> dict:
    conn = open_db()
    try:
        conversation = _get_visible(conn, user, conversation_id)
        reporter_access = not can_view(user, conversation)
        history = [
            {"id": row["id"], "owner": row["owner"], "status": row["status"],
             "close_reason": row["close_reason"], "created_at": row["created_at"]}
            for row in repo.list_conversations(conn, issue_key=conversation["issue_key"])
            if reporter_access or can_view(user, row)
        ]
        return {
            "conversation": conversation_view(conn, user, conversation),
            "turns": [_turn_view(conn, turn) for turn in repo.list_turns(conn, conversation_id)],
            "files": [_file_view(record) for record in repo.list_files(conn, conversation_id)],
            "events": repo.list_events(conn, conversation_id),
            "rev": repo.max_event_rev(conn, conversation_id),
            "issue_conversations": history,
            "upload_limits": {"max_files": MAX_UPLOAD_FILES, "max_file_bytes": MAX_UPLOAD_BYTES},
        }
    finally:
        conn.close()


def list_events(user: dict, conversation_id: str, after_rev: int) -> dict:
    conn = open_db()
    try:
        conversation = _get_visible(conn, user, conversation_id)
        return {
            "conversation": conversation_view(conn, user, conversation),
            "events": repo.list_events(conn, conversation_id, after_rev=after_rev),
            "rev": repo.max_event_rev(conn, conversation_id),
        }
    finally:
        conn.close()


async def delete_conversation(user: dict, conversation_id: str) -> dict:
    if not _is_rm(user):
        raise AuthzError("只有 RM 可以删除对话")
    if conversation_id in _DELETING_CONVERSATIONS:
        raise ApiError(409, "该对话正在删除，请稍后再试")
    _DELETING_CONVERSATIONS.add(conversation_id)
    conn = None
    warnings = []
    try:
        conn = open_db()
        conversation = repo.get_conversation(conn, conversation_id)
        if conversation is None:
            raise ApiError(404, "对话不存在或已删除")
        if conversation["source_kind"] == "test":
            raise ApiError(409, "测试记录不能通过 Jira 对话接口删除")
        from app.services.jira_agent_comments import BUSY
        if any(t["id"] in BUSY for t in repo.list_turns(conn, conversation_id)) or runner.active_for_conversation(conversation_id) or not repo.can_delete_conversation(conn, conversation_id):
            raise ApiError(409, "对话仍在执行、回收文件或发布评论，请稍后再删除")
        host = f"未知机器（组 {conversation['agent_group']}）"
        try:
            group = runner_module.load_groups().get(conversation["agent_group"])
            if group is None:
                raise ValueError("数字员工组配置不可用")
            group = jira_executor.for_conversation(group, conversation)
            host = urlsplit(group.endpoint).hostname or host
            if ":" in host:
                host = f"[{host}]"
            workspace = domain.workspace_for_deletion(group, conversation)
            async with jira_executor.create_client(group) as client:
                await client.remove_directory(workspace)
        except (CodexAppServerError, ConfigError, ValueError):
            warnings.append(f"B 上目录未清理：{host}:{conversation['workspace']}，请联系管理员手动清理")
            logging.getLogger(__name__).warning("Could not remove B workspace for deleted conversation %s", conversation_id)
        with transaction(conn):
            if not repo.delete_conversation(conn, conversation_id):
                raise ApiError(409, "对话状态已变化；记录已保留，请刷新后重试")
    finally:
        if conn is not None:
            conn.close()
        _DELETING_CONVERSATIONS.discard(conversation_id)
    # SQLite cascades turns/events/file rows; local
    # cleanup still only uses this conversation id, never a supplied path.
    if Path(conversation_id).name == conversation_id and conversation_id.startswith("jac_"):
        folder = Path(settings.jira_agent_data_dir) / conversation_id
        try:
            if folder.is_symlink():
                folder.unlink()
            elif folder.exists():
                await asyncio.to_thread(shutil.rmtree, folder)
        except OSError:
            logging.getLogger(__name__).warning("Could not remove local files for deleted conversation %s", conversation_id)
            warnings.append("本地文件清理失败，请联系管理员清理")
    warning = "对话已删除，但" + "；".join(warnings) if warnings else ""
    return {"deleted": True, "issue_key": conversation["issue_key"], "warning": warning}


def file_for_download(user: dict, conversation_id: str, file_id: str) -> tuple[Path, str]:
    conn = open_db()
    try:
        _get_visible(conn, user, conversation_id)
        record = repo.get_file(conn, file_id)
    finally:
        conn.close()
    if record is None or record["conversation_id"] != conversation_id or not record["local_path"]:
        raise ApiError(404, "文件不存在或不可下载")
    path = Path(record["local_path"])
    if not path.is_file():
        raise ApiError(404, "文件已不存在")
    return path, record["name"]


# ─────────────────────────────────────────────────────────────
# Use cases
# ─────────────────────────────────────────────────────────────

async def preview_issue(user: dict, issue_key: str) -> dict:
    issue = await fetch_issue(issue_key)
    conn = open_db()
    try:
        if not can_view_issue(user):
            raise ApiError(404, "JIRA 工单不存在或无权访问")
        reporter = (issue.get("reporter") or {}).get("name", "")
        open_conversation = repo.get_open_conversation(conn, issue["key"])
        if open_conversation and not can_view(user, open_conversation, reporter):
            open_conversation = None
        history = [
            conversation_view(conn, user, row)
            for row in repo.list_conversations(conn, issue_key=issue["key"])
            if can_view(user, row, reporter)
        ]
    finally:
        conn.close()
    assignee = assignee_name(issue)
    try:
        agent_group = domain.group_for_issue(runner_module.load_groups(), issue["components"]).name
    except RuntimeError:  # no digital employee configured
        agent_group = ""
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
        "risk_locked": risk_locked(issue["key"]),
        "can_handover": can_act(user, issue) and bool(assignee),
        "open_conversation": {
            "id": open_conversation["id"],
            "owner": open_conversation["owner"],
            "owner_is_assignee": _same_user(open_conversation["owner"], assignee),
            "recovering": _is_recovering(open_conversation["id"]),
        } if open_conversation else None,
        "conversations": history,
        "upload_limits": {"max_files": MAX_UPLOAD_FILES, "max_file_bytes": MAX_UPLOAD_BYTES},
    }


_SEARCH_ISSUE_FIELDS = (
    "key", "url", "summary", "issue_type", "status", "priority", "assignee",
    "reporter", "components", "created", "updated",
)


async def _jql_search(jql: str, *, max_results: int, validate: bool = True) -> dict:
    try:
        return await asyncio.to_thread(
            jira.search_issues, jql, max_results=max_results, validate=validate,
        )
    except urllib.error.HTTPError as exc:
        raise ApiError(502, f"JIRA 查询失败：HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ApiError(502, f"无法连接 JIRA：{exc.reason}") from exc


def _search_item(conn: sqlite3.Connection, user: dict, issue: dict, conversation: dict | None) -> dict:
    assignee = assignee_name(issue)
    reporter = (issue.get("reporter") or {}).get("name", "")
    visible = conversation and can_view(user, conversation, reporter)
    return {
        **{field: issue.get(field) for field in _SEARCH_ISSUE_FIELDS},
        "risk_locked": risk_locked(issue["key"]),
        "can_handover": can_act(user, issue) and bool(assignee),
        "open_conversation": {
            "id": conversation["id"],
            "owner": conversation["owner"],
            "owner_is_assignee": _same_user(conversation["owner"], assignee),
            "state": _state(conversation, repo.latest_turn(conn, conversation["id"])),
        } if visible else None,
    }


async def search_issues(user: dict, query: str) -> dict:
    """Search box: empty → default list, one issue key → that issue, else JQL.

    The default list is the Owner's unresolved assigned issues; RM sees QA bugs
    currently or previously assigned to the configured JIRA member groups.  RM and
    Owner may search any key or JQL.  Searches run with the JIRA account in
    release_system.conf [jira]; hand-over is still limited to the assignee or RM.
    """
    if not can_view_issue(user) and query.strip():
        raise AuthzError("只有 RM 或 Owner 可以搜索 JIRA 工单")
    mode, value = domain.parse_issue_query(query)
    missing: list[str] = []
    jql = ""
    if mode == "key":
        issues = []
        try:
            issues.append(await fetch_issue(value))
        except ApiError as exc:
            if exc.status_code != 404:
                raise
            missing.append(value)
        total = len(issues)
    else:
        if mode == "jql":
            jql = value
        elif _is_rm(user):
            jql = domain.default_issue_jql(
                username=user["username"], is_rm=True, groups=runner_module.load_groups(),
                reporter_group=jira.owner_qa_reporter_group(),
            )
        else:
            jql = domain.owner_issue_jql(jira.agent_username(user))
        # Jira Server rejects membersOf() in WAS IN during validation, although
        # the search executes it correctly. Only our generated RM query skips it.
        validate = not (mode == "mine" and _is_rm(user) and "assignee was in membersOf(" in jql)
        found = await _jql_search(jql, max_results=MAX_SEARCH_RESULTS, validate=validate)
        issues, total = found["issues"], found["total"]

    conn = open_db()
    try:
        open_by_key = repo.open_conversations_by_issue(conn, [issue["key"] for issue in issues])
        results = [_search_item(conn, user, issue, open_by_key.get(issue["key"])) for issue in issues]
    finally:
        conn.close()
    return {"mode": mode, "jql": jql, "total": total, "missing": missing, "issues": results}


async def list_handled_issues(user: dict) -> dict:
    """RM sees all handled issues; Owner sees own conversations and own reported issues."""
    conn = open_db()
    try:
        total, rows = repo.handled_issues(conn)
    finally:
        conn.close()

    keys = [row["issue_key"] for row in rows]
    jira_by_key: dict[str, dict] = {}
    for start in range(0, len(keys), HANDLED_JQL_CHUNK):
        chunk = keys[start:start + HANDLED_JQL_CHUNK]
        found = await _jql_search(f"key in ({', '.join(chunk)})", max_results=len(chunk), validate=False)
        jira_by_key.update({issue["key"]: issue for issue in found["issues"]})

    conn = open_db()
    try:
        open_by_key = repo.open_conversations_by_issue(conn, keys)
        results = []
        missing = []
        for row in rows:
            key = row["issue_key"]
            issue = jira_by_key.get(key)
            if issue is None:
                if _is_rm(user) or any(repo.has_owner_history(conn, key, name)
                                      for name in {user['username'], jira.agent_username(user)}):
                    missing.append(key)
                continue
            reporter = (issue.get("reporter") or {}).get("name", "")
            history = repo.list_conversations(conn, issue_key=key, limit=1 if _is_rm(user) else 100000)
            visible = [item for item in history if can_view(user, item, reporter)]
            if not visible:
                continue
            latest = visible[0]
            latest_turn = repo.latest_turn(conn, latest["id"])
            latest_result = loads_json(latest_turn["result_json"], {}) if latest_turn else {}
            if latest_turn and not latest_result.get("conclusion"):
                latest_result["conclusion"] = latest_turn["conclusion"]
            conclusion, action = domain.result_state(latest_result)
            results.append({
                **_search_item(conn, user, issue, open_by_key.get(key)),
                "agent": {
                    "conversation_count": row["conversation_count"] if _is_rm(user) else len(visible),
                    "last_activity": row["last_activity"] if _is_rm(user) else visible[0]["updated_at"],
                    "latest_conversation": {
                        "id": latest["id"],
                        "owner": latest["owner"],
                        "state": _state(latest, latest_turn),
                        "conclusion": conclusion,
                        "action_required": action,
                    },
                },
            })
    finally:
        conn.close()
    return {
        "mode": "handled", "jql": "",
        "total": total if _is_rm(user) else len(results) + len(missing),
        "missing": missing, "issues": results,
    }


_RECOVERING_TEXT = "正在重新接管本轮并核对远端状态，请稍后再试"


def _is_recovering(conversation_id: str) -> bool:
    active = runner.active_for_conversation(conversation_id)
    return active is not None and active.phase == "recovering"


def _check_not_recovering(conversation_id: str) -> None:
    """While a restarted site re-attaches to a turn, its outcome is not known yet."""
    if _is_recovering(conversation_id):
        raise ApiError(409, _RECOVERING_TEXT)


def _close_conversation_rows(conn, conversation, reason):
    """The caller owns the transaction; remote interruption happens after commit."""
    if conn.execute("SELECT 1 FROM jira_agent_turns WHERE conversation_id=? AND comment_status='pending'", (conversation["id"],)).fetchone():
        raise ApiError(409, "正在发送 JIRA 评论，请完成后再关闭对话")
    from app.services.jira_agent_comments import BUSY
    if any(t["id"] in BUSY for t in repo.list_turns(conn, conversation["id"])):
        raise ApiError(409, "正在发送 JIRA 评论，请完成后再关闭对话")
    _check_not_recovering(conversation["id"])
    _check_not_delivering(conn, conversation["id"])
    if not repo.close_conversation(conn, conversation["id"], reason):
        return ""
    turn = repo.active_turn(conn, conversation["id"])
    running_turn_id = ""
    if turn is not None and not repo.cancel_queued_turn(conn, turn["id"], _CLOSE_TEXT[reason]):
        running_turn_id = turn["id"]
    repo.add_event(conn, conversation_id=conversation["id"], kind="status",
                   payload={"status": "closed", "text": _CLOSE_TEXT[reason]})
    return running_turn_id


async def _finish_close(conn, conversation, reason, running_turn_id):
    if running_turn_id and not await runner.stop_turn(running_turn_id, "closed"):
        with transaction(conn):
            repo.update_turn(conn, running_turn_id, status="interrupted", error=_CLOSE_TEXT[reason])
    runner.schedule_archive(conversation["id"])


def execution_group(user: dict, group: domain.AgentGroup, backend: str = '') -> domain.AgentGroup:
    with open_db() as conn:
        saved = repo.model_defaults(conn, group.name)
    default = saved['executor_backend'] if saved else group.executor_backend
    if backend and backend != default and not _is_rm(user):
        raise AuthzError('只有 RM 可以选择执行后端')
    return jira_executor.select(group, backend or default,
                                saved['connection_id'] if saved and (backend or default) == default else None)


def list_model_defaults(user: dict) -> dict:
    if not _is_rm(user):
        raise AuthzError('只有 RM 可以管理默认模型')
    with open_db() as conn:
        return {'groups': [
            {'agent_group': group.name, 'display_name': group.display_name,
             **(repo.model_defaults(conn, group.name) or {
                 'executor_backend': group.executor_backend, 'connection_id': '', 'model_provider': '', 'model': '',
                 'effort': '', 'revision': 0, 'updated_by': '', 'updated_at': ''})}
            for group in runner_module.load_groups().values()]}


async def default_model(user: dict, group_name: str) -> dict:
    group = runner_module.load_groups().get(group_name)
    if group is None:
        raise ValueError('数字员工组不存在')
    group = execution_group(user, group)
    catalog = await _model_catalog(group_name, selected_group=group, strict_defaults=True)
    model, effort = catalog.select(catalog.default_provider)
    return {'executor_backend': group.executor_backend, 'model_provider': catalog.default_provider,
            'model': model, 'effort': effort}


async def save_model_defaults(user: dict, group_name: str, body: dict) -> dict:
    if not _is_rm(user):
        raise AuthzError('只有 RM 可以管理默认模型')
    # Validate against the service catalog, so unavailable saved defaults can be replaced.
    catalog = await _model_catalog(group_name, executor_backend=body['executor_backend'],
                                   connection_id=body.get('connection_id', ''), use_defaults=False)
    provider = body.get('model_provider') or catalog.default_provider
    model, effort = catalog.select(provider, body.get('model', ''), body.get('effort', ''))
    values = {'executor_backend': body['executor_backend'], 'connection_id': body.get('connection_id', ''), 'model_provider': provider,
              'model': model, 'effort': effort}
    with open_db() as conn, transaction(conn):
        if not repo.save_model_defaults(conn, group_name, values, body['revision'], user['username']):
            raise ApiError(409, '默认模型已被其他人修改，请重新读取后再保存')
        return repo.model_defaults(conn, group_name)


def list_executors(user: dict, group_name: str) -> dict:
    if not _is_rm(user):
        raise AuthzError('只有 RM 可以选择执行后端')
    group = runner_module.load_groups().get(group_name)
    if group is None:
        raise ValueError('数字员工组不存在')
    with open_db() as conn:
        saved = repo.model_defaults(conn, group.name)
    return {'executors': jira_executor.choices(group),
            'default_executor': saved['executor_backend'] if saved else group.executor_backend}


async def list_models(user: dict, group_name: str, executor_backend: str = '', conversation_id: str = '',
                      connection_id: str | None = None) -> dict:
    if not _is_rm(user):
        raise AuthzError("只有 RM 可以选择模型和 effort")
    conversation = None
    if conversation_id:
        with open_db() as conn:
            conversation = _get_visible(conn, user, conversation_id)
        if conversation['agent_group'] != group_name:
            raise ApiError(409, '对话所属组不一致')
    return (await _model_catalog(group_name, conversation, executor_backend, connection_id=connection_id)).view()


async def _model_catalog(group_name: str, conversation: dict | None = None,
                         executor_backend: str = '', *, use_defaults: bool = True,
                         strict_defaults: bool = False, connection_id: str | None = None,
                         selected_group: domain.AgentGroup | None = None) -> jira_agent_models.ModelCatalog:
    group = runner_module.load_groups().get(group_name)
    if group is None:
        raise ValueError("数字员工组不存在")
    if conversation is not None:
        group = jira_executor.for_conversation(group, conversation)
        if executor_backend and executor_backend != group.executor_backend:
            raise ApiError(409, '同一对话固定执行后端，切换请新建对话')
        if connection_id is not None and connection_id != group.connection_id:
            raise ApiError(409, '同一对话固定执行服务，切换请新建对话')
    else:
        group = selected_group or (jira_executor.select(group, executor_backend, connection_id)
                                   if connection_id is not None else execution_group({'role': 'RM'}, group, executor_backend))
    try:
        async with jira_executor.create_client(group) as client:
            catalog = await jira_agent_models.read_catalog(client, group)
    except CodexAppServerError as exc:
        raise ApiError(502, str(exc)) from exc
    if conversation is None and use_defaults:
        with open_db() as conn:
            saved = repo.model_defaults(conn, group_name)
        if saved and saved['executor_backend'] == group.executor_backend and saved['connection_id'] == group.connection_id:
            try:
                catalog.select(saved['model_provider'], saved['model'], saved['effort'])
            except ValueError as exc:
                message = '网站默认模型不可用，请由 RM 在平台配置中重新设置：' + str(exc)
                if strict_defaults:
                    raise ApiError(409, message) from exc
                catalog.errors.append({'provider': saved['model_provider'], 'message': message})
            else:
                catalog.default_provider = saved['model_provider']
                catalog.provider(saved['model_provider']).update(default_model=saved['model'], default_effort=saved['effort'])
    return catalog


async def _model_choice(
    user: dict, group_name: str, body: dict, *, fixed_provider: str = "", conversation: dict | None = None,
    selected_group: domain.AgentGroup | None = None,
) -> tuple[str, str, str]:
    model, effort = (body.get("model") or "").strip(), (body.get("effort") or "").strip()
    provider = (body.get("model_provider") or "").strip()
    if (model or effort or provider) and not _is_rm(user):
        raise AuthzError("只有 RM 可以选择服务商、模型和 effort")
    if fixed_provider and provider and provider != fixed_provider:
        raise ApiError(409, "同一对话固定服务商，切换 GPT/DeepSeek 请新建对话")
    backend = (body.get('executor_backend') or '').strip()
    if backend and not _is_rm(user):
        execution_group(user, runner_module.load_groups()[group_name], backend)
    catalog = await _model_catalog(group_name, conversation, backend, selected_group=selected_group, strict_defaults=True)
    provider = fixed_provider or provider or catalog.default_provider
    model, effort = catalog.select(provider, model, effort)
    return model, effort, provider


async def _resolve_legacy_provider(conn, conversation: dict) -> str:
    if conversation["model_provider"]:
        return conversation["model_provider"]
    group = runner_module.load_groups().get(conversation["agent_group"])
    if group is None:
        raise ValueError("数字员工组不存在")
    if conversation is not None:
        group = jira_executor.for_conversation(group, conversation)
    try:
        async with jira_executor.create_client(group) as client:
            if conversation["thread_id"]:
                result = await client.request("thread/read", {"threadId": conversation["thread_id"], "includeTurns": False})
                provider = (result.get("thread") or {}).get("modelProvider") or ""
            else:
                provider = (await client.model_settings(group.workspace_root))["provider"]
        with transaction(conn):
            repo.bind_model_provider(conn, conversation["id"], provider)
        conversation["model_provider"] = provider
        return provider
    except CodexAppServerError as exc:
        raise ApiError(502, "无法确认旧对话的服务商，请检查 app-server 连接") from exc


async def close_conversation(conn: sqlite3.Connection, conversation: dict, reason: str) -> None:
    """Close read-only, cancel/interrupt its active turn, archive its thread."""
    with transaction(conn):
        running_turn_id = _close_conversation_rows(conn, conversation, reason)
    await _finish_close(conn, conversation, reason, running_turn_id)


async def handover(user: dict, body: dict) -> dict:
    issue = await fetch_issue(body.get("issue_key", ""))
    conn = open_db()
    try:
        if not can_view_issue(user):
            raise ApiError(404, "JIRA 工单不存在或无权访问")
    finally:
        conn.close()
    check_actor(user, issue)
    assignee = assignee_name(issue)
    if not assignee:
        raise ApiError(409, "工单没有 assignee，请先在 JIRA 指派负责人")
    note = (body.get("note") or "").strip()
    uploads = _decode_uploads(body.get("files"))
    post_comment = False
    group = domain.group_for_issue(runner_module.load_groups(), issue["components"])
    group = execution_group(user, group, body.get('executor_backend', ''))

    model, effort, provider = await _model_choice(user, group.name, body, selected_group=group)
    conn = open_db()
    try:
        prior = preflight.previous(conn, user, body)
        if prior:
            return {"created": False, "conversation": conversation_view(conn, user, repo.get_conversation(conn, prior["consumed_by"]))}
        existing = repo.get_open_conversation(conn, issue["key"])
        if existing is not None:
            _check_not_recovering(existing["id"])
            _check_not_delivering(conn, existing["id"])
        scope = {"kind": "jira", "issue_key": issue["key"], "owner": assignee.casefold()}
        receipt = preflight.resolve(conn, user, group, body, scope)
        machine = jira_execution.legacy_machine(receipt["execution"])
        existing = repo.get_open_conversation(conn, issue["key"])
        if existing is not None:
            _check_not_deleting(existing["id"])
            same_owner = _same_user(existing["owner"], assignee)
            if same_owner and not body.get("new_conversation"):
                return {"created": False, "conversation": conversation_view(conn, user, existing)}
        close_reason = "new_conversation" if existing and _same_user(existing["owner"], assignee) else "superseded"
        old_running_turn = ""

        conversation_id = new_id("jac")
        try:
            with transaction(conn):
                prior = preflight.previous(conn, user, body)
                if prior:
                    return {"created": False, "conversation": conversation_view(conn, user, repo.get_conversation(conn, prior["consumed_by"]))}
                check_risk_lock(user, issue["key"], conn)
                preflight.consume(conn, user, body, receipt, conversation_id)
                if existing:
                    old_running_turn = _close_conversation_rows(conn, existing, close_reason)
                conversation = repo.create_conversation(
                    conn,
                    conversation_id=conversation_id,
                    issue_key=issue["key"],
                    issue_summary=issue["summary"],
                    agent_group=group.name,
                    owner=assignee,
                    created_by=user["username"],
                    workspace=domain.workspace_path(group, issue["key"], conversation_id),
                    machine=machine,
                    model_provider=provider,
                    execution_config=receipt["execution"], execution_snapshot=receipt["snapshot"],
                    executor_binding=jira_executor.binding(group),
                )
                turn = repo.create_turn(
                    conn, conversation_id=conversation_id, trigger="handover",
                    created_by=user["username"], input_text=note, post_comment=post_comment, model=model, effort=effort,
                )
                for name, data in uploads:
                    _store_upload(conn, conversation_id, turn["id"], name, data)
                repo.add_event(
                    conn, conversation_id=conversation_id, turn_id=turn["id"], kind="user_message",
                    payload={
                        "author": user["username"],
                        "text": note or f"把 {issue['key']} 交给 {group.display_name} 处理",
                        "files": [name for name, _ in uploads],
                        "mode": "handover",
                        "post_comment": post_comment,
                    },
                )
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, "该工单刚刚已被交给 agent，请刷新后查看") from exc
        if existing:
            await _finish_close(conn, existing, close_reason, old_running_turn)
        runner.wake()
        return {"created": True, "conversation": conversation_view(conn, user, conversation)}
    finally:
        conn.close()


async def send_message(user: dict, conversation_id: str, body: dict) -> dict:
    text = (body.get("text") or "").strip()
    uploads = _decode_uploads(body.get("files"))
    post_comment = False
    if not text and not uploads:
        raise ValueError("请输入补充信息或上传文件")

    conn = open_db()
    try:
        conversation = _get_visible(conn, user, conversation_id)
        if conversation["source_kind"] == "test":
            raise ApiError(409, "测试运行不接受追加提示；请保存新版本或重新运行")
        if conversation["status"] != "open":
            raise ApiError(409, "该对话已结束（只读），请重新把工单交给 agent 新建对话")
        _check_not_recovering(conversation_id)
        issue = await fetch_issue(conversation["issue_key"])
        check_risk_lock(user, issue["key"], conn)
        assignee = assignee_name(issue)
        if not _same_user(assignee, conversation["owner"]):
            await close_conversation(conn, conversation, "superseded")
            raise ApiError(
                409,
                f"JIRA assignee 已变更为 {assignee or '无'}，本对话已结束；请由当前 assignee 交给 agent 新建对话",
            )
        check_actor(user, issue)

        previous = repo.latest_turn(conn, conversation_id) or {}
        post_comment = False
        if body.get('executor_backend'):
            bound = jira_executor.for_conversation(runner_module.load_groups()[conversation['agent_group']], conversation)
            if body['executor_backend'] != bound.executor_backend:
                raise ApiError(409, '同一对话固定执行后端，切换请新建对话')
        changing_model = any(key in body for key in ("model", "effort", "model_provider"))
        if changing_model:
            if not _is_rm(user):
                raise AuthzError("只有 RM 可以选择模型和 effort")
            provider = await _resolve_legacy_provider(conn, conversation)
            model, effort, _ = await _model_choice(user, conversation["agent_group"], body, fixed_provider=provider, conversation=conversation)
        else:
            model, effort = previous.get("model", ""), previous.get("effort", "")
        if changing_model and repo.active_turn(conn, conversation_id):
            raise ApiError(409, "本轮已排队或运行，模型和 effort 只能在新一轮选择")
        _check_not_delivering(conn, conversation_id)
        names = [name for name, _ in uploads]
        active = runner.active_for_conversation(conversation_id)
        if active is not None and active.phase == "running":
            if not getattr(active.client, "supports_steer", True):
                backend = loads_json(conversation['executor_binding_json'] or '{}', {}).get('backend', 'codex')
                raise ApiError(409, f"{domain.EXECUTOR_NAMES[backend]} 当前不支持运行中追加，请等本轮结束后发送下一轮")
            return await _steer(conn, user, conversation, active, text, uploads, post_comment)
        if active is not None and active.phase != "preparing":
            raise ApiError(409, "agent 正在启动或收尾本轮，请几秒后再发送")

        with transaction(conn):
            check_risk_lock(user, conversation["issue_key"], conn)
            turn = repo.active_turn(conn, conversation_id)
            if turn is not None:
                repo.append_turn_input(conn, turn["id"], text)
                repo.update_turn(conn, turn["id"], post_comment=int(post_comment))
                mode = "merged"
            else:
                turn = repo.create_turn(
                    conn, conversation_id=conversation_id, trigger="followup",
                    created_by=user["username"], input_text=text, post_comment=post_comment, model=model, effort=effort,
                )
                mode = "queued"
            for name, data in uploads:
                _store_upload(conn, conversation_id, turn["id"], name, data)
            repo.add_event(
                conn, conversation_id=conversation_id, turn_id=turn["id"], kind="user_message",
                payload={
                    "author": user["username"], "text": text, "files": names,
                    "mode": mode, "post_comment": post_comment,
                },
            )
        runner.wake()
        return {"mode": mode, "conversation": conversation_view(conn, user, conversation)}
    finally:
        conn.close()


async def _steer(
    conn, user: dict, conversation: dict, active, text: str, uploads, post_comment: bool,
) -> dict:
    remote = []
    try:
        for name, data in uploads:
            rel = f"uploads/{new_id('up')}-{name}"
            await runner.upload_to_active(active, f"{conversation['workspace']}/{rel}", data)
            with transaction(conn):
                _store_upload(conn, conversation["id"], active.turn_id, name, data, remote_path=rel)
            remote.append(rel)
        check_risk_lock(user, conversation["issue_key"], conn)
        steer_text = text or "用户上传了补充文件，请查看。"
        if remote:
            steer_text += "\n新上传文件：\n" + "\n".join(f"- {rel}" for rel in remote)
        await runner.steer(active, steer_text)
    except CodexAppServerError as exc:
        raise ApiError(409, f"补充信息未送达 agent（{exc}），请稍后重试") from exc
    with transaction(conn):
        repo.update_turn(conn, active.turn_id, post_comment=int(post_comment))
        repo.add_event(
            conn, conversation_id=conversation["id"], turn_id=active.turn_id, kind="user_message",
            payload={
                "author": user["username"], "text": text, "files": [n for n, _ in uploads],
                "mode": "steer", "post_comment": post_comment,
            },
        )
    return {"mode": "steer", "conversation": conversation_view(conn, user, conversation)}


async def cancel(user: dict, conversation_id: str) -> dict:
    conn = open_db()
    try:
        conversation = _get_visible(conn, user, conversation_id)
        check_risk_lock(user, conversation["issue_key"], conn)
        if not (_is_rm(user) or _same_user(jira.agent_username(user), conversation["owner"])):
            raise AuthzError("只有对话 owner 或 RM 可以取消")
        _check_not_recovering(conversation_id)
        turn = repo.active_turn(conn, conversation_id)
        if turn is None:
            raise ApiError(409, "当前没有排队或运行中的轮次")
        with transaction(conn):
            cancelled = repo.cancel_queued_turn(conn, turn["id"], "已由用户取消排队")
            if cancelled:
                repo.add_event(
                    conn, conversation_id=conversation_id, turn_id=turn["id"],
                    kind="status", payload={"status": "cancelled", "text": "已由用户取消排队"},
                )
        if not cancelled and not await runner.stop_turn(turn["id"], "user"):
            with transaction(conn):
                repo.update_turn(conn, turn["id"], status="interrupted", error="已由用户中断")
        return {"conversation": conversation_view(conn, user, conversation)}
    finally:
        conn.close()


def _check_not_deleting(conversation_id: str) -> None:
    if conversation_id in _DELETING_CONVERSATIONS:
        raise ApiError(409, "对话正在删除，请稍后再操作")


def _check_not_delivering(conn: sqlite3.Connection, conversation_id: str) -> None:
    _check_not_deleting(conversation_id)
    if repo.get_conversation(conn, conversation_id) is None:
        raise ApiError(404, "对话不存在或已删除")
    latest = repo.latest_turn(conn, conversation_id)
    if latest and latest["delivery_status"] == "collecting":
        raise ApiError(409, "正在回收本轮文件，请完成后再操作")


async def retry_delivery(user: dict, turn_id: str) -> dict:
    conn = open_db()
    try:
        turn = repo.get_turn(conn, turn_id)
        if turn is None:
            raise ApiError(404, "轮次不存在")
        conversation = _get_visible(conn, user, turn["conversation_id"])
        if conversation["status"] != "open":
            raise ApiError(409, "对话已结束，不能重试交付")
        if conversation["source_kind"] == "jira":
            issue = await fetch_issue(conversation["issue_key"])
            check_actor(user, issue)
            if not _same_user(assignee_name(issue), conversation["owner"]):
                raise ApiError(409, "JIRA assignee 已变更，不能重试旧对话交付")
        group = runner_module.load_groups().get(conversation["agent_group"])
        if group is None:
            raise ApiError(409, "数字员工组配置不可用")
        group = runner_module.jira_testing_execution.group_for(conn, conversation, group)
        with transaction(conn):
            _check_not_deleting(conversation["id"])
            conversation = _get_visible(conn, user, conversation["id"])
            latest = repo.latest_turn(conn, conversation["id"])
            if (conversation["status"] != "open" or latest["id"] != turn_id
                    or repo.active_turn(conn, conversation["id"]) or runner.active_for_conversation(conversation["id"])):
                raise ApiError(409, "仅可重试当前对话最新一轮的交付，请等待当前操作结束")
            if not repo.claim_delivery(conn, turn_id):
                raise ApiError(409, "该轮交付无需重试或正在回收")
            runner._delivery_state(conn, conversation["id"], turn_id, "collecting", [])
        await runner.retry_delivery(conn, group, conversation, repo.get_turn(conn, turn_id))
        return {"turn": _turn_view(conn, repo.get_turn(conn, turn_id))}
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────
# Execution machines
# ─────────────────────────────────────────────────────────────

MAX_MACHINE_DESCRIPTION = 500


def _check_rm(user: dict) -> None:
    if not _is_rm(user):
        raise AuthzError("只有 RM 可以维护系统机器列表")


def _machine_fields(body: dict) -> tuple[str, str]:
    target = domain.parse_ssh_target(body.get("ssh_target") or "")
    description = (body.get("description") or "").strip()
    if len(description) > MAX_MACHINE_DESCRIPTION:
        raise ValueError(f"说明不能超过 {MAX_MACHINE_DESCRIPTION} 字")
    return target, description


def list_machines(user: dict, group: str = "") -> dict:
    groups = runner_module.load_groups()
    conn = open_db()
    try:
        machines = repo.list_machines(conn, group or None)
    finally:
        conn.close()
    return {
        "groups": [{"name": g.name, "display_name": g.display_name} for g in groups.values()],
        "machines": machines,
        "can_manage": _is_rm(user),
    }


def create_machine(user: dict, body: dict) -> dict:
    _check_rm(user)
    group = (body.get("agent_group") or "").strip()
    if group not in runner_module.load_groups():
        raise ValueError("请选择已配置的数字员工组")
    target, description = _machine_fields(body)
    conn = open_db()
    try:
        try:
            with transaction(conn):
                machine = repo.create_machine(
                    conn, agent_group=group, ssh_target=target, description=description,
                    created_by=user["username"],
                )
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, f"{group} 已有机器 {target}") from exc
        return {"machine": machine}
    finally:
        conn.close()


def update_machine(user: dict, machine_id: str, body: dict) -> dict:
    _check_rm(user)
    target, description = _machine_fields(body)
    conn = open_db()
    try:
        try:
            with transaction(conn):
                if not repo.update_machine(conn, machine_id, ssh_target=target, description=description):
                    raise ApiError(404, "机器不存在")
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, f"已有机器 {target}") from exc
        return {"machine": repo.get_machine(conn, machine_id)}
    finally:
        conn.close()


def delete_machine(user: dict, machine_id: str) -> dict:
    _check_rm(user)
    conn = open_db()
    try:
        with transaction(conn):
            if not repo.delete_machine(conn, machine_id):
                raise ApiError(404, "机器不存在")
        return {"ok": True}
    finally:
        conn.close()
