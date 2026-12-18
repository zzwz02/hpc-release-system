"""The shared LLM entry (app/integrations/llm.py): config, streaming, JSON replies."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest import mock

import pytest

from app.core.config import settings
from app.integrations import llm


@pytest.fixture(autouse=True)
def llm_config(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    cfg = {"BASE_URL": "http://local-llm/v1", "MODEL": "m", "API_KEY": "k"}
    previous = llm._config_provider
    llm.register_config_provider(lambda: dict(cfg))
    yield cfg
    llm.register_config_provider(previous)


@pytest.fixture(autouse=True)
def conf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "release_system.conf"
    path.write_text("", encoding="utf-8")
    monkeypatch.setattr(settings, "runtime_conf_path", path)
    return path


def _openai_module(fake_openai, http_clients: list[dict] | None = None):
    """A stand-in openai module; records how each HTTP client is routed."""

    def http_client(**kwargs):
        if http_clients is not None:
            http_clients.append(kwargs)
        return kwargs

    return types.SimpleNamespace(OpenAI=fake_openai, DefaultHttpxClient=http_client)


def _chunk(content=None, reasoning=None, usage=None, choices=True):
    delta = types.SimpleNamespace(content=content, reasoning_content=reasoning)
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(delta=delta)] if choices else [],
        usage=usage,
    )


def _run(monkeypatch, create):
    class FakeOpenAI:
        def __init__(self, **kwargs):
            assert (kwargs["base_url"], kwargs["api_key"]) == ("http://local-llm/v1", "k")
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))

    stats: list[dict] = []
    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        result = llm.chat_json("s", "u", progress=stats.append)
    return result, stats


def test_counts_reasoning_and_reports_usage(monkeypatch):
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(kwargs)
        return iter(
            [
                _chunk(reasoning="think"),
                _chunk(content='{"ok"'),
                _chunk(content=": true}"),
                _chunk(
                    choices=False,
                    usage=types.SimpleNamespace(prompt_tokens=120, completion_tokens=7),
                ),
            ]
        )

    result, stats = _run(monkeypatch, create)
    assert result == '{"ok": true}'
    assert calls[0]["stream_options"] == {"include_usage": True}
    assert [(s["content_chunks"], s["reasoning_chunks"]) for s in stats] == [
        (0, 1),
        (1, 1),
        (2, 1),
        (2, 1),
    ]
    assert stats[-1]["usage"] == {"prompt_tokens": 120, "completion_tokens": 7}


def test_retries_without_stream_options_when_rejected(monkeypatch):
    calls: list[dict] = []

    class Rejected(Exception):
        status_code = 400

    def create(**kwargs):
        calls.append(kwargs)
        if "stream_options" in kwargs:
            raise Rejected("unknown field stream_options")
        return iter([_chunk(content="{}")])

    result, stats = _run(monkeypatch, create)
    assert result == "{}"
    assert len(calls) == 2 and "stream_options" not in calls[1]
    assert stats[-1]["usage"] is None


def test_config_comes_only_from_platform_provider(
    llm_config: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_MODEL", "env-model")
    assert llm.require_config() == {"BASE_URL": "http://local-llm/v1", "API_KEY": "k", "MODEL": "m"}

    llm_config["MODEL"] = ""
    with pytest.raises(llm.LLMConfigError, match=r"平台配置 → 通用大模型.*BASE_URL 和 MODEL"):
        llm.require_config()


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('{"items": []}', {"items": []}),
        ('好的：\n```json\n{"a": 1}\n```', {"a": 1}),
        ('结果如下 {"a": {"b": 2}} 以上', {"a": {"b": 2}}),
    ],
)
def test_parse_json_object_tolerates_text_around_the_object(reply: str, expected: dict) -> None:
    assert llm.parse_json_object(reply) == expected


@pytest.mark.parametrize("reply", ["没有 JSON", "[1, 2]", "{broken"])
def test_parse_json_object_rejects_anything_else(reply: str) -> None:
    with pytest.raises(llm.LLMCallError):
        llm.parse_json_object(reply)


def test_ask_json_retries_a_failed_or_unparseable_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm.time, "sleep", lambda _seconds: None)
    replies = iter([RuntimeError("timeout"), "不是 JSON", '{"ok": true}'])
    attempts: list[tuple[int, int]] = []
    retries: list[str] = []

    def call(system: str, user: str) -> str:
        assert (system, user) == ("s", "u")
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    result = llm.ask_json(
        "s",
        "u",
        attempts=3,
        call=call,
        on_attempt=lambda n, total: attempts.append((n, total)),
        on_retry=lambda exc: retries.append(str(exc)),
    )

    assert result == {"ok": True}
    assert attempts == [(1, 3), (2, 3), (3, 3)]
    assert retries[0] == "timeout" and retries[1].startswith("LLM 输出不是 JSON")


def test_ask_json_gives_up_after_the_last_attempt_and_never_retries_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(llm.time, "sleep", lambda _seconds: None)
    calls: list[int] = []

    def always_text(_system: str, _user: str) -> str:
        calls.append(1)
        return "还是文本"

    with pytest.raises(llm.LLMCallError, match="不是 JSON"):
        llm.ask_json("s", "u", attempts=2, call=always_text)
    assert len(calls) == 2

    def unconfigured(_system: str, _user: str) -> str:
        calls.append(1)
        raise llm.LLMConfigError("未配置 LLM")

    with pytest.raises(llm.LLMConfigError):
        llm.ask_json("s", "u", attempts=3, call=unconfigured)
    assert len(calls) == 3


def test_meter_adds_up_streamed_chunks_and_reported_usage() -> None:
    meter = llm.LlmMeter()
    heard: list[dict] = []

    def streaming_call(system: str, prompt: str, progress) -> str:
        progress({"content_chunks": 0, "reasoning_chunks": 2, "usage": None})
        progress({"content_chunks": 3, "reasoning_chunks": 2, "usage": None})
        progress(
            {
                "content_chunks": 5,
                "reasoning_chunks": 2,
                "usage": {"prompt_tokens": 40, "completion_tokens": 6},
            }
        )
        return "{}"

    counted = meter.wrap(streaming_call, streaming=True, listener=heard.append)
    counted("sys", "prompt")
    counted("sys", "p")

    assert meter.snapshot() == {
        "calls": 2,
        "finished": 2,
        "sent_chars": 13,
        "received": 10,
        "reasoning": 4,
        "prompt_tokens": 80,
        "completion_tokens": 12,
        "usage_calls": 2,
        "sent_tokens_est": 4,
    }
    # The listener hears running totals, not one call's own counts.
    assert [entry["received"] for entry in heard] == [0, 3, 5, 5, 8, 10]


def test_ask_json_counts_streamed_calls_on_the_given_meter(monkeypatch) -> None:
    def create(**_kwargs):
        return iter(
            [
                _chunk(reasoning="think"),
                _chunk(content='{"ok": '),
                _chunk(content="true}"),
                _chunk(
                    choices=False,
                    usage=types.SimpleNamespace(prompt_tokens=120, completion_tokens=7),
                ),
            ]
        )

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))

    meter = llm.LlmMeter()
    heard: list[dict] = []
    replies: list[bool] = []
    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        result = llm.ask_json(
            "s", "u", meter=meter, progress=heard.append, on_reply=lambda: replies.append(True)
        )

    assert result == {"ok": True}
    assert replies == [True]
    totals = meter.snapshot()
    assert (totals["calls"], totals["received"], totals["reasoning"]) == (1, 2, 1)
    assert (totals["prompt_tokens"], totals["completion_tokens"], totals["usage_calls"]) == (
        120,
        7,
        1,
    )
    assert heard[-1]["received"] == 2


def test_cancel_cuts_a_streamed_reply_that_is_still_coming() -> None:
    import threading
    import time

    reading = threading.Event()

    class EndlessStream:
        """Yields one chunk, then blocks like a socket read until closed."""

        def __init__(self) -> None:
            self.closed = threading.Event()

        def __iter__(self):
            yield _chunk(reasoning="think")
            reading.set()
            if not self.closed.wait(30):
                raise AssertionError("never cut")
            raise OSError("connection closed")

        def close(self) -> None:
            self.closed.set()

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=lambda **_: EndlessStream())
            )

        def close(self) -> None:
            pass

    token = llm.CancelToken()
    outcome: dict = {}

    def run() -> None:
        try:
            llm.chat_json("s", "u", cancel=token)
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion
            outcome["error"] = exc

    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        worker = threading.Thread(target=run)
        worker.start()
        assert reading.wait(5)
        started = time.monotonic()
        token.cancel()
        worker.join(5)

    assert time.monotonic() - started < 1
    assert isinstance(outcome["error"], llm.LLMCancelled)
    # Once cancelled, nothing new starts and ask_json does not retry.
    with pytest.raises(llm.LLMCancelled):
        llm.chat_json("s", "u", cancel=token)
    with pytest.raises(llm.LLMCancelled):
        llm.ask_json("s", "u", cancel=token, call=lambda _s, _u: "{}")


def test_cancel_token_runs_late_closers_at_once_and_forgets_released_ones() -> None:
    token = llm.CancelToken()
    closed: list[str] = []
    release = token.on_cancel(lambda: closed.append("released"))
    release()
    token.on_cancel(lambda: closed.append("kept"))
    token.cancel()
    token.on_cancel(lambda: closed.append("late"))
    assert closed == ["kept", "late"]


@pytest.mark.parametrize(
    "base_url,via_proxy",
    [
        ("https://llm-gw.kai.metax-tech.com/v1", False),
        ("http://metax-tech.com/v1", False),
        ("https://llm.METAX-INTERNAL.com./v1", False),
        ("https://api.deepseek.com", True),
        ("https://API.DEEPSEEK.COM./v1", True),
        ("https://api.deepseek.com.evil.example/v1", True),
        ("https://other.deepseek.com/v1", True),
        ("http://10.1.2.3:8000/v1", True),
        ("https://api.example.com/v1", True),
        ("https://notmetax-tech.com/v1", True),
        ("https://metax-tech.com.evil.example/v1", True),
    ],
)
def test_llm_uses_shared_proxy_except_company_domains(
    conf: Path, llm_config: dict[str, str], monkeypatch, base_url, via_proxy
) -> None:
    proxy = "http://proxy.sha-dc01.metax-tech.com:1080"
    monkeypatch.setenv("HTTPS_PROXY", "http://unrelated-proxy.invalid:8888")
    llm_config["BASE_URL"] = base_url
    conf.write_text(f"[proxy]\nURL = {proxy}\n", encoding="utf-8")
    clients: list[dict] = []

    class FakeOpenAI:
        def __init__(self, **kwargs):
            assert kwargs["http_client"] is clients[-1]
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=lambda **_: iter([_chunk(content="{}")]))
            )

    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI, clients)}):
        assert llm.chat_json("s", "u") == "{}"
    assert clients[-1]["proxy"] == (proxy if via_proxy else None)
    assert clients[-1]["trust_env"] is False


@pytest.mark.parametrize("base_url", ["https://api.example.com/v1", "https://api.deepseek.com"])
def test_llm_connects_directly_without_a_proxy_section(conf: Path, base_url: str) -> None:
    conf.write_text("", encoding="utf-8")
    assert llm.proxy_for(base_url) is None


def test_deepseek_follows_runtime_proxy_changes(conf: Path) -> None:
    conf.write_text("[proxy]\nURL =\n", encoding="utf-8")
    assert llm.proxy_for("https://api.deepseek.com") is None
    conf.write_text("[proxy]\nURL = http://business-proxy.test:1080\n", encoding="utf-8")
    assert llm.proxy_for("https://api.deepseek.com") == "http://business-proxy.test:1080"


def test_attachment_images_use_the_same_configured_model_and_meter(monkeypatch):
    calls = []

    class FakeOpenAI:
        def __init__(self, **kwargs):
            assert kwargs["base_url"] == "http://local-llm/v1"
            assert kwargs["api_key"] == "k"

            def create(**request):
                calls.append(request)
                return iter([_chunk(content='{"text":"18/18"}')])

            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))

    meter = llm.LlmMeter()
    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        result = llm.ask_json(
            "read image", "JIRA evidence", images=["data:image/jpeg;base64,AA=="], meter=meter
        )
    assert result == {"text": "18/18"}
    assert calls[0]["model"] == "m"
    assert calls[0]["messages"][1]["content"] == [
        {"type": "text", "text": "JIRA evidence"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}},
    ]
    assert meter.snapshot()["calls"] == 1


def test_wall_clock_timeout_cuts_heartbeat_stream_without_cancelling_parent(monkeypatch):
    import threading

    closed = threading.Event()
    requests = []

    class Heartbeats:
        def __iter__(self):
            while not closed.wait(0.005):
                yield _chunk(choices=False)
            raise OSError("socket closed")

        def close(self):
            closed.set()

    class FakeOpenAI:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
            assert kwargs["timeout"].connect <= 10

            def create(**request):
                requests.append(request)
                return Heartbeats()

            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))

        def close(self):
            pass

    parent = llm.CancelToken()
    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        with pytest.raises(llm.LLMTimeoutError, match="已断开连接"):
            llm.chat_json("s", "u", timeout=0.05, cancel=parent)
    assert closed.is_set() and not parent.cancelled
    assert len(requests) == 1


def test_unsupported_image_error_is_not_retried_or_mistaken_for_stream_options(monkeypatch):
    calls = []

    class Rejected(Exception):
        status_code = 400

    def create(**request):
        calls.append(request)
        raise Rejected("model does not support image input")

    class FakeOpenAI:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))

    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        with pytest.raises(llm.LLMCallError, match="HTTP 400") as error:
            llm.ask_json("s", "u", images=["data:image/png;base64,AA=="], attempts=3)
    assert error.value.status_code == 400 and len(calls) == 1


def test_connection_uses_explicit_config_without_mutating_file_config(conf: Path) -> None:
    seen: list[dict] = []

    class FakeOpenAI:
        def __init__(self, **kwargs):
            seen.append(kwargs)
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(
                    create=lambda **req: seen.append(req) or iter([_chunk(content='{"ok": true}')])
                )
            )

        def close(self):
            pass

    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        result = llm.test_connection(
            base_url="https://probe.metax-tech.com/v1",
            model="probe-model",
            api_key="probe-key",
        )
    assert result["ok"] is True
    assert result["model"] == "probe-model"
    assert result["via_proxy"] is False
    assert result["latency_ms"] >= 1
    assert seen[0]["base_url"] == "https://probe.metax-tech.com/v1"
    assert seen[0]["api_key"] == "probe-key"
    assert seen[1]["model"] == "probe-model"


def test_chat_json_uses_openai_timeout_for_sdk_v3_httpx2_compatibility() -> None:
    """openai 3.x DefaultHttpxClient uses httpx2 and rejects raw httpx.Timeout."""
    seen: list[object] = []

    class FakeOpenAiTimeout:
        def __init__(self, timeout: float, *, connect: float) -> None:
            self.timeout = timeout
            self.connect = connect

    def fake_http_client(**kwargs):
        assert isinstance(kwargs["timeout"], FakeOpenAiTimeout)
        seen.append(kwargs["timeout"])
        return kwargs

    class FakeOpenAI:
        def __init__(self, **kwargs):
            assert isinstance(kwargs["timeout"], FakeOpenAiTimeout)
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=lambda **_: iter([_chunk(content="{}")]))
            )

        def close(self) -> None:
            pass

    fake_mod = types.SimpleNamespace(
        OpenAI=FakeOpenAI,
        DefaultHttpxClient=fake_http_client,
        Timeout=FakeOpenAiTimeout,
    )
    with mock.patch.dict(sys.modules, {"openai": fake_mod}):
        assert llm.chat_json("s", "u", timeout=20) == "{}"
    assert len(seen) == 1
    assert seen[0].connect == 10  # type: ignore[attr-defined]


def test_idle_timeout_cuts_stream_without_output_even_with_heartbeats() -> None:
    import threading

    closed = threading.Event()

    class StalledWithHeartbeats:
        def __iter__(self):
            yield _chunk(reasoning="start")
            while not closed.wait(0.005):
                yield _chunk(choices=False)
            raise OSError("socket closed")

        def close(self) -> None:
            closed.set()

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=lambda **_: StalledWithHeartbeats())
            )

        def close(self) -> None:
            pass

    parent = llm.CancelToken()
    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        with pytest.raises(llm.LLMTimeoutError, match=r"连续 .* 秒无输出"):
            llm.chat_json("s", "u", timeout=2, idle_timeout=0.06, cancel=parent)
    assert closed.is_set() and not parent.cancelled


def test_active_chunks_extend_idle_timeout_under_total_timeout() -> None:
    import time

    class SlowActiveStream:
        def __iter__(self):
            for part in ["{", '"ok":', " true", "}"]:
                time.sleep(0.025)
                yield _chunk(content=part)

        def close(self) -> None:
            pass

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=lambda **_: SlowActiveStream())
            )

        def close(self) -> None:
            pass

    with mock.patch.dict(sys.modules, {"openai": _openai_module(FakeOpenAI)}):
        result = llm.ask_json("s", "u", timeout=1.0, idle_timeout=0.05, attempts=1)
    assert result == {"ok": True}


def test_llm_meter_can_be_seeded_with_prior_totals() -> None:
    meter = llm.LlmMeter(
        initial={
            "calls": 10,
            "finished": 10,
            "sent_chars": 3000,
            "received": 400,
            "reasoning": 120,
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "usage_calls": 10,
            "sent_tokens_est": 999999,
            "bogus": "ignored",
        }
    )
    wrapped = meter.wrap(lambda _s, _u: '{"ok": true}', streaming=False)
    assert wrapped("sys", "usr") == '{"ok": true}'
    snap = meter.snapshot()
    assert snap["calls"] == 11
    assert snap["finished"] == 11
    assert snap["sent_chars"] == 3006
    assert snap["sent_tokens_est"] == 1002
    assert snap["received"] == 400
    assert snap["prompt_tokens"] == 1000


def test_child_meters_isolate_reports_and_count_batch_totals() -> None:
    batch = llm.LlmMeter(initial={"calls": 1})
    first = llm.LlmMeter(parent=batch)
    second = llm.LlmMeter(parent=batch)
    first.wrap(lambda *_: "{}", streaming=False)("a", "bc")
    second.wrap(lambda *_: "{}", streaming=False)("a", "def")
    assert first.snapshot()["sent_chars"] == 3
    assert second.snapshot()["sent_chars"] == 4
    assert batch.snapshot()["sent_chars"] == 7
    assert batch.snapshot()["calls"] == 3
