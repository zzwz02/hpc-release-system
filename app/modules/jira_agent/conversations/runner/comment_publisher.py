"""Idempotent JIRA comment publishing and reconciliation."""

from __future__ import annotations

import asyncio
import sqlite3
import urllib.error

from app.core.db.sqlite import transaction
from app.integrations import jira
from app.modules.jira_agent.conversations.repo import (
    comment_repo,
    conversation_repo,
    event_repo,
    turn_repo,
)
from app.modules.jira_agent.conversations.runner.models import error_text


async def post_turn_comment(
    conn: sqlite3.Connection,
    turn_id: str,
    *,
    posting: set[str],
) -> dict:
    """Publish once, or reconcile an uncertain send without repeating the POST."""
    if turn_id in posting:
        return turn_repo.get_turn(conn, turn_id)  # type: ignore[return-value]
    posting.add(turn_id)
    try:
        turn = turn_repo.get_turn(conn, turn_id)
        assert turn is not None
        if (
            not turn["post_comment"]
            or turn["comment_status"] not in ("pending", "failed")
            or turn["status"] != "completed"
            or turn["delivery_status"] not in ("", "complete")
        ):
            return turn
        conversation = conversation_repo.get_conversation(conn, turn["conversation_id"])
        assert conversation is not None
        if conversation["source_kind"] == "test":
            with transaction(conn):
                turn_repo.update_turn(conn, turn_id, post_comment=0, comment_status="")
            return turn_repo.get_turn(conn, turn_id)  # type: ignore[return-value]
        publication = comment_repo.comment_publication(conn, turn_id)
        if publication is None:
            # Before this migration, pending/failed did not distinguish an
            # unsent request from a POST accepted by Jira. Never assume it did.
            with transaction(conn):
                publication = comment_repo.prepare_comment(
                    conn, turn_id, turn["comment_body"], legacy=True
                )
        if publication["manual"] and comment_repo.has_unposted_uploads(conn, turn_id):
            return turn
        if not publication["manual"] and publication["state"] in {"ready", "rejected"}:
            return turn
        state, comment_id, error = (
            publication["state"],
            publication["comment_id"],
            "",
        )
        if state in {"sending", "uncertain"}:
            try:
                comment_id = await asyncio.to_thread(
                    jira.find_agent_comment,
                    conversation["issue_key"],
                    publication["body"],
                    turn_id,
                )
                if comment_id:
                    state = "posted"
                else:
                    state = "uncertain"
                    error = "尚未找到对应评论；原请求可能仍在处理，请稍后核对。未再次发送。"
            except Exception as exc:
                state, error = "uncertain", error_text(exc)
        elif state in {"ready", "rejected"}:
            with transaction(conn):
                # Re-read user choice immediately before the irreversible I/O.
                latest = turn_repo.get_turn(conn, turn_id)
                assert latest is not None
                if not latest["post_comment"]:
                    return latest
                claimed = comment_repo.claim_comment_sending(conn, turn_id)
            if not claimed:
                return turn_repo.get_turn(conn, turn_id)  # type: ignore[return-value]
            try:
                comment_id = await asyncio.to_thread(
                    jira.add_comment, conversation["issue_key"], publication["body"]
                )
                if not comment_id:
                    raise ValueError("JIRA 未返回评论 ID")
                state = "posted"
            except Exception as exc:
                # Timeouts, connection loss, HTTP 408/5xx and malformed success
                # responses are ambiguous. A known rejection is safe to retry.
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
                state = "rejected" if rejected else "uncertain"
                error = error_text(exc)
        status = "posted" if state == "posted" else "failed"
        if state == "uncertain":
            error = "发布结果待确认：" + error
        with transaction(conn):
            comment_repo.set_comment_publication(
                conn, turn_id, state, comment_id=comment_id, error=error
            )
            turn_repo.update_turn(
                conn,
                turn_id,
                comment_status=status,
                comment_id=comment_id,
                comment_error=error,
            )
            event_repo.add_event(
                conn,
                conversation_id=conversation["id"],
                turn_id=turn_id,
                kind="jira_comment",
                item_id=f"comment-publication:{turn_id}",
                payload={
                    "status": "uncertain" if state == "uncertain" else status,
                    "comment_id": comment_id,
                    "error": error,
                },
            )
        return turn_repo.get_turn(conn, turn_id)  # type: ignore[return-value]
    finally:
        posting.discard(turn_id)
