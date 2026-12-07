"""Real SQLite + HTTP + two local app-server peers; no Jira or GPU side effects."""

import asyncio
import copy
import json
import time
import uuid

import pytest

from app.core.config import settings
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.db_registries import init_jira_agent_db
from app.modules.jira_agent.conversations.repo import (
    machine_repo as _machine_repo,
)
from app.modules.jira_agent.conversations.repo import (
    turn_repo as _turn_repo,
)
from app.modules.jira_agent.testing import (
    evaluation_repo as evaluations,
)
from app.modules.jira_agent.testing import (
    evaluation_service as evidence,
)
from app.modules.jira_agent.testing import (
    runner as jira_testing_runner,
)
from app.modules.jira_agent.testing.domain import evaluation as grading
from app.modules.jira_agent.testing.domain import scoring
from tests.jira_agent.test_jira_agent import (
    FakeCodex,
    _done,
    _enable_deepseek,
    _preflight,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_testing import (
    BASE,
    forbid_jira,
    start,
)
from tests.jira_agent.test_jira_testing import (
    setup as setup,
)


class Evaluator(FakeCodex):
    def _result(self, ws, method, params):
        result = super()._result(ws, method, params)
        if method == "thread/resume":
            # A server request stays pending across transport reconnects.
            for target, message in getattr(self, "tool_requests", {}).values():
                if target == params["threadId"]:
                    asyncio.get_running_loop().call_soon(
                        lambda payload=message: asyncio.ensure_future(
                            self._send(params["threadId"], payload)
                        )
                    )
        return result

    async def read(self, thread, turn, arguments, **overrides):
        call = str(uuid.uuid4())
        if not hasattr(self, "tool_responses"):
            self.tool_responses = {}
            self.tool_requests = {}
        future = asyncio.get_running_loop().create_future()
        self.tool_responses[call] = future
        message = {
            "id": call,
            "method": "item/tool/call",
            "params": {
                "threadId": thread,
                "turnId": turn,
                "callId": call,
                "tool": evidence.TOOL["name"],
                "arguments": {
                    "action": "read",
                    "source_id": "",
                    "offset": 0,
                    "limit": 48000,
                    "reason": "核对交付证据",
                    **arguments,
                },
                **overrides,
            },
        }
        self.tool_requests[call] = (thread, message)
        await self._send(thread, message)
        response = await asyncio.wait_for(future, 10)
        self.tool_requests.pop(call)
        return response, json.loads(response["contentItems"][0]["text"]) if response[
            "success"
        ] else None

    async def _play(self, params, turn_id, plan):
        if plan in ("overloaded", "upstream_error"):
            self.turn_state[turn_id].update(
                status="failed",
                error={
                    "message": "Selected model is at capacity. Please try a different model."
                    if plan == "overloaded"
                    else "Usage limit reached",
                    "codexErrorInfo": "serverOverloaded"
                    if plan == "overloaded"
                    else "usageLimitExceeded",
                },
            )
            return
        if plan == "hold":
            await self._released(turn_id)
        cwd = self.thread_cwd[params["threadId"]]
        if cwd + "/input.json" in self.files:
            self.turn_state[turn_id].update(
                status="completed",
                items=[
                    {
                        "type": "agentMessage",
                        "id": "draft",
                        "text": json.dumps({"criteria": ["复现问题并提供运行证据"]}),
                    }
                ],
            )
            return
        if params.get("outputSchema") == grading.REFERENCE_SCHEMA:
            request = json.loads(params["input"][0]["text"].split("\n", 1)[1])
            source = (
                self.read_sources[params["threadId"]] if plan != "invalid" else "still-invented"
            )
            response = {
                "corrections": [
                    {**item, "evidence_id": source} for item in request["invalid_references"]
                ]
            }
            self.turn_state[turn_id].update(
                status="completed",
                items=[{"type": "agentMessage", "id": "correction", "text": json.dumps(response)}],
            )
            return
        material = json.loads(self.files[cwd + "/material.json"])
        thread = params["threadId"]
        response, _ = await self.read(thread, turn_id, {}, threadId="another-task")
        assert not response["success"]
        response, index = await self.read(thread, turn_id, {"action": "list"})
        assert response["success"]
        source = next(item["id"] for item in index["items"] if item["kind"] == "agent_artifact")
        response, observed = await self.read(thread, turn_id, {"source_id": source})
        assert response["success"] and observed["text"]
        source = observed["evidence_id"]
        if not hasattr(self, "read_sources"):
            self.read_sources = {}
        self.read_sources[thread] = source
        response = {
            "decision": "pass",
            "summary": "完成约定分析并交付运行证据。",
            "criteria": [
                {
                    "id": item["id"],
                    "status": "met",
                    "reason": "交付记录与标准相符",
                    "evidence_ids": [source],
                }
                for item in material["standards"]["criteria"]
            ],
        }
        if material["standards"].get("scoring"):
            response = {
                "summary": "按原通过标准核对完成程度。",
                "critical_error": "",
                "critical_evidence_ids": [],
                "criteria": [
                    {
                        "id": item["id"],
                        "level": 100,
                        "reason": "记录提供了该项验证",
                        "evidence_ids": [source],
                        "blocker": "none",
                        "retry_condition": "",
                    }
                    for item in material["standards"]["criteria"]
                ],
            }
            if plan == "scored_blocked":
                response["criteria"][-1].update(
                    level=None,
                    blocker="environment",
                    reason="记录显示所需数据挂载失效",
                    retry_condition="恢复所需数据挂载后重测",
                )
        if plan == "invalid":
            response["criteria"][0]["evidence_ids"] = ["invented"]
        if plan in ("invalid_partial", "unmet", "partial", "partial_invalid"):
            level = 13 if plan == "invalid_partial" else 0 if plan == "unmet" else 50
            response["summary"] = "已有进展，尚需补充验证。"
            for item in response["criteria"]:
                item.update(
                    level=level, reason="已完成代码修改；缺少运行对照，尚不能确认验证要求。"
                )
        if plan == "partial_invalid":
            response["criteria"][0]["evidence_ids"] = [
                source,
                source.rsplit(":", 1)[0] + ":wrong-hash",
            ]
        self.turn_state[turn_id].update(
            status="completed",
            items=[{"type": "agentMessage", "id": "answer", "text": json.dumps(response)}],
        )


@pytest.fixture
def grading_setup(setup, monkeypatch):
    env, root, body, case = setup
    peer = Evaluator().start()
    monkeypatch.setattr(jira_testing_runner, "SCAN_SECONDS", 0.05)
    with env.conf.open("a") as config:
        config.write(
            f"\n[jira_evaluation:HPC]\nCODEX_WS_URL = {peer.url}\nCODEX_WS_TOKEN = "
            f"{peer.token}\nWORKSPACE_ROOT = /evaluation\nMODEL = judge-"
            "model\nREASONING_EFFORT = high\nTURN_TIMEOUT_SECONDS = 120\n"
        )
    yield env, peer, root, body, case
    peer.stop()


def suite(env, ids, request=None, **choice):
    request = request or str(uuid.uuid4())
    cache = getattr(env, "suite_proofs", {})
    if request not in cache:
        cache[request] = _preflight(env, context={"kind": "suite", "case_ids": ids})
        env.suite_proofs = cache
    response = env.client.post(
        BASE + "/suites",
        json={
            "case_ids": ids,
            "agent_group": "HPC",
            "model": "tested-model",
            **cache[request],
            "request_id": request,
            **choice,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def wait_suite(env, sid, condition):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        response = env.client.get(BASE + "/suites/" + sid)
        assert response.status_code == 200, response.text
        value = response.json()
        if condition(value):
            return value
        time.sleep(0.05)
    raise AssertionError(value)


def wait_eval(env, cid, status="completed"):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        response = env.client.get(BASE + f"/runs/{cid}/evaluations")
        value = response.json()["evaluations"][0]
        if value["status"] == status:
            return value
        time.sleep(0.05)
    raise AssertionError(value)


def test_batch_uses_provider_defaults_without_changing_evaluator(grading_setup, monkeypatch):
    env, peer, _, body, case = grading_setup
    path = _enable_deepseek(env)
    other = copy.deepcopy(body)
    other["title"] = "Another input"
    other["input"]["note"] = "A second scenario"
    second = env.client.post(BASE + "/cases", json=other).json()
    calls = forbid_jira(monkeypatch)
    key = str(uuid.uuid4())
    submitted = suite(
        env, [case["id"], second["id"]], key, model_provider="deepseek", model="", effort=""
    )
    completed = wait_suite(env, submitted["id"], lambda s: not s["active"])
    assert completed["counts"] == {"pass": 2}
    for item in completed["entries"]:
        assert item["batch"]["config"]["model_provider"] == "deepseek"
        assert item["batch"]["config"]["model"] == "deepseek-flash"
        assert item["batch"]["config"]["effort"] == "high"
    assert all(
        p["modelProvider"] == "deepseek" and p["config"] == {"web_search": "disabled"}
        for p in env.fake.params("thread/start")
    )
    assert any(p["path"] == path for p in env.fake.params("fs/readFile"))
    assert all(
        p["model"] == "deepseek-flash" and p["effort"] == "high"
        for p in env.fake.params("turn/start")
    )
    assert all(
        p["model"] == "judge-model" and p["effort"] == "high" for p in peer.params("turn/start")
    )
    assert not calls
    env.fake.files.pop(path)
    assert (
        suite(env, [case["id"], second["id"]], key, model_provider="deepseek", model="", effort="")[
            "id"
        ]
        == submitted["id"]
    )
    assert env.fake.turns == 2


@pytest.mark.parametrize("kind", ["suite", "test"])
@pytest.mark.parametrize(
    "choice",
    [
        {"model_provider": "unknown"},
        {"model_provider": "deepseek", "model": "default-model"},
        {"model_provider": "deepseek", "model": "deepseek-flash", "effort": "xhigh"},
    ],
)
def test_invalid_model_selection_does_not_queue_test(setup, kind, choice):
    env, _, _, case = setup
    _enable_deepseek(env)
    context = (
        {"kind": "suite", "case_ids": [case["id"]]}
        if kind == "suite"
        else {"kind": "test", "case_id": case["id"], "version_id": case["versions"][0]["id"]}
    )
    url = "/suites" if kind == "suite" else f"/cases/{case['id']}/batches"
    response = env.client.post(
        BASE + url,
        json={
            "agent_group": "HPC",
            "case_ids": [case["id"]],
            "version_id": case["versions"][0]["id"],
            **_preflight(env, context=context),
            **choice,
        },
    )
    assert response.status_code == 400, response.text
    assert env.client.get(BASE + "/suites").json()["suites"] == []
    assert env.client.get(BASE + f"/cases/{case['id']}/batches").json()["batches"] == []
    assert not env.fake.params("thread/start")


def test_new_evaluation_completes_with_materialized_thread_required(grading_setup):
    env, peer, root, body, case = grading_setup
    cid = start(env, case)["runs"][0]["conversation_id"]
    result = wait_eval(env, cid)
    assert result["error"] == ""
    assert result["result"]["decision"] == "pass"
    assert peer.turns == env.fake.turns == 1
    assert peer.params("thread/turns/list")
    assert peer.params("thread/start")[0]["dynamicTools"] == [evidence.TOOL]
    assert peer.params("initialize")[0]["capabilities"]["experimentalApi"]
    saved = env.client.get(BASE + f"/runs/{cid}/evaluations/{result['id']}/evidence").json()
    cited = result["result"]["criteria"][0]["evidence_ids"][0]
    assert saved["sources"][0]["id"] == cited and saved["sources"][0]["text"]
    assert saved["sources"][0]["range"]["start"] == 0
    assert saved["material_reads"][-1]["evidence_id"] == cited


def test_batch_freezes_versions_uses_one_snapshot_and_recovers(grading_setup, monkeypatch):
    env, peer, root, body, case = grading_setup
    other = copy.deepcopy(body)
    other["title"] = "Second case"
    other["input"]["note"] = "another question"
    second = env.client.post(BASE + "/cases", json=other).json()
    calls = forbid_jira(monkeypatch)
    env.fake.plans = ["gate", "complete"]
    key = str(uuid.uuid4())
    submitted = suite(env, [case["id"], second["id"]], key)
    assert suite(env, [case["id"], second["id"]], key)["id"] == submitted["id"]
    changed = copy.deepcopy(body)
    changed["criteria"] = "NEW_STANDARD_AFTER_SUBMISSION"
    changed["input"]["note"] = "NEW_INPUT_AFTER_SUBMISSION"
    env.client.post(BASE + f"/cases/{case['id']}/versions", json=changed)
    value = wait_suite(env, submitted["id"], lambda s: all(item["batch"] for item in s["entries"]))
    first, next_run = [item["batch"]["runs"][0]["conversation_id"] for item in value["entries"]]
    _wait(env, first, lambda d: d["conversation"]["phase"] == "running")
    assert value["entries"][1]["batch"]["runs"][0]["status"] == "queued"
    conflict = env.client.post(
        BASE + "/suites",
        json={
            "case_ids": [case["id"]],
            "agent_group": "HPC",
            "model": "tested-model",
            "request_id": str(uuid.uuid4()),
        },
    )
    assert conflict.status_code == 409
    env.stop_site()
    env.start_site()
    env.fake.release()
    completed = wait_suite(env, submitted["id"], lambda s: not s["active"])
    assert completed["counts"] == {"pass": 2}
    assert env.fake.turns == 2 and peer.turns == 2
    assert (
        len(
            [
                p
                for p in env.fake.params("command/exec")
                if p["command"][:2] == ["python3", "-c"]
                and "knowledge pack changed during collection" in p["command"][2]
            ]
        )
        == 1
    )
    assert "NEW_STANDARD_AFTER_SUBMISSION" not in str(peer.files)
    assert "NEW_INPUT_AFTER_SUBMISSION" not in str(env.fake.files)
    assert "SECRET_REFERENCE_RESULT" not in str(env.fake.requests) + str(env.fake.files)
    assert "SECRET_REFERENCE_RESULT" in str(peer.files)
    assert all(
        p["sandbox"] == "read-only" and p["approvalPolicy"] == "never"
        for p in peer.params("thread/start")
    )
    assert all(p["model"] == "judge-model" for p in peer.params("turn/start"))
    assert not calls
    assert _wait(env, next_run, _done)["turns"][0]["post_comment"] is False


def test_manual_review_is_optional_and_invalidated_by_new_evidence(grading_setup):
    env, peer, root, body, case = grading_setup
    result = suite(env, [case["id"]])
    complete = wait_suite(env, result["id"], lambda s: not s["active"])
    run = complete["entries"][0]["batch"]["runs"][0]
    cid = run["conversation_id"]
    assert run["current"]["source"] == "ai" and run["reviews"] == []
    response = env.client.post(
        BASE + f"/runs/{cid}/review",
        json={
            "decision": "pass",
            "confirm_ai": True,
            "evaluation_id": run["evaluation"]["id"],
            "evidence_key": run["evidence_key"],
        },
    )
    assert response.status_code == 200, response.text
    manual = env.client.get(BASE + "/suites/" + result["id"]).json()
    assert manual["counts"] == {"pass": 1}
    assert manual["ai_counts"] == {"pass": 1}
    assert manual["entries"][0]["batch"]["runs"][0]["current"]["source"] == "human"
    # Re-evaluate unchanged evidence: human decision remains current.
    assert env.client.post(BASE + f"/runs/{cid}/evaluate").status_code == 200
    wait_eval(env, cid)
    assert (
        env.client.get(BASE + "/suites/" + result["id"]).json()["entries"][0]["batch"]["runs"][0][
            "current"
        ]["source"]
        == "human"
    )
    path = env.tmp / "extra.log"
    path.write_text("additional evidence")
    with open_jira_agent_db() as conn, transaction(conn):
        turn = _turn_repo.latest_turn(conn, cid)
        _machine_repo.add_file(
            conn,
            conversation_id=cid,
            turn_id=turn["id"],
            direction="output",
            source="artifact",
            name="extra.log",
            size=path.stat().st_size,
            local_path=str(path),
            sha256="new",
        )
    assert (
        env.client.post(
            BASE + f"/runs/{cid}/review",
            json={"decision": "pass", "note": "old page", "evidence_key": run["evidence_key"]},
        ).status_code
        == 409
    )
    changed = env.client.get(BASE + "/suites/" + result["id"]).json()
    assert changed["entries"][0]["batch"]["runs"][0]["current"]["decision"] == "stale"
    assert not changed["entries"][0]["batch"]["runs"][0]["reviews"][0]["current"]


def test_failed_grading_retries_without_running_experiment_and_resumes(grading_setup):
    env, peer, root, body, case = grading_setup
    peer.plans = ["invalid", "invalid", "hold"]
    batch = start(env, case)
    cid = batch["runs"][0]["conversation_id"]
    failed = wait_eval(env, cid, "failed")
    assert "纠错后仍未找到已读取的证据" in failed["error"]
    assert env.client.post(BASE + f"/runs/{cid}/evaluate").status_code == 200
    deadline = time.monotonic() + 10
    while peer.turns < 3 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert peer.turns == 3
    env.stop_site()
    env.start_site()
    peer.release()
    completed = wait_eval(env, cid)
    assert completed["result"]["decision"] == "pass"
    assert env.fake.turns == 1 and peer.turns == 3
    assert len(env.client.get(BASE + f"/runs/{cid}/evaluations").json()["evaluations"]) == 2
    assert failed["error"] in peer.params("turn/start")[-1]["input"][0]["text"]


@pytest.mark.parametrize("plan", ["invalid", "partial_invalid"])
def test_reference_correction_preserves_verdict_and_analysis(grading_setup, plan):
    env, peer, _, _, case = grading_setup
    peer.plans = [plan, "complete"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    completed = wait_eval(env, cid)
    calls = peer.params("turn/start")
    assert len(calls) == 2 and calls[0]["threadId"] == calls[1]["threadId"]
    assert calls[0]["outputSchema"] == scoring.schema()
    assert calls[1]["outputSchema"] == grading.REFERENCE_SCHEMA
    assert env.fake.turns == 1
    with open_jira_agent_db() as conn:
        row = evaluations.latest(conn, cid)
    material = json.loads(row["material_json"])
    original = material["reference_correction"]["value"]
    value = completed["result"]
    assert value["decision"] == ("partial" if plan == "partial_invalid" else "pass")
    assert value["summary"] == original["summary"]
    for before, after in zip(original["criteria"], value["criteria"], strict=False):
        assert {k: v for k, v in before.items() if k != "evidence_ids"} == {
            k: v for k, v in after.items() if k not in ("evidence_ids", "status")
        }
        assert len(before["evidence_ids"]) == len(after["evidence_ids"])
        assert all(ref == peer.read_sources[calls[0]["threadId"]] for ref in after["evidence_ids"])
    assert len(env.client.get(BASE + f"/runs/{cid}/evaluations").json()["evaluations"]) == 1


@pytest.mark.parametrize("phase", ["starting", "running"])
def test_reference_correction_resumes_without_repeating_turn(grading_setup, phase):
    env, peer, _, _, case = grading_setup
    peer.plans = ["invalid", "hold"]
    peer.turn_start_delay = 0.8 if phase == "starting" else 0
    cid = start(env, case)["runs"][0]["conversation_id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with open_jira_agent_db() as conn:
            row = evaluations.latest(conn, cid)
        if "reference_correction" in json.loads(row["material_json"]) and row["phase"] == phase:
            break
        time.sleep(0.02)
    assert row["phase"] == phase and "reference_correction" in json.loads(row["material_json"])
    started = row["started_at"]
    env.stop_site()
    env.start_site()
    peer.release()
    assert wait_eval(env, cid)["result"]["decision"] == "pass"
    assert peer.turns == 2 and env.fake.turns == 1
    with open_jira_agent_db() as conn:
        assert evaluations.latest(conn, cid)["started_at"] == started


def test_reference_correction_does_not_restart_on_capacity_failure(grading_setup, monkeypatch):
    env, peer, _, _, case = grading_setup
    monkeypatch.setattr(jira_testing_runner, "OVERLOAD_RETRY_DELAYS", (0, 0))
    peer.plans = ["invalid", "overloaded"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    failed = wait_eval(env, cid, "failed")
    assert "serverOverloaded" in failed["error"]
    assert failed["result"] == {} and peer.turns == 2 and env.fake.turns == 1


@pytest.mark.parametrize("changed_material", [False, True])
def test_invalid_level_is_rejected_and_retry_accepts_partial_progress(
    grading_setup, changed_material
):
    env, peer, _, body, case = grading_setup
    body = copy.deepcopy(body)
    body["criteria"] = "完整重复验证\n说明有效样本与结论范围\n如实列出待补测项"
    updated = env.client.post(BASE + f"/cases/{case['id']}/versions", json=body)
    assert updated.status_code == 200
    case = updated.json()
    peer.plans = ["invalid_partial", "partial", "partial"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    failed = wait_eval(env, cid, "failed")
    error = "评分输出格式错误（分值只允许 0/25/50/75/100 或待判定）：criteria.0.level"
    assert failed["error"] == error and failed["result"] == {}
    assert peer.turns == env.fake.turns == 1
    original_turns = _wait(env, cid, _done)["turns"]
    if changed_material:
        path = env.tmp / "supplement.log"
        path.write_text("Additional evidence after failed evaluation")
        with open_jira_agent_db() as conn, transaction(conn):
            _machine_repo.add_file(
                conn,
                conversation_id=cid,
                turn_id=original_turns[-1]["id"],
                direction="output",
                source="artifact",
                name=path.name,
                size=path.stat().st_size,
                local_path=str(path),
                sha256="new-evidence",
            )
    assert env.client.post(BASE + f"/runs/{cid}/evaluate").status_code == 200
    completed = wait_eval(env, cid)
    prompt = peer.params("turn/start")[-1]["input"][0]["text"]
    assert (error in prompt) is not changed_material
    assert completed["snapshot"] == failed["snapshot"]
    assert completed["result"]["decision"] == "partial"
    assert len(completed["result"]["criteria"]) == 3
    assert {item["status"] for item in completed["result"]["criteria"]} == {"partial"}
    assert all(item["evidence_ids"] for item in completed["result"]["criteria"])
    assert env.fake.turns == 1 and peer.turns == 2
    assert _wait(env, cid, _done)["turns"] == original_turns
    assert env.client.get(BASE + f"/runs/{cid}/evaluations").json()["evaluations"][1] == failed
    assert peer.params("turn/start")[-1]["outputSchema"] == scoring.schema()
    # A new review after a valid verdict must not inherit an older failure.
    assert env.client.post(BASE + f"/runs/{cid}/evaluate").status_code == 200
    assert wait_eval(env, cid)["result"]["decision"] == "partial"
    assert error not in peer.params("turn/start")[-1]["input"][0]["text"]
    assert env.fake.turns == 1 and peer.turns == 3


def test_capacity_retry_keeps_model_standards_and_analysis(grading_setup, monkeypatch):
    env, peer, _, _, case = grading_setup
    monkeypatch.setattr(jira_testing_runner, "OVERLOAD_RETRY_DELAYS", (0, 0))
    peer.plans = ["overloaded", "overloaded", "complete"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    completed = wait_eval(env, cid)
    assert completed["result"]["decision"] == "pass"
    assert completed["error"] == ""
    assert peer.turns == 3 and env.fake.turns == 1
    assert len(peer.params("thread/start")) == 3
    assert all(
        p["model"] == "judge-model" and p["sandbox"] == "read-only"
        for p in peer.params("thread/start")
    )
    assert all(
        p["model"] == "judge-model" and p["effort"] == "high" for p in peer.params("turn/start")
    )
    assert len(env.client.get(BASE + f"/runs/{cid}/evaluations").json()["evaluations"]) == 1
    with open_jira_agent_db() as conn:
        saved = evaluations.latest(conn, cid)
    assert saved["retry_count"] == 2 and saved["retry_at"] == ""
    assert completed["snapshot"] == json.loads(saved["snapshot_json"])


def test_capacity_backoff_survives_restart_and_does_not_block_other_cases(
    grading_setup, monkeypatch
):
    env, peer, _, body, case = grading_setup
    monkeypatch.setattr(jira_testing_runner, "OVERLOAD_RETRY_DELAYS", (60,))
    peer.plans = ["overloaded", "complete", "complete"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    pending = wait_eval(env, cid, "queued")
    assert "60 秒后自动重试" in pending["error"]
    with open_jira_agent_db() as conn:
        before = evaluations.latest(conn, cid)
    assert before["retry_count"] == 1 and before["retry_at"]
    assert before["thread_id"] == before["turn_id"] == ""
    env.stop_site()
    env.start_site()
    assert wait_eval(env, cid, "queued")["id"] == pending["id"]
    assert peer.turns == 1
    other = copy.deepcopy(body)
    other.update(title="Other case during capacity backoff")
    other["input"]["note"] = "Another independent input"
    second = env.client.post(BASE + "/cases", json=other).json()
    second_cid = start(env, second)["runs"][0]["conversation_id"]
    assert wait_eval(env, second_cid)["result"]["decision"] == "pass"
    assert wait_eval(env, cid, "queued")["id"] == pending["id"]
    assert peer.turns == 2

    # Editing a case or the default model cannot alter a scheduled evaluation.
    changed = copy.deepcopy(body)
    changed["criteria"] = "Changed after evaluation was queued"
    env.client.post(BASE + f"/cases/{case['id']}/versions", json=changed)
    env.conf.write_text(
        env.conf.read_text().replace("MODEL = judge-model", "MODEL = changed-model")
    )
    with open_jira_agent_db() as conn, transaction(conn):
        evaluations.update(conn, before["id"], retry_at="2000-01-01 00:00:00")
    completed = wait_eval(env, cid)
    assert completed["snapshot"] == pending["snapshot"]
    assert completed["config"]["model"] == "judge-model"
    assert peer.params("turn/start")[-1]["model"] == "judge-model"
    assert peer.turns == 3 and env.fake.turns == 2
    with open_jira_agent_db() as conn:
        after = evaluations.latest(conn, cid)
    assert after["started_at"] == before["started_at"]
    assert after["evidence_key"] == before["evidence_key"]


@pytest.mark.parametrize(
    "plan,delays,attempts,message",
    [
        ("overloaded", (0, 0), 3, "自动重试 2 次仍未成功"),
        ("overloaded", (120,), 1, "初评超时"),
        ("upstream_error", (0, 0), 1, "Usage limit reached"),
        ("invalid", (0, 0), 2, "纠错后仍未找到已读取的证据"),
    ],
)
def test_capacity_retry_is_bounded_and_only_for_explicit_overload(
    grading_setup, monkeypatch, plan, delays, attempts, message
):
    env, peer, _, _, case = grading_setup
    monkeypatch.setattr(jira_testing_runner, "OVERLOAD_RETRY_DELAYS", delays)
    peer.plans = [plan] * attempts
    cid = start(env, case)["runs"][0]["conversation_id"]
    failed = wait_eval(env, cid, "failed")
    assert message in failed["error"]
    assert peer.turns == attempts and env.fake.turns == 1
    assert failed["result"] == {}


def test_stop_only_cancels_queued_and_missing_criteria_needs_manual_evaluation(grading_setup):
    env, peer, root, body, case = grading_setup
    other = copy.deepcopy(body)
    other.update(title="no criteria", criteria="")
    second = env.client.post(BASE + "/cases", json=other).json()
    env.fake.plans = ["gate"]
    submitted = suite(env, [second["id"], case["id"]])
    ready = wait_suite(
        env,
        submitted["id"],
        lambda s: (
            s["entries"][0]["batch"] and s["entries"][0]["batch"]["runs"][0]["status"] == "running"
        ),
    )
    cid = ready["entries"][0]["batch"]["runs"][0]["conversation_id"]
    stopped = env.client.post(BASE + f"/suites/{submitted['id']}/stop").json()
    assert stopped["entries"][0]["batch"]["runs"][0]["status"] == "running"
    assert stopped["entries"][1]["batch"]["runs"][0]["status"] == "cancelled"
    env.fake.release()
    wait_suite(env, submitted["id"], lambda s: not s["active"])
    evaluation = wait_eval(env, cid, "skipped")
    assert evaluation["error"] == "未设置通过标准" and peer.turns == 0
    assert (
        env.client.post(
            BASE + f"/runs/{cid}/review",
            json={"decision": "pass", "note": "人工核对了运行和交付记录"},
        ).status_code
        == 200
    )
    final = env.client.get(BASE + f"/suites/{submitted['id']}").json()
    assert final["counts"] == {"pass": 1, "cancelled": 1}
    assert final["reviewed"] == 1 and not final["active"]


def test_manual_evaluation_before_ai_completion_survives_and_can_be_updated(grading_setup):
    env, peer, root, body, case = grading_setup
    peer.plans = ["hold"]
    submitted = suite(env, [case["id"]])
    running = wait_suite(env, submitted["id"], lambda s: s["phase"] == "evaluating")
    cid = running["entries"][0]["batch"]["runs"][0]["conversation_id"]
    wait_eval(env, cid, "running")
    assert running["finished"] == 1 and running["evaluated"] == 0
    review = env.client.post(
        BASE + f"/runs/{cid}/review", json={"decision": "partial", "note": "缺少独立验证"}
    )
    assert review.status_code == 200, review.text
    before = env.client.get(BASE + "/suites/" + submitted["id"]).json()
    assert before["counts"] == {"partial": 1} and before["reviewed"] == 1
    peer.release()
    completed = wait_suite(env, submitted["id"], lambda s: not s["active"])
    assert completed["phase"] == "completed" and completed["evaluated"] == 1
    assert completed["counts"] == {"partial": 1} and completed["ai_counts"] == {"pass": 1}
    assert (
        env.client.post(
            BASE + f"/runs/{cid}/review",
            json={"decision": "fail", "note": "重新检查后，结论缺少证据"},
        ).status_code
        == 200
    )
    final = env.client.get(BASE + "/suites/" + submitted["id"]).json()
    assert final["counts"] == {"fail": 1} and final["reviewed"] == 1
    assert len(final["entries"][0]["batch"]["runs"][0]["reviews"]) == 2


def test_manual_evaluation_works_when_ai_fails(grading_setup):
    env, peer, root, body, case = grading_setup
    peer.plans = ["invalid", "invalid"]
    submitted = suite(env, [case["id"]])
    completed = wait_suite(env, submitted["id"], lambda s: not s["active"])
    cid = completed["entries"][0]["batch"]["runs"][0]["conversation_id"]
    assert completed["counts"] == {"evaluation_failed": 1}
    assert completed["phase"] == "completed" and completed["reviewed"] == 0
    assert (
        env.client.post(
            BASE + f"/runs/{cid}/review", json={"decision": "pass", "note": "已人工核对标准和交付"}
        ).status_code
        == 200
    )
    final = env.client.get(BASE + "/suites/" + submitted["id"]).json()
    assert final["counts"] == {"pass": 1} and final["ai_counts"] == {"evaluation_failed": 1}


@pytest.mark.parametrize("repeated", [False, True])
def test_old_single_case_runs_are_visible_in_batch_records(setup, repeated):
    env, root, body, case = setup
    batch = start(env, case)
    cid = batch["runs"][0]["conversation_id"]
    _wait(env, cid, _done)
    if repeated:
        other = start(env, case)
        _wait(env, other["runs"][0]["conversation_id"], _done)
        with open_jira_agent_db() as conn, transaction(conn):
            conn.execute(
                "UPDATE jira_test_runs SET batch_id=?,ordinal=2 WHERE batch_id=?",
                (batch["id"], other["id"]),
            )
            conn.execute("DELETE FROM jira_test_batches WHERE id=?", (other["id"],))
    records = env.client.get(BASE + "/suites").json()["suites"]
    assert len(records) == 1
    assert records[0]["id"] == "legacy:" + batch["id"]
    assert records[0]["executor_backend"] == batch["config"]["executor_backend"] == "codex"
    assert "config_json" not in records[0]
    assert records[0]["entries"][0]["batch"]["runs"][0]["conversation_id"] == cid
    assert records[0]["total"] == records[0]["finished"] == (2 if repeated else 1)
    assert "preparing" not in records[0]["counts"]
    assert env.client.get(BASE + "/suites/" + records[0]["id"]).status_code == 200


def test_standard_update_import_is_explicit_and_historical_snapshot_stays(setup):
    env, root, body, case = setup
    batch = start(env, case)
    cid = batch["runs"][0]["conversation_id"]
    draft = copy.deepcopy(body)
    draft.update(criteria="new criterion", package_import=True)
    assert env.client.post(BASE + "/cases", json=draft).status_code == 409
    draft["import_update"] = case["id"]
    updated = env.client.post(BASE + "/cases", json=draft)
    assert updated.status_code == 200, updated.text
    assert updated.json()["id"] == case["id"] and len(updated.json()["versions"]) == 2
    assert (
        env.client.get(BASE + f"/runs/{cid}/evaluations").json()["evaluations"][0]["snapshot"][
            "criteria"
        ][0]["text"]
        == body["criteria"]
    )
    env.as_user("alice")
    assert env.client.get(BASE + "/suites").status_code == 403
    assert env.client.get(BASE + f"/runs/{cid}/evaluations").status_code == 403
    assert env.client.post(BASE + f"/runs/{cid}/evaluate").status_code == 403


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "invented", "false_pass", "incomplete", "hidden_failure"]
)
def test_invalid_ai_verdicts_are_not_saved(change):
    snapshot = {"criteria": [{"id": "C1", "text": "reproduce"}, {"id": "C2", "text": "deliver"}]}
    material = {
        "sources": [{"id": "log", "text": "measured"}],
        "status": "completed",
        "delivery_status": "complete",
    }
    value = {
        "decision": "pass",
        "summary": "done",
        "criteria": [
            {"id": c["id"], "status": "met", "reason": "evidence", "evidence_ids": ["log"]}
            for c in snapshot["criteria"]
        ],
    }
    if change == "missing":
        value["criteria"].pop()
    if change == "duplicate":
        value["criteria"][1]["id"] = "C1"
    if change == "invented":
        value["criteria"][1]["evidence_ids"] = ["absent"]
    if change == "false_pass":
        value["criteria"][1]["status"] = "unknown"
    if change == "incomplete":
        material["delivery_status"] = "incomplete"
    if change == "hidden_failure":
        value["criteria"][1]["status"] = "unmet"
        value["decision"] = "unknown"
    with pytest.raises(ValueError):
        grading.validate(json.dumps(value), snapshot, material)


@pytest.mark.parametrize(
    "change", ["none", "unread", "unknown", "missing", "duplicate", "extra_verdict"]
)
def test_reference_correction_only_accepts_complete_read_evidence_mapping(change):
    valid = "agent:artifact:jaf_example:excerpt:8042f0da4989d8d17880"
    invalid = "agent:artifact:jaf_example:excerpt:1dc2df72a61031e82f6e"
    snapshot = {"criteria": [{"id": "C1", "text": "复现并验证输出"}]}
    material = {
        "sources": [
            {"id": valid, "name": "md_ab_original.log", "text": "Measured timings"},
            {"id": "unread", "name": "unread.log", "text": ""},
        ],
        "status": "completed",
        "delivery_status": "complete",
    }
    value = {
        "decision": "partial",
        "summary": "复现已完成，输出验证仍缺失。",
        "criteria": [
            {
                "id": "C1",
                "status": "partial",
                "reason": "程序未比较计算结果。",
                "evidence_ids": [valid, invalid],
            }
        ],
    }
    with pytest.raises(grading.EvidenceReferenceError) as error:
        grading.validate(json.dumps(value), snapshot, material)
    correction = {"value": error.value.value, "references": error.value.references}
    response = {
        "corrections": [{"criterion_id": "C1", "invalid_id": invalid, "evidence_id": valid}]
    }
    if change in ("unread", "unknown"):
        response["corrections"][0]["evidence_id"] = change
    if change == "missing":
        response["corrections"] = []
    if change == "duplicate":
        response["corrections"] *= 2
    if change == "extra_verdict":
        response["decision"] = "pass"
    before = copy.deepcopy(value)
    if change == "none":
        result = grading.correct_references(json.dumps(response), correction, snapshot, material)
        expected = copy.deepcopy(value)
        expected["criteria"][0]["evidence_ids"] = [valid, valid]
        assert result == expected
    else:
        with pytest.raises(ValueError):
            grading.correct_references(json.dumps(response), correction, snapshot, material)
    assert value == before


def test_reference_error_does_not_mask_contradictory_verdict():
    snapshot = {"criteria": [{"id": "C1", "text": "复现"}]}
    material = {"sources": [], "status": "completed", "delivery_status": "complete"}
    value = {
        "decision": "pass",
        "summary": "done",
        "criteria": [
            {"id": "C1", "status": "unmet", "reason": "缺少验证", "evidence_ids": ["invented"]}
        ],
    }
    with pytest.raises(ValueError, match="不能判定通过") as error:
        grading.validate(json.dumps(value), snapshot, material)
    assert not isinstance(error.value, grading.EvidenceReferenceError)


@pytest.mark.parametrize(
    "statuses,decision,accepted",
    [
        (["partial", "partial", "partial"], "partial", True),
        (["met", "partial"], "partial", True),
        (["met", "unmet"], "partial", True),
        (["met", "unknown"], "partial", True),
        (["partial", "unmet"], "partial", True),
        (["partial", "unmet"], "fail", True),  # Evidence can still disprove the core conclusion.
        (["partial", "unknown"], "unknown", True),
        (["unmet", "unknown"], "unknown", False),
        (["met", "partial"], "pass", False),
        (["unmet", "unmet"], "partial", False),
        (["unknown", "unknown"], "partial", False),
        (["met", "met"], "partial", False),
        (["met", "met"], "pass", True),
        (["unmet", "unmet"], "fail", True),
        (["unknown", "unknown"], "unknown", True),
    ],
)
def test_partial_progress_keeps_evidence_and_overall_decision_consistent(
    statuses, decision, accepted
):
    snapshot = {
        "criteria": [{"id": f"C{i}", "text": "复现并提供完整验证"} for i in range(len(statuses))]
    }
    material = {
        "sources": [{"id": "log", "text": "运行结果及验证记录"}],
        "status": "completed",
        "delivery_status": "complete",
    }
    value = {
        "decision": decision,
        "summary": "按证据说明进展、缺项和关键结论。",
        "criteria": [
            {
                "id": criterion["id"],
                "status": status,
                "reason": "已完成复现，完整验证待补充。",
                "evidence_ids": ["log"],
            }
            for criterion, status in zip(snapshot["criteria"], statuses, strict=False)
        ],
    }
    if accepted:
        assert grading.validate(json.dumps(value), snapshot, material) == value
    else:
        with pytest.raises(ValueError):
            grading.validate(json.dumps(value), snapshot, material)


def test_restart_during_ambiguous_turn_start_does_not_grade_twice(grading_setup):
    env, peer, root, body, case = grading_setup
    peer.turn_start_delay = 0.8
    cid = start(env, case)["runs"][0]["conversation_id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with open_jira_agent_db() as conn:
            row = evaluations.latest(conn, cid)
        if row["phase"] == "starting":
            break
        time.sleep(0.02)
    assert row["phase"] == "starting" and row["turn_id"] == ""
    env.stop_site()
    env.start_site()
    assert wait_eval(env, cid)["result"]["decision"] == "pass"
    assert peer.turns == env.fake.turns == 1


def test_simultaneous_submission_is_idempotent_and_preparation_can_retry(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    env, root, body, case = setup
    monkeypatch.setattr(jira_testing_runner, "SCAN_SECONDS", 0.05)
    # Failure happens before any queued analysis is created.
    (root / "AGENTS.md").unlink()
    key = str(uuid.uuid4())
    # Both concurrent submissions refer to the same completed preflight, as a double click does.
    env.suite_proofs = {key: _preflight(env, context={"kind": "suite", "case_ids": [case["id"]]})}
    with ThreadPoolExecutor(max_workers=2) as pool:
        submitted = list(pool.map(lambda _: suite(env, [case["id"]], key), range(2)))
    assert submitted[0]["id"] == submitted[1]["id"]
    sid = submitted[0]["id"]
    failed = wait_suite(env, sid, lambda s: s["status"] == "failed")
    assert not failed["active"] and failed["entries"][0]["batch"] is None
    assert env.fake.turns == 0
    (root / "AGENTS.md").write_text("# Restored identity")
    assert env.client.post(BASE + f"/suites/{sid}/retry").status_code == 200
    finished = wait_suite(env, sid, lambda s: not s["active"])
    assert finished["entries"][0]["batch"] and env.fake.turns == 1
    assert finished["counts"] == {
        "evaluation_failed": 1
    }  # Missing evaluator config isn't an analysis failure.


@pytest.mark.parametrize(
    "backend,status", [("codex", "preparing"), ("opencode", "failed"), ("", "stopped")]
)
def test_suite_backend_is_read_from_snapshot_without_a_session(setup, monkeypatch, backend, status):
    env, _, _, case = setup
    env.stop_site()
    monkeypatch.setattr(settings, "jira_testing_runner_enabled", False)
    env.start_site()
    submitted = suite(env, [case["id"]])
    assert submitted["executor_backend"] == "codex"
    # Simulate saved snapshots, including one predating executor selection.
    config = {"executor_backend": backend} if backend else {}
    config["internal_only"] = "DO_NOT_EXPOSE_SUITE_CONFIG"
    with open_jira_agent_db() as conn, transaction(conn):
        conn.execute(
            "UPDATE jira_test_suites SET config_json=?,status=? WHERE id=?",
            (json.dumps(config), status, submitted["id"]),
        )
    response = env.client.get(BASE + "/suites/" + submitted["id"])
    assert response.status_code == 200
    assert response.json()["executor_backend"] == backend
    assert response.json()["entries"][0]["batch"] is None
    assert "config_json" not in response.json() and config["internal_only"] not in response.text
    assert env.client.get(BASE + "/suites").json()["suites"][0]["executor_backend"] == backend
    assert env.fake.turns == 0


def test_cancel_before_preparation_stays_cancelled_on_restart(setup, monkeypatch):
    env, root, body, case = setup
    env.stop_site()
    monkeypatch.setattr(settings, "jira_testing_runner_enabled", False)
    env.start_site()
    submitted = suite(env, [case["id"]])
    stopped = env.client.post(BASE + f"/suites/{submitted['id']}/stop").json()
    assert stopped["finished"] == 1 and stopped["counts"] == {"cancelled": 1}
    env.stop_site()
    monkeypatch.setattr(settings, "jira_testing_runner_enabled", True)
    env.start_site()
    assert env.client.get(BASE + f"/suites/{submitted['id']}").json()["status"] == "stopped"
    assert env.fake.turns == 0


def test_evaluator_cannot_be_the_analysis_service(grading_setup):
    env, peer, root, body, case = grading_setup
    config = env.conf.read_text().replace(peer.url, env.fake.url)
    env.conf.write_text(config)
    cid = start(env, case)["runs"][0]["conversation_id"]
    failed = wait_eval(env, cid, "failed")
    assert "独立" in failed["error"]
    assert env.fake.turns == 1 and peer.turns == 0


def test_builtin_standard_changes_are_packaged_without_overwriting_local_edits(
    tmp_path, monkeypatch
):
    from app.modules.jira_agent.testing import builtins, service
    from app.modules.jira_agent.testing.domain import catalog
    from tests.jira_agent.test_jira_test_builtins import write_case

    root = tmp_path / "cases"
    path = write_case(root)
    monkeypatch.setattr(settings, "jira_testing_cases_dir", root)
    monkeypatch.setattr(settings, "jira_agent_database_url", f"sqlite:///{tmp_path / 'cases.db'}")
    (path / "review.json").write_text(json.dumps({"criteria": "C1", "reference": ""}))
    assert builtins.initialize() == ""
    with open_jira_agent_db() as conn:
        cid = conn.execute("SELECT id FROM jira_test_cases").fetchone()[0]
    before = service.detail(cid)
    (path / "review.json").write_text(json.dumps({"criteria": "C2", "reference": "checked"}))
    assert builtins.initialize() == ""
    updated = service.detail(cid)
    assert updated["versions"][0]["input_sha256"] == before["versions"][0]["input_sha256"]
    assert updated["versions"][0]["criteria"] == "C2"
    assert catalog.load(root)[0]["body"]["reference"] == "checked"
    body = updated["versions"][0]
    body["criteria"] = "human change"
    service.save({"username": "rm"}, body, cid)
    (path / "review.json").write_text(json.dumps({"criteria": "C3", "reference": ""}))
    assert builtins.initialize() == ""
    assert service.detail(cid)["versions"][0]["criteria"] == "human change"
    assert service.detail(cid)["builtin"]["update_available"]


def test_existing_manual_reviews_survive_schema_upgrade(setup):
    env, root, body, case = setup
    cid = start(env, case)["runs"][0]["conversation_id"]
    _wait(env, cid, _done)
    assert (
        env.client.post(
            BASE + f"/runs/{cid}/review", json={"decision": "pass", "note": "legacy review"}
        ).status_code
        == 200
    )
    env.stop_site()
    with open_jira_agent_db() as conn:
        # Restore the previous table definition, then run the actual migration.
        saved = [tuple(row) for row in conn.execute("SELECT * FROM jira_test_reviews")]
        conn.executescript("""DROP TABLE jira_test_review_links;
            DROP TABLE jira_test_reviews;
            CREATE TABLE jira_test_reviews (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES jira_test_runs(conversation_id),
                decision TEXT NOT NULL CHECK(
                    decision IN ('pass','partial','fail','environment','platform','cancelled')
                ),
                note TEXT NOT NULL, reviewer TEXT NOT NULL, created_at TEXT NOT NULL);
        """)
        conn.executemany("INSERT INTO jira_test_reviews VALUES(?,?,?,?,?,?)", saved)
        conn.commit()
        init_jira_agent_db(conn)
        assert [tuple(row) for row in conn.execute("SELECT * FROM jira_test_reviews")] == saved
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        conn.execute("UPDATE jira_test_reviews SET decision='unknown'")
        conn.commit()
    env.start_site()


def test_criteria_draft_is_not_saved_or_sent_to_analysis(grading_setup):
    env, peer, root, body, case = grading_setup
    response = env.client.post(
        BASE + "/criteria/draft",
        json={"agent_group": "HPC", "input": body["input"], "reference": body["reference"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["criteria"] == "复现问题并提供运行证据"
    assert env.fake.turns == 0
    saved = env.client.get(BASE + "/cases/" + case["id"]).json()
    assert len(saved["versions"]) == 1 and saved["versions"][0]["criteria"] == body["criteria"]
    assert peer.params("thread/start")[0]["sandbox"] == "read-only"
