"""Review connections use native transports and keep tasks on their original service."""

import asyncio
import json

from app.core.db.registries import open_jira_agent_db
from app.integrations import jira_executor
from app.modules.jira_agent.learning import domain as jira_learning
from app.modules.jira_agent.shared import group_config as jira_agent_runner
from app.modules.jira_agent.skills import review_settings_service as review
from app.modules.jira_agent.testing.domain import evaluation as jira_test_evaluation
from tests.jira_agent.test_jira_agent import (
    FakeCodex,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_agent_connections import URL, payload, route
from tests.jira_agent.test_jira_testing import setup as setup
from tests.jira_agent.test_opencode_executor import native as native

SETTINGS = "/api/jira-agent/review-settings/HPC/"


def connection(env, **extra):
    result = env.client.post(
        URL, json=payload(purpose="review", url="https://review.example.test", **extra)
    )
    assert result.status_code == 200, result.text
    return result.json()


def values(row, **extra):
    return {
        "backend": row["executor_backend"],
        "connection_id": row["connection_id"],
        "model_provider": "litellm",
        "model": "deepseek",
        "effort": "default",
        "timeout": 300,
        "revision": 0,
        **extra,
    }


def test_learning_and_evaluation_settings_are_independent_and_secret_free(env, native, monkeypatch):
    route(env, native, monkeypatch)
    original = env.conf.read_bytes()
    row = connection(env)
    assert row["executor_backend"] == "opencode"
    assert row["id"] not in {p["id"] for p in env.client.get(URL).json()["connections"]}
    assert row["id"] in {
        p["id"] for p in env.client.get(URL + "?purpose=review").json()["connections"]
    }
    for purpose in ("learning", "evaluation"):
        result = env.client.put(SETTINGS + purpose, json=values(row))
        assert result.status_code == 200, result.text
        assert result.json()["model"] == "deepseek"
        assert "test-token" not in result.text
    assert env.client.put(SETTINGS + "learning", json=values(row)).status_code == 409
    assert jira_learning.load_groups()["HPC"].execution.executor_backend == "opencode"
    assert jira_test_evaluation.config("HPC")["backend"] == "opencode"
    assert env.conf.read_bytes() == original
    assert (
        env.client.get("/api/jira-agent/model-defaults/HPC").json()["executor_backend"] == "codex"
    )
    assert not native.prompts


def test_active_review_binding_survives_default_and_directory_changes(env, native, monkeypatch):
    route(env, native, monkeypatch)
    row = connection(env)
    env.client.put(SETTINGS + "learning", json=values(row))
    profile, binding = review.resolve("HPC", "learning")
    edited = payload(
        purpose="review",
        url=row["url"],
        token="",
        revision=1,
        workspace_root=str(native.root / "next"),
        agent=row["agent"],
    )
    assert env.client.put(URL + "/" + row["id"], json=edited).status_code == 200
    next_row = env.client.post(
        URL, json=payload(purpose="review", url="https://second-review.example.test")
    ).json()
    assert (
        env.client.put(SETTINGS + "learning", json=values(next_row, revision=1)).status_code == 200
    )
    bound, _ = review.resolve("HPC", "learning", binding)
    assert bound.endpoint == profile.endpoint and bound.workspace_root == profile.workspace_root
    assert bound.opencode_token == "test-token"
    assert review.resolve("HPC", "learning")[0].endpoint != bound.endpoint


def test_review_cannot_use_analysis_service_or_owner_access(env, native, monkeypatch):
    route(env, native, monkeypatch)
    result = env.client.post(
        URL, json=payload(purpose="review", url="https://opencode.example.test")
    )
    assert result.status_code == 400 and "独立" in result.text
    row = connection(env)
    env.as_user("alice")
    assert env.client.get(SETTINGS + "learning").status_code == 403
    assert env.client.put(SETTINGS + "evaluation", json=values(row)).status_code == 403
    assert env.client.get(URL + "?purpose=review").status_code == 403


def test_codex_connection_can_be_added_and_edited(env):
    env.as_user("carol")
    # A new workspace on the local protocol fixture, with the same account.
    group = jira_agent_runner.load_groups()["HPC"]
    body = payload(
        executor_backend="codex",
        url=group.ws_url,
        token=group.ws_token,
        workspace_root=group.workspace_root,
    )
    # Edit the configured connection; do not duplicate its address.
    result = env.client.put(URL + "/configured-codex", json=body)
    assert result.status_code == 200, result.text
    assert result.json()["executor_backend"] == "codex" and result.json()["editable"]
    assert result.json()["connection_id"] == ""
    assert env.client.get(URL).json()["connections"][0]["revision"] == 1
    assert (
        jira_executor.select(jira_agent_runner.load_groups()["HPC"], "codex", "").ws_token
        == group.ws_token
    )


def test_codex_review_connection_and_model_can_be_saved_without_config_file(env):
    env.as_user("carol")
    peer = FakeCodex().start()
    original = env.conf.read_bytes()
    try:
        response = env.client.post(
            URL,
            json=payload(
                executor_backend="codex",
                purpose="review",
                url=peer.url,
                token=peer.token,
                workspace_root="/review",
            ),
        )
        assert response.status_code == 200, response.text
        row = response.json()
        for purpose in ("learning", "evaluation"):
            saved = env.client.put(
                SETTINGS + purpose,
                json=values(row, model_provider="openai", model="other-model", effort="high"),
            )
            assert saved.status_code == 200, saved.text
            profile, bound = review.resolve("HPC", purpose)
            assert profile.ws_url == peer.url and bound["model"] == "other-model"
            assert peer.token not in json.dumps(bound)
        assert env.conf.read_bytes() == original
    finally:
        peer.stop()


def test_opencode_learning_reads_materials_and_produces_reviewable_proposal(
    setup, native, monkeypatch
):
    import uuid
    from pathlib import Path

    from app.modules.jira_agent.learning import repo as jira_learning_repo
    from app.modules.jira_agent.learning import runner as jira_learning_runner
    from app.modules.jira_agent.learning import service as jira_learning_service
    from tests.jira_agent.learning_helpers import uploaded_baseline

    env, _, _, _ = setup
    route(env, native, monkeypatch)
    row = connection(env)
    response = env.client.put(SETTINGS + "learning", json=values(row))
    assert response.status_code == 200, response.text

    @native.app.post("/instance/dispose")
    async def dispose():
        return True

    @native.app.get("/experimental/tool/ids")
    async def tools():
        return ["read_learning_material", "submit_review"]

    async def play(sid, body):
        folder = Path(native.sessions[sid]["directory"])
        sid_source = "skill:repository:.agents/skills/hpc-jira-agent/SKILL.md"
        call = str(uuid.uuid4())
        native.messages[sid].append(
            {
                "info": {"id": "read-review", "parentID": body["messageID"], "role": "assistant"},
                "parts": [
                    {
                        "id": call,
                        "type": "tool",
                        "tool": "read_learning_material",
                        "state": {
                            "status": "running",
                            "input": {
                                "action": "read",
                                "source_id": sid_source,
                                "offset": 0,
                                "limit": 1000,
                                "reason": "verify",
                            },
                            "metadata": {"jira_request": call},
                        },
                    }
                ],
            }
        )
        path = folder / ".jira-tools/replies" / (call + ".json")
        async with asyncio.timeout(15):
            while not path.exists():
                await asyncio.sleep(0.05)
        response = json.loads(path.read_text())
        assert response["success"], response
        observed = json.loads(response["content"][0])
        native.result = {
            "proposals": [
                {
                    "kind": "do_not_publish",
                    "title": "保留现有规则",
                    "summary": "材料已覆盖",
                    "proposed_text": "无需修改",
                    "files": [],
                    "dependencies": [],
                    "previous_id": "",
                    "applicability": "本案例",
                    "evidence_ids": [observed["evidence_id"]],
                    "evidence_notes": [],
                    "limitations": "",
                    "material_gaps": [],
                    "validation": "已读原始材料",
                }
            ]
        }
        native.complete(sid)

    native.review_handler = play
    # Drive one claimed job on a fresh runner, independently of the shared
    # website fixture's background-loop lifecycle.
    env.client.portal.call(env.client.app.state.context.jira_learning_runner.stop)
    job = jira_learning_service.create_job(
        {"username": "rm", "role": "RM"},
        "HPC",
        ["MC3-1"],
        **uploaded_baseline(),
        runner=env.client.app.state.context.jira_learning_runner,
    )["job"]
    with open_jira_agent_db() as conn:
        work = jira_learning_repo.claim_next_turn(conn)
        conn.commit()

    async def execute():
        runner = jira_learning_runner.JiraLearningRunner()
        try:
            async with asyncio.timeout(30):
                await runner._run(work["job"], work["turn"])
        finally:
            await runner.stop()

    asyncio.run(execute())
    result = env.client.get("/api/jira-agent/learning/jobs/" + job["id"]).json()
    assert result["job"]["status"] == "completed", result["job"]["error"]
    assert result["proposals"][0]["title"] == "保留现有规则"
    with open_jira_agent_db() as conn:
        assert (
            json.loads(jira_learning_repo.get_job(conn, job["id"])["executor_binding_json"])[
                "backend"
            ]
            == "opencode"
        )
    assert not list(native.root.glob("**/fix-*.patch"))


def test_opencode_evaluation_reads_evidence_and_returns_score(setup, native, monkeypatch):
    import uuid
    from pathlib import Path

    from app.modules.jira_agent.testing import runner as jira_testing_runner
    from tests.jira_agent.test_jira_testing_batch import suite, wait_suite

    env, _, _, case = setup
    route(env, native, monkeypatch)
    monkeypatch.setattr(jira_testing_runner, "SCAN_SECONDS", 0.05)
    row = connection(env)
    response = env.client.put(SETTINGS + "evaluation", json=values(row))
    assert response.status_code == 200, response.text

    @native.app.post("/instance/dispose")
    async def dispose():
        return True

    @native.app.get("/experimental/tool/ids")
    async def tools():
        return ["read_evaluation_material", "submit_review"]

    async def play(sid, body):
        folder = Path(native.sessions[sid]["directory"])
        material = json.loads((folder / "material.json").read_text())
        call = str(uuid.uuid4())
        native.messages[sid].append(
            {
                "info": {"id": "read-review", "parentID": body["messageID"], "role": "assistant"},
                "parts": [
                    {
                        "id": call,
                        "type": "tool",
                        "tool": "read_evaluation_material",
                        "state": {
                            "status": "running",
                            "input": {
                                "action": "read",
                                "source_id": material["result_source_id"],
                                "offset": 0,
                                "limit": 48000,
                                "reason": "verify",
                            },
                            "metadata": {"jira_request": call},
                        },
                    }
                ],
            }
        )
        path = folder / ".jira-tools/replies" / (call + ".json")
        async with asyncio.timeout(10):
            while not path.exists():
                await asyncio.sleep(0.05)
        response = json.loads(path.read_text())
        assert response["success"], response
        observed = json.loads(response["content"][0])
        assert observed["text"]
        native.result = {
            "summary": "交付记录符合标准",
            "critical_error": "",
            "critical_evidence_ids": [],
            "criteria": [
                {
                    "id": item["id"],
                    "level": 100,
                    "reason": "已读取对应验证",
                    "evidence_ids": [observed["evidence_id"]],
                    "blocker": "none",
                    "retry_condition": "",
                }
                for item in material["standards"]["criteria"]
            ],
        }
        native.complete(sid)

    native.review_handler = play
    batch = suite(env, [case["id"]])
    result = wait_suite(env, batch["id"], lambda item: not item["active"])
    assert result["counts"] == {"pass": 1}, result
    run = result["entries"][0]["batch"]["runs"][0]
    assert run["evaluation"]["result"]["score"]["earned"] == 100
