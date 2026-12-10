"""Website model defaults, using the existing local executor protocol peers."""

import json
import uuid

from app.core.db.registries import open_jira_agent_db
from tests.jira_agent.test_jira_agent import (
    _done,
    _handover,
    _latest,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_executor_switch import configure
from tests.jira_agent.test_jira_testing import (
    BASE,
)
from tests.jira_agent.test_jira_testing import (
    setup as setup,
)
from tests.jira_agent.test_opencode_executor import native as native

URL = "/api/jira-agent/model-defaults"


def save(env, revision=0, **values):
    return env.client.put(
        URL + "/HPC",
        json={
            "executor_backend": "codex",
            "model_provider": "openai",
            "model": "other-model",
            "effort": "high",
            "revision": revision,
            **values,
        },
    )


def test_defaults_permissions_validation_and_conflicts(env):
    original = env.conf.read_bytes()
    assert env.client.get(URL).status_code == 403
    assert save(env).status_code == 403
    assert env.client.get(URL + "/HPC").json()["model"] == "default-model"
    env.as_user("carol")
    assert env.client.get(URL).json()["groups"][0]["revision"] == 0
    for values in (
        {"model": "missing"},
        {"effort": "missing"},
        {"model_provider": "missing"},
        {"executor_backend": "opencode"},
    ):
        assert save(env, **values).status_code == 400
    saved = save(env)
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 1
    assert save(env).status_code == 409
    assert env.client.get(URL).json()["groups"][0]["model"] == "other-model"
    assert env.conf.read_bytes() == original
    env.as_user("alice")
    defaults = env.client.get(URL + "/HPC")
    assert defaults.json() == {
        "executor_backend": "codex",
        "model_provider": "openai",
        "model": "other-model",
        "effort": "high",
    }
    assert env.client.get("/api/jira-agent/models?group=HPC").status_code == 403
    assert (
        env.client.post(
            "/api/jira-agent/conversations", json={"issue_key": "MC3-1", "model": "test-model"}
        ).status_code
        == 403
    )


def test_new_tasks_use_saved_defaults_and_continuations_keep_original(env):
    old = _handover(env, "MC3-1")["conversation"]
    _wait(env, old["id"], _done)
    env.as_user("carol")
    assert save(env).status_code == 200
    env.as_user("alice")
    new = _handover(env, "MC3-2")["conversation"]
    result = _wait(env, new["id"], _done)
    assert (_latest(result)["model"], _latest(result)["effort"]) == ("other-model", "high")
    assert (
        env.client.post(
            f"/api/jira-agent/conversations/{old['id']}/messages", json={"text": "继续核查"}
        ).status_code
        == 200
    )
    result = _wait(env, old["id"], lambda value: _done(value) and _latest(value)["seq"] == 2)
    assert (_latest(result)["model"], _latest(result)["effort"]) == ("default-model", "medium")
    env.as_user("carol")
    temporary = _handover(env, "MC3-3", model="test-model", effort="xhigh")["conversation"]
    assert _latest(_wait(env, temporary["id"], _done))["model"] == "test-model"
    assert env.client.get(URL + "/HPC").json()["model"] == "other-model"


def test_backend_defaults_route_owner_to_native_and_leave_existing_binding(
    env, native, monkeypatch
):
    configure(env, native, monkeypatch)
    old = _handover(env, "MC3-1")["conversation"]
    _wait(env, old["id"], _done)
    env.as_user("carol")
    response = save(
        env, executor_backend="opencode", model_provider="moonshot", model="kimi-test", effort="max"
    )
    assert response.status_code == 200, response.text
    assert (
        env.client.get("/api/jira-agent/executors?group=HPC").json()["default_executor"]
        == "opencode"
    )
    catalog = env.client.get("/api/jira-agent/models?group=HPC").json()
    assert (catalog["default_provider"], catalog["default_model"], catalog["default_effort"]) == (
        "moonshot",
        "kimi-test",
        "max",
    )
    original = env.client.get(
        f"/api/jira-agent/models?group=HPC&conversation_id={old['id']}"
    ).json()
    assert original["default_provider"] == "openai"
    env.as_user("alice")
    new = _handover(env, "MC3-2")["conversation"]
    result = _wait(env, new["id"], _done, timeout=30)
    assert result["conversation"]["executor_backend"] == "opencode"
    assert _latest(result)["status"] == "completed"
    assert native.prompts[-1]["model"] == {"providerID": "moonshot", "modelID": "kimi-test"}
    assert native.prompts[-1]["variant"] == "max"
    assert (
        env.client.post(
            f"/api/jira-agent/conversations/{old['id']}/messages", json={"text": "继续"}
        ).status_code
        == 200
    )
    result = _wait(env, old["id"], lambda value: _done(value) and _latest(value)["seq"] == 2)
    assert result["conversation"]["executor_backend"] == "codex"


def test_suite_freezes_defaults_before_preparation(setup):
    env, _, _, case = setup
    env.as_user("carol")
    env.client.portal.call(env.client.app.state.context.jira_testing_runner.stop)
    assert save(env).status_code == 200
    response = env.client.post(
        BASE + "/suites",
        json={"case_ids": [case["id"]], "agent_group": "HPC", "request_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200, response.text
    with open_jira_agent_db() as conn:
        config = json.loads(
            conn.execute(
                "SELECT config_json FROM jira_test_suites WHERE id=?", (response.json()["id"],)
            ).fetchone()[0]
        )
    assert (config["model"], config["effort"]) == ("other-model", "high")
    assert save(env, revision=1, model="test-model", effort="xhigh").status_code == 200
    with open_jira_agent_db() as conn:
        after = json.loads(
            conn.execute(
                "SELECT config_json FROM jira_test_suites WHERE id=?", (response.json()["id"],)
            ).fetchone()[0]
        )
    assert after == config


def test_invalid_saved_default_is_not_silently_replaced_and_can_be_repaired(env):
    env.as_user("carol")
    assert save(env).status_code == 200
    with open_jira_agent_db() as conn:
        conn.execute("UPDATE jira_agent_model_defaults SET model='retired-model'")
        conn.commit()
    assert env.client.get(URL + "/HPC").status_code == 409
    catalog = env.client.get("/api/jira-agent/models?group=HPC")
    assert catalog.status_code == 200 and catalog.json()["errors"]
    env.as_user("alice")
    assert (
        env.client.post("/api/jira-agent/conversations", json={"issue_key": "MC3-1"}).status_code
        == 409
    )
    assert env.fake.turns == 0
    env.as_user("carol")
    assert save(env, revision=1).status_code == 200
    assert env.client.get(URL + "/HPC").json()["model"] == "other-model"
