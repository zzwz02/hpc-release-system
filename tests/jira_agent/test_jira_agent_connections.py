"""Connection management against local HTTP/PTY services and real SQLite storage."""

import json
import stat
import uuid

from app.core.config import settings
from app.core.db.registries import open_jira_agent_db
from app.integrations import jira_executor
from app.integrations.agent_runtime.opencode import OpenCodeClient
from app.modules.jira_agent.shared import group_config as jira_agent_runner
from tests.jira_agent.test_jira_agent import (
    _done,
    _handover,
    _latest,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_agent_defaults import save as defaults
from tests.jira_agent.test_jira_executor_switch import configure
from tests.jira_agent.test_jira_testing import (
    BASE,
)
from tests.jira_agent.test_jira_testing import (
    setup as setup,
)
from tests.jira_agent.test_opencode_executor import native as native

URL = "/api/jira-agent/connections/HPC"


def payload(**extra):
    return {
        "name": "新的执行服务",
        "url": "https://new.example.test",
        "token": "test-token",
        "workspace_root": "",
        "agent": "",
        "ssh_key_path": "",
        "revision": 0,
        **extra,
    }


def route(env, native, monkeypatch):
    configure(env, native, monkeypatch)
    # Replace only transport addresses; all calls still use HTTP authentication,
    # service discovery, native PTY execution and website persistence.
    monkeypatch.setattr(
        jira_executor,
        "OpenCodeClient",
        lambda endpoint, **kwargs: OpenCodeClient(native.url, **kwargs),
    )
    env.as_user("carol")


def test_check_add_encrypt_and_readback(env, native, monkeypatch):
    route(env, native, monkeypatch)
    original = env.conf.read_bytes()
    body = payload()
    response = env.client.post(URL + "/check", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["agents"] == ["hpc-jira"]
    assert response.json()["workspace_root"] == str(native.root)
    assert "test-token" not in response.text
    assert len(env.client.get(URL).json()["connections"]) == 2
    saved = env.client.post(URL, json=body)
    assert saved.status_code == 200, saved.text
    entry = saved.json()
    assert entry["connection_id"].startswith("jec_") and entry["has_token"]
    assert entry["revision"] == 1 and "test-token" not in saved.text
    assert (
        env.client.get("/api/jira-agent/model-defaults/HPC").json()["executor_backend"] == "codex"
    )
    assert env.conf.read_bytes() == original
    with open_jira_agent_db() as conn:
        row = dict(conn.execute("SELECT * FROM jira_agent_connections").fetchone())
    assert "test-token" not in json.dumps(row)
    assert row["token_ciphertext"]
    key = settings.jira_agent_data_dir / "credentials/opencode.key"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    profile = jira_executor.select(jira_agent_runner.load_groups()["HPC"], "opencode", entry["id"])
    assert profile.opencode_token == "test-token"
    assert "test-token" not in json.dumps(jira_executor.binding(profile))
    assert env.client.post(URL, json=body).status_code == 409
    assert env.client.get(URL).json()["connections"][-1]["id"] == entry["id"]
    assert not native.sessions and not native.prompts


def test_edit_retains_credentials_and_detects_conflicts(env, native, monkeypatch):
    route(env, native, monkeypatch)
    created = env.client.post(URL, json=payload()).json()
    edited = payload(
        token="",
        agent=created["agent"],
        workspace_root=created["workspace_root"],
        revision=1,
        name="修改名称",
    )
    response = env.client.put(URL + "/" + created["id"], json=edited)
    assert response.status_code == 200, response.text
    assert response.json()["revision"] == 2
    assert env.client.put(URL + "/" + created["id"], json=edited).status_code == 409
    response = env.client.put(
        URL + "/" + created["id"],
        json={**edited, "revision": 2, "url": "https://another.example.test"},
    )
    assert response.status_code == 409, response.text
    response = env.client.put(
        URL + "/" + created["id"], json={**edited, "revision": 2, "agent": "helper"}
    )
    assert response.status_code == 400, response.text
    bad = env.client.put(
        URL + "/" + created["id"], json={**edited, "revision": 2, "token": "invalid-token"}
    )
    assert bad.status_code == 502 and "invalid-token" not in bad.text
    assert env.client.get(URL).json()["connections"][-1]["revision"] == 2


def test_permissions_and_validation_do_not_disclose_tokens(env, native, monkeypatch):
    route(env, native, monkeypatch)
    env.as_user("alice")
    for method, path in [
        ("get", URL),
        ("post", URL),
        ("post", URL + "/check"),
        ("put", URL + "/configured-opencode"),
    ]:
        response = getattr(env.client, method)(
            path, **({"json": payload()} if method != "get" else {})
        )
        assert response.status_code == 403
    env.as_user("carol")
    for change in (
        {"url": "http://host"},
        {"url": "https://user:secret@host"},
        {"url": "https://host/?key=secret"},
        {"workspace_root": "relative"},
        {"token": ""},
        {"token": "two words"},
        {"ca_pem": "PRIVATE KEY"},
    ):
        result = env.client.post(URL + "/check", json=payload(**change))
        assert result.status_code == 400, result.text
        assert "test-token" not in result.text and "secret@" not in result.text
    native.redirect = True
    response = env.client.post(URL, json=payload())
    assert response.status_code == 502 and "secret" not in response.text


def test_switch_defaults_leaves_old_conversations_on_original_service(env, native, monkeypatch):
    route(env, native, monkeypatch)
    assert (
        defaults(
            env,
            executor_backend="opencode",
            model_provider="litellm",
            model="deepseek",
            effort="default",
        ).status_code
        == 200
    )
    old = _handover(env, "MC3-1")["conversation"]
    _wait(env, old["id"], _done, timeout=30)
    created = env.client.post(URL, json=payload()).json()
    changed = defaults(
        env,
        revision=1,
        executor_backend="opencode",
        connection_id=created["id"],
        model_provider="moonshot",
        model="kimi-test",
        effort="max",
    )
    assert changed.status_code == 200, changed.text
    env.as_user("alice")
    new = _handover(env, "MC3-2")["conversation"]
    detail = _wait(env, new["id"], _done, timeout=30)
    assert _latest(detail)["status"] == "completed"
    assert native.prompts[-1]["model"]["modelID"] == "kimi-test"
    with open_jira_agent_db() as conn:
        bindings = {
            row["id"]: json.loads(row["executor_binding_json"])
            for row in conn.execute("SELECT * FROM jira_agent_conversations")
        }
    assert bindings[old["id"]]["endpoint"] == "https://opencode.example.test"
    assert bindings[new["id"]]["connection_id"] == created["id"]
    assert bindings[new["id"]]["endpoint"] == "https://new.example.test"
    group = jira_agent_runner.load_groups()["HPC"]
    for cid, expected in [(old["id"], ""), (new["id"], created["id"])]:
        bound = jira_executor.for_conversation(
            group, {"executor_binding_json": json.dumps(bindings[cid])}
        )
        assert bound.connection_id == expected
    env.as_user("carol")
    edited = env.client.put(
        URL + "/" + created["id"],
        json=payload(
            revision=1,
            token="",
            workspace_root=str(native.root / "new-workspace"),
            ssh_key_path="/keys/new-key",
        ),
    )
    assert edited.status_code == 200, edited.text
    group = jira_agent_runner.load_groups()["HPC"]
    bound = jira_executor.for_conversation(
        group, {"executor_binding_json": json.dumps(bindings[new["id"]])}
    )
    assert bound.workspace_root == bindings[new["id"]]["workspace_root"]
    assert bound.ssh_key_path == bindings[new["id"]]["ssh_key_path"]
    env.as_user("alice")
    assert (
        env.client.post(
            f"/api/jira-agent/conversations/{old['id']}/messages", json={"text": "继续检查"}
        ).status_code
        == 200
    )
    result = _wait(
        env, old["id"], lambda value: _done(value) and _latest(value)["seq"] == 2, timeout=30
    )
    assert _latest(result)["model"] == "deepseek"


def test_configured_connection_can_update_auth_without_changing_config(env, native, monkeypatch):
    route(env, native, monkeypatch)
    before = env.conf.read_bytes()
    current = next(
        item
        for item in env.client.get(URL).json()["connections"]
        if item["id"] == "configured-opencode"
    )
    body = payload(
        url=current["url"],
        token="",
        agent=current["agent"],
        workspace_root=current["workspace_root"],
        ssh_key_path=current["ssh_key_path"],
    )
    response = env.client.put(URL + "/configured-opencode", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["connection_id"] == ""
    group = jira_executor.select(jira_agent_runner.load_groups()["HPC"], "opencode", "")
    assert group.opencode_token == "test-token" and not group.connection_id
    assert env.conf.read_bytes() == before


def test_queued_suite_keeps_connection_when_default_changes(setup, native, monkeypatch):
    env, _, _, case = setup
    route(env, native, monkeypatch)
    created = env.client.post(URL, json=payload()).json()
    assert (
        defaults(
            env,
            executor_backend="opencode",
            connection_id=created["id"],
            model_provider="litellm",
            model="deepseek",
            effort="default",
        ).status_code
        == 200
    )
    env.client.portal.call(env.client.app.state.context.jira_testing_runner.stop)
    response = env.client.post(
        BASE + "/suites",
        json={"case_ids": [case["id"]], "agent_group": "HPC", "request_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200, response.text
    assert defaults(env, revision=1).status_code == 200
    with open_jira_agent_db() as conn:
        config = json.loads(
            conn.execute(
                "SELECT config_json FROM jira_test_suites WHERE id=?", (response.json()["id"],)
            ).fetchone()[0]
        )
    assert config["executor_binding"]["connection_id"] == created["id"]
    resolved = jira_executor.for_conversation(
        jira_agent_runner.load_groups()["HPC"],
        {"executor_binding_json": json.dumps(config["executor_binding"])},
    )
    assert resolved.endpoint == "https://new.example.test"
