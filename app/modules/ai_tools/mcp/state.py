"""Process-scoped MCP runtime state owned by AppContext (confirmations, tickets, throttling)."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from app.core.api.errors import ApiError

DOWNLOAD_TICKET_SECONDS = 30 * 60
UPLOAD_TICKET_SECONDS = 30 * 60
UPLOAD_MAX_BYTES = 50 * 1024 * 1024
SETUP_MAX_FAILURES = 5
SETUP_LOCK_SECONDS = 10 * 60


@dataclass
class McpCaller:
    token_id: int
    user: dict[str, Any]


@dataclass
class DownloadTicket:
    caller: McpCaller
    session: dict[str, Any]
    issue_key: str
    filename: str
    content_url: str
    expires: float


@dataclass
class UploadTicket:
    caller: McpCaller
    session: dict[str, Any]
    issue_key: str
    filename: str
    expires: float
    busy: bool = False


@dataclass
class McpRuntimeState:
    """Holds in-process MCP confirmation waiters, download/upload tickets, and setup throttling."""

    _setup_failures: dict[str, list[float]] = field(default_factory=dict)
    _setup_lock: threading.Lock = field(default_factory=threading.Lock)
    _tickets: dict[str, DownloadTicket] = field(default_factory=dict)
    _uploads: dict[str, UploadTicket] = field(default_factory=dict)
    _tickets_lock: threading.Lock = field(default_factory=threading.Lock)
    _pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    _pending_lock: threading.Lock = field(default_factory=threading.Lock)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        with self._pending_lock:
            for waiter in self._pending.values():
                waiter["event"].set()
            self._pending.clear()
        with self._tickets_lock:
            self._tickets.clear()
            self._uploads.clear()
        with self._setup_lock:
            self._setup_failures.clear()

    def health(self) -> dict[str, Any]:
        with self._pending_lock:
            pending_count = len(self._pending)
        with self._tickets_lock:
            downloads = len(self._tickets)
            uploads = len(self._uploads)
        return {
            "ok": True,
            "pending_confirmations": pending_count,
            "download_tickets": downloads,
            "upload_tickets": uploads,
        }

    # ------------------------------------------------------------------
    # Setup password throttle
    # ------------------------------------------------------------------

    def check_setup_throttle(self, username: str) -> None:
        now = time.monotonic()
        with self._setup_lock:
            recent = [
                t for t in self._setup_failures.get(username, []) if now - t < SETUP_LOCK_SECONDS
            ]
            self._setup_failures[username] = recent
            if len(recent) >= SETUP_MAX_FAILURES:
                wait = int(SETUP_LOCK_SECONDS - (now - recent[0])) // 60 + 1
                raise ApiError(429, f"密码错误次数过多，请 {wait} 分钟后再试")

    def record_setup_failure(self, username: str, failed: bool) -> None:
        with self._setup_lock:
            if failed:
                self._setup_failures.setdefault(username, []).append(time.monotonic())
            else:
                self._setup_failures.pop(username, None)

    def clear_setup_failures(self) -> None:
        with self._setup_lock:
            self._setup_failures.clear()

    # ------------------------------------------------------------------
    # Download & upload tickets
    # ------------------------------------------------------------------

    def issue_ticket(
        self,
        caller: McpCaller,
        session: dict[str, Any],
        *,
        issue_key: str,
        filename: str,
        content_url: str,
    ) -> str:
        ticket = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self._tickets_lock:
            for key in [k for k, v in self._tickets.items() if v.expires < now]:
                del self._tickets[key]
            self._tickets[ticket] = DownloadTicket(
                caller,
                session,
                issue_key,
                filename,
                content_url,
                now + DOWNLOAD_TICKET_SECONDS,
            )
        return ticket

    def redeem_ticket(self, ticket: str) -> DownloadTicket:
        with self._tickets_lock:
            entry = self._tickets.get(ticket)
        if not entry or entry.expires < time.monotonic():
            raise ApiError(404, "下载链接无效或已过期，请重新通过 MCP 拉取")
        return entry

    def issue_upload_ticket(
        self,
        caller: McpCaller,
        session: dict[str, Any],
        *,
        issue_key: str,
        filename: str,
    ) -> str:
        ticket = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self._tickets_lock:
            for key in [k for k, v in self._uploads.items() if v.expires < now]:
                del self._uploads[key]
            self._uploads[ticket] = UploadTicket(
                caller,
                session,
                issue_key,
                filename,
                now + UPLOAD_TICKET_SECONDS,
            )
        return ticket

    def claim_upload(self, ticket: str) -> UploadTicket:
        with self._tickets_lock:
            entry = self._uploads.get(ticket)
            if not entry or entry.expires < time.monotonic():
                raise ApiError(404, "上传链接无效、已过期或已用过，请重新通过 MCP 获取")
            if entry.busy:
                raise ApiError(409, "该链接正在上传中")
            entry.busy = True
        return entry

    def finish_upload(self, ticket: str, *, succeeded: bool) -> None:
        with self._tickets_lock:
            if succeeded:
                self._uploads.pop(ticket, None)
            elif ticket in self._uploads:
                self._uploads[ticket].busy = False

    # ------------------------------------------------------------------
    # Elicitation confirmation waiters
    # ------------------------------------------------------------------

    def register_pending(
        self,
        request_id: str,
        caller: McpCaller,
        session: dict[str, Any],
    ) -> dict[str, Any]:
        waiter: dict[str, Any] = {
            "event": threading.Event(),
            "reply": None,
            "token_id": caller.token_id,
            "session_id": session.get("session_id"),
        }
        with self._pending_lock:
            self._pending[request_id] = waiter
        return waiter

    def pop_pending(self, request_id: str) -> None:
        with self._pending_lock:
            self._pending.pop(request_id, None)

    def settle_pending(
        self,
        message: dict[str, Any],
        caller: McpCaller,
        session: dict[str, Any],
    ) -> bool:
        with self._pending_lock:
            waiter = self._pending.get(str(message.get("id")))
            if (
                not waiter
                or waiter["token_id"] != caller.token_id
                or waiter["session_id"] != session.get("session_id")
                or waiter["reply"] is not None
            ):
                return False
            waiter["reply"] = message
            waiter["event"].set()
        return True
