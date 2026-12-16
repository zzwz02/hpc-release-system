from unittest.mock import Mock
from urllib.parse import parse_qs

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.api.errors import register_error_handlers
from app.modules.cicd_agent import proxy
from app.modules.cicd_agent.platform_config.router import router
from app.modules.platform.public import ALL_ROLES, require_login


def make_app(role):
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[require_login] = lambda: {"username": "trusted", "role": role}
    return app


@pytest.mark.parametrize("role", ALL_ROLES)
@pytest.mark.parametrize("method,path", [
    ("GET", "/status"), ("GET", "/notifications"),
    ("GET", "/build-interceptions"), ("GET", "/build-retention"), ("POST", "/build-retention"),
    ("GET", "/notifications/daily_email/1"), ("POST", "/notifications/daily_email/1/retry"),
])
def test_operations_require_rm_and_forward_session_identity(monkeypatch, role, method, path):
    upstream = Mock(return_value=(200, {"components": [], "items": []}))
    monkeypatch.setattr(proxy, "request_agent_payload", upstream)
    with TestClient(make_app(role)) as client:
        response = client.request(method, "/api/cicd-agent/operations" + path,
            **({"json": {"expected_version": "a" * 64, "reason": "邮箱已修复"}} if method == "POST" else {}),
            headers={"X-Actor": "untrusted", "X-Actor-Role": "RM"})
    assert response.status_code == (200 if role == "RM" else 403)
    if role != "RM":
        upstream.assert_not_called()
    else:
        assert upstream.call_args.kwargs["actor"] == {"username": "trusted", "role": "RM"}
        assert response.headers["cache-control"] == "no-store"


def test_filters_are_forwarded_and_backend_outage_remains_unknown(monkeypatch):
    upstream = Mock(return_value=(200, {"items": [], "total": 0}))
    monkeypatch.setattr(proxy, "request_agent_payload", upstream)
    with TestClient(make_app("RM")) as client:
        response = client.get("/api/cicd-agent/operations/notifications?kind=weekly&date_from=2026-12-01&status=attention&page=2")
        assert response.status_code == 200
        assert parse_qs(upstream.call_args.kwargs["query"]) == {
            "kind": ["weekly"], "date_from": ["2026-12-01"], "status": ["attention"], "page": ["2"], "page_size": ["20"]}
        upstream.return_value = (502, {"detail": "sensitive upstream response"})
        response = client.get("/api/cicd-agent/operations/status")
        assert response.status_code == 200
        cards = {c["key"]: c for c in response.json()["components"]}
        assert cards["workbench"]["state"] == "online"
        assert cards["backend"]["state"] == "unknown"
        assert "sensitive" not in response.text
