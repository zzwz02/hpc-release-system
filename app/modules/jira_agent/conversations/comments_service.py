"""Versioned comment edits and reviewed JIRA comment publication."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import urllib.error

from app.core.api.errors import ApiError, AuthzError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.integrations import jira
from app.modules.jira_agent.conversations import files_service, views
from app.modules.jira_agent.conversations.domain.wiki_markup import (
    jira_attachment_name,
    jira_monospace_spacing,
    link_jira_attachments,
)
from app.modules.jira_agent.conversations.repo import (
    comment_repo,
    machine_repo,
    turn_repo,
)
from app.modules.jira_agent.conversations.runner.models import error_text
from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner
from app.modules.jira_agent.shared import issue_access


def visible_turn(conn: sqlite3.Connection, user: dict, turn_id: str) -> tuple[dict, dict]:
    turn = turn_repo.get_turn(conn, turn_id)
    if not turn:
        raise ApiError(404, "轮次不存在")
    conversation = views.get_visible(conn, user, turn["conversation_id"])
    return turn, conversation


async def writable_turn(
    conn: sqlite3.Connection,
    user: dict,
    turn_id: str,
    *,
    runner: JiraAgentRunner,
) -> tuple[dict, dict]:
    turn, conversation = visible_turn(conn, user, turn_id)
    if runner.is_deleting(conversation["id"]):
        raise ApiError(409, "对话正在删除，请稍后再操作")
    issue_access.check_risk_lock(user, conversation["issue_key"], conn)
    if conversation["source_kind"] != "jira" or conversation["status"] != "open":
        raise ApiError(409, "仅开放的 JIRA 对话可以编辑和发送评论")
    issue = await issue_access.fetch_issue(conversation["issue_key"])
    if not issue_access.can_act(user, issue):
        raise AuthzError("只有当前 JIRA assignee 或 RM 可以编辑和发送评论")
    turn, conversation = visible_turn(conn, user, turn_id)
    if runner.is_deleting(conversation["id"]):
        raise ApiError(409, "对话正在删除，请稍后再操作")
    issue_access.check_risk_lock(user, conversation["issue_key"], conn)
    if conversation["status"] != "open":
        raise ApiError(409, "对话已关闭")
    if turn["status"] != "completed" or not turn["result_json"]:
        raise ApiError(409, "请先完成本轮分析")
    if turn["delivery_status"] not in ("", "complete"):
        raise ApiError(409, "请先回收完整产物")
    return turn, conversation


def state(user: dict, turn_id: str) -> dict:
    with open_jira_agent_db() as conn:
        turn, _ = visible_turn(conn, user, turn_id)
        row = comment_repo.get_draft(conn, turn_id)
        publication = comment_repo.comment_publication(conn, turn_id)
        uploads = comment_repo.list_uploads_public(conn, turn_id)
        frozen = bool(publication) or bool(turn["comment_status"])
        body = (
            (publication["body"] if publication else turn["comment_body"])
            if frozen
            else turn["comment_body"]
        )
        return {
            "body": body,
            "frozen": bool(frozen),
            "uploads": uploads,
            "revision": row["revision"] if row else 0,
            "selected_file_ids": [u["file_id"] for u in uploads] if frozen else [],
            "draft_status": row["status"] if row else "",
            "draft_error": row["error"] if row else "",
            "turn": views.turn_view(conn, turn),
        }


def _selected_files(
    conn: sqlite3.Connection,
    user: dict,
    conversation: dict,
    turn_id: str,
    file_ids: list[str],
    *,
    hash_content: bool = True,
) -> list[tuple[dict, object, str]]:
    records: list[tuple[dict, object, str]] = []
    for fid in dict.fromkeys(file_ids):
        record = machine_repo.get_file(conn, fid)
        if not record or record["turn_id"] != turn_id or record["source"] != "artifact":
            raise ApiError(400, "只能上传本轮产物")
        path, _ = files_service.file_for_download(user, conversation["id"], fid)
        if hash_content:
            hasher = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
            digest = hasher.hexdigest()
        else:
            digest = ""
        records.append((record, path, digest))
    return records


def _check_revision(conn: sqlite3.Connection, turn_id: str, expected: int | None) -> dict:
    comment_repo.ensure_draft(conn, turn_id)
    row = comment_repo.get_draft(conn, turn_id)
    if not row or row["revision"] != expected:
        raise ApiError(409, "评论已被其他窗口或用户修改，请载入最新版本后再操作；当前编辑尚未覆盖")
    if row["status"] == "running":
        raise ApiError(409, "正在生成评论，请稍后编辑")
    return row


def history(user: dict, turn_id: str, before: int = 0) -> dict:
    with open_jira_agent_db() as conn:
        visible_turn(conn, user, turn_id)
        rows = comment_repo.list_revisions(conn, turn_id, before=before, limit=101)
        items = [{**row, "file_ids": json.loads(row["file_ids_json"])} for row in rows[:100]]
        for item in items:
            item.pop("file_ids_json")
        return {
            "items": items,
            "next_before": items[-1]["revision"] if len(rows) > 100 else 0,
        }


async def _reconcile_legacy(
    conn: sqlite3.Connection,
    turn: dict,
    publication: dict | None,
    *,
    runner: JiraAgentRunner,
) -> None:
    if not publication and turn["comment_status"] in {"failed", "pending"}:
        with transaction(conn):
            publication = comment_repo.prepare_comment(
                conn, turn["id"], turn["comment_body"], legacy=True
            )
    if not publication or publication["state"] not in {"sending", "uncertain"}:
        raise ApiError(409, "本轮没有可核对的历史发送请求")
    await runner.post_turn_comment(conn, turn["id"])


async def retry(
    user: dict,
    turn_id: str,
    *,
    runner: JiraAgentRunner,
) -> dict:
    with open_jira_agent_db() as conn:
        await writable_turn(conn, user, turn_id, runner=runner)
    current = state(user, turn_id)
    if not current["frozen"] or current["turn"]["comment_status"] != "failed":
        raise ApiError(409, "本轮没有需要核对的发送请求")
    return await send(
        user,
        turn_id,
        current["body"],
        current["selected_file_ids"],
        current["revision"],
        runner=runner,
    )


async def _upload_pending(
    conn: sqlite3.Connection,
    user: dict,
    conversation: dict,
    turn_id: str,
    *,
    runner: JiraAgentRunner,
) -> str:
    uploads = comment_repo.list_uploads(conn, turn_id)
    for upload in uploads:
        if upload["state"] == "posted":
            continue
        fid = upload["file_id"]
        attempted = upload["state"] in {"sending", "uncertain"}
        try:
            await writable_turn(conn, user, turn_id, runner=runner)
            path, _ = files_service.file_for_download(user, conversation["id"], fid)
            data = await asyncio.to_thread(path.read_bytes)
            if hashlib.sha256(data).hexdigest() != upload["sha256"]:
                raise ValueError("产物内容已变化，停止发送")
            if upload["state"] in {"sending", "uncertain"}:
                attachment_id = await asyncio.to_thread(
                    jira.find_agent_attachment,
                    conversation["issue_key"],
                    upload["name"],
                    upload["sha256"],
                )
                if not attachment_id:
                    raise ValueError("附件上传结果待确认，请稍后核对；未重复上传")
            else:
                with transaction(conn):
                    comment_repo.update_upload_state(conn, turn_id, fid, state="sending", error="")
                attempted = True
                attachment_id = await asyncio.to_thread(
                    jira.upload_agent_attachment,
                    conversation["issue_key"],
                    upload["name"],
                    data,
                )
            with transaction(conn):
                comment_repo.update_upload_state(
                    conn,
                    turn_id,
                    fid,
                    state="posted",
                    attachment_id=attachment_id,
                    error="",
                )
        except Exception as exc:
            rejected = isinstance(exc, urllib.error.HTTPError) and exc.code in {
                400,
                401,
                403,
                404,
                405,
                413,
                415,
                422,
                429,
            }
            error = error_text(exc)
            next_state = "rejected" if rejected else "uncertain" if attempted else "ready"
            with transaction(conn):
                comment_repo.update_upload_state(conn, turn_id, fid, state=next_state, error=error)
            return error
    return ""


async def add_attachments(
    user: dict,
    turn_id: str,
    file_ids: list[str],
    *,
    runner: JiraAgentRunner,
) -> dict:
    conn = open_jira_agent_db()
    claimed = False
    try:
        turn, conversation = await writable_turn(conn, user, turn_id, runner=runner)
        if turn["comment_status"] != "posted":
            raise ApiError(409, "评论发送后才能补充上传附件；发送前请在发送时勾选")
        if not runner.claim_comment_busy(turn_id):
            raise ApiError(409, "本轮正在发送评论或上传附件")
        claimed = True
        files = await asyncio.to_thread(
            _selected_files, conn, user, conversation, turn_id, file_ids
        )
        with transaction(conn):
            existing = comment_repo.list_upload_file_ids(conn, turn_id)
            for record, _, digest in files:
                if record["id"] not in existing:
                    comment_repo.insert_upload(
                        conn,
                        turn_id,
                        record["id"],
                        jira_attachment_name(record["name"], turn_id, record["id"]),
                        digest,
                    )
            pending = comment_repo.has_unposted_uploads(conn, turn_id)
        if not pending:
            raise ApiError(400, "请选择尚未上传的本轮产物")
        error = await _upload_pending(conn, user, conversation, turn_id, runner=runner)
        return {**state(user, turn_id), "upload_error": error}
    finally:
        if claimed:
            runner.release_comment_busy(turn_id)
        conn.close()


async def send(
    user: dict,
    turn_id: str,
    body: str,
    file_ids: list[str],
    revision: int | None = None,
    *,
    runner: JiraAgentRunner,
) -> dict:
    conn = open_jira_agent_db()
    claimed = False
    try:
        turn, conversation = await writable_turn(conn, user, turn_id, runner=runner)
        if turn["comment_status"] == "posted":
            raise ApiError(409, "本轮已发送 JIRA 评论，不能再次发送")
        if not runner.claim_comment_busy(turn_id):
            raise ApiError(409, "本轮正在生成或发送评论")
        claimed = True
        publication = comment_repo.comment_publication(conn, turn_id)
        if (publication and not publication["manual"]) or (
            not publication and turn["comment_status"]
        ):
            if body != turn["comment_body"] or file_ids:
                raise ApiError(409, "历史发送内容不能修改，请核对原发布结果")
            await _reconcile_legacy(conn, turn, publication, runner=runner)
            return state(user, turn_id)
        if not publication:
            if not body.strip() or len(body) > 30000:
                raise ApiError(400, "评论不能为空且不能超过 30000 字")
            files = await asyncio.to_thread(
                _selected_files, conn, user, conversation, turn_id, file_ids
            )
            names = {
                record["id"]: jira_attachment_name(record["name"], turn_id, record["id"])
                for record, _, _ in files
            }
            final = link_jira_attachments(
                jira_monospace_spacing(body.strip()),
                [(record["name"], names[record["id"]]) for record, _, _ in files],
            )
            if len(final) > 30000:
                raise ApiError(400, "评论加入附件链接后超过 30000 字")
            with transaction(conn):
                _check_revision(conn, turn_id, revision)
                comment_repo.record_revision(
                    conn, turn_id, body.strip(), file_ids, user["username"], "sent"
                )
                comment_repo.prepare_comment(conn, turn_id, final)
                comment_repo.set_publication_manual(conn, turn_id)
                for record, _, digest in files:
                    comment_repo.insert_upload(
                        conn,
                        turn_id,
                        record["id"],
                        names[record["id"]],
                        digest,
                    )
                turn_repo.update_turn(
                    conn,
                    turn_id,
                    post_comment=1,
                    comment_status="pending",
                    comment_error="",
                )
        elif body != publication["body"] or set(file_ids) != comment_repo.list_upload_file_ids(
            conn, turn_id
        ):
            raise ApiError(409, "已提交发送的正文和附件已锁定，请刷新并核对原请求")
        else:
            with transaction(conn):
                turn_repo.update_turn(conn, turn_id, comment_status="pending")
        error = await _upload_pending(conn, user, conversation, turn_id, runner=runner)
        if error:
            with transaction(conn):
                turn_repo.update_turn(
                    conn,
                    turn_id,
                    comment_status="failed",
                    comment_error="附件未全部上传：" + error,
                )
            return state(user, turn_id)
        try:
            await writable_turn(conn, user, turn_id, runner=runner)
        except Exception as exc:
            with transaction(conn):
                turn_repo.update_turn(
                    conn,
                    turn_id,
                    comment_status="failed",
                    comment_error=error_text(exc),
                )
            raise
        await runner.post_turn_comment(conn, turn_id)
        return state(user, turn_id)
    finally:
        if claimed:
            runner.release_comment_busy(turn_id)
        conn.close()
