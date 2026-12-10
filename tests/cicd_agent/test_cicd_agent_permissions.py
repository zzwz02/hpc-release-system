from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core.api.errors import register_error_handlers
from app.modules.cicd_agent import proxy as cicd_agent_proxy
from app.modules.cicd_agent.deps import get_assistant_db
from app.modules.cicd_agent.public import get_routers
from app.modules.platform.public import ALL_ROLES, require_login, roles_for_tab


def _client_for_role(monkeypatch: pytest.MonkeyPatch, role: str, responder=None) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    for subrouter in get_routers():
        app.include_router(subrouter)
    app.dependency_overrides[require_login] = lambda: {
        "username": role.lower(),
        "display_name": role,
        "role": role,
    }
    monkeypatch.setattr(
        cicd_agent_proxy,
        "request_agent",
        responder or (lambda *_args, **_kwargs: JSONResponse({"ok": True})),
    )
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("role", ALL_ROLES)
def test_dingtalk_binding_uses_session_identity_only(monkeypatch, role):
    captured = []

    def responder(*args, **kwargs):
        captured.append(kwargs)
        return JSONResponse({"bound": False})

    allowed = role in roles_for_tab("jenkins-failures")
    with _client_for_role(monkeypatch, role, responder) as client:
        path = "/api/cicd-agent/failure-notifications/dingtalk"
        assert client.get(path + "?actor_user=other").status_code == (200 if allowed else 403)
        assert client.post(path + "/code", json={}).status_code == (200 if allowed else 403)
        response = client.post(path, json={"action": "unbind"})
        assert response.status_code == (200 if allowed else 403)
        if allowed:
            assert response.headers["cache-control"] == "no-store"
            assert captured == [
                {"query": f"actor_user={role.lower()}"},
                {"body": {"actor_user": role.lower()}},
                {"body": {"actor_user": role.lower(), "action": "unbind"}},
            ]
            assert client.post(path + "/code", json={"actor_user": "other"}).status_code == 422
            assert (
                client.post(path, json={"action": "enable", "user_id": "other"}).status_code == 422
            )


@pytest.mark.parametrize("role", ALL_ROLES)
def test_notification_preference_uses_logged_in_identity_and_page_permission(monkeypatch, role):
    captured = []

    def responder(*args, **kwargs):
        captured.append((args, kwargs))
        return JSONResponse({"enabled": True})

    allowed = role in roles_for_tab("jenkins-failures")
    with _client_for_role(monkeypatch, role, responder) as client:
        path = "/api/cicd-agent/failure-notifications/preferences"
        response = client.get(path + "?actor_user=someone_else")
        assert response.status_code == (200 if allowed else 403)
        response = client.post(path, json={"enabled": True})
        assert response.status_code == (200 if allowed else 403)
        if allowed:
            assert response.headers["cache-control"] == "no-store"
            assert captured == [
                (
                    ("GET", "/api/v1/failure-notifications/preferences"),
                    {"query": f"actor_user={role.lower()}"},
                ),
                (
                    ("POST", "/api/v1/failure-notifications/preferences"),
                    {"body": {"actor_user": role.lower(), "enabled": True}},
                ),
            ]
            assert (
                client.post(path, json={"enabled": True, "actor_user": "someone_else"}).status_code
                == 422
            )
            assert client.post(path, json={"enabled": "false"}).status_code == 422
            assert len(captured) == 2


@pytest.mark.parametrize("role", ALL_ROLES)
def test_repro_reuses_page_permission_and_trusted_actor(monkeypatch, role):
    captured = {}

    def responder(*args, **kwargs):
        captured.update(kwargs)
        return JSONResponse({"id": "test"})

    allowed = role in roles_for_tab("jenkins-failures")
    with _client_for_role(monkeypatch, role, responder) as client:
        assert client.get("/api/cicd-agent/failures/1/repro-tasks").status_code == (
            200 if allowed else 403
        )
        response = client.post(
            "/api/cicd-agent/failures/1/repro-tasks",
            json={"reason": "复现依赖错误", "actor_user": "fake", "actor_role": "RM"},
        )
        assert response.status_code == (200 if allowed else 403)
    if allowed:
        assert captured["body"] == {
            "reason": "复现依赖错误",
            "actor_user": role.lower(),
            "actor_role": role,
        }


@pytest.mark.parametrize("role", ALL_ROLES)
def test_repro_logs_reuse_page_permission_including_download(monkeypatch, role):
    allowed = role in roles_for_tab("jenkins-failures")
    with _client_for_role(monkeypatch, role) as client:
        monkeypatch.setattr(
            cicd_agent_proxy,
            "request_agent_payload",
            lambda *_args, **_kwargs: (200, {"content": "redacted log"}),
        )
        prefix = f"/api/cicd-agent/repro-tasks/{'a' * 32}/logs"
        for suffix in ("", "/build-0-1.log", "/build-0-1.log/download"):
            response = client.get(prefix + suffix)
            assert response.status_code == (200 if allowed else 403)
            if allowed:
                assert response.headers["cache-control"] == "no-store"
        if allowed:
            assert "attachment" in response.headers["content-disposition"]
            assert response.text == "redacted log"


@pytest.mark.parametrize("role", ALL_ROLES)
def test_jenkins_failure_api_role_gate(
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    paths = [
        "/api/cicd-agent/failures",
        "/api/cicd-agent/failures/summary",
        "/api/cicd-agent/failures/filter-options",
        "/api/cicd-agent/failures/1",
    ]
    expected_status = 200 if role in roles_for_tab("jenkins-failures") else 403
    with _client_for_role(monkeypatch, role) as client:
        for path in paths:
            assert client.get(path).status_code == expected_status


@pytest.mark.parametrize("suffix", ["", "/summary", "/filter-options"])
def test_repro_filter_passes_through_gateway_without_changing_query(monkeypatch, suffix):
    captured = {}

    def responder(*args, **kwargs):
        captured.update(kwargs)
        return JSONResponse({"pending_repro_update_count": 2})

    query = "has_repro=true&code_owner=owner&date_from=2026-11-10&date_to=2026-11-16"
    with _client_for_role(monkeypatch, "RM", responder) as client:
        response = client.get(f"/api/cicd-agent/failures{suffix}?{query}")
    assert response.status_code == 200
    assert captured["query"] == query
    assert captured["actor"]["username"] == "rm"
    assert response.json()["pending_repro_update_count"] == 2


@pytest.mark.parametrize("role", ALL_ROLES)
def test_jenkins_failure_feedback_role_gate_and_actor_injection(
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    captured: dict[str, object] = {}

    def fake_request_agent(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return JSONResponse({"record": {"id": 1}})

    expected_status = 200 if role in roles_for_tab("jenkins-failures") else 403
    with _client_for_role(monkeypatch, role, responder=fake_request_agent) as client:
        response = client.post(
            "/api/cicd-agent/failures/1/responsibility-feedback",
            json={
                "feedback_type": "owner_wrong",
                "reason": "不是我的责任",
                "suggested_owner_account": "owner02",
                "suggested_owner_role": "Code Owner",
                "actor_user": "spoofed",
                "actor_role": "Admin",
            },
        )

    assert response.status_code == expected_status
    if expected_status == 200:
        assert captured["args"] == (
            "POST",
            "/api/v1/failures/1/responsibility-feedback",
        )
        assert captured["kwargs"] == {
            "body": {
                "feedback_type": "owner_wrong",
                "reason": "不是我的责任",
                "suggested_owner_account": "owner02",
                "suggested_owner_role": "Code Owner",
                "evidence": None,
                "actor_user": role.lower(),
                "actor_role": role,
            }
        }


@pytest.mark.parametrize("role", ALL_ROLES)
def test_jenkins_failure_resolution_is_limited_to_rm(
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    captured: dict[str, object] = {}

    def fake_request_agent(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return JSONResponse({"record": {"id": 1}})

    expected_status = 200 if role == "RM" else 403
    with _client_for_role(monkeypatch, role, responder=fake_request_agent) as client:
        response = client.post(
            "/api/cicd-agent/failures/1/responsibility-resolution",
            json={
                "action": "correct",
                "final_owner_account": "owner02",
                "final_owner_role": "Code Owner",
                "note": "改派给代码负责人",
                "actor_user": "spoofed",
                "actor_role": "Admin",
            },
        )

    assert response.status_code == expected_status
    if expected_status == 200:
        assert captured["args"] == (
            "POST",
            "/api/v1/failures/1/responsibility-resolution",
        )
        assert captured["kwargs"] == {
            "body": {
                "action": "correct",
                "final_owner_account": "owner02",
                "final_owner_role": "Code Owner",
                "final_reason_summary": None,
                "source_repro_task_id": None,
                "final_action_suggestion": None,
                "note": "改派给代码负责人",
                "actor_user": role.lower(),
                "actor_role": role,
            }
        }


@pytest.mark.parametrize("role", ALL_ROLES)
def test_report_adoption_delegates_record_authorization_with_trusted_actor(monkeypatch, role):
    captured = []

    def responder(*args, **kwargs):
        captured.append(kwargs["body"])
        return JSONResponse({"record": {"id": 1}})

    with _client_for_role(monkeypatch, role, responder) as client:
        response = client.post(
            "/api/cicd-agent/failures/1/responsibility-resolution",
            json={
                "source_repro_task_id": "a" * 32,
                "action": "correct",
                "final_owner_role": "DevOps",
                "actor_user": "fake",
                "actor_role": "RM",
            },
        )
    allowed = role in roles_for_tab("jenkins-failures")
    assert response.status_code == (200 if allowed else 403)
    if allowed:
        assert captured[0]["actor_user"] == role.lower()
        assert captured[0]["actor_role"] == role


@pytest.mark.parametrize("role", ["RM", "Owner", "SPD"])
def test_pending_queries_forward_logged_in_identity_not_query_actor(monkeypatch, role):
    captured = []

    def responder(*args, **kwargs):
        captured.append(kwargs["actor"])
        return JSONResponse({"total": 0})

    with _client_for_role(monkeypatch, role, responder) as client:
        for path in ["", "/summary", "/filter-options"]:
            assert (
                client.get(
                    f"/api/cicd-agent/failures{path}?pending_rm_review=true&actor_user=rm"
                ).status_code
                == 200
            )
    assert all(actor["username"] == role.lower() and actor["role"] == role for actor in captured)


@pytest.mark.parametrize("role", ALL_ROLES)
def test_cicd_assistant_v2_conversations_role_gate(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    from app.db_registries import connect_assistant, reset_assistant_init_state
    from app.main import create_app

    reset_assistant_init_state()
    conn = connect_assistant(f"sqlite:///{(tmp_path / 'assistant.db').as_posix()}")
    try:
        app = create_app()
        app.dependency_overrides[require_login] = lambda: {
            "username": role.lower(),
            "display_name": role,
            "role": role,
        }
        app.dependency_overrides[get_assistant_db] = lambda: conn
        expected_status = 200 if role in roles_for_tab("cicd-assistant") else 403
        with TestClient(app, raise_server_exceptions=False) as client:
            listed = client.get("/api/cicd-agent/assistant/conversations")
            assert listed.status_code == expected_status
            created = client.post("/api/cicd-agent/assistant/conversations", json={"title": ""})
            assert created.status_code == expected_status
    finally:
        conn.close()
        reset_assistant_init_state()


@pytest.mark.parametrize("role", ALL_ROLES)
def test_repro_agent_admin_requires_rm_and_uses_session_actor(monkeypatch, role):
    calls = []

    def responder(*args, **kwargs):
        calls.append(kwargs.get("actor"))
        return JSONResponse({"ok": True})

    with _client_for_role(monkeypatch, role, responder) as client:
        expected = 200 if role == "RM" else 403
        for method, path in [
            ("GET", ""),
            ("POST", ""),
            ("PUT", "/example"),
            ("POST", "/example/check"),
            ("POST", "/example/select"),
            ("GET", "/example/history"),
            ("POST", "/discover-models"),
            ("DELETE", "/example"),
        ]:
            kwargs = (
                {} if method == "GET" else {"json": {"actor_user": "spoofed", "actor_role": "RM"}}
            )
            response = client.request(
                method,
                "/api/cicd-agent/repro-agents" + path,
                headers={"X-Actor": "spoofed", "X-Actor-Role": "RM"},
                **kwargs,
            )
            assert response.status_code == expected
        if role == "RM":
            assert len(calls) == 8
            assert all(c["username"] == "rm" and c["role"] == "RM" for c in calls)
        else:
            assert calls == []


@pytest.mark.parametrize("role", ALL_ROLES)
def test_repro_nodes_are_rm_only_and_use_session_actor(monkeypatch, role):
    captured = []

    def responder(*args, **kwargs):
        captured.append((args, kwargs))
        return JSONResponse({"ok": True})

    with _client_for_role(monkeypatch, role, responder) as client:
        for method, suffix in [("GET", ""), ("PUT", ""), ("POST", "/check"), ("GET", "/history")]:
            response = client.request(
                method,
                "/api/cicd-agent/repro-nodes" + suffix,
                json={} if method in {"POST", "PUT"} else None,
                headers={"X-Actor": "fake", "X-Actor-Role": "RM"},
            )
            assert response.status_code == (200 if role == "RM" else 403)
    if role == "RM":
        assert len(captured) == 4
        assert all(kwargs["actor"]["username"] == "rm" for _, kwargs in captured)
        assert captured[2][0] == ("POST", "/api/v1/repro-nodes/check")
    else:
        assert captured == []


@pytest.mark.parametrize("role", ALL_ROLES)
def test_continue_repro_forwards_logged_in_actor(monkeypatch, role):
    captured = []

    def responder(*args, **kwargs):
        captured.append((args, kwargs))
        return JSONResponse({"id": "child"})

    allowed = role in roles_for_tab("jenkins-failures")
    with _client_for_role(monkeypatch, role, responder) as client:
        response = client.post(
            "/api/cicd-agent/repro-tasks/" + "a" * 32 + "/continue",
            json={"reason": "继续", "actor_user": "fake", "actor_role": "RM"},
        )
        assert response.status_code == (200 if allowed else 403)
    if allowed:
        assert captured[0][1]["body"] == {
            "reason": "继续",
            "agent_mode": "original",
            "expected_selection_revision": None,
            "actor_user": role.lower(),
            "actor_role": role,
        }


def test_continue_repro_forwards_explicit_default_choice_and_validates_mode(monkeypatch):
    captured = []

    def responder(*args, **kwargs):
        captured.append(kwargs["body"])
        return JSONResponse({"id": "child"})

    with _client_for_role(monkeypatch, "RM", responder) as client:
        url = "/api/cicd-agent/repro-tasks/" + "a" * 32 + "/continue"
        response = client.post(
            url,
            json={
                "agent_mode": "current_default",
                "expected_selection_revision": 8,
                "actor_user": "fake",
                "actor_role": "Owner",
            },
        )
        assert response.status_code == 200
        assert captured == [
            {
                "reason": "继续上次诊断",
                "agent_mode": "current_default",
                "expected_selection_revision": 8,
                "actor_user": "rm",
                "actor_role": "RM",
            }
        ]
        assert client.post(url, json={"agent_mode": "some-profile-id"}).status_code == 422
        assert len(captured) == 1
