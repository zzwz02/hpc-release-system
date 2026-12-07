"""Thin router for CICD Assistant V2 conversations."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from app.modules.cicd_agent.assistant import service
from app.modules.cicd_agent.assistant.domain import (
    AssistantConversationCreate,
    AssistantConversationMessageCreate,
    AssistantConversationUpdate,
)
from app.modules.cicd_agent.deps import get_assistant_db, require_assistant_access

router = APIRouter(prefix="/api/cicd-agent", tags=["cicd-agent"])


@router.get("/assistant/conversations")
def list_assistant_conversations(
    q: str = Query("", max_length=100),
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    return service.list_conversations(conn, user=user, q=q)


@router.post("/assistant/conversations")
def create_assistant_conversation(
    payload: AssistantConversationCreate,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    return service.create_conversation(conn, user=user, title=payload.title)


@router.get("/assistant/conversations/{conversation_id}")
def get_assistant_conversation(
    conversation_id: str,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    return service.get_conversation_detail(
        conn,
        conversation_id=conversation_id,
        user=user,
    )


@router.patch("/assistant/conversations/{conversation_id}")
def update_assistant_conversation(
    conversation_id: str,
    payload: AssistantConversationUpdate,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    return service.update_conversation_title(
        conn,
        conversation_id=conversation_id,
        user=user,
        raw_title=payload.title,
    )


@router.delete("/assistant/conversations/{conversation_id}")
def delete_assistant_conversation(
    conversation_id: str,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    return service.delete_conversation(
        conn,
        conversation_id=conversation_id,
        user=user,
    )


@router.post("/assistant/conversations/{conversation_id}/messages")
def send_assistant_conversation_message(
    conversation_id: str,
    payload: AssistantConversationMessageCreate,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    return service.send_message(
        conn,
        conversation_id=conversation_id,
        user=user,
        raw_message=payload.message,
    )


@router.post("/assistant/conversations/{conversation_id}/messages/stream")
async def stream_assistant_conversation_message(
    conversation_id: str,
    payload: AssistantConversationMessageCreate,
    request: Request,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> StreamingResponse:
    stream = service.prepare_message_stream(
        conn,
        conversation_id=conversation_id,
        user=user,
        raw_message=payload.message,
        request=request,
    )
    return StreamingResponse(
        stream,
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/assistant/conversations/{conversation_id}/messages/{message_id}/regenerate/stream")
async def regenerate_assistant_conversation_message(
    conversation_id: str,
    message_id: str,
    request: Request,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> StreamingResponse:
    stream = service.prepare_regenerate_stream(
        conn,
        conversation_id=conversation_id,
        message_id=message_id,
        user=user,
        request=request,
    )
    return StreamingResponse(
        stream,
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
