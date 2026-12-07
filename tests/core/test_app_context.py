"""AppContext lifecycle, RequestIdMiddleware, AppError hierarchy, and 500 logging tests."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.api.deps import get_app_context
from app.core.api.errors import (
    AuthnError,
    AuthzError,
    ConflictError,
    DomainValidationError,
    GerritNetworkError,
    NotFoundError,
    RequestIdMiddleware,
    UpstreamError,
    current_request_id,
    register_error_handlers,
)
from app.core.config import Settings
from app.core.context import AppContext, BackgroundComponent


class _FakeComponent:
    def __init__(
        self,
        name: str,
        events: list[str],
        *,
        fail_start: bool = False,
        fail_stop: bool = False,
        fail_health: bool = False,
    ) -> None:
        self.name = name
        self.events = events
        self.fail_start = fail_start
        self.fail_stop = fail_stop
        self.fail_health = fail_health

    async def start(self) -> None:
        if self.fail_start:
            raise RuntimeError(f"{self.name} start failed")
        self.events.append(f"start:{self.name}")

    async def stop(self) -> None:
        self.events.append(f"stop:{self.name}")
        if self.fail_stop:
            raise RuntimeError(f"{self.name} stop failed")

    def health(self) -> dict:
        if self.fail_health:
            raise RuntimeError(f"{self.name} health failed")
        return {"ok": True, "component": self.name}


@pytest.mark.anyio
async def test_app_context_starts_and_stops_in_reverse_order() -> None:
    events: list[str] = []
    ctx = AppContext(settings=Settings())
    ctx.register_startup_hook(lambda _c: events.append("hook_sync"))

    async def async_hook(_c: AppContext) -> None:
        events.append("hook_async")

    ctx.register_startup_hook(async_hook)
    c1 = _FakeComponent("one", events)
    c2 = _FakeComponent("two", events)
    assert isinstance(c1, BackgroundComponent)
    ctx.register_component("one", c1)
    ctx.register_component("two", c2)

    await ctx.start()
    # Second start is idempotent
    await ctx.start()
    assert events == ["hook_sync", "hook_async", "start:one", "start:two"]
    health = ctx.health()
    assert health["ok"] is True
    assert health["started"] is True
    assert set(health["components"]) == {"one", "two"}

    await ctx.stop()
    assert events == ["hook_sync", "hook_async", "start:one", "start:two", "stop:two", "stop:one"]
    assert ctx.health()["started"] is False


@pytest.mark.anyio
async def test_app_context_rolls_back_started_components_on_start_failure() -> None:
    events: list[str] = []
    ctx = AppContext(settings=Settings())
    ctx.register_component("first", _FakeComponent("first", events))
    ctx.register_component("broken", _FakeComponent("broken", events, fail_start=True))

    with pytest.raises(RuntimeError, match="broken start failed"):
        await ctx.start()

    assert events == ["start:first", "stop:first"]
    assert ctx.health()["started"] is False


@pytest.mark.anyio
async def test_app_context_stop_and_health_handle_component_errors() -> None:
    events: list[str] = []
    ctx = AppContext(settings=Settings())
    ctx.register_component("first", _FakeComponent("first", events))
    ctx.register_component(
        "bad_stop",
        _FakeComponent("bad_stop", events, fail_stop=True, fail_health=True),
    )

    await ctx.start()
    health = ctx.health()
    assert health["ok"] is False
    assert health["components"]["bad_stop"]["ok"] is False
    assert "bad_stop health failed" in health["components"]["bad_stop"]["error"]

    with pytest.raises(RuntimeError, match="bad_stop stop failed"):
        await ctx.stop()
    # First component still stopped even though bad_stop raised
    assert events == ["start:first", "start:bad_stop", "stop:bad_stop", "stop:first"]


def test_depends_get_app_context_request_id_and_error_envelopes(caplog) -> None:
    events: list[str] = []
    ctx = AppContext(settings=Settings())
    ctx.register_component("svc", _FakeComponent("svc", events))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await app.state.context.start()
        try:
            yield
        finally:
            await app.state.context.stop()

    app = FastAPI(lifespan=lifespan)
    app.state.context = ctx
    app.add_middleware(RequestIdMiddleware)
    register_error_handlers(app)

    @app.get("/probe/context")
    def probe_context(context: AppContext = Depends(get_app_context)) -> dict:
        return {"health": context.health(), "request_id": current_request_id()}

    @app.get("/probe/error/{kind}")
    def probe_error(kind: str) -> dict:
        mapping = {
            "validation": DomainValidationError("bad input"),
            "authn": AuthnError("need login"),
            "authz": AuthzError("no access"),
            "not_found": NotFoundError("missing item"),
            "conflict": ConflictError("already exists"),
            "upstream": UpstreamError("bad gateway"),
            "gerrit": GerritNetworkError("gerrit down"),
        }
        if kind == "boom":
            raise KeyError("unexpected bug")
        raise mapping[kind]

    with TestClient(app, raise_server_exceptions=False) as client:
        # Generated request ID
        ok = client.get("/probe/context")
        assert ok.status_code == 200
        gen_id = ok.headers["x-request-id"]
        assert gen_id
        assert ok.json()["request_id"] == gen_id
        assert ok.json()["health"]["started"] is True

        # Echoed safe X-Request-Id
        echo = client.get("/probe/context", headers={"X-Request-Id": "req-abc_1.2"})
        assert echo.status_code == 200
        assert echo.headers["x-request-id"] == "req-abc_1.2"
        assert echo.json()["request_id"] == "req-abc_1.2"

        # Invalid X-Request-Id is replaced
        sanitized = client.get("/probe/context", headers={"X-Request-Id": "bad id/with spaces"})
        assert sanitized.headers["x-request-id"] != "bad id/with spaces"

        expected_errors = [
            ("validation", 400, "validation_error", "bad input"),
            ("authn", 401, "unauthorized", "need login"),
            ("authz", 403, "forbidden", "no access"),
            ("not_found", 404, "not_found", "missing item"),
            ("conflict", 409, "conflict", "already exists"),
            ("upstream", 502, "upstream_error", "bad gateway"),
            ("gerrit", 502, "gerrit_network_error", "gerrit down"),
        ]
        for kind, status, code, msg in expected_errors:
            req_id = f"trace-{kind}"
            resp = client.get(f"/probe/error/{kind}", headers={"X-Request-Id": req_id})
            assert resp.status_code == status
            assert resp.headers["x-request-id"] == req_id
            assert resp.json() == {
                "ok": False,
                "error": msg,
                "code": code,
                "request_id": req_id,
            }

        with caplog.at_level(logging.ERROR, logger="app.core.api.errors"):
            boom = client.get("/probe/error/boom", headers={"X-Request-Id": "boom-500"})
        assert boom.status_code == 500
        assert boom.headers["x-request-id"] == "boom-500"
        assert boom.json() == {
            "ok": False,
            "error": "内部服务器错误",
            "code": "internal_error",
            "request_id": "boom-500",
        }
        assert any(
            "Unhandled exception request_id=boom-500" in rec.message and rec.exc_info is not None
            for rec in caplog.records
        )

    assert events == ["start:svc", "stop:svc"]
