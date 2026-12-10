from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.api.errors import register_error_handlers
from app.modules.cicd_agent import proxy as cicd_agent_proxy
from app.modules.cicd_agent.public import get_routers
from app.modules.platform.public import ALL_ROLES, require_login, roles_for_tab


@pytest.mark.parametrize("role", ALL_ROLES)
@pytest.mark.parametrize(
    "method,suffix",
    [
        ("GET", ""),
        ("POST", ""),
        ("PUT", "/1"),
        ("GET", "/1/history"),
        ("POST", "/1/preview"),
        ("POST", "/1/apply"),
        ("DELETE", "/1"),
    ],
)
def test_rule_gateway_uses_rm_session_not_browser_headers(monkeypatch, role, method, suffix):
    app = FastAPI()
    register_error_handlers(app)
    for subrouter in get_routers():
        app.include_router(subrouter)
    app.dependency_overrides[require_login] = lambda: {"username": "trusted", "role": role}
    upstream = Mock(return_value=(200, {"items": []}))
    monkeypatch.setattr(cicd_agent_proxy, "request_agent_payload", upstream)
    with TestClient(app) as client:
        response = client.request(
            method,
            "/api/cicd-agent/known-fault-rules" + suffix,
            **({"json": {"config": {}}} if method != "GET" else {}),
            headers={"X-Actor": "forged", "X-Actor-Role": "RM"},
        )
    assert response.status_code == (200 if role in roles_for_tab("jenkins-failures") else 403)
    if role not in roles_for_tab("jenkins-failures"):
        upstream.assert_not_called()
    else:
        assert upstream.call_args.kwargs["actor"] == {"username": "trusted", "role": role}
        assert upstream.call_args.args[1] == "/api/v1/known-fault-rules" + suffix


def test_deleted_filter_is_forwarded_with_trusted_identity(monkeypatch):
    app = FastAPI()
    for subrouter in get_routers():
        app.include_router(subrouter)
    app.dependency_overrides[require_login] = lambda: {"username": "alice", "role": "Owner"}
    upstream = Mock(return_value=(200, {"items": []}))
    monkeypatch.setattr(cicd_agent_proxy, "request_agent_payload", upstream)
    with TestClient(app) as client:
        response = client.get("/api/cicd-agent/known-fault-rules?include_deleted=true")
    assert response.status_code == 200
    assert upstream.call_args.kwargs["query"] == "include_deleted=true"
    assert upstream.call_args.kwargs["actor"]["username"] == "alice"
