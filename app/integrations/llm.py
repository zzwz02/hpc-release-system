"""LLM integration — the one way site features call the LLM.

Every feature that asks the LLM something (QA log analysis, 周报, ...)
goes through ask_json(): one OpenAI-compatible endpoint, streamed, the reply
parsed as one JSON object, a failed or unparseable reply asked again.
Callers run it from a worker thread; it blocks.

Reads settings from the registered runtime config provider (Platform Config UI
in SQLite) at call time:

  BASE_URL  OpenAI-compatible endpoint, e.g. http://10.x.x.x:8000/v1
  MODEL     model name passed in the payload
  API_KEY   bearer token (optional; sent only if set)

Calls go through the shared [proxy] URL, except to the company's own domains
(DIRECT_DOMAINS and their subdomains), which are reached directly.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from app.core import runtime_config

LLM_CONFIG_KEYS = ("BASE_URL", "API_KEY", "MODEL")
# Endpoints on these domains (or their subdomains) bypass the [proxy] URL.
DIRECT_DOMAINS = ("metax-tech.com", "metax-internal.com")
# Rough characters per token for mixed Chinese / English / table text; the
# server's own count replaces the estimate once a call reports usage.
SENT_CHARS_PER_TOKEN = 3

_config_provider: Callable[[], dict[str, str] | None] | None = None


def register_config_provider(
    provider: Callable[[], dict[str, str] | None] | None,
) -> None:
    """Register an optional runtime LLM settings provider (e.g. Platform Config DB)."""
    global _config_provider
    _config_provider = provider


class LLMConfigError(RuntimeError):
    """Endpoint not configured — surfaced to the UI as a clear setup message."""


class LLMCallError(RuntimeError):
    """Endpoint returned an error or unparseable body."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class LLMTimeoutError(LLMCallError):
    """The entire call exceeded its deadline, including streamed heartbeats."""


class LLMCancelled(RuntimeError):
    """The call was stopped on request (CancelToken); never retried."""


class CancelToken:
    """Stops LLM calls on request by cutting their connections.

    A call registers how to close its connection while it runs; cancel()
    runs every registered closer at once, from any thread, so a call blocked
    on the network fails right away instead of finishing first.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._closers: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def cancel(self) -> None:
        with self._lock:
            if self._cancelled:
                return
            self._cancelled = True
            closers, self._closers = self._closers, []
        for closer in closers:
            _quietly(closer)

    def on_cancel(self, closer: Callable[[], None]) -> Callable[[], None]:
        """Run *closer* on cancel (now, if already cancelled); returns the unregister function."""
        with self._lock:
            if not self._cancelled:
                self._closers.append(closer)

                def unregister() -> None:
                    with self._lock:
                        if closer in self._closers:
                            self._closers.remove(closer)

                return unregister
        _quietly(closer)
        return lambda: None


def _quietly(action: Callable[[], None]) -> None:
    try:
        action()
    except Exception:
        pass


def _cut_stream(stream: Any) -> None:
    """Shut the streaming reply's socket down, then close the stream.

    A plain close does not wake a thread blocked reading the socket;
    shutdown does, and it tells the server at once that nobody is listening.
    """
    response = getattr(stream, "response", None)
    network = (getattr(response, "extensions", None) or {}).get("network_stream")
    sock = network.get_extra_info("socket") if network is not None else None
    if sock is not None:
        _quietly(lambda: sock.shutdown(socket.SHUT_RDWR))
    _quietly(stream.close)


def llm_settings() -> dict[str, str]:
    if _config_provider is not None:
        provided = _config_provider()
        if provided is not None:
            return {key: str(provided.get(key, "") or "") for key in LLM_CONFIG_KEYS}
    return {key: "" for key in LLM_CONFIG_KEYS}


def require_config(override: dict[str, str] | None = None) -> dict[str, str]:
    """Return effective LLM settings, or raise LLMConfigError naming what to fill in."""
    settings = (
        {key: str(override.get(key, "") or "") for key in LLM_CONFIG_KEYS}
        if override is not None
        else llm_settings()
    )
    if settings["BASE_URL"] and settings["MODEL"]:
        return settings
    raise LLMConfigError("未配置 LLM：请在「平台配置 → 通用大模型」填写 BASE_URL 和 MODEL")


def proxy_for(base_url: str) -> str | None:
    """The proxy to reach *base_url* through: none for DIRECT_DOMAINS, else [proxy] URL."""
    host = (urlsplit(base_url).hostname or "").rstrip(".").lower()
    if any(host == domain or host.endswith("." + domain) for domain in DIRECT_DOMAINS):
        return None
    return runtime_config.proxy_url()


def _stream_delta_text(chunk, field: str) -> str:
    try:
        choice = chunk.choices[0]
    except (AttributeError, IndexError, TypeError):
        return ""
    delta = getattr(choice, "delta", None)
    if isinstance(delta, dict):
        value = delta.get(field)
    else:
        value = getattr(delta, field, None)
    return value if isinstance(value, str) else ""


def _stream_usage(chunk) -> dict[str, int] | None:
    usage = getattr(chunk, "usage", None)
    if usage is None:
        return None
    get = usage.get if isinstance(usage, dict) else lambda key: getattr(usage, key, None)
    prompt, completion = get("prompt_tokens"), get("completion_tokens")
    if not isinstance(prompt, int) or not isinstance(completion, int):
        return None
    return {"prompt_tokens": prompt, "completion_tokens": completion}


def chat_json(
    system: str,
    user: str,
    *,
    timeout: int | float = 180,
    idle_timeout: int | float | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    cancel: CancelToken | None = None,
    images: list[str] | None = None,
    config: dict[str, str] | None = None,
) -> str:
    """Stream one reply in JSON mode and return its raw text (see ask_json).

    ``progress`` receives a stats dict after each chunk: ``content_chunks``,
    ``reasoning_chunks`` and, once the server reports it, ``usage``
    ({prompt_tokens, completion_tokens}).  ``timeout`` enforces the total
    wall-clock deadline; when ``idle_timeout`` is set, it also cuts the stream
    if no content, reasoning, or usage arrives within that window.  Cancelling
    *cancel* cuts the connection and raises LLMCancelled."""
    if cancel is not None and cancel.cancelled:
        raise LLMCancelled("LLM 调用已中止")
    settings = require_config(config)
    base = settings["BASE_URL"].rstrip("/")
    model = settings["MODEL"]
    key = settings["API_KEY"]
    proxy = proxy_for(base)
    try:
        import httpx
        import openai
        from openai import DefaultHttpxClient, OpenAI
    except ImportError as exc:
        raise LLMConfigError(
            "服务器未安装 OpenAI Python SDK：请运行 python -m pip install openai"
        ) from exc

    # Route explicitly like DingTalk: the [proxy] URL or direct, never environment proxies.
    # Use openai.Timeout when available so both openai 2.x (httpx) and 3.x (httpx2) accept it.
    has_idle = idle_timeout is not None and idle_timeout > 0
    read_timeout = min(idle_timeout, timeout) if has_idle and idle_timeout is not None else timeout
    timeout_cls = getattr(openai, "Timeout", httpx.Timeout)
    network_timeout = timeout_cls(read_timeout, connect=min(10, timeout))
    http_client = DefaultHttpxClient(proxy=proxy, trust_env=False, timeout=network_timeout)
    # ask_json owns retries. SDK retries would multiply each visible attempt,
    # leaving optional attachment calls blocked for many minutes.
    client = OpenAI(
        base_url=base,
        api_key=key or "not-needed",
        timeout=network_timeout,
        http_client=http_client,
        max_retries=0,
    )
    active_cancel = CancelToken()
    timed_out = threading.Event()
    idle_timed_out = threading.Event()
    releases: list[Callable[[], None]] = []
    if cancel is not None:
        releases.append(cancel.on_cancel(active_cancel.cancel))
    releases.append(active_cancel.on_cancel(lambda: client.close()))

    def expire() -> None:
        timed_out.set()
        active_cancel.cancel()

    idle_lock = threading.Lock()
    last_activity = [time.monotonic()]
    idle_timer: list[threading.Timer | None] = [None]
    closed_flag = [False]

    def on_activity() -> None:
        with idle_lock:
            last_activity[0] = time.monotonic()

    def check_idle() -> None:
        assert idle_timeout is not None
        with idle_lock:
            if closed_flag[0] or active_cancel.cancelled:
                return
            remaining = idle_timeout - (time.monotonic() - last_activity[0])
            if remaining <= 0:
                idle_timed_out.set()
                active_cancel.cancel()
                return
            nxt = threading.Timer(remaining, check_idle)
            nxt.daemon = True
            idle_timer[0] = nxt
            nxt.start()

    # A read timeout restarts with every heartbeat; enforce both the wall-clock
    # deadline and (when enabled) a meaningful-chunk idle timeout, cutting the
    # actual stream socket on expiry.
    timer = threading.Timer(timeout, expire)
    timer.daemon = True
    timer.start()
    if has_idle:
        assert idle_timeout is not None
        with idle_lock:
            first = threading.Timer(idle_timeout, check_idle)
            first.daemon = True
            idle_timer[0] = first
            first.start()
    try:
        reply = _stream_reply(
            client,
            model,
            system,
            user,
            progress,
            active_cancel,
            releases,
            images,
            on_activity=on_activity if has_idle else None,
        )
        if active_cancel.cancelled:
            raise LLMCancelled("LLM 调用已中止")
        return reply
    except LLMCancelled as exc:
        if cancel is not None and cancel.cancelled:
            raise
        if idle_timed_out.is_set() and idle_timeout is not None:
            raise LLMTimeoutError(f"LLM 连续 {idle_timeout:g} 秒无输出，已断开连接") from exc
        if timed_out.is_set():
            raise LLMTimeoutError(f"LLM 调用超过 {timeout:g} 秒，已断开连接") from exc
        raise
    finally:
        timer.cancel()
        if has_idle:
            with idle_lock:
                closed_flag[0] = True
                if idle_timer[0] is not None:
                    idle_timer[0].cancel()
                    idle_timer[0] = None
        for release in releases:
            release()
        _quietly(lambda: client.close())


def test_connection(
    *,
    base_url: str,
    model: str,
    api_key: str = "",
    timeout: int = 20,
) -> dict[str, Any]:
    """Verify an OpenAI-compatible LLM endpoint using the same routing path as chat_json."""
    started = time.monotonic()
    via_proxy = proxy_for(base_url) is not None
    chat_json(
        'Reply with a compact JSON object: {"ok": true}',
        "ping",
        timeout=timeout,
        config={"BASE_URL": base_url, "MODEL": model, "API_KEY": api_key},
    )
    latency_ms = max(1, int((time.monotonic() - started) * 1000))
    return {
        "ok": True,
        "latency_ms": latency_ms,
        "model": model,
        "via_proxy": via_proxy,
    }


def _stream_reply(
    client: Any,
    model: str,
    system: str,
    user: str,
    progress: Callable[[dict[str, Any]], None] | None,
    cancel: CancelToken | None,
    releases: list[Callable[[], None]],
    images: list[str] | None = None,
    on_activity: Callable[[], None] | None = None,
) -> str:
    def stopped(exc: Exception) -> bool:
        return cancel is not None and cancel.cancelled

    request = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": (
                    [{"type": "text", "text": user}]
                    + [{"type": "image_url", "image_url": {"url": url}} for url in images]
                )
                if images
                else user,
            },
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "stream": True,
    }
    try:
        try:
            stream = client.chat.completions.create(
                **request, stream_options={"include_usage": True}
            )
        except Exception as exc:
            # Servers that reject stream_options answer 400/422; retry without it.
            if getattr(exc, "status_code", None) not in (400, 422) or "stream_options" not in str(
                exc
            ):
                raise
            stream = client.chat.completions.create(**request)
    except Exception as exc:
        if stopped(exc):
            raise LLMCancelled("LLM 调用已中止") from exc
        status = getattr(exc, "status_code", None)
        if status:
            raise LLMCallError(f"LLM HTTP {status}: {str(exc)[:400]}", status_code=status) from exc
        raise LLMCallError(f"LLM 调用失败：{str(exc)[:400]}") from exc
    if cancel is not None:
        releases.append(cancel.on_cancel(lambda: _cut_stream(stream)))

    chunks: list[str] = []
    stats: dict[str, Any] = {"content_chunks": 0, "reasoning_chunks": 0, "usage": None}
    try:
        for chunk in stream:
            usage = _stream_usage(chunk)
            if usage:
                stats["usage"] = usage
            content = _stream_delta_text(chunk, "content")
            reasoning = _stream_delta_text(chunk, "reasoning_content")
            if content:
                chunks.append(content)
                stats["content_chunks"] += 1
            if reasoning:
                stats["reasoning_chunks"] += 1
            if content or reasoning or usage:
                if on_activity is not None:
                    on_activity()
                if progress:
                    progress(dict(stats))
        content = "".join(chunks)
        if not content:
            raise ValueError("empty content")
        return content
    except Exception as exc:
        if stopped(exc):
            raise LLMCancelled("LLM 调用已中止") from exc
        if isinstance(exc, (AttributeError, IndexError, TypeError, ValueError)):
            raise LLMCallError(f"LLM 返回格式异常：{str(chunks)[:400]}") from exc
        raise LLMCallError(f"LLM 流式返回失败：{str(exc)[:400]}") from exc


class LlmMeter:
    """Running totals of one job's LLM calls, read by its progress display.

    Every feature counts the same way, so their displays read alike.  Calls
    may run on several threads at once; every update takes the lock.
    ``prompt_tokens`` / ``completion_tokens`` add up what the server reports
    when a call ends; ``received`` counts streamed chunks (about one token
    each) as they arrive, so it moves while calls are still under way.
    """

    def __init__(
        self, initial: dict[str, Any] | None = None, *, parent: LlmMeter | None = None
    ) -> None:
        # A batch can expose total progress while each saved document records its own calls.
        self._parent = parent
        self._lock = threading.Lock()
        self._values = {
            "calls": 0,
            "finished": 0,
            "sent_chars": 0,
            "received": 0,
            "reasoning": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "usage_calls": 0,
        }
        if initial:
            for key in self._values:
                val = initial.get(key)
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    self._values[key] = val

    def snapshot(self) -> dict[str, int]:
        """The totals, plus ``sent_tokens_est``: tokens sent, guessed from characters
        until the server reports them."""
        with self._lock:
            values = dict(self._values)
        values["sent_tokens_est"] = values["sent_chars"] // SENT_CHARS_PER_TOKEN
        return values

    def _add(self, **amounts: int) -> None:
        with self._lock:
            for key, amount in amounts.items():
                self._values[key] += amount
        if self._parent is not None:
            self._parent._add(**amounts)

    def wrap(
        self,
        call: Callable[..., str],
        *,
        streaming: bool,
        listener: Callable[[dict[str, int]], None] | None = None,
    ) -> Callable[[str, str], str]:
        """Count *call*; a streaming call (chat_json) also reports chunks and usage.

        *listener* receives the totals after every streamed chunk.
        """

        def counted(system: str, prompt: str) -> str:
            self._add(calls=1, sent_chars=len(system) + len(prompt))
            seen = {"content_chunks": 0, "reasoning_chunks": 0}
            usage: dict[str, int] = {}

            def on_chunk(stats: dict[str, Any]) -> None:
                # Stats are cumulative per call; add only what is new.
                self._add(
                    received=stats.get("content_chunks", 0) - seen["content_chunks"],
                    reasoning=stats.get("reasoning_chunks", 0) - seen["reasoning_chunks"],
                )
                seen.update(
                    content_chunks=stats.get("content_chunks", 0),
                    reasoning_chunks=stats.get("reasoning_chunks", 0),
                )
                if stats.get("usage"):
                    usage.update(stats["usage"])
                if listener:
                    listener(self.snapshot())

            try:
                return (
                    call(system, prompt, progress=on_chunk) if streaming else call(system, prompt)
                )
            finally:
                self._add(finished=1)
                if usage:
                    self._add(
                        prompt_tokens=usage.get("prompt_tokens", 0),
                        completion_tokens=usage.get("completion_tokens", 0),
                        usage_calls=1,
                    )

        return counted


def parse_json_object(reply: str) -> dict[str, Any]:
    """The JSON object in a reply, tolerating a code fence or text around it."""
    text = reply.strip()
    try:
        value = json.loads(text)
    except ValueError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            raise LLMCallError(f"LLM 输出不是 JSON：{text[:300]}") from None
        try:
            value = json.loads(match.group(0))
        except ValueError as exc:
            raise LLMCallError(f"LLM 输出不是有效的 JSON：{exc}") from exc
    if not isinstance(value, dict):
        raise LLMCallError(f"LLM 输出不是 JSON 对象：{text[:300]}")
    return value


def ask_json(
    system: str,
    user: str,
    *,
    attempts: int = 2,
    timeout: int | float = 180,
    idle_timeout: int | float | None = None,
    meter: LlmMeter | None = None,
    progress: Callable[[dict[str, int]], None] | None = None,
    on_attempt: Callable[[int, int], None] | None = None,
    on_reply: Callable[[], None] | None = None,
    on_retry: Callable[[Exception], None] | None = None,
    call: Callable[[str, str], str] | None = None,
    cancel: CancelToken | None = None,
    images: list[str] | None = None,
) -> dict[str, Any]:
    """Ask the LLM and return the JSON object it answers with.

    A call that fails or answers something unparseable is made again, up to
    *attempts* times in all, after a short pause; a configuration error is
    raised at once.  Every call is counted on *meter* (see LlmMeter), and
    ``progress`` receives its totals after each streamed chunk.
    ``on_attempt(n, attempts)`` runs before each call, ``on_reply()`` when a
    reply has arrived and ``on_retry(error)`` before a retry.  *call* replaces
    the endpoint (tests, offline runs) and is not streamed.  Cancelling
    *cancel* cuts the call under way and raises LLMCancelled, without retry.
    """
    meter = meter or LlmMeter()
    if call is None:

        def _invoke_chat(
            system_text: str, user_text: str, progress: Callable[[dict[str, Any]], None]
        ) -> str:
            kwargs: dict[str, Any] = {
                "timeout": timeout,
                "progress": progress,
                "cancel": cancel,
            }
            if idle_timeout is not None:
                kwargs["idle_timeout"] = idle_timeout
            if images:
                kwargs["images"] = images
            return chat_json(system_text, user_text, **kwargs)

        call = meter.wrap(
            _invoke_chat,
            streaming=True,
            listener=progress,
        )
    else:
        call = meter.wrap(call, streaming=False)
    attempts = max(1, attempts)
    for attempt in range(1, attempts + 1):
        if cancel is not None and cancel.cancelled:
            raise LLMCancelled("LLM 调用已中止")
        if on_attempt:
            on_attempt(attempt, attempts)
        try:
            reply = call(system, user)
            if on_reply:
                on_reply()
            return parse_json_object(reply)
        except (LLMConfigError, LLMCancelled):
            raise
        except Exception as exc:
            if cancel is not None and cancel.cancelled:
                raise LLMCancelled("LLM 调用已中止") from exc
            if isinstance(exc, LLMCallError) and exc.status_code in (400, 401, 403, 404, 422):
                raise
            if attempt >= attempts:
                raise
            if on_retry:
                on_retry(exc)
            time.sleep(min(attempt, 3))
    raise AssertionError("unreachable")
