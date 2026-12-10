"""Pure domain models, slot merging, rolling summary, and stream metadata helpers."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

ASSISTANT_SLOT_KEYS = frozenset(
    {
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
)


class AssistantConversationCreate(BaseModel):
    title: str | None = None


class AssistantConversationUpdate(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)


class AssistantConversationMessageCreate(BaseModel):
    message: str = Field(..., min_length=1)


def interrupted_answer(answer: str) -> str:
    text = answer.strip()
    if text:
        return f"{text}\n\n（已停止生成）"
    return "已停止生成，未产生可展示内容。"


def title_from_message(message: str) -> str:
    title = " ".join(message.strip().split())
    if not title:
        return "新会话"
    return title[:36]


def agent_history(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    for message in messages:
        role = message.get("role")
        content = str(message.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            history.append({"role": str(role), "content": content})
    return history


def agent_error_message(status_code: int, payload: Any) -> str | None:
    if isinstance(payload, dict):
        raw_error = payload.get("error")
        if raw_error:
            return str(raw_error)
        if payload.get("ok") is False:
            return f"CICD Agent HTTP {status_code}"
    if status_code >= 400:
        return f"CICD Agent HTTP {status_code}"
    return None


def clean_timings(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    timings: dict[str, int] = {}
    for key, item in value.items():
        try:
            timings[str(key)] = int(item)
        except (TypeError, ValueError):
            continue
    return timings


def bool_or_none(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def merge_stream_metadata(current: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    for key in ("conversation_id", "provider", "model", "route"):
        value = str(event.get(key) or "").strip()
        if value:
            merged[key] = value
    for key in ("tools", "available_tools"):
        items = event.get(key)
        if isinstance(items, list):
            merged[key] = items
    if "tool_error" in event:
        merged["tool_error"] = event.get("tool_error") or None
    timings = clean_timings(event.get("timings"))
    if timings:
        merged["timings"] = {**clean_timings(merged.get("timings")), **timings}
    for key in ("publish_skill_included", "publish_tool_enabled", "query_tools_enabled"):
        flag = bool_or_none(event.get(key))
        if flag is not None:
            merged[key] = flag
    state_delta = event.get("state_delta")
    if isinstance(state_delta, dict):
        merged["state_delta"] = state_delta
    return merged


def assistant_result(
    *,
    conversation_id: str,
    status_code: int,
    payload: Any,
) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    agent_error = agent_error_message(status_code, data)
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
        "timings": clean_timings(data.get("timings")),
        "publish_skill_included": bool_or_none(data.get("publish_skill_included")),
        "publish_tool_enabled": bool_or_none(data.get("publish_tool_enabled")),
        "query_tools_enabled": bool_or_none(data.get("query_tools_enabled")),
        "tool_error": data.get("tool_error") or None,
        "agent_error": agent_error,
        "agent_status_code": status_code,
        "state_delta": (
            data.get("state_delta") if isinstance(data.get("state_delta"), dict) else {}
        ),
    }


def assistant_context(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "rolling_summary": state.get("rolling_summary") or "",
        "slots": state.get("slots") if isinstance(state.get("slots"), dict) else {},
    }


def clean_state_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text[:500] if text else None
    if isinstance(value, list):
        result: list[Any] = []
        for item in value:
            clean = clean_state_value(item)
            if clean is not None and clean not in result:
                result.append(clean)
        return result or None
    if isinstance(value, dict):
        mapped = {
            str(key): clean
            for key, item in value.items()
            if (clean := clean_state_value(item)) is not None
        }
        return mapped or None
    if isinstance(value, bool | int | float):
        return value
    return str(value).strip()[:500] or None


def merge_slots(current: dict[str, Any], state_delta: Any) -> dict[str, Any]:
    merged = dict(current)
    if not isinstance(state_delta, dict):
        return merged
    for key, value in state_delta.items():
        if key not in ASSISTANT_SLOT_KEYS:
            continue
        clean = clean_state_value(value)
        if clean is not None:
            merged[key] = clean
    return merged


def summary_line(message: dict[str, Any]) -> str:
    role = "用户" if message.get("role") == "user" else "助手"
    content = " ".join(str(message.get("content") or "").split())
    if len(content) > 320:
        content = f"{content[:320]}..."
    return f"- {role}: {content}"


def append_rolling_summary(
    existing: str,
    *,
    messages: list[dict[str, Any]],
    through_sequence: int,
    max_chars: int,
) -> str:
    if not messages:
        return existing
    lines = [summary_line(message) for message in messages]
    section = f"[截至第 {through_sequence} 条消息]\n" + "\n".join(lines)
    combined = f"{existing.rstrip()}\n\n{section}".strip() if existing else section
    bounded_max = max(max_chars, 500)
    if len(combined) <= bounded_max:
        return combined
    return "（前序摘要已截断）\n" + combined[-bounded_max:]
