"""Tests for Platform Config shared LLM settings (UI API, SQLite persistence, gerrit auth/me)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db_registries import connect as open_main_db
from app.integrations import llm
from app.main import create_app
from app.modules.platform.auth.service import login


def _client_for(
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    username: str = "rm",
    password: str = "rm",
) -> TestClient:
    monkeypatch.setattr(settings, "db_path", db_path)
    app = create_app()
    client = TestClient(app)
    conn = open_main_db(db_path)
    try:
        res = login(conn, username=username, password=password)
        assert res["ok"]
    finally:
        conn.close()
    client.cookies.set("hpc_session", res["token"])
    return client


def test_llm_settings_requires_rm_role(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "db_path", db_path)
    app = create_app()
    anon = TestClient(app)
    assert anon.get("/api/platform/llm").status_code == 401
    assert anon.post("/api/platform/llm/save", json={}).status_code == 401
    assert anon.post("/api/platform/llm/test", json={}).status_code == 401

    owner_client = _client_for(db_path, monkeypatch, username="owner_test", password="owner_test")
    assert owner_client.get("/api/platform/llm").status_code == 403
    assert owner_client.post("/api/platform/llm/save", json={}).status_code == 403
    assert owner_client.post("/api/platform/llm/test", json={}).status_code == 403


def test_llm_settings_save_plaintext_and_key_rules(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client_for(db_path, monkeypatch)

    # 1. Initial empty state.
    initial = client.get("/api/platform/llm")
    assert initial.status_code == 200
    assert initial.json()["configured"] is False
    assert llm.llm_settings() == {"BASE_URL": "", "API_KEY": "", "MODEL": ""}

    # 2. Save URL, model, and API key (stored plaintext in SQLite, masked in response).
    saved1 = client.post(
        "/api/platform/llm/save",
        json={
            "base_url": "http://llm.metax-tech.com/v1/",
            "model": "ui-model-v1",
            "api_key": "secret-key-1234",
        },
    )
    assert saved1.status_code == 200
    data1 = saved1.json()
    assert data1["configured"] is True
    assert data1["base_url"] == "http://llm.metax-tech.com/v1"
    assert data1["model"] == "ui-model-v1"
    assert data1["has_api_key"] is True
    assert data1["api_key_mask"].endswith("1234")
    assert "secret-key-1234" not in saved1.text
    assert data1["updated_by"] == "rm"
    assert data1["updated_at"]
    assert llm.llm_settings() == {
        "BASE_URL": "http://llm.metax-tech.com/v1",
        "MODEL": "ui-model-v1",
        "API_KEY": "secret-key-1234",
    }

    # Verify plaintext storage in SQLite and audit entry never leaks secret.
    conn = open_main_db(db_path)
    try:
        row = conn.execute(
            "SELECT base_url, model, api_key FROM llm_settings WHERE id = 1"
        ).fetchone()
        assert dict(row) == {
            "base_url": "http://llm.metax-tech.com/v1",
            "model": "ui-model-v1",
            "api_key": "secret-key-1234",
        }
        audit = conn.execute(
            "SELECT message, detail FROM audit "
            "WHERE event = 'llm_settings' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit is not None
        assert "ui-model-v1" in audit["message"]
        assert "secret-key-1234" not in audit["detail"]
    finally:
        conn.close()

    # 3. Updating model on same base_url with api_key=None preserves stored key.
    kept = client.post(
        "/api/platform/llm/save",
        json={
            "base_url": "http://llm.metax-tech.com/v1",
            "model": "ui-model-v2",
            "api_key": None,
        },
    )
    assert kept.status_code == 200
    assert kept.json()["has_api_key"] is True
    assert llm.llm_settings()["API_KEY"] == "secret-key-1234"

    # 4. Changing base_url without supplying a new api_key does NOT forward old key to new host.
    saved2 = client.post(
        "/api/platform/llm/save",
        json={
            "base_url": "https://other-llm.example.com/v1",
            "model": "other-model",
            "api_key": None,
        },
    )
    assert saved2.status_code == 200
    assert saved2.json()["has_api_key"] is False
    assert llm.llm_settings()["API_KEY"] == ""

    # 5. Saving a new key and then explicitly clearing it works.
    saved3 = client.post(
        "/api/platform/llm/save",
        json={
            "base_url": "https://other-llm.example.com/v1",
            "model": "other-model",
            "api_key": "sk-fresh-9876",
        },
    )
    assert saved3.status_code == 200
    assert saved3.json()["has_api_key"] is True
    assert saved3.json()["api_key_mask"].endswith("9876")

    cleared = client.post(
        "/api/platform/llm/save",
        json={
            "base_url": "https://other-llm.example.com/v1",
            "model": "other-model",
            "api_key": None,
            "clear_api_key": True,
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["has_api_key"] is False
    assert llm.llm_settings()["API_KEY"] == ""


def test_llm_settings_validation_and_connectivity_test(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client_for(db_path, monkeypatch)

    # Validation errors return 400.
    assert (
        client.post(
            "/api/platform/llm/save",
            json={"base_url": "ftp://bad.example/v1", "model": "m"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/platform/llm/save",
            json={"base_url": "https://api.example.com/v1", "model": "   "},
        ).status_code
        == 400
    )

    # Seed stored key so we can test same-host reuse vs cross-host isolation on /test.
    client.post(
        "/api/platform/llm/save",
        json={
            "base_url": "https://api.example.com/v1",
            "model": "m1",
            "api_key": "stored-key-4321",
        },
    )

    seen: list[dict[str, Any]] = []

    def fake_test_connection(*, base_url: str, model: str, api_key: str = "", timeout: int = 20):
        seen.append({"base_url": base_url, "model": model, "api_key": api_key})
        if model == "broken-model":
            raise llm.LLMCallError("LLM HTTP 404: model not found", status_code=404)
        return {"ok": True, "latency_ms": 123, "model": model, "via_proxy": True}

    monkeypatch.setattr(llm, "test_connection", fake_test_connection)

    ok_res = client.post(
        "/api/platform/llm/test",
        json={"base_url": "https://api.example.com/v1", "model": "m2", "api_key": None},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["ok"] is True
    assert "123 ms" in ok_res.json()["message"]
    assert seen[-1] == {
        "base_url": "https://api.example.com/v1",
        "model": "m2",
        "api_key": "stored-key-4321",
    }

    # Different host must NOT receive the stored key.
    other_res = client.post(
        "/api/platform/llm/test",
        json={"base_url": "https://attacker.example/v1", "model": "m2", "api_key": None},
    )
    assert other_res.status_code == 200
    assert seen[-1]["api_key"] == ""

    # Error from LLM endpoint surfaces cleanly as ok=False with error envelope for apiFetch.
    fail_res = client.post(
        "/api/platform/llm/test",
        json={"base_url": "https://api.example.com/v1", "model": "broken-model"},
    )
    assert fail_res.status_code == 200
    assert fail_res.json()["ok"] is False
    assert "404" in fail_res.json()["error"]
    assert fail_res.json()["message"] == fail_res.json()["error"]


def test_auth_me_includes_gerrit_config_only_when_authenticated(
    db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conf = tmp_path / "release_system.conf"
    conf.write_text(
        "[gerrit]\n"
        "SSH_BASE_URL = ssh://gerrit-live.example.test:29418\n"
        "HPC_PROJECT = PDE/HPC\n"
        "MANIFEST_PROJECT = manifest\n"
        "MANIFEST_BRANCH = release-branch\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "runtime_conf_path", conf)
    client = _client_for(db_path, monkeypatch)

    authed = client.get("/api/platform/auth/me").json()
    assert authed["user"]["username"] == "rm"
    assert authed["gerrit"] == {
        "ssh_base_url": "ssh://gerrit-live.example.test:29418",
        "hpc_project": "PDE/HPC",
        "manifest_project": "manifest",
        "manifest_branch": "release-branch",
    }

    client.cookies.clear()
    assert client.get("/api/platform/auth/me").json() == {"user": None}
