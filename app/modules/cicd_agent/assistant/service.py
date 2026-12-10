"""Application service for CICD Assistant V2 conversations and NDJSON streaming."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from typing import Any

from fastapi import HTTPException, Request

from app.core.api.errors import NotFoundError
from app.core.config import settings
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.modules.cicd_agent import proxy
from app.modules.cicd_agent.assistant import domain, repo


def _refresh_assistant_state(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    state: dict[str, Any],
    state_delta: Any,
    message_count: int,
    updated_at: str,
) -> dict[str, Any]:
    raw_slots = state.get("slots")
    slots = domain.merge_slots(
        raw_slots if isinstance(raw_slots, dict) else {},
        state_delta,
    )
    rolling_summary = str(state.get("rolling_summary") or "")
    summarized_until = int(state.get("summarized_until_sequence") or 0)

    trigger = max(settings.assistant_summary_trigger_messages, 0)
    keep_messages = max(settings.assistant_summary_keep_messages, 0)
    if trigger and message_count > trigger:
        target_sequence = max(message_count - keep_messages, summarized_until)
        if target_sequence > summarized_until:
            messages = repo.messages_in_sequence_range(
                conn,
                conversation_id=conversation_id,
                after_sequence=summarized_until,
                through_sequence=target_sequence,
            )
            rolling_summary = domain.append_rolling_summary(
                rolling_summary,
                messages=messages,
                through_sequence=target_sequence,
                max_chars=settings.assistant_summary_max_chars,
            )
            summarized_until = target_sequence

    return repo.update_state(
        conn,
        conversation_id=conversation_id,
        rolling_summary=rolling_summary,
        slots=slots,
        summarized_until_sequence=summarized_until,
        updated_at=updated_at,
    )


def _persist_stream_assistant_result(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    user_id: str,
    state: dict[str, Any],
    agent_event: dict[str, Any],
    fallback_answer: str,
) -> dict[str, Any]:
    event = dict(agent_event)
    if not str(event.get("answer") or "").strip():
        event["answer"] = fallback_answer or "CICD助手没有返回可展示的回答。"
    status_code = int(event.get("agent_status_code") or 200)
    assistant = domain.assistant_result(
        conversation_id=conversation_id,
        status_code=status_code,
        payload=event,
    )
    with transaction(conn):
        assistant_message = repo.add_message(
            conn,
            conversation_id=conversation_id,
            role="assistant",
            content=assistant["answer"],
            created_at=beijing_timestamp(),
            metadata={
                "streaming": True,
                "provider": assistant["provider"],
                "model": assistant["model"],
                "tools": assistant["tools"],
                "available_tools": assistant["available_tools"],
                "route": assistant["route"],
                "timings": assistant["timings"],
                "publish_skill_included": assistant["publish_skill_included"],
                "publish_tool_enabled": assistant["publish_tool_enabled"],
                "query_tools_enabled": assistant["query_tools_enabled"],
                "tool_error": assistant["tool_error"],
                "agent_error": assistant["agent_error"],
                "agent_status_code": assistant["agent_status_code"],
                "agent_conversation_id": assistant["conversation_id"],
            },
        )
        updated_conversation = repo.get_conversation(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
        )
        updated_state = _refresh_assistant_state(
            conn,
            conversation_id=conversation_id,
            state=state,
            state_delta=assistant["state_delta"],
            message_count=int(updated_conversation["message_count"]) if updated_conversation else 0,
            updated_at=beijing_timestamp(),
        )
    return {
        "conversation": updated_conversation,
        "assistant_message": assistant_message,
        "assistant": assistant,
        "state": updated_state,
    }


async def _stream_agent_events_to_browser(
    *,
    request: Request,
    conn: sqlite3.Connection,
    conversation_id: str,
    user_id: str,
    state: dict[str, Any],
    agent_body: dict[str, Any],
    start_event: dict[str, Any],
) -> AsyncIterator[str]:
    finalized = False
    yield proxy.encode_ndjson(start_event)
    answer_parts: list[str] = []
    stream_metadata: dict[str, Any] = {}
    used_tools: list[str] = []

    def persist_interrupted() -> None:
        nonlocal finalized
        if finalized:
            return
        final_event = {
            **stream_metadata,
            "type": "error",
            "answer": domain.interrupted_answer("".join(answer_parts)),
            "error": "用户停止了生成",
            "agent_status_code": 499,
            "tools": used_tools or stream_metadata.get("tools", []),
            "state_delta": stream_metadata.get("state_delta", {}),
        }
        _persist_stream_assistant_result(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
            state=state,
            agent_event=final_event,
            fallback_answer=domain.interrupted_answer("".join(answer_parts)),
        )
        finalized = True

    try:
        async for event in proxy.request_agent_stream_events(
            "/api/v1/cicd-assistant/stream",
            body=agent_body,
        ):
            if await request.is_disconnected():
                persist_interrupted()
                return

            event_type = event.get("type")
            if event_type == "start":
                stream_metadata = domain.merge_stream_metadata(stream_metadata, event)
                yield proxy.encode_ndjson({"type": "metadata", **stream_metadata})
                continue
            if event_type == "metadata":
                stream_metadata = domain.merge_stream_metadata(stream_metadata, event)
                yield proxy.encode_ndjson({"type": "metadata", **stream_metadata})
                continue
            if event_type == "status":
                stream_metadata = domain.merge_stream_metadata(stream_metadata, event)
                stream_metadata["status_stage"] = str(event.get("stage") or "")
                stream_metadata["status_message"] = str(event.get("message") or "")
                yield proxy.encode_ndjson({"type": "status", **event})
                continue
            if event_type == "token":
                content = str(event.get("content") or "")
                if content:
                    answer_parts.append(content)
                yield proxy.encode_ndjson(event)
                continue
            if event_type == "tool":
                tool_name = str(event.get("name") or "").strip()
                if tool_name and tool_name not in used_tools:
                    used_tools.append(tool_name)
                yield proxy.encode_ndjson(event)
                continue
            if event_type in {"done", "error"}:
                final_event = {**stream_metadata, **event}
                if event_type == "error" and not final_event.get("agent_status_code"):
                    final_event["agent_status_code"] = 502
                result = _persist_stream_assistant_result(
                    conn,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    state=state,
                    agent_event=final_event,
                    fallback_answer="".join(answer_parts).strip(),
                )
                finalized = True
                yield proxy.encode_ndjson({"type": event_type, **result})
                return
            yield proxy.encode_ndjson({"type": "metadata", "event": event})

        result = _persist_stream_assistant_result(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
            state=state,
            agent_event={
                **stream_metadata,
                "type": "error",
                "error": "CICD Agent 流式响应提前结束",
                "agent_status_code": 502,
                "state_delta": stream_metadata.get("state_delta", {}),
            },
            fallback_answer="".join(answer_parts).strip(),
        )
        finalized = True
        yield proxy.encode_ndjson({"type": "error", **result})
    except asyncio.CancelledError:
        persist_interrupted()
        raise


def list_conversations(
    conn: sqlite3.Connection,
    *,
    user: dict[str, Any],
    q: str,
) -> dict[str, Any]:
    conversations = repo.list_conversations(
        conn,
        user_id=proxy.actor_user_id(user),
        query=" ".join(q.split()),
    )
    return {"conversations": conversations}


def create_conversation(
    conn: sqlite3.Connection,
    *,
    user: dict[str, Any],
    title: str | None,
) -> dict[str, Any]:
    now = beijing_timestamp()
    with transaction(conn):
        conversation = repo.create_conversation(
            conn,
            user_id=proxy.actor_user_id(user),
            title=title or "新会话",
            created_at=now,
        )
    return {"conversation": conversation}


def get_conversation_detail(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    user: dict[str, Any],
) -> dict[str, Any]:
    user_id = proxy.actor_user_id(user)
    conversation = repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise NotFoundError("会话不存在或无权访问")
    return {
        "conversation": conversation,
        "messages": repo.list_messages(conn, conversation_id=conversation_id),
        "state": repo.get_state(conn, conversation_id=conversation_id),
    }


def update_conversation_title(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    user: dict[str, Any],
    raw_title: str,
) -> dict[str, Any]:
    user_id = proxy.actor_user_id(user)
    title = " ".join(raw_title.split())[:80]
    if not title:
        raise HTTPException(status_code=422, detail="标题不能为空")
    conversation = repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise NotFoundError("会话不存在或无权访问")
    with transaction(conn):
        repo.update_title(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
            title=title,
            updated_at=beijing_timestamp(),
        )
        updated = repo.get_conversation(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
        )
    return {"conversation": updated}


def delete_conversation(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    user: dict[str, Any],
) -> dict[str, Any]:
    with transaction(conn):
        deleted = repo.soft_delete_conversation(
            conn,
            conversation_id=conversation_id,
            user_id=proxy.actor_user_id(user),
            deleted_at=beijing_timestamp(),
        )
    if not deleted:
        raise NotFoundError("会话不存在或无权访问")
    return {"ok": True}


def send_message(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    user: dict[str, Any],
    raw_message: str,
) -> dict[str, Any]:
    user_id = proxy.actor_user_id(user)
    message_text = raw_message.strip()
    if not message_text:
        raise HTTPException(status_code=422, detail="消息不能为空")

    conversation = repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise NotFoundError("会话不存在或无权访问")

    history = repo.recent_messages(
        conn,
        conversation_id=conversation_id,
        limit=max(settings.assistant_history_limit, 0),
    )
    state = repo.get_state(conn, conversation_id=conversation_id)
    now = beijing_timestamp()
    with transaction(conn):
        user_message = repo.add_message(
            conn,
            conversation_id=conversation_id,
            role="user",
            content=message_text,
            created_at=now,
        )
        if not conversation["message_count"]:
            repo.update_title(
                conn,
                conversation_id=conversation_id,
                user_id=user_id,
                title=domain.title_from_message(message_text),
                updated_at=now,
            )

    status_code, agent_payload = proxy.request_agent_payload(
        "POST",
        "/api/v1/cicd-assistant",
        body={
            "message": message_text,
            "conversation_id": conversation_id,
            "history": domain.agent_history(history),
            "context": domain.assistant_context(state),
            "user_id": user_id,
        },
    )
    assistant = domain.assistant_result(
        conversation_id=conversation_id,
        status_code=status_code,
        payload=agent_payload,
    )

    with transaction(conn):
        assistant_message = repo.add_message(
            conn,
            conversation_id=conversation_id,
            role="assistant",
            content=assistant["answer"],
            created_at=beijing_timestamp(),
            metadata={
                "provider": assistant["provider"],
                "model": assistant["model"],
                "tools": assistant["tools"],
                "available_tools": assistant["available_tools"],
                "route": assistant["route"],
                "timings": assistant["timings"],
                "publish_skill_included": assistant["publish_skill_included"],
                "publish_tool_enabled": assistant["publish_tool_enabled"],
                "query_tools_enabled": assistant["query_tools_enabled"],
                "tool_error": assistant["tool_error"],
                "agent_error": assistant["agent_error"],
                "agent_status_code": assistant["agent_status_code"],
                "agent_conversation_id": assistant["conversation_id"],
            },
        )
        updated_conversation = repo.get_conversation(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
        )
        updated_state = _refresh_assistant_state(
            conn,
            conversation_id=conversation_id,
            state=state,
            state_delta=assistant["state_delta"],
            message_count=int(updated_conversation["message_count"]) if updated_conversation else 0,
            updated_at=beijing_timestamp(),
        )

    return {
        "conversation": updated_conversation,
        "messages": [user_message, assistant_message],
        "assistant": assistant,
        "state": updated_state,
    }


def prepare_message_stream(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    user: dict[str, Any],
    raw_message: str,
    request: Request,
) -> AsyncIterator[str]:
    user_id = proxy.actor_user_id(user)
    message_text = raw_message.strip()
    if not message_text:
        raise HTTPException(status_code=422, detail="消息不能为空")

    conversation = repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise NotFoundError("会话不存在或无权访问")

    history = repo.recent_messages(
        conn,
        conversation_id=conversation_id,
        limit=max(settings.assistant_history_limit, 0),
    )
    state = repo.get_state(conn, conversation_id=conversation_id)
    now = beijing_timestamp()
    with transaction(conn):
        user_message = repo.add_message(
            conn,
            conversation_id=conversation_id,
            role="user",
            content=message_text,
            created_at=now,
        )
        if not conversation["message_count"]:
            repo.update_title(
                conn,
                conversation_id=conversation_id,
                user_id=user_id,
                title=domain.title_from_message(message_text),
                updated_at=now,
            )
        started_conversation = repo.get_conversation(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
        )

    agent_body = {
        "message": message_text,
        "conversation_id": conversation_id,
        "history": domain.agent_history(history),
        "context": domain.assistant_context(state),
        "user_id": user_id,
    }
    return _stream_agent_events_to_browser(
        request=request,
        conn=conn,
        conversation_id=conversation_id,
        user_id=user_id,
        state=state,
        agent_body=agent_body,
        start_event={
            "type": "start",
            "conversation": started_conversation,
            "user_message": user_message,
        },
    )


def prepare_regenerate_stream(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    message_id: str,
    user: dict[str, Any],
    request: Request,
) -> AsyncIterator[str]:
    user_id = proxy.actor_user_id(user)
    conversation = repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise NotFoundError("会话不存在或无权访问")

    target_message = repo.get_message(
        conn,
        conversation_id=conversation_id,
        message_id=message_id,
    )
    if not target_message or target_message["role"] != "assistant":
        raise NotFoundError("助手消息不存在")

    source_user_message = repo.previous_user_message(
        conn,
        conversation_id=conversation_id,
        before_sequence=int(target_message["sequence"]),
    )
    if not source_user_message:
        raise HTTPException(status_code=422, detail="找不到可重新生成的用户消息")

    history = repo.recent_messages_before_sequence(
        conn,
        conversation_id=conversation_id,
        before_sequence=int(source_user_message["sequence"]),
        limit=max(settings.assistant_history_limit, 0),
    )
    state = repo.get_state(conn, conversation_id=conversation_id)
    agent_body = {
        "message": source_user_message["content"],
        "conversation_id": conversation_id,
        "history": domain.agent_history(history),
        "context": domain.assistant_context(state),
        "user_id": user_id,
    }
    return _stream_agent_events_to_browser(
        request=request,
        conn=conn,
        conversation_id=conversation_id,
        user_id=user_id,
        state=state,
        agent_body=agent_body,
        start_event={
            "type": "start",
            "conversation": conversation,
            "source_user_message": source_user_message,
            "regenerated_from_message_id": message_id,
        },
    )
