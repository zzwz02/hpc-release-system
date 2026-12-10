"""MCP router — Streamable HTTP /mcp plus AI助手 → MCP management endpoints."""

from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.core.api.errors import ApiError, AuthzError
from app.core.config import PROJECT_ROOT
from app.core.context import AppContext
from app.modules.ai_tools.mcp import access_service
from app.modules.ai_tools.mcp import protocol as mcp_protocol
from app.modules.ai_tools.mcp import service as mcp_service
from app.modules.ai_tools.mcp.state import McpRuntimeState
from app.modules.platform.public import (
    get_app_context,
    get_db,
    require_capability,
    require_tab_access,
)

router = APIRouter(tags=["mcp"])
require_view = require_tab_access("mcp", message="无权访问 MCP")
require_permission_manager = require_capability(
    "mcp.permissions.manage", message="无权管理 MCP 工具权限"
)
MAX_BODY_BYTES = 4 * 1024 * 1024
PAGE_PATH = "/mcp-console"
SETUP_SCRIPT = PROJECT_ROOT / "app" / "resources" / "mcp" / "setup.sh"
POWERSHELL_SETUP_SCRIPT = SETUP_SCRIPT.with_suffix(".ps1")
HARNESSES_FILE = PROJECT_ROOT / "shared" / "mcp_harnesses.json"
_SAFE_BASE_URL = re.compile(r"^https?://[A-Za-z0-9.\-]+(:\d+)?(/[A-Za-z0-9._\-/]*)?$")


def _mcp_state(request: Request) -> McpRuntimeState | None:
    ctx = getattr(request.app.state, "context", None)
    return ctx.mcp_state if ctx is not None else None


def _rpc_error(status: int, message: str, code: int = -32001) -> JSONResponse:
    headers = {"WWW-Authenticate": 'Bearer realm="release-system-mcp"'} if status == 401 else None
    return JSONResponse(
        status_code=status,
        headers=headers,
        content={"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}},
    )


@router.post("/mcp")
async def mcp_post(request: Request) -> Response:
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _rpc_error(413, "Request too large", -32600)
    try:
        payload = json.loads(body or b"null")
    except ValueError:
        return _rpc_error(400, "Parse error", mcp_protocol.PARSE_ERROR)
    session_id = request.headers.get("mcp-session-id", "")
    base_url = _request_base(request)
    mcp_state = _mcp_state(request)

    def handle(conn: Any, caller: Any) -> tuple[Any, str]:
        return mcp_protocol.handle_payload(
            conn, caller, session_id, base_url, payload, mcp_state=mcp_state
        )

    try:
        reply, new_session = await run_in_threadpool(
            mcp_service.run_authenticated_action,
            request.headers.get("authorization", ""),
            handle,
        )
    except PermissionError as exc:
        return _rpc_error(401, str(exc))
    except AuthzError as exc:
        return _rpc_error(403, str(exc))
    headers = {"Mcp-Session-Id": new_session} if new_session else {}
    if reply is None:
        return Response(status_code=202, headers=headers)
    if isinstance(reply, mcp_protocol._Stream):
        return StreamingResponse(
            reply.events(),
            media_type="text/event-stream",
            headers={
                **headers,
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )
    return JSONResponse(reply, headers=headers)


@router.get("/mcp")
def mcp_get(request: Request) -> Response:
    """No server-initiated stream (MCP clients get 405); a browser goes to the page."""
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse(PAGE_PATH, status_code=307)
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("/mcp")
async def mcp_delete(request: Request) -> Response:
    session_id = request.headers.get("mcp-session-id", "")

    def end(conn: Any, caller: Any) -> None:
        if session_id:
            mcp_service.end_session(conn, caller, session_id)

    try:
        await run_in_threadpool(
            mcp_service.run_authenticated_action,
            request.headers.get("authorization", ""),
            end,
        )
    except PermissionError as exc:
        return _rpc_error(401, str(exc))
    except AuthzError as exc:
        return _rpc_error(403, str(exc))
    return Response(status_code=204)


@router.get("/api/mcp/downloads/{ticket}")
def mcp_download(
    ticket: str,
    ctx: AppContext = Depends(get_app_context),
) -> Response:
    filename, data = mcp_service.download_ticket_attachment(ticket, mcp_state=ctx.mcp_state)
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.api_route("/api/mcp/uploads/{ticket}", methods=["PUT", "POST"])
async def mcp_upload(ticket: str, request: Request) -> Response:
    """Receive the local file and attach it to JIRA. Plain-text replies: curl prints them."""
    limit = mcp_service.UPLOAD_MAX_BYTES
    mcp_state = _mcp_state(request)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        return PlainTextResponse(f"文件超过 {limit // (1024 * 1024)} MB\n", status_code=413)
    try:
        entry = mcp_service.claim_upload(ticket, mcp_state=mcp_state)
    except ApiError as exc:
        return PlainTextResponse(f"{exc}\n", status_code=exc.status_code)
    started = time.monotonic()
    succeeded = False
    try:
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise ValueError(f"文件超过 {limit // (1024 * 1024)} MB")
            chunks.append(chunk)
        if not size:
            raise ValueError("文件为空")
        data = b"".join(chunks)
        attachment_id, reference = await run_in_threadpool(
            mcp_service.upload_ticket_attachment,
            entry,
            data,
            started=started,
        )
        succeeded = True
    except (ApiError, ValueError, OSError, RuntimeError, Exception) as exc:
        message = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else str(exc)
        status = (
            exc.status_code
            if isinstance(exc, ApiError)
            else 403
            if type(exc).__name__ == "ToolError"
            else 413
            if "超过" in message
            else 400
            if isinstance(exc, ValueError)
            else 502
        )
        return PlainTextResponse(f"上传失败：{message}\n", status_code=status)
    finally:
        mcp_service.finish_upload(ticket, succeeded=succeeded, mcp_state=mcp_state)
    return PlainTextResponse(
        f"已上传到 {entry.issue_key}：{entry.filename}（{size} bytes，附件 ID {attachment_id}）\n"
        f"{reference}\n"
    )


def _request_base(request: Request) -> str:
    url = request.base_url
    if request.headers.get("x-forwarded-proto", "").strip().lower() == "https":
        url = url.replace(scheme="https")
    base = str(url).rstrip("/")
    if not _SAFE_BASE_URL.match(base):
        raise ApiError(400, "无法识别网站地址")
    return base


def setup_config(endpoint: str, token: str) -> dict:
    entry = {"type": "http", "url": endpoint, "headers": {"Authorization": f"Bearer {token}"}}
    return {
        "claude_json": {"mcpServers": {mcp_protocol.SERVER_NAME: entry}},
        "codex_toml": (
            f"[mcp_servers.{mcp_protocol.SERVER_NAME}]\n"
            f'url = "{endpoint}"\n'
            f'http_headers = {{ "Authorization" = "Bearer {token}" }}\n'
            "enabled = true\nstartup_timeout_sec = 30\n"
        ),
    }


def _plain_status(active: dict | None) -> str:
    if not active:
        return "none"
    return "\t".join(
        [
            "active",
            active["token_prefix"],
            active["name"],
            active["created_at"],
            active["last_used_at"] or "-",
            active.get("last_client") or "-",
        ]
    )


@router.get("/api/mcp/setup.sh")
def setup_script(request: Request) -> Response:
    return _setup_script_response(request, SETUP_SCRIPT, "text/x-shellscript")


@router.get("/api/mcp/setup.ps1")
def powershell_setup_script(request: Request) -> Response:
    return _setup_script_response(request, POWERSHELL_SETUP_SCRIPT, "text/plain")


def _setup_script_response(request: Request, path: Path, media_type: str) -> Response:
    marks = {
        "form": "",
        "none": "（不支持 JIRA 评论确认）",
        "unknown": "（谨慎使用：未核实是否支持发布前确认）",
    }
    harnesses = json.loads(HARNESSES_FILE.read_text(encoding="utf-8"))["harnesses"]
    links = "\n".join(
        f"#   - {item['name']}：{item['url']}{marks.get(item.get('confirm'), '')}"
        for item in harnesses
    )
    script = (
        path.read_text(encoding="utf-8")
        .replace("__BASE_URL__", _request_base(request))
        .replace("__HARNESS_LINKS__", links)
    )
    return Response(content=script, media_type=f"{media_type}; charset=utf-8")


@router.post("/api/mcp/account")
async def account(request: Request) -> Response:
    plain = "text/plain" in request.headers.get("accept", "")
    raw = await request.body()
    if len(raw) > 64 * 1024:
        raise ApiError(413, "请求过大")
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ApiError(400, "请求体必须是 JSON 对象")
    else:
        body = {key: values[0] for key, values in parse_qs(raw.decode("utf-8", "replace")).items()}

    mcp_state = _mcp_state(request)
    try:
        result = await run_in_threadpool(
            mcp_service.run_account_action,
            username=str(body.get("username") or ""),
            password=str(body.get("password") or ""),
            action=str(body.get("action") or "status"),
            name=str(body.get("name") or ""),
            mcp_state=mcp_state,
        )
    except (PermissionError, AuthzError, ApiError, ValueError, RuntimeError) as exc:
        status = (
            401
            if isinstance(exc, PermissionError)
            else 403
            if isinstance(exc, AuthzError)
            else exc.status_code
            if isinstance(exc, ApiError)
            else 400
        )
        if plain:
            return PlainTextResponse(str(exc), status_code=status)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=status)
    if plain:
        return PlainTextResponse((result.get("token") or _plain_status(result["active"])) + "\n")
    endpoint = f"{_request_base(request)}/mcp"
    if result.get("token"):
        result["endpoint"] = endpoint
        result["config"] = setup_config(endpoint, result["token"])
    return JSONResponse(result)


class TokenBody(BaseModel):
    name: str = ""


class PermissionsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    grants: dict[str, list[str]]
    guest_jira_write_all: dict[str, StrictBool] = Field(default_factory=dict)


@router.get("/api/mcp/permissions")
def permissions(
    _user: dict = Depends(require_permission_manager),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return access_service.permission_matrix(conn)


@router.post("/api/mcp/permissions")
def save_permissions(
    body: PermissionsBody,
    user: dict = Depends(require_permission_manager),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return access_service.save_permissions(
        conn,
        user,
        body.revision,
        body.grants,
        guest_jira_write_all=body.guest_jira_write_all,
    )


@router.get("/api/mcp/tokens")
def list_tokens(
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {
        "tokens": mcp_service.list_tokens(conn, user),
        "active": mcp_service.active_token(conn, user["username"]),
    }


@router.post("/api/mcp/tokens")
def create_token(
    body: TokenBody,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {"token": mcp_service.create_token(conn, user, body.name.strip() or "网站生成")}


@router.post("/api/mcp/tokens/{token_id}/revoke")
def revoke_token(
    token_id: int,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {"token": mcp_service.revoke_token(conn, user, token_id)}


@router.get("/api/mcp/info")
def info(
    request: Request,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return mcp_service.build_mcp_info(
        conn,
        user,
        endpoint=f"{_request_base(request)}/mcp",
        server_name=mcp_protocol.SERVER_NAME,
    )


@router.get("/api/mcp/stats")
def stats(
    days: int = 30,
    username: str = "",
    token_id: int | None = None,
    include_zhawu: bool = False,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return mcp_service.stats(
        conn,
        user,
        days=days,
        username=username,
        token_id=str(token_id or ""),
        include_zhawu=include_zhawu,
    )


@router.get("/api/mcp/logs")
def logs(
    days: int = 30,
    username: str = "",
    category: str = "",
    tool: str = "",
    status: str = "",
    kind: str = "",
    target: str = "",
    token_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
    include_zhawu: bool = False,
    user: dict = Depends(require_view),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return mcp_service.logs(
        conn,
        user,
        days=days,
        username=username,
        category=category,
        tool=tool,
        status=status,
        kind=kind,
        target=target,
        token_id=str(token_id or ""),
        limit=limit,
        offset=offset,
        include_zhawu=include_zhawu,
    )
