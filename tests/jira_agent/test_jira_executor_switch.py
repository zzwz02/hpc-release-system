"""Two local protocol peers verify backend/provider routing without external services."""

import asyncio
import json
import re
import uuid
from pathlib import Path

import pytest

from app.core.runtime_config import ConfigError
from app.integrations import jira_executor
from app.modules.jira_agent.conversations.domain import prompts as domain
from app.modules.jira_agent.shared import group_config as jira_agent_runner
from app.modules.jira_agent.shared.domain import config as domain_config
from app.modules.jira_agent.skills.knowledge import service as knowledge_service
from tests.jira_agent.test_jira_agent import (
    KEY_PATH,
    PUBKEY,
    RESULT,
    _done,
    _enable_deepseek,
    _handover,
    _latest,
    _upload_key,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_testing import (
    BASE,
)
from tests.jira_agent.test_jira_testing import (
    setup as setup,
)
from tests.jira_agent.test_opencode_executor import native as native


def configure(env, native, monkeypatch):
    with env.conf.open("a") as config:
        config.write(f"""\n[jira_executor:HPC:codex]
CODEX_WS_URL = {env.fake.url}
CODEX_WS_TOKEN = {env.fake.token}
WORKSPACE_ROOT = /b/workspaces
SSH_KEY_PATH = {KEY_PATH}
[jira_executor:HPC:opencode]
OPENCODE_URL = https://opencode.example.test
OPENCODE_AUTH_TYPE = bearer
OPENCODE_TOKEN = test-token
OPENCODE_AGENT = hpc-jira
OPENCODE_PROVIDER = litellm
MODEL = deepseek
WORKSPACE_ROOT = {native.root}
SSH_KEY_PATH = {native.root}/ssh/key
""")
    # Only replace the local peer's transport address; retain real configuration,
    # adapter, HTTP/PTY protocol, API authorization, SQLite and queue execution.
    cls = jira_executor.OpenCodeClient

    def client(endpoint, **kwargs):
        assert endpoint in {"https://opencode.example.test", "https://new-opencode.example.test"}
        return cls(native.url, **kwargs)

    monkeypatch.setattr(jira_executor, "OpenCodeClient", client)
    (native.root / "ssh").mkdir()
    (native.root / "ssh/key.pub").write_bytes(PUBKEY)
    native.providers["all"] += [
        {
            "id": "moonshot",
            "name": "Moonshot",
            "models": {
                "kimi-test": {
                    "name": "Kimi test",
                    "variants": {
                        "low": {"effort": "low"},
                        "high": {"effort": "high"},
                        "max": {"effort": "max"},
                    },
                }
            },
        },
        {"id": "offline", "models": {"unavailable": {}}},
    ]
    native.providers["connected"].append("moonshot")
    native.providers["default"]["moonshot"] = "kimi-test"
    native.result = {
        **RESULT,
        "comment": {
            "kind": "fix",
            "outcome": "协议测试",
            "body": "保留证据",
            "evidence_indices": [0],
            "commands": [],
            "link_text": "测试文件",
        },
    }


def switch_default(env, backend):
    text = re.sub(r"(?m)^EXECUTOR_BACKEND = .*\n", "", env.conf.read_text())
    text = text.replace("[jira_agent:HPC]\n", f"[jira_agent:HPC]\nEXECUTOR_BACKEND = {backend}\n")
    env.conf.write_text(text)


def test_profiles_validate_and_do_not_inherit_other_backend_credentials():
    groups = {
        "HPC": {
            "DISPLAY_NAME": "HPC",
            "WORKSPACE_ROOT": "/codex",
            "CODEX_WS_URL": "ws://codex",
            "CODEX_WS_TOKEN": "codex-only",
            "MAX_CONCURRENT": "2",
            "TURN_TIMEOUT_SECONDS": "120",
            "MODEL_PROVIDER": "deepseek",
            "MODEL_CATALOGS": '{"deepseek":"/private/catalog"}',
        }
    }
    profile = {
        "WORKSPACE_ROOT": "/native",
        "OPENCODE_URL": "https://native",
        "OPENCODE_AUTH_TYPE": "bearer",
        "OPENCODE_TOKEN": "native-only",
        "OPENCODE_AGENT": "jira",
        "OPENCODE_PROVIDER": "litellm",
        "MODEL": "glm",
    }
    group = domain_config.groups_from_sections(groups, {"HPC:opencode": profile})["HPC"]
    other = jira_executor.select(group, "opencode")
    assert other.max_concurrent == 2 and other.workspace_root == "/native"
    assert (
        other.ws_token == ""
        and other.ws_url == ""
        and other.model_catalogs == ()
        and other.ssh_key_path == ""
    )
    assert other.model_provider == ""
    assert jira_executor.select(group, "codex").ws_token == "codex-only"
    assert jira_executor.select(group, "codex").model_provider == "deepseek"
    for changed in (
        {**profile, "OPENCODE_TOKEN": ""},
        {**profile, "WORKSPACE_ROOT": ""},
        {**profile, "MAX_CONCURRENT": "3"},
    ):
        with pytest.raises(ConfigError, match="jira_executor:HPC:opencode"):
            domain_config.groups_from_sections(groups, {"HPC:opencode": changed})
    with pytest.raises(ConfigError):
        domain_config.groups_from_sections(groups, {"HPC:unknown": profile})


def test_codex_profile_default_does_not_change_opencode(env, native, monkeypatch):
    path = _enable_deepseek(env)
    configure(env, native, monkeypatch)
    env.conf.write_text(
        env.conf.read_text().replace(
            "[jira_executor:HPC:codex]\n",
            "[jira_executor:HPC:codex]\nMODEL_PROVIDER = deepseek\nMODEL = deepseek-v4-pro\n"
            f"MODEL_CATALOGS = {json.dumps({'deepseek': path})}\n",
        )
    )
    env.as_user("carol")
    for backend, expected in [
        ("codex", ("deepseek", "deepseek-v4-pro", "high")),
        ("opencode", ("litellm", "deepseek", "default")),
    ]:
        response = env.client.get(f"/api/jira-agent/models?group=HPC&executor_backend={backend}")
        assert response.status_code == 200, response.text
        assert (
            tuple(
                response.json()[key]
                for key in ("default_provider", "default_model", "default_effort")
            )
            == expected
        )
    env.as_user("alice")
    cid = _handover(env, post_comment=False)["conversation"]["id"]
    detail = _wait(env, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert detail["conversation"]["model_provider"] == "deepseek"
    assert (_latest(detail)["model"], _latest(detail)["effort"]) == ("deepseek-v4-pro", "high")
    assert not native.prompts and not env.jira.comments


def test_opencode_metax_provider_keeps_native_results_and_continuations(env, native, monkeypatch):
    configure(env, native, monkeypatch)
    native.providers["all"].append({"id": "metax", "name": "MetaX", "models": {"GLM-5.3": {}}})
    native.providers["connected"].append("metax")
    native.providers["default"]["metax"] = "GLM-5.3"
    env.as_user("carol")
    cid = _handover(
        env,
        executor_backend="opencode",
        model_provider="metax",
        model="GLM-5.3",
        post_comment=False,
    )["conversation"]["id"]
    first = _wait(env, cid, _done, timeout=30)
    assert _latest(first)["status"] == "completed", _latest(first)
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages",
        json={"text": "继续核对", "post_comment": False},
    )
    assert response.status_code == 200, response.text
    final = _wait(env, cid, lambda d: _done(d) and _latest(d)["seq"] == 2, timeout=30)
    assert _latest(final)["status"] == "completed", _latest(final)
    assert final["conversation"]["thread_id"] == first["conversation"]["thread_id"]
    assert len(native.prompts) == 2 and not env.fake.params("thread/start")
    for prompt in native.prompts:
        assert prompt["model"] == {"providerID": "metax", "modelID": "GLM-5.3"}
        assert domain.RESULT_TOOL_INSTRUCTIONS not in prompt["system"]
    assert not env.jira.comments


def test_tasks_route_models_files_and_continuations_to_bound_backend(env, native, monkeypatch):
    configure(env, native, monkeypatch)
    assert env.client.get("/api/jira-agent/executors?group=HPC").status_code == 403
    denied = env.client.post(
        "/api/jira-agent/conversations",
        json={
            "issue_key": "MC3-1",
            "executor_backend": "opencode",
            "request_id": str(uuid.uuid4()),
        },
    )
    assert denied.status_code == 403 and not native.prompts
    env.as_user("carol")
    options = env.client.get("/api/jira-agent/executors?group=HPC").json()
    assert options["default_executor"] == "codex"
    assert {item["id"] for item in options["executors"]} == {"codex", "opencode"}
    catalog = env.client.get("/api/jira-agent/models?group=HPC&executor_backend=opencode").json()
    assert {p["id"]: p["name"] for p in catalog["providers"]} == {
        "litellm": "MetaX LLM",
        "moonshot": "Moonshot",
    }
    assert {m["model"] for m in catalog["models"]} == {"deepseek", "kimi-test"}
    kimi = next(m for m in catalog["models"] if m["model"] == "kimi-test")
    assert [e["reasoningEffort"] for e in kimi["supportedReasoningEfforts"]] == [
        "default",
        "low",
        "high",
        "max",
    ]
    codex = _handover(env, "MC3-1", executor_backend="codex")["conversation"]
    assert _latest(_wait(env, codex["id"], _done))["status"] == "completed"
    native_task = _handover(
        env,
        "MC3-2",
        executor_backend="opencode",
        model_provider="moonshot",
        effort="max",
        files=[{"filename": "input.txt", "content_base64": "dGVzdA=="}],
    )["conversation"]
    done = _wait(env, native_task["id"], _done, timeout=30)
    assert _latest(done)["status"] == "completed", _latest(done)
    assert done["conversation"]["executor_backend"] == "opencode"
    assert done["conversation"]["model_provider"] == "moonshot"
    assert native.prompts[-1]["model"] == {"providerID": "moonshot", "modelID": "kimi-test"}
    assert native.prompts[-1]["variant"] == "max" and _latest(done)["effort"] == "max"
    assert (Path(native_task["workspace"]) / "uploads/input.txt").read_bytes() == b"test"
    assert "test-token" not in json.dumps(done) and not env.jira.comments
    switch_default(env, "opencode")
    from app.integrations.agent_runtime.codex_app_server import CodexAppServerError

    with pytest.raises(CodexAppServerError, match="旧对话"):
        jira_executor.for_conversation(jira_agent_runner.load_groups()["HPC"], {})
    # Model choices for old Codex conversations must not come from the new default.
    query = f"/api/jira-agent/models?group=HPC&conversation_id={codex['id']}"
    assert env.client.get(query).json()["default_provider"] == "openai"
    assert env.client.get(query + "&executor_backend=opencode").status_code == 409
    for task in (codex, native_task):
        body = {"text": "继续", **({"effort": "high"} if task is native_task else {})}
        response = env.client.post(
            f"/api/jira-agent/conversations/{task['id']}/messages", json=body
        )
        assert response.status_code == 200, response.text
        value = _wait(env, task["id"], lambda d: _done(d) and _latest(d)["seq"] == 2, timeout=30)
        assert _latest(value)["status"] == "completed", _latest(value)
    assert len(native.sessions) == 1 and len(native.prompts) == 2
    assert native.prompts[-1]["variant"] == "high"
    assert env.fake.turns == 2
    reject = env.client.post(
        f"/api/jira-agent/conversations/{codex['id']}/messages",
        json={"text": "换后端", "executor_backend": "opencode"},
    )
    assert reject.status_code == 409 and env.fake.turns == 2


def test_ssh_authorization_and_preflight_cannot_cross_backends(env, native, monkeypatch):
    configure(env, native, monkeypatch)
    env.as_user("carol")
    native_key = env.client.get("/api/jira-agent/ssh-key-info?group=HPC&executor_backend=opencode")
    assert native_key.status_code == 200, native_key.text
    assert native_key.json()["path"] == str(native.root / "ssh/key.pub")
    assert native_key.json()["executor_backend"] == "opencode"
    target = "tester@node-a"
    key = _upload_key(env, target)
    body = {
        "agent_group": "HPC",
        "context": {"kind": "jira", "issue_key": "MC3-1"},
        "execution": {"mode": "custom", "targets": [{"target": target}]},
        "key_sessions": {target: key},
    }
    rejected = env.client.post(
        "/api/jira-agent/execution-preflights", json={**body, "executor_backend": "opencode"}
    )
    assert rejected.status_code == 409 and "上传 SSH 公钥" in rejected.text
    receipt = env.client.post("/api/jira-agent/execution-preflights", json=body)
    assert receipt.status_code == 200, receipt.text
    submitted = env.client.post(
        "/api/jira-agent/conversations",
        json={
            "issue_key": "MC3-1",
            "executor_backend": "opencode",
            "preflight_id": receipt.json()["id"],
            "request_id": str(uuid.uuid4()),
            "acknowledged_issue_ids": [],
        },
    )
    assert submitted.status_code == 409 and "配置已变化" in submitted.text
    assert not native.prompts and env.fake.turns == 0
    native.redirect = True
    assert (
        env.client.get("/api/jira-agent/models?group=HPC&executor_backend=opencode").status_code
        == 502
    )
    assert (
        env.client.get("/api/jira-agent/models?group=HPC&executor_backend=codex").status_code == 200
    )


def test_native_config_defaults_drive_provider_and_effort_without_changing_site_default(
    env, native, monkeypatch
):
    configure(env, native, monkeypatch)
    env.as_user("carol")
    switch_default(env, "opencode")
    kimi = next(p for p in native.providers["all"] if p["id"] == "moonshot")
    kimi["models"]["new-kimi"] = {
        "name": "New Kimi",
        "options": {"effort": "max"},
        "variants": {"high": {"effort": "high"}, "max": {"effort": "max"}},
    }
    native.config["model"] = "moonshot/new-kimi"
    native.config["private"] = "must-not-be-exposed"
    default = native.providers["all"][0]["models"]["deepseek"]
    default.update(options={"reasoningEffort": "max"}, variants={"max": {"reasoningEffort": "max"}})
    catalog = env.client.get("/api/jira-agent/models?group=HPC&executor_backend=opencode").json()
    assert catalog["default_provider"] == "litellm" and catalog["default_model"] == "deepseek"
    assert catalog["default_effort"] == "max"
    other = next(p for p in catalog["providers"] if p["id"] == "moonshot")
    assert (other["default_model"], other["default_effort"]) == ("new-kimi", "max")
    assert "must-not-be-exposed" not in json.dumps(catalog)
    task = _handover(env, "MC3-2", executor_backend="opencode", model_provider="moonshot")[
        "conversation"
    ]
    done = _wait(env, task["id"], _done, timeout=30)
    assert _latest(done)["status"] == "completed"
    assert (_latest(done)["model"], _latest(done)["effort"]) == ("new-kimi", "max")
    assert (
        native.prompts[-1]["model"]["modelID"] == "new-kimi"
        and native.prompts[-1]["variant"] == "max"
    )


def test_suite_keeps_selected_backend_when_prepared_and_resumed_after_default_changes(
    setup, native, monkeypatch
):
    env, _, _, case = setup
    configure(env, native, monkeypatch)
    env.client.portal.call(env.client.app.state.context.jira_testing_runner.stop)
    switch_default(env, "opencode")
    selected = []

    async def capture(group, **kwargs):
        selected.append(group.executor_backend)
        return {"files": {"AGENTS.md": "# test"}, "executable": [], "deployed_commit": ""}

    monkeypatch.setattr(knowledge_service, "capture", capture)
    response = env.client.post(
        BASE + "/suites",
        json={
            "case_ids": [case["id"]],
            "agent_group": "HPC",
            "executor_backend": "opencode",
            "model_provider": "moonshot",
            "request_id": str(uuid.uuid4()),
        },
    )
    assert response.status_code == 200, response.text
    switch_default(env, "codex")
    # Preparation happens after the configured default has changed.
    assert jira_agent_runner.load_groups()["HPC"].executor_backend == "codex"
    native.hold = True
    env.client.portal.call(env.client.app.state.context.jira_testing_runner.prepare)
    suite = env.client.get(BASE + "/suites/" + response.json()["id"]).json()
    batch = suite["entries"][0]["batch"]
    assert batch["config"]["executor_backend"] == "opencode"
    cid = batch["runs"][0]["conversation_id"]
    active = _wait(env, cid, lambda d: d["conversation"]["phase"] == "running", timeout=30)
    assert env.client.post(f"/api/jira-agent/conversations/{cid}/cancel").status_code == 200
    cancelled = _wait(env, cid, _done)["turns"][-1]
    assert cancelled["status"] == "cancelled"
    native.hold = False
    response = env.client.post(BASE + f"/runs/{cid}/resume", json={"turn_id": cancelled["id"]})
    assert response.status_code == 200, response.text
    done = _wait(env, cid, _done, timeout=30)
    assert _latest(done)["status"] == "completed", _latest(done)
    assert done["turns"][0] == cancelled
    assert done["conversation"]["thread_id"] == active["conversation"]["thread_id"]
    assert len(native.sessions) == 1 and len(native.prompts) == 2
    assert selected == ["opencode"] and env.fake.turns == 0
    assert native.prompts[-1]["model"]["providerID"] == "moonshot"


def test_profile_only_config_keeps_learning_and_evaluation_independent(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.modules.jira_agent.learning import domain as jira_learning
    from app.modules.jira_agent.learning import knowledge as jira_learning_knowledge
    from app.modules.jira_agent.testing.domain import evaluation as jira_test_evaluation

    path = tmp_path / "profiles.conf"
    monkeypatch.setattr(settings, "runtime_conf_path", path)
    path.write_text("""[jira_agent:HPC]
DISPLAY_NAME = HPC
EXECUTOR_BACKEND = opencode
MAX_CONCURRENT = 1
TURN_TIMEOUT_SECONDS = 120
[jira_executor:HPC:codex]
CODEX_WS_URL = ws://analysis:4510
CODEX_WS_TOKEN = test
WORKSPACE_ROOT = /codex/workspaces
[jira_executor:HPC:opencode]
OPENCODE_URL = https://native.example.test
OPENCODE_AUTH_TYPE = bearer
OPENCODE_TOKEN = test
OPENCODE_AGENT = jira
OPENCODE_PROVIDER = litellm
MODEL = glm
WORKSPACE_ROOT = /native/workspaces
[jira_learning:HPC]
CODEX_WS_URL = ws://analysis:4510
CODEX_WS_TOKEN = test
WORKSPACE_ROOT = /learning
REPOSITORY_REF = main
TURN_TIMEOUT_SECONDS = 120
[jira_evaluation:HPC]
CODEX_WS_URL = ws://analysis:4510
CODEX_WS_TOKEN = test
WORKSPACE_ROOT = /evaluation
MODEL = judge
REASONING_EFFORT = high
TURN_TIMEOUT_SECONDS = 120
""")
    assert jira_agent_runner.load_groups()["HPC"].executor_backend == "opencode"
    with pytest.raises(ValueError, match="独立于问题分析"):
        jira_learning.load_groups()
    with pytest.raises(ValueError, match="独立于问题分析"):
        jira_test_evaluation.config("HPC")

    async def capture(config, **kwargs):
        return {"backend": config.executor_backend, "root": config.workspace_root}

    monkeypatch.setattr(knowledge_service, "capture", capture)
    assert asyncio.run(jira_learning_knowledge.capture("HPC")) == {
        "backend": "opencode",
        "root": "/native/workspaces",
    }
