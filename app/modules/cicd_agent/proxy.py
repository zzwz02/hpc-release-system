"""Shared HTTP and NDJSON streaming proxy helpers for the CICD Agent backend."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi.responses import JSONResponse

from app.core import runtime_config
from app.integrations import cicd_agent_client


def actor_user_id(user: dict[str, Any]) -> str:
    return str(user.get("username") or user.get("display_name") or "frontend")


def agent_timeout_seconds() -> int:
    return cicd_agent_client._agent_timeout_seconds()


def agent_url(path: str, query: str = "") -> str:
    return cicd_agent_client._agent_url(path, query)


def decode_json(body: bytes) -> Any:
    return cicd_agent_client._decode_json(body)


def request_agent_payload(
    method: str,
    path: str,
    *,
    query: str = "",
    body: Any = None,
    actor: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    kwargs: dict[str, Any] = {"query": query}
    if body is not None:
        kwargs["body"] = body
    if actor is not None:
        kwargs["actor"] = actor
    return cicd_agent_client._request_agent_payload(
        method,
        path,
        **kwargs,
    )


def request_agent(
    method: str,
    path: str,
    *,
    query: str = "",
    body: Any = None,
    actor: dict[str, Any] | None = None,
) -> JSONResponse:
    kwargs: dict[str, Any] = {"actor": actor} if actor is not None else {}
    status_code, payload = request_agent_payload(
        method,
        path,
        query=query,
        body=body,
        **kwargs,
    )
    if status_code >= 400 and isinstance(payload, dict) and isinstance(payload.get("detail"), str):
        payload = {**payload, "error": payload["detail"]}
    return JSONResponse(status_code=status_code, content=payload)


def encode_ndjson(event: dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"


def agent_stream_timeout_error() -> str:
    return f"CICD Agent 请求超时（超过 {agent_timeout_seconds()} 秒）"


def agent_request_error(exc: httpx.RequestError) -> str:
    detail = str(exc).strip() or exc.__class__.__name__
    return f"CICD Agent 不可用：{detail}"


async def request_agent_stream_events(
    path: str,
    *,
    body: Any,
) -> AsyncIterator[dict[str, Any]]:
    try:
        url, timeout_seconds = agent_url(path), agent_timeout_seconds()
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
                    payload = decode_json(await response.aread())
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
            "error": agent_stream_timeout_error(),
            "agent_status_code": 504,
        }
    except httpx.RequestError as exc:
        yield {
            "type": "error",
            "error": agent_request_error(exc),
            "agent_status_code": 502,
        }
