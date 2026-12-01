"""CICD Agent proxy routes.

The browser stays same-origin with hpc_release_system while this router talks to
the standalone CICD_Agent backend configured in the [cicd_agent] section of
release_system.conf.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import runtime_config
from app.integrations.cicd_agent import (
    _agent_timeout_seconds, _agent_url, _decode_json, _request_agent_payload,
)
from app.config import settings
from app.db.connection import transaction
from app.deps import get_assistant_db, require_roles, require_tab_access
from app.repositories import assistant_repo
from app.timeutil import beijing_timestamp

router = APIRouter(prefix="/api/cicd-agent", tags=["cicd-agent"])

require_jenkins_access = require_tab_access(
    "jenkins-failures",
    message="无权访问 Jenkins 失败查询",
)
require_assistant_access = require_tab_access(
    "cicd-assistant",
    message="无权访问 CICD 助手",
)
require_failure_lifecycle = require_roles("RM", message="只有 RM 可以管理 Jenkins 失败回收站")
require_known_fault_manager = require_jenkins_access


require_repro_manager = require_roles("RM", message="只有 RM 可以配置复议诊断 Agent")
require_node_manager = require_roles("RM", message="只有 RM 可以配置复议节点")


@router.get("/repro-nodes")
def list_repro_nodes(user: dict = Depends(require_node_manager)):
    return _request_agent("GET", "/api/v1/repro-nodes", actor=user)


@router.put("/repro-nodes")
def save_repro_nodes(payload: Any = Body(...), user: dict = Depends(require_node_manager)):
    return _request_agent("PUT", "/api/v1/repro-nodes", body=payload, actor=user)


@router.post("/repro-nodes/check")
def check_repro_node(payload: Any = Body(...), user: dict = Depends(require_node_manager)):
    return _request_agent("POST", "/api/v1/repro-nodes/check", body=payload, actor=user)


@router.get("/repro-nodes/history")
def repro_node_history(user: dict = Depends(require_node_manager)):
    return _request_agent("GET", "/api/v1/repro-nodes/history", actor=user)


@router.get("/repro-agents")
def list_repro_agents(user: dict = Depends(require_repro_manager)):
    return _request_agent("GET", "/api/v1/repro-agents", actor=user)


@router.post("/repro-agents")
def create_repro_agent(payload: dict, user: dict = Depends(require_repro_manager)):
    return _request_agent("POST", "/api/v1/repro-agents", body=payload, actor=user)


@router.post("/repro-agents/discover-models")
def discover_repro_agent_models(payload: Any = Body(...), user: dict = Depends(require_repro_manager)):
    return _request_agent("POST", "/api/v1/repro-agents/discover-models", body=payload, actor=user)


@router.put("/repro-agents/{agent_id}")
def update_repro_agent(agent_id: str, payload: dict, user: dict = Depends(require_repro_manager)):
    return _request_agent("PUT", f"/api/v1/repro-agents/{urllib.parse.quote(agent_id, safe='')}", body=payload, actor=user)


@router.delete("/repro-agents/{agent_id}")
def delete_repro_agent(agent_id: str, payload: Any = Body(...), user: dict = Depends(require_repro_manager)):
    return _request_agent("DELETE", f"/api/v1/repro-agents/{urllib.parse.quote(agent_id, safe='')}", body=payload, actor=user)


@router.post("/repro-agents/{agent_id}/{action}")
def repro_agent_action(agent_id: str, action: str, payload: dict, user: dict = Depends(require_repro_manager)):
    if action not in {"check", "select"}:
        raise HTTPException(404, "未知操作")
    return _request_agent("POST", f"/api/v1/repro-agents/{urllib.parse.quote(agent_id, safe='')}/{action}", body=payload, actor=user)


@router.get("/repro-agents/{agent_id}/history")
def repro_agent_history(agent_id: str, user: dict = Depends(require_repro_manager)):
    return _request_agent("GET", f"/api/v1/repro-agents/{urllib.parse.quote(agent_id, safe='')}/history", actor=user)


@router.get("/known-fault-rules")
def known_fault_rules(include_deleted: bool = False, user: dict = Depends(require_known_fault_manager)):
    return _request_agent("GET", "/api/v1/known-fault-rules", query="include_deleted=true" if include_deleted else "", actor=user)


@router.post("/known-fault-rules")
def create_known_fault_rule(payload: dict, user: dict = Depends(require_known_fault_manager)):
    return _request_agent("POST", "/api/v1/known-fault-rules", body=payload, actor=user)


@router.post("/known-fault-rules/scope-options")
def known_fault_scope_options(payload: dict, user: dict = Depends(require_known_fault_manager)):
    return _request_agent("POST", "/api/v1/known-fault-rules/scope-options", body=payload, actor=user)


@router.put("/known-fault-rules/{rule_id}")
def update_known_fault_rule(rule_id: int, payload: dict, user: dict = Depends(require_known_fault_manager)):
    return _request_agent("PUT", f"/api/v1/known-fault-rules/{rule_id}", body=payload, actor=user)


@router.get("/known-fault-rules/{rule_id}/history")
def known_fault_rule_history(rule_id: int, user: dict = Depends(require_known_fault_manager)):
    return _request_agent("GET", f"/api/v1/known-fault-rules/{rule_id}/history", actor=user)


@router.delete("/known-fault-rules/{rule_id}")
def delete_known_fault_rule(rule_id: int, payload: dict, user: dict = Depends(require_known_fault_manager)):
    return _request_agent("DELETE", f"/api/v1/known-fault-rules/{rule_id}", body=payload, actor=user)


@router.post("/known-fault-rules/{rule_id}/{action}")
def apply_known_fault_rule(rule_id: int, action: Literal["preview", "apply"], payload: dict,
                          user: dict = Depends(require_known_fault_manager)):
    return _request_agent("POST", f"/api/v1/known-fault-rules/{rule_id}/{action}", body=payload, actor=user)


class FailureLifecycleRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    reason: str = Field(default="", max_length=4000)


class FailureBatchLifecycleRequest(FailureLifecycleRequest):
    record_ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1, max_length=100)
    action: Literal["trash", "restore", "purge"]

    @field_validator("record_ids")
    @classmethod
    def unique_ids(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("记录 ID 不能重复")
        return value


class AssistantConversationCreate(BaseModel):
    title: str | None = None


class AssistantConversationUpdate(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)


class AssistantConversationMessageCreate(BaseModel):
    message: str = Field(..., min_length=1)


class FailureResponsibilityFeedbackCreate(BaseModel):
    feedback_type: str = Field(..., min_length=1, max_length=100)
    reason: str = Field(..., min_length=1, max_length=4000)
    suggested_owner_account: str | None = Field(default=None, max_length=255)
    suggested_owner_role: str | None = Field(default=None, max_length=100)
    evidence: str | None = Field(default=None, max_length=4000)


class FailureResponsibilityResolutionCreate(BaseModel):
    source_repro_task_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    action: Literal["confirm", "correct", "unresolved"]
    final_owner_account: str | None = Field(default=None, max_length=255)
    final_owner_role: str | None = Field(default=None, max_length=100)
    final_reason_summary: str | None = Field(default=None, max_length=4000)
    final_action_suggestion: str | None = Field(default=None, max_length=4000)
    note: str | None = Field(default=None, max_length=4000)


_ASSISTANT_SLOT_KEYS = {
    "intent",
    "app_name",
    "app_version",
    "dockerfile_path",
    "os",
    "arch",
    "sdk",
    "sdkversion",
    "supported_chip",
    "image_aliases",
    "test_cases",
    "last_query_summary",
}


def _encode_ndjson(event: dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"


def _request_agent(
    method: str, path: str, *, query: str = "", body: Any = None, actor: dict | None = None,
) -> JSONResponse:
    kwargs = {"actor": actor} if actor is not None else {}
    status_code, payload = _request_agent_payload(method, path, query=query, body=body, **kwargs)
    if status_code >= 400 and isinstance(payload, dict) and isinstance(payload.get("detail"), str):
        payload = {**payload, "error": payload["detail"]}
    return JSONResponse(status_code=status_code, content=payload)


def _agent_stream_timeout_error() -> str:
    return f"CICD Agent 请求超时（超过 {_agent_timeout_seconds()} 秒）"


def _agent_request_error(exc: httpx.RequestError) -> str:
    detail = str(exc).strip() or exc.__class__.__name__
    return f"CICD Agent 不可用：{detail}"


async def _request_agent_stream_events(path: str, *, body: Any) -> AsyncIterator[dict[str, Any]]:
    try:
        url, timeout_seconds = _agent_url(path), _agent_timeout_seconds()
    except runtime_config.ConfigError as exc:
        yield {"type": "error", "error": str(exc)}
        return
    timeout = httpx.Timeout(timeout_seconds)
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream(
                "POST",
                url,
                json=body,
                headers={
                    "Accept": "application/x-ndjson",
                    "Content-Type": "application/json",
                },
            ) as response:
                if response.status_code >= 400:
                    payload = _decode_json(await response.aread())
                    error = payload.get("error") if isinstance(payload, dict) else None
                    yield {
                        "type": "error",
                        "error": error or f"CICD Agent HTTP {response.status_code}",
                        "agent_status_code": response.status_code,
                    }
                    return

                async for raw_line in response.aiter_lines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        yield {
                            "type": "error",
                            "error": "CICD Agent 返回了无效的 NDJSON 流",
                            "agent_status_code": response.status_code,
                        }
                        return
                    if isinstance(event, dict):
                        yield event
                    else:
                        yield {
                            "type": "error",
                            "error": "CICD Agent 返回的流事件不是 JSON object",
                            "agent_status_code": response.status_code,
                        }
                        return
    except httpx.TimeoutException:
        yield {
            "type": "error",
            "error": _agent_stream_timeout_error(),
            "agent_status_code": 504,
        }
    except httpx.RequestError as exc:
        yield {
            "type": "error",
            "error": _agent_request_error(exc),
            "agent_status_code": 502,
        }


def _interrupted_answer(answer: str) -> str:
    text = answer.strip()
    if text:
        return f"{text}\n\n（已停止生成）"
    return "已停止生成，未产生可展示内容。"


def _assistant_user_id(user: dict) -> str:
    return str(user.get("username") or user.get("display_name") or "frontend")


def _title_from_message(message: str) -> str:
    title = " ".join(message.strip().split())
    if not title:
        return "新会话"
    return title[:36]


def _agent_history(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    for message in messages:
        role = message.get("role")
        content = str(message.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            history.append({"role": str(role), "content": content})
    return history


def _agent_error(status_code: int, payload: Any) -> str | None:
    if isinstance(payload, dict):
        raw_error = payload.get("error")
        if raw_error:
            return str(raw_error)
        if payload.get("ok") is False:
            return f"CICD Agent HTTP {status_code}"
    if status_code >= 400:
        return f"CICD Agent HTTP {status_code}"
    return None


def _clean_timings(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    timings: dict[str, int] = {}
    for key, item in value.items():
        try:
            timings[str(key)] = int(item)
        except (TypeError, ValueError):
            continue
    return timings


def _bool_or_none(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _merge_stream_metadata(current: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    for key in ("conversation_id", "provider", "model", "route"):
        value = str(event.get(key) or "").strip()
        if value:
            merged[key] = value
    for key in ("tools", "available_tools"):
        value = event.get(key)
        if isinstance(value, list):
            merged[key] = value
    if "tool_error" in event:
        merged["tool_error"] = event.get("tool_error") or None
    timings = _clean_timings(event.get("timings"))
    if timings:
        merged["timings"] = {**_clean_timings(merged.get("timings")), **timings}
    for key in ("publish_skill_included", "publish_tool_enabled", "query_tools_enabled"):
        value = _bool_or_none(event.get(key))
        if value is not None:
            merged[key] = value
    state_delta = event.get("state_delta")
    if isinstance(state_delta, dict):
        merged["state_delta"] = state_delta
    return merged


def _assistant_result(
    *,
    conversation_id: str,
    status_code: int,
    payload: Any,
) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    agent_error = _agent_error(status_code, data)
    answer = str(data.get("answer") or "").strip()
    if not answer and agent_error:
        answer = f"CICD助手调用失败：{agent_error}"
    if not answer:
        answer = "CICD助手没有返回可展示的回答。"
    return {
        "answer": answer,
        "conversation_id": str(data.get("conversation_id") or conversation_id),
        "provider": str(data.get("provider") or ""),
        "model": str(data.get("model") or ""),
        "tools": data.get("tools") if isinstance(data.get("tools"), list) else [],
        "available_tools": (
            data.get("available_tools") if isinstance(data.get("available_tools"), list) else []
        ),
        "route": str(data.get("route") or ""),
        "timings": _clean_timings(data.get("timings")),
        "publish_skill_included": _bool_or_none(data.get("publish_skill_included")),
        "publish_tool_enabled": _bool_or_none(data.get("publish_tool_enabled")),
        "query_tools_enabled": _bool_or_none(data.get("query_tools_enabled")),
        "tool_error": data.get("tool_error") or None,
        "agent_error": agent_error,
        "agent_status_code": status_code,
        "state_delta": (
            data.get("state_delta") if isinstance(data.get("state_delta"), dict) else {}
        ),
    }


def _assistant_context(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "rolling_summary": state.get("rolling_summary") or "",
        "slots": state.get("slots") if isinstance(state.get("slots"), dict) else {},
    }


def _clean_state_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text[:500] if text else None
    if isinstance(value, list):
        result = []
        for item in value:
            clean = _clean_state_value(item)
            if clean is not None and clean not in result:
                result.append(clean)
        return result or None
    if isinstance(value, dict):
        result = {
            str(key): clean
            for key, item in value.items()
            if (clean := _clean_state_value(item)) is not None
        }
        return result or None
    if isinstance(value, bool | int | float):
        return value
    return str(value).strip()[:500] or None


def _merge_slots(current: dict[str, Any], state_delta: Any) -> dict[str, Any]:
    merged = dict(current)
    if not isinstance(state_delta, dict):
        return merged
    for key, value in state_delta.items():
        if key not in _ASSISTANT_SLOT_KEYS:
            continue
        clean = _clean_state_value(value)
        if clean is not None:
            merged[key] = clean
    return merged


def _summary_line(message: dict[str, Any]) -> str:
    role = "用户" if message.get("role") == "user" else "助手"
    content = " ".join(str(message.get("content") or "").split())
    if len(content) > 320:
        content = f"{content[:320]}..."
    return f"- {role}: {content}"


def _append_rolling_summary(
    existing: str,
    *,
    messages: list[dict[str, Any]],
    through_sequence: int,
) -> str:
    if not messages:
        return existing
    lines = [_summary_line(message) for message in messages]
    section = f"[截至第 {through_sequence} 条消息]\n" + "\n".join(lines)
    combined = f"{existing.rstrip()}\n\n{section}".strip() if existing else section
    max_chars = max(settings.assistant_summary_max_chars, 500)
    if len(combined) <= max_chars:
        return combined
    return "（前序摘要已截断）\n" + combined[-max_chars:]


def _refresh_assistant_state(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    state: dict[str, Any],
    state_delta: Any,
    message_count: int,
    updated_at: str,
) -> dict[str, Any]:
    slots = _merge_slots(
        state.get("slots") if isinstance(state.get("slots"), dict) else {},
        state_delta,
    )
    rolling_summary = str(state.get("rolling_summary") or "")
    summarized_until = int(state.get("summarized_until_sequence") or 0)

    trigger = max(settings.assistant_summary_trigger_messages, 0)
    keep_messages = max(settings.assistant_summary_keep_messages, 0)
    if trigger and message_count > trigger:
        target_sequence = max(message_count - keep_messages, summarized_until)
        if target_sequence > summarized_until:
            messages = assistant_repo.messages_in_sequence_range(
                conn,
                conversation_id=conversation_id,
                after_sequence=summarized_until,
                through_sequence=target_sequence,
            )
            rolling_summary = _append_rolling_summary(
                rolling_summary,
                messages=messages,
                through_sequence=target_sequence,
            )
            summarized_until = target_sequence

    return assistant_repo.update_state(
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
    assistant = _assistant_result(
        conversation_id=conversation_id,
        status_code=status_code,
        payload=event,
    )
    with transaction(conn):
        assistant_message = assistant_repo.add_message(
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
        updated_conversation = assistant_repo.get_conversation(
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
    yield _encode_ndjson(start_event)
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
            "answer": _interrupted_answer("".join(answer_parts)),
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
            fallback_answer=_interrupted_answer("".join(answer_parts)),
        )
        finalized = True

    try:
        async for event in _request_agent_stream_events(
            "/api/v1/cicd-assistant/stream",
            body=agent_body,
        ):
            if await request.is_disconnected():
                persist_interrupted()
                return

            event_type = event.get("type")
            if event_type == "start":
                stream_metadata = _merge_stream_metadata(stream_metadata, event)
                yield _encode_ndjson({"type": "metadata", **stream_metadata})
                continue
            if event_type == "metadata":
                stream_metadata = _merge_stream_metadata(stream_metadata, event)
                yield _encode_ndjson({"type": "metadata", **stream_metadata})
                continue
            if event_type == "status":
                stream_metadata = _merge_stream_metadata(stream_metadata, event)
                stream_metadata["status_stage"] = str(event.get("stage") or "")
                stream_metadata["status_message"] = str(event.get("message") or "")
                yield _encode_ndjson({"type": "status", **event})
                continue
            if event_type == "token":
                content = str(event.get("content") or "")
                if content:
                    answer_parts.append(content)
                yield _encode_ndjson(event)
                continue
            if event_type == "tool":
                tool_name = str(event.get("name") or "").strip()
                if tool_name and tool_name not in used_tools:
                    used_tools.append(tool_name)
                yield _encode_ndjson(event)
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
                yield _encode_ndjson({"type": event_type, **result})
                return
            yield _encode_ndjson({"type": "metadata", "event": event})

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
        yield _encode_ndjson({"type": "error", **result})
    except asyncio.CancelledError:
        persist_interrupted()
        raise


class FailureNotificationPreferenceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)


class DingTalkBindingAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["enable", "disable", "unbind"]


class DingTalkBindingCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.get("/failure-notifications/dingtalk")
def dingtalk_binding(user: dict = Depends(require_jenkins_access)):
    response = _request_agent("GET", "/api/v1/failure-notifications/dingtalk",
                              query=urllib.parse.urlencode({"actor_user": user["username"]}))
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/failure-notifications/dingtalk/code")
def dingtalk_binding_code(payload: DingTalkBindingCodeRequest, user: dict = Depends(require_jenkins_access)):
    response = _request_agent("POST", "/api/v1/failure-notifications/dingtalk/code",
                              body={"actor_user": user["username"]})
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/failure-notifications/dingtalk")
def change_dingtalk_binding(payload: DingTalkBindingAction, user: dict = Depends(require_jenkins_access)):
    response = _request_agent("POST", "/api/v1/failure-notifications/dingtalk",
                              body={"actor_user": user["username"], "action": payload.action})
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/failure-notifications/preferences")
def failure_notification_preference(user: dict = Depends(require_jenkins_access)):
    response = _request_agent("GET", "/api/v1/failure-notifications/preferences",
                              query=urllib.parse.urlencode({"actor_user": user["username"]}))
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/failure-notifications/preferences")
def update_failure_notification_preference(payload: FailureNotificationPreferenceUpdate,
                                          user: dict = Depends(require_jenkins_access)):
    response = _request_agent("POST", "/api/v1/failure-notifications/preferences",
                              body={"actor_user": user["username"], "enabled": payload.enabled})
    response.headers["Cache-Control"] = "no-store"
    return response


def _read_failures(
    path: str, request: Request, record_state: str, user: dict,
) -> JSONResponse:
    # Reject ambiguous state queries before forwarding to a different query parser.
    if len(request.query_params.getlist("record_state")) > 1:
        raise HTTPException(status_code=422, detail="record_state 只能指定一次")
    if record_state == "trashed":
        if user.get("role") != "RM":
            raise HTTPException(status_code=403, detail="只有 RM 可以查看 Jenkins 失败回收站")
    response = _request_agent("GET", path, query=request.url.query, actor=user)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/failures")
def list_failures(
    request: Request,
    record_state: Literal["active", "trashed"] = Query(default="active"),
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return _read_failures("/api/v1/failures", request, record_state, user)


@router.get("/failures/summary")
def summarize_failures(
    request: Request,
    record_state: Literal["active", "trashed"] = Query(default="active"),
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return _read_failures("/api/v1/failures/summary", request, record_state, user)


@router.get("/failures/filter-options")
def failure_filter_options(
    request: Request,
    record_state: Literal["active", "trashed"] = Query(default="active"),
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return _read_failures("/api/v1/failures/filter-options", request, record_state, user)


@router.post("/failures/batch/record-state")
def change_failure_states(
    payload: FailureBatchLifecycleRequest,
    user: dict = Depends(require_failure_lifecycle),
) -> JSONResponse:
    response = _request_agent(
        "POST", "/api/v1/failures/batch/record-state",
        body={**payload.model_dump(), "actor": _assistant_user_id(user),
              "actor_role": str(user.get("role") or "")}, actor=user,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/failures/{record_id}")
def failure_detail(
    record_id: int,
    request: Request,
    record_state: Literal["active", "trashed"] = Query(default="active"),
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    return _read_failures(f"/api/v1/failures/{record_id}", request, record_state, user)


def _change_failure_state(
    record_id: int, action: str, payload: FailureLifecycleRequest, user: dict,
) -> JSONResponse:
    response = _request_agent(
        "POST", f"/api/v1/failures/{record_id}/{action}",
        body={"actor": _assistant_user_id(user), "actor_role": str(user.get("role") or ""),
              "reason": payload.reason},
        actor=user,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/failures/{record_id}/trash")
def trash_failure(
    record_id: int, payload: FailureLifecycleRequest,
    user: dict = Depends(require_failure_lifecycle),
) -> JSONResponse:
    return _change_failure_state(record_id, "trash", payload, user)


@router.post("/failures/{record_id}/restore")
def restore_failure(
    record_id: int, payload: FailureLifecycleRequest,
    user: dict = Depends(require_failure_lifecycle),
) -> JSONResponse:
    return _change_failure_state(record_id, "restore", payload, user)


@router.post("/failures/{record_id}/purge")
def purge_failure(
    record_id: int, payload: FailureLifecycleRequest,
    user: dict = Depends(require_failure_lifecycle),
) -> JSONResponse:
    return _change_failure_state(record_id, "purge", payload, user)


@router.post("/failures/{record_id}/responsibility-feedback")
def submit_failure_responsibility_feedback(
    record_id: int,
    payload: FailureResponsibilityFeedbackCreate,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    body = payload.model_dump()
    body["actor_user"] = _assistant_user_id(user)
    body["actor_role"] = str(user.get("role") or "")
    return _request_agent(
        "POST",
        f"/api/v1/failures/{record_id}/responsibility-feedback",
        body=body,
    )


@router.post("/failures/{record_id}/responsibility-resolution")
def resolve_failure_responsibility(
    record_id: int,
    payload: FailureResponsibilityResolutionCreate,
    user: dict = Depends(require_jenkins_access),
) -> JSONResponse:
    if user.get("role") != "RM" and not payload.source_repro_task_id:
        raise HTTPException(status_code=403, detail="只有 RM 可以直接人工改判；相关人员可采纳复议报告")
    body = payload.model_dump()
    body["actor_user"] = _assistant_user_id(user)
    body["actor_role"] = str(user.get("role") or "")
    return _request_agent(
        "POST",
        f"/api/v1/failures/{record_id}/responsibility-resolution",
        body=body,
    )


class FailureReproCreate(BaseModel):
    reason: str = Field(min_length=1, max_length=4000)


@router.get("/failures/{record_id}/repro-tasks")
def list_failure_repro_tasks(record_id: int, _user: dict = Depends(require_jenkins_access)):
    return _request_agent("GET", f"/api/v1/failures/{record_id}/repro-tasks")


@router.post("/failures/{record_id}/repro-tasks")
def create_failure_repro_task(record_id: int, payload: FailureReproCreate,
                             user: dict = Depends(require_jenkins_access)):
    return _request_agent("POST", f"/api/v1/failures/{record_id}/repro-tasks", body={
        "reason": payload.reason, "actor_user": _assistant_user_id(user), "actor_role": str(user.get("role") or "")})


@router.post("/repro-tasks/{task_id}/cancel")
def cancel_failure_repro_task(task_id: str, user: dict = Depends(require_jenkins_access)):
    return _request_agent("POST", f"/api/v1/repro-tasks/{task_id}/cancel", body={
        "actor_user": _assistant_user_id(user), "actor_role": str(user.get("role") or "")})


class FailureReproContinue(BaseModel):
    reason: str = Field(default="继续上次诊断", max_length=4000)
    agent_mode: Literal["original", "current_default"] = "original"
    expected_selection_revision: int | None = Field(default=None, ge=1)


@router.post("/repro-tasks/{task_id}/continue")
def continue_failure_repro_task(task_id: str, payload: FailureReproContinue,
                               user: dict = Depends(require_jenkins_access)):
    return _request_agent("POST", f"/api/v1/repro-tasks/{urllib.parse.quote(task_id, safe='')}/continue", body={
        "reason": payload.reason, "agent_mode": payload.agent_mode,
        "expected_selection_revision": payload.expected_selection_revision,
        "actor_user": _assistant_user_id(user), "actor_role": str(user.get("role") or "")})


@router.get("/repro-tasks/{task_id}/logs")
def list_repro_logs(task_id: str, _user: dict = Depends(require_jenkins_access)):
    response = _request_agent("GET", f"/api/v1/repro-tasks/{urllib.parse.quote(task_id, safe='')}/logs")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/repro-tasks/{task_id}/logs/{name}")
def read_repro_log(task_id: str, name: str, before: int | None = Query(default=None, ge=0),
                   _user: dict = Depends(require_jenkins_access)):
    path = f"/api/v1/repro-tasks/{urllib.parse.quote(task_id, safe='')}/logs/{urllib.parse.quote(name, safe='')}"
    response = _request_agent("GET", path, query=urllib.parse.urlencode({"before": before}) if before is not None else "")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/repro-tasks/{task_id}/logs/{name}/download")
def download_repro_log(task_id: str, name: str, _user: dict = Depends(require_jenkins_access)):
    path = f"/api/v1/repro-tasks/{urllib.parse.quote(task_id, safe='')}/logs/{urllib.parse.quote(name, safe='')}"
    status, payload = _request_agent_payload("GET", path, query="full=true")
    if status != 200:
        return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})
    return PlainTextResponse(payload["content"], headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "attachment; filename=repro-log.txt"})


@router.post("/failure-chat")
async def failure_chat(
    request: Request,
    _user: dict = Depends(require_assistant_access),
) -> JSONResponse:
    body = await request.json()
    return _request_agent("POST", "/api/v1/failure-chat", body=body)


@router.get("/assistant/conversations")
def list_assistant_conversations(
    q: str = Query("", max_length=100),
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    conversations = assistant_repo.list_conversations(
        conn,
        user_id=_assistant_user_id(user),
        query=" ".join(q.split()),
    )
    return {"conversations": conversations}


@router.post("/assistant/conversations")
def create_assistant_conversation(
    payload: AssistantConversationCreate,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    now = beijing_timestamp()
    with transaction(conn):
        conversation = assistant_repo.create_conversation(
            conn,
            user_id=_assistant_user_id(user),
            title=payload.title or "新会话",
            created_at=now,
        )
    return {"conversation": conversation}


@router.get("/assistant/conversations/{conversation_id}")
def get_assistant_conversation(
    conversation_id: str,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    user_id = _assistant_user_id(user)
    conversation = assistant_repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")
    return {
        "conversation": conversation,
        "messages": assistant_repo.list_messages(conn, conversation_id=conversation_id),
        "state": assistant_repo.get_state(conn, conversation_id=conversation_id),
    }


@router.patch("/assistant/conversations/{conversation_id}")
def update_assistant_conversation(
    conversation_id: str,
    payload: AssistantConversationUpdate,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    user_id = _assistant_user_id(user)
    title = " ".join(payload.title.split())[:80]
    if not title:
        raise HTTPException(status_code=422, detail="标题不能为空")
    conversation = assistant_repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")
    with transaction(conn):
        assistant_repo.update_title(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
            title=title,
            updated_at=beijing_timestamp(),
        )
        updated = assistant_repo.get_conversation(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
        )
    return {"conversation": updated}


@router.delete("/assistant/conversations/{conversation_id}")
def delete_assistant_conversation(
    conversation_id: str,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    with transaction(conn):
        deleted = assistant_repo.soft_delete_conversation(
            conn,
            conversation_id=conversation_id,
            user_id=_assistant_user_id(user),
            deleted_at=beijing_timestamp(),
        )
    if not deleted:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")
    return {"ok": True}


@router.post("/assistant/conversations/{conversation_id}/messages")
def send_assistant_conversation_message(
    conversation_id: str,
    payload: AssistantConversationMessageCreate,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> dict:
    user_id = _assistant_user_id(user)
    message_text = payload.message.strip()
    if not message_text:
        raise HTTPException(status_code=422, detail="消息不能为空")

    conversation = assistant_repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")

    history = assistant_repo.recent_messages(
        conn,
        conversation_id=conversation_id,
        limit=max(settings.assistant_history_limit, 0),
    )
    state = assistant_repo.get_state(conn, conversation_id=conversation_id)
    now = beijing_timestamp()
    with transaction(conn):
        user_message = assistant_repo.add_message(
            conn,
            conversation_id=conversation_id,
            role="user",
            content=message_text,
            created_at=now,
        )
        if not conversation["message_count"]:
            assistant_repo.update_title(
                conn,
                conversation_id=conversation_id,
                user_id=user_id,
                title=_title_from_message(message_text),
                updated_at=now,
            )

    status_code, agent_payload = _request_agent_payload(
        "POST",
        "/api/v1/cicd-assistant",
        body={
            "message": message_text,
            "conversation_id": conversation_id,
            "history": _agent_history(history),
            "context": _assistant_context(state),
            "user_id": user_id,
        },
    )
    assistant = _assistant_result(
        conversation_id=conversation_id,
        status_code=status_code,
        payload=agent_payload,
    )

    with transaction(conn):
        assistant_message = assistant_repo.add_message(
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
        updated_conversation = assistant_repo.get_conversation(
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


@router.post("/assistant/conversations/{conversation_id}/messages/stream")
async def stream_assistant_conversation_message(
    conversation_id: str,
    payload: AssistantConversationMessageCreate,
    request: Request,
    user: dict = Depends(require_assistant_access),
    conn: sqlite3.Connection = Depends(get_assistant_db),
) -> StreamingResponse:
    user_id = _assistant_user_id(user)
    message_text = payload.message.strip()
    if not message_text:
        raise HTTPException(status_code=422, detail="消息不能为空")

    conversation = assistant_repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")

    history = assistant_repo.recent_messages(
        conn,
        conversation_id=conversation_id,
        limit=max(settings.assistant_history_limit, 0),
    )
    state = assistant_repo.get_state(conn, conversation_id=conversation_id)
    now = beijing_timestamp()
    with transaction(conn):
        user_message = assistant_repo.add_message(
            conn,
            conversation_id=conversation_id,
            role="user",
            content=message_text,
            created_at=now,
        )
        if not conversation["message_count"]:
            assistant_repo.update_title(
                conn,
                conversation_id=conversation_id,
                user_id=user_id,
                title=_title_from_message(message_text),
                updated_at=now,
            )
        started_conversation = assistant_repo.get_conversation(
            conn,
            conversation_id=conversation_id,
            user_id=user_id,
        )

    agent_body = {
        "message": message_text,
        "conversation_id": conversation_id,
        "history": _agent_history(history),
        "context": _assistant_context(state),
        "user_id": user_id,
    }

    return StreamingResponse(
        _stream_agent_events_to_browser(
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
        ),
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
    user_id = _assistant_user_id(user)
    conversation = assistant_repo.get_conversation(
        conn,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")

    target_message = assistant_repo.get_message(
        conn,
        conversation_id=conversation_id,
        message_id=message_id,
    )
    if not target_message or target_message["role"] != "assistant":
        raise HTTPException(status_code=404, detail="助手消息不存在")

    source_user_message = assistant_repo.previous_user_message(
        conn,
        conversation_id=conversation_id,
        before_sequence=int(target_message["sequence"]),
    )
    if not source_user_message:
        raise HTTPException(status_code=422, detail="找不到可重新生成的用户消息")

    history = assistant_repo.recent_messages_before_sequence(
        conn,
        conversation_id=conversation_id,
        before_sequence=int(source_user_message["sequence"]),
        limit=max(settings.assistant_history_limit, 0),
    )
    state = assistant_repo.get_state(conn, conversation_id=conversation_id)
    agent_body = {
        "message": source_user_message["content"],
        "conversation_id": conversation_id,
        "history": _agent_history(history),
        "context": _assistant_context(state),
        "user_id": user_id,
    }

    return StreamingResponse(
        _stream_agent_events_to_browser(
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
        ),
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/cicd-assistant")
async def cicd_assistant(
    request: Request,
    user: dict = Depends(require_assistant_access),
) -> JSONResponse:
    body = await request.json()
    body["user_id"] = user.get("username") or user.get("display_name") or "frontend"
    return _request_agent("POST", "/api/v1/cicd-assistant", body=body)
