"""Global exception types, RequestIdMiddleware, and FastAPI exception handlers."""

from __future__ import annotations

import logging
import re
import uuid
from contextvars import ContextVar
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.runtime_config import ConfigError

logger = logging.getLogger(__name__)

_REQUEST_ID_CTX: ContextVar[str] = ContextVar("request_id", default="")
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def current_request_id() -> str:
    return _REQUEST_ID_CTX.get()


def _sanitize_request_id(raw: str | None) -> str:
    candidate = (raw or "").strip()
    if candidate and _SAFE_REQUEST_ID_RE.fullmatch(candidate):
        return candidate
    return uuid.uuid4().hex


class RequestIdMiddleware:
    """Pure ASGI middleware that binds X-Request-Id for requests and streaming responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = scope.get("headers") or []
        incoming_id: str | None = None
        for key, value in headers:
            if key.lower() == b"x-request-id":
                incoming_id = value.decode("latin-1", errors="ignore")
                break
        request_id = _sanitize_request_id(incoming_id)
        scope.setdefault("state", {})["request_id"] = request_id
        token = _REQUEST_ID_CTX.set(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                raw_headers = [(k, v) for k, v in raw_headers if k.lower() != b"x-request-id"]
                raw_headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            _REQUEST_ID_CTX.reset(token)


class AppError(Exception):
    """Base application error mapped deterministically to an HTTP status + error code."""

    default_status_code: int = 400
    default_code: str = "app_error"

    def __init__(
        self,
        status_code: int | None = None,
        message: str = "",
        *,
        code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = self.default_status_code if status_code is None else status_code
        self.message = message
        self.code = code or self.default_code
        self.details = details


class DomainValidationError(AppError):
    default_status_code = 400
    default_code = "validation_error"

    def __init__(
        self, message: str = "请求参数无效", *, code: str | None = None, details: Any = None
    ) -> None:
        super().__init__(400, message, code=code, details=details)


class AuthnError(AppError):
    default_status_code = 401
    default_code = "unauthorized"

    def __init__(
        self, message: str = "Login required", *, code: str | None = None, details: Any = None
    ) -> None:
        super().__init__(401, message, code=code, details=details)


class AuthzError(AppError):
    default_status_code = 403
    default_code = "forbidden"

    def __init__(
        self, message: str = "Forbidden", *, code: str | None = None, details: Any = None
    ) -> None:
        super().__init__(403, message, code=code, details=details)


class ApiError(AppError):
    """Compatibility alias raised with an explicit HTTP status and user-facing message."""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(status_code, message, code=code or f"http_{status_code}", details=details)


class NotFoundError(ApiError):
    default_status_code = 404
    default_code = "not_found"

    def __init__(
        self, message: str = "Not found", *, code: str | None = None, details: Any = None
    ) -> None:
        super().__init__(404, message, code=code or self.default_code, details=details)


class ConflictError(AppError):
    default_status_code = 409
    default_code = "conflict"

    def __init__(
        self, message: str = "Conflict", *, code: str | None = None, details: Any = None
    ) -> None:
        super().__init__(409, message, code=code, details=details)


class UpstreamError(AppError):
    default_status_code = 502
    default_code = "upstream_error"

    def __init__(
        self, message: str = "Upstream error", *, code: str | None = None, details: Any = None
    ) -> None:
        super().__init__(502, message, code=code, details=details)


class GerritNetworkError(UpstreamError, RuntimeError):
    """Raised when a Gerrit network operation fails (unreachable / timeout)."""

    default_code = "gerrit_network_error"

    def __init__(self, message: str = "Gerrit 网络不可达", *, code: str | None = None) -> None:
        UpstreamError.__init__(self, message, code=code or self.default_code)


def _request_id(request: Request) -> str:
    state_id = getattr(getattr(request, "state", None), "request_id", "")
    return str(state_id or current_request_id() or "")


def _error_payload(
    request: Request,
    *,
    error: str,
    code: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "error": error,
        "code": code,
        "request_id": _request_id(request),
    }
    if extra:
        payload.update(extra)
    return payload


def _error_response(
    request: Request,
    *,
    status_code: int,
    error: str,
    code: str,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    req_id = _request_id(request)
    merged_headers = dict(headers) if headers else {}
    if req_id:
        merged_headers.setdefault("X-Request-Id", req_id)
    return JSONResponse(
        status_code=status_code,
        headers=merged_headers or None,
        content=_error_payload(request, error=error, code=code, extra=extra),
    )


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return _error_response(request, status_code=exc.status_code, error=str(exc), code=exc.code)


async def gerrit_network_error_handler(request: Request, exc: GerritNetworkError) -> JSONResponse:
    return _error_response(request, status_code=502, error=str(exc), code=exc.code)


async def permission_error_handler(request: Request, exc: PermissionError) -> JSONResponse:
    return _error_response(request, status_code=401, error=str(exc), code="unauthorized")


async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    return _error_response(request, status_code=400, error=str(exc), code="validation_error")


async def config_error_handler(request: Request, exc: ConfigError) -> JSONResponse:
    return _error_response(request, status_code=400, error=str(exc), code="config_error")


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    detail = jsonable_encoder(exc.detail)
    message = exc.detail if isinstance(exc.detail, str) else "请求失败"
    return _error_response(
        request,
        status_code=exc.status_code,
        error=message,
        code=f"http_{exc.status_code}",
        headers=getattr(exc, "headers", None),
        extra={"detail": detail},
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    errors = jsonable_encoder(exc.errors())
    first_msg = ""
    if errors and isinstance(errors[0], dict):
        first_msg = str(errors[0].get("msg") or "").strip()
    return _error_response(
        request,
        status_code=422,
        error=first_msg or "请求参数校验失败",
        code="validation_error",
        extra={"detail": errors},
    )


async def generic_error_handler(request: Request, exc: Exception) -> JSONResponse:
    req_id = _request_id(request)
    logger.exception(
        "Unhandled exception request_id=%s method=%s path=%s",
        req_id,
        request.method,
        request.url.path,
    )
    return _error_response(
        request,
        status_code=500,
        error="内部服务器错误",
        code="internal_error",
    )


def register_error_handlers(app: FastAPI) -> None:
    """Register all exception handlers on the FastAPI app instance."""
    # Register GerritNetworkError and AppError before general exception handlers.
    app.add_exception_handler(GerritNetworkError, cast(Any, gerrit_network_error_handler))
    app.add_exception_handler(AppError, cast(Any, app_error_handler))
    app.add_exception_handler(PermissionError, cast(Any, permission_error_handler))
    app.add_exception_handler(ConfigError, cast(Any, config_error_handler))
    app.add_exception_handler(ValueError, cast(Any, value_error_handler))
    app.add_exception_handler(StarletteHTTPException, cast(Any, http_exception_handler))
    app.add_exception_handler(RequestValidationError, cast(Any, validation_exception_handler))
    app.add_exception_handler(Exception, generic_error_handler)
