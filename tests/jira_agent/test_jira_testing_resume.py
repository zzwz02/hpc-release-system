"""Manual test recovery through the real queue, protocol peer and evaluation flow."""

import json
from types import SimpleNamespace

import pytest

from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.modules.jira_agent.conversations.repo import (
    machine_repo as _machine_repo,
)
from app.modules.jira_agent.conversations.repo import (
    turn_repo as _turn_repo,
)
from app.modules.jira_agent.conversations.runner import (
    models as runner_models,
)
from app.modules.jira_agent.conversations.runner import (
    scheduler as runner_scheduler,
)
from tests.jira_agent.test_jira_agent import (
    _done,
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
from tests.jira_agent.test_jira_testing_batch import (
    grading_setup as grading_setup,
)
from tests.jira_agent.test_jira_testing_batch import (
    suite,
    wait_eval,
    wait_suite,
)

agent = SimpleNamespace(
    create_machine=_machine_repo.create_machine,
    update_turn=_turn_repo.update_turn,
)


def resume(env, cid, turn):
    return env.client.post(BASE + f"/runs/{cid}/resume", json={"turn_id": turn["id"]})


@pytest.mark.parametrize(
    "plan", ["capacity_after_tool", "stream_error", "auth_error", "invalid_result"]
)
def test_manual_resume_preserves_context_and_regrades_without_duplicate_runs(
    grading_setup, monkeypatch, plan
):
    env, peer, root, body, case = grading_setup
    calls = forbid_jira(monkeypatch)
    env.fake.plans = [plan] * (2 if plan == "invalid_result" else 1)
    batch = suite(env, [case["id"]])
    value = wait_suite(env, batch["id"], lambda s: not s["active"])
    run = value["entries"][0]["batch"]["runs"][0]
    cid = run["conversation_id"]
    initial = _wait(env, cid, _done)
    failed = initial["turns"][-1]
    assert failed["status"] == "failed" and run["can_resume"]
    assert failed["failure_kind"] == ("response" if plan == "invalid_result" else "model")
    previous = wait_eval(env, cid, "skipped")
    writes = len(env.fake.params("fs/writeFile"))
    # A deployed skill update must not replace the snapshot in this workspace.
    (root / "AGENTS.md").write_text("NEW_DEPLOYED_RULE")
    env.fake.plans = ["complete"]
    request = resume(env, cid, failed)
    assert request.status_code == 200, request.text
    assert resume(env, cid, failed).json() == request.json()
    completed = _wait(env, cid, _done)
    result = wait_eval(env, cid)
    value = wait_suite(env, batch["id"], lambda s: not s["active"])
    assert value["total"] == value["finished"] == 1
    assert value["counts"] == {"pass": 1}
    run = value["entries"][0]["batch"]["runs"][0]
    assert run["resume_count"] == 1 and not run["can_resume"]
    assert completed["turns"][0] == failed
    assert len(completed["turns"]) == 2
    assert completed["turns"][1]["status"] == "completed"
    assert completed["conversation"]["thread_id"] == initial["conversation"]["thread_id"]
    assert completed["conversation"]["workspace"] == initial["conversation"]["workspace"]
    assert env.fake.threads == 1 and env.fake.turns == (3 if plan == "invalid_result" else 2)
    assert len(env.fake.params("fs/writeFile")) == writes
    assert result["snapshot"] == previous["snapshot"]
    assert result["id"] != previous["id"]
    final = env.fake.params("turn/start")[-1]
    assert final["model"] == "tested-model"
    assert final["outputSchema"] == env.fake.params("turn/start")[0]["outputSchema"]
    assert "不重复启动" in json.dumps(final, ensure_ascii=False)
    prompt = final["input"][0]["text"]
    assert failed["error"] in prompt
    assert ("不重复已完成的实验" in prompt) == (plan == "invalid_result")
    assert "REVIEW_ONLY_CRITERIA" not in json.dumps(final)
    assert "SECRET_REFERENCE_RESULT" not in json.dumps(final)
    assert not calls and not env.jira.comments
    assert resume(env, cid, completed["turns"][-1]).status_code == 409


def test_running_remote_is_adopted_and_survives_site_restart(setup):
    env, _, _, case = setup
    env.fake.plans = ["gate"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    active = _wait(env, cid, lambda d: d["conversation"]["phase"] == "running")
    turn = active["turns"][-1]
    # Emulate a previously exhausted transport recovery while the remote experiment lives on.
    env.stop_site()
    with open_jira_agent_db() as conn, transaction(conn):
        agent.update_turn(
            conn, turn["id"], status="failed", failure_kind="model", error="Codex connection lost"
        )
    env.start_site()
    assert resume(env, cid, turn).status_code == 200
    _wait(env, cid, lambda d: d["conversation"]["phase"] == "running")
    assert env.fake.turns == 1
    assert not env.fake.params("turn/interrupt")
    env.stop_site()
    env.start_site()
    env.fake.release()
    done = _wait(env, cid, _done)
    assert done["turns"][-1]["status"] == "completed"
    assert env.fake.turns == 1
    assert (
        len(env.client.get(BASE + f"/cases/{case['id']}/batches").json()["batches"][0]["runs"]) == 1
    )


@pytest.mark.parametrize("damage", ["workspace", "skill"])
def test_missing_or_changed_workspace_does_not_start_another_experiment(setup, damage):
    env, _, _, case = setup
    env.fake.plans = ["stream_error"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    failed = _wait(env, cid, _done)
    root = failed["conversation"]["workspace"]
    if damage == "workspace":
        env.fake.files.pop(root + "/issue.json")
    else:
        env.fake.files[root + "/AGENTS.md"] = b"changed"
    assert resume(env, cid, failed["turns"][-1]).status_code == 200
    done = _wait(env, cid, _done)
    assert done["turns"][-1]["status"] == "failed"
    assert "请重新运行测试" in done["turns"][-1]["error"]
    assert env.fake.turns == 1


def test_resume_permissions_cancellation_and_stale_requests(setup):
    env, _, _, case = setup
    env.fake.plans = ["stream_error"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    failed = _wait(env, cid, _done)["turns"][-1]
    env.as_user("alice")
    assert resume(env, cid, failed).status_code == 403
    env.as_user("carol")
    assert resume(env, cid, {"id": "stale"}).status_code == 409
    env.fake.plans = ["hold"]
    assert resume(env, cid, failed).status_code == 200
    _wait(env, cid, lambda d: d["conversation"]["phase"] == "running")
    assert env.client.post(f"/api/jira-agent/conversations/{cid}/cancel").status_code == 200
    done = _wait(env, cid, _done)
    assert done["turns"][-1]["status"] == "cancelled"
    cancelled = done["turns"][-1]
    env.as_user("alice")
    assert resume(env, cid, cancelled).status_code == 403
    env.as_user("carol")
    env.fake.plans = ["complete"]
    response = resume(env, cid, cancelled)
    assert response.status_code == 200, response.text
    assert resume(env, cid, cancelled).json() == response.json()
    completed = _wait(env, cid, _done)
    assert completed["turns"][:-1] == done["turns"]
    assert completed["turns"][-1]["status"] == "completed"
    assert completed["conversation"]["thread_id"] == done["conversation"]["thread_id"]
    assert env.fake.threads == 1 and env.fake.turns == 3
    prompt = env.fake.params("turn/start")[-1]["input"][0]["text"]
    assert "现按用户要求继续执行" in prompt and "不重复启动" in prompt
    assert "模型调用或响应处理错误" not in prompt


@pytest.mark.parametrize("has_session", [False, True])
def test_stopped_queued_test_or_continuation_recovers_only_when_requested(
    grading_setup, monkeypatch, has_session
):
    env, _, root, _, case = grading_setup
    jira_runner = env.client.app.state.context.jira_agent_runner
    schedule = runner_scheduler.schedule_once
    if has_session:
        env.fake.plans = ["stream_error"]
    else:
        monkeypatch.setattr(runner_scheduler, "schedule_once", lambda _runner=None: None)
    submitted = suite(env, [case["id"]])
    value = wait_suite(env, submitted["id"], lambda s: bool(s["entries"][0]["batch"]))
    cid = value["entries"][0]["batch"]["runs"][0]["conversation_id"]
    if has_session:
        failed = _wait(env, cid, _done)["turns"][-1]
        wait_eval(env, cid, "skipped")
        monkeypatch.setattr(runner_scheduler, "schedule_once", lambda _runner=None: None)
        assert resume(env, cid, failed).status_code == 200
    response = env.client.post(BASE + f"/suites/{submitted['id']}/stop")
    assert response.status_code == 200, response.text
    stopped = _wait(env, cid, _done)
    cancelled = stopped["turns"][-1]
    assert cancelled["status"] == "cancelled" and not cancelled["started_at"]
    assert not cancelled["codex_turn_id"]
    wait_eval(env, cid, "skipped")
    record = env.client.get(BASE + "/suites/" + submitted["id"]).json()["entries"][0]["batch"]
    assert record["runs"][0]["can_resume"] == has_session
    assert record["runs"][0]["can_retry_start"] != has_session
    assert env.fake.turns == (1 if has_session else 0)
    original_skill = (root / "AGENTS.md").read_bytes()
    (root / "AGENTS.md").write_text("updated after cancellation")
    response = resume(env, cid, cancelled)
    assert response.status_code == 200, response.text
    assert resume(env, cid, cancelled).json() == response.json()
    monkeypatch.setattr(runner_scheduler, "schedule_once", schedule)
    jira_runner.wake()
    completed = _wait(env, cid, _done)
    assert completed["turns"][:-1] == stopped["turns"]
    assert completed["turns"][-1]["status"] == "completed", completed["turns"][-1]
    assert completed["conversation"]["workspace"] == stopped["conversation"]["workspace"]
    if has_session:
        assert completed["conversation"]["thread_id"] == stopped["conversation"]["thread_id"]
    assert env.fake.threads == 1 and env.fake.turns == (2 if has_session else 1)
    assert env.fake.files[completed["conversation"]["workspace"] + "/AGENTS.md"] == original_skill
    assert wait_eval(env, cid)["result"]["decision"] == "pass"
    final = wait_suite(env, submitted["id"], lambda s: not s["active"])
    assert final["total"] == 1 and final["counts"] == {"pass": 1}
    assert final["entries"][0]["batch"]["config"] == record["config"]


def test_non_model_failure_cannot_be_resumed(setup):
    env, _, _, case = setup
    cid = start(env, case)["runs"][0]["conversation_id"]
    turn = _wait(env, cid, _done)["turns"][-1]
    with open_jira_agent_db() as conn, transaction(conn):
        agent.update_turn(
            conn, turn["id"], status="failed", result_json="", failure_kind="", error="实验编译失败"
        )
    assert resume(env, cid, turn).status_code == 409
    assert env.fake.turns == 1


def test_lost_resume_start_reply_does_not_start_twice(setup):
    env, _, _, case = setup
    env.fake.plans = ["stream_error", "complete"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    failed = _wait(env, cid, _done)["turns"][-1]
    env.fake.lose_start_reply = True
    assert resume(env, cid, failed).status_code == 200
    done = _wait(env, cid, _done)
    assert done["turns"][-1]["status"] == "completed"
    assert env.fake.turns == 2


def test_repeated_manual_recovery_keeps_all_failures_and_one_summary(grading_setup):
    env, _, _, _, case = grading_setup
    env.fake.plans = ["stream_error", "auth_error", "complete"]
    batch = suite(env, [case["id"]])
    value = wait_suite(env, batch["id"], lambda s: not s["active"])
    cid = value["entries"][0]["batch"]["runs"][0]["conversation_id"]
    first = _wait(env, cid, _done)["turns"][-1]
    assert resume(env, cid, first).status_code == 200
    second = _wait(env, cid, _done)["turns"][-1]
    assert second["status"] == "failed"
    wait_eval(env, cid, "skipped")
    assert resume(env, cid, first).json()["turn_id"] == second["id"]
    assert env.fake.turns == 2
    assert resume(env, cid, second).status_code == 200
    value = wait_suite(env, batch["id"], lambda s: not s["active"])
    assert value["total"] == 1 and value["counts"] == {"pass": 1}
    run = value["entries"][0]["batch"]["runs"][0]
    assert run["resume_count"] == 2
    assert len(_wait(env, cid, _done)["turns"]) == 3


def startup_failure(setup, monkeypatch, **options):
    from app.integrations import jira_executor
    from app.integrations.agent_runtime.codex_app_server import CodexTransportError

    env, root, body, case = setup
    original = jira_executor.create_client
    fault = {"enabled": True}

    def create(group, *, workspace="", **kwargs):
        client = original(group, workspace=workspace, **kwargs)
        if workspace and fault["enabled"]:

            async def unavailable():
                raise CodexTransportError("执行服务网络请求失败：ConnectError")

            client.connect = unavailable
        return client

    monkeypatch.setattr(jira_executor, "create_client", create)
    monkeypatch.setattr(runner_models, "RECOVERY_BACKOFF_SECONDS", 0.01)
    cid = start(env, case, **options)["runs"][0]["conversation_id"]
    detail = _wait(env, cid, _done)
    assert detail["turns"][-1]["failure_kind"] == "startup"
    assert "网站重启" not in detail["turns"][-1]["error"]
    assert "可重试启动" in detail["turns"][-1]["error"]
    assert not detail["conversation"]["thread_id"] and env.fake.turns == 0
    return env, cid, fault


@pytest.mark.parametrize("legacy", [False, True])
def test_retry_start_keeps_snapshot_failure_and_idempotency(setup, monkeypatch, legacy):
    env, root, _, case = setup
    calls = forbid_jira(monkeypatch)
    original_skill = (root / "AGENTS.md").read_bytes()
    env, cid, fault = startup_failure(setup, monkeypatch)
    initial = _wait(env, cid, _done)
    failed = initial["turns"][-1]
    if legacy:
        with open_jira_agent_db() as conn, transaction(conn):
            agent.update_turn(
                conn,
                failed["id"],
                status="interrupted",
                failure_kind="model",
                error="网站重启后未能重新接管本轮（OpenCode 网络请求失败：ConnectError）；"
                "发送消息可继续处理",
            )
        failed = _wait(env, cid, _done)["turns"][-1]
    batches_url = BASE + f"/cases/{case['id']}/batches"
    before = env.client.get(batches_url).json()["batches"][0]
    assert before["runs"][0]["can_retry_start"] and not before["runs"][0]["can_resume"]
    (root / "AGENTS.md").write_text("changed after first failure")
    with open_jira_agent_db() as conn, transaction(conn):
        agent.create_machine(
            conn,
            agent_group="HPC",
            ssh_target="new@192.0.2.123",
            description="Not in original test scope",
            created_by="carol",
        )
    fault["enabled"] = False
    request = resume(env, cid, failed)
    assert request.status_code == 200, request.text
    assert resume(env, cid, failed).json() == request.json()
    done = _wait(env, cid, _done)
    assert len(done["turns"]) == 2 and done["turns"][0] == failed
    assert done["turns"][-1]["status"] == "completed"
    assert done["conversation"]["workspace"] == initial["conversation"]["workspace"]
    assert env.fake.turns == env.fake.threads == 1
    workspace = done["conversation"]["workspace"]
    assert env.fake.files[workspace + "/AGENTS.md"] == original_skill
    assert env.fake.files[workspace + "/uploads/input.txt"] == b"original input"
    assert "new@192.0.2.123" not in done["turns"][-1]["execution_snapshot"]["available_targets"]
    after = env.client.get(batches_url).json()["batches"]
    assert len(after) == len(after[0]["runs"]) == 1
    assert after[0]["config"] == before["config"]
    assert not after[0]["runs"][0]["can_retry_start"]
    assert not calls and not env.jira.comments


def test_retry_start_can_fail_again_and_preserves_each_attempt(setup, monkeypatch):
    env, cid, fault = startup_failure(setup, monkeypatch)
    first = _wait(env, cid, _done)["turns"][-1]
    assert resume(env, cid, first).status_code == 200
    second = _wait(env, cid, _done)["turns"][-1]
    assert second["status"] == "failed" and second["failure_kind"] == "startup"
    assert resume(env, cid, first).json()["turn_id"] == second["id"]
    assert env.fake.turns == env.fake.threads == 0
    fault["enabled"] = False
    assert resume(env, cid, second).status_code == 200
    done = _wait(env, cid, _done)
    assert len(done["turns"]) == 3 and done["turns"][-1]["status"] == "completed"
    assert env.fake.turns == env.fake.threads == 1


def test_retry_start_rechecks_permissions_and_refuses_lost_executed_session(setup, monkeypatch):
    env, cid, fault = startup_failure(setup, monkeypatch)
    failed = _wait(env, cid, _done)["turns"][-1]
    env.as_user("alice")
    assert resume(env, cid, failed).status_code == 403
    env.as_user("carol")
    assert resume(env, cid, {"id": "old-request"}).status_code == 409
    with open_jira_agent_db() as conn, transaction(conn):
        agent.update_turn(conn, failed["id"], codex_turn_id="previously-executed")
    assert resume(env, cid, failed).status_code == 409
    with open_jira_agent_db() as conn, transaction(conn):
        agent.update_turn(conn, failed["id"], status="cancelled")
    assert resume(env, cid, failed).status_code == 409
    with open_jira_agent_db() as conn, transaction(conn):
        agent.update_turn(conn, failed["id"], status="failed")
        conn.execute("UPDATE jira_agent_conversations SET status='closed' WHERE id=?", (cid,))
    assert resume(env, cid, failed).status_code == 409
    assert env.fake.turns == env.fake.threads == 0


def test_site_restart_after_retry_creates_empty_session_does_not_duplicate_execution(
    setup, monkeypatch
):
    import asyncio

    from app.integrations.agent_runtime.codex_app_server import CodexAppServerClient

    env, cid, fault = startup_failure(setup, monkeypatch)
    failed = _wait(env, cid, _done)["turns"][-1]
    original = CodexAppServerClient.start_turn

    async def before_send(self, *args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(CodexAppServerClient, "start_turn", before_send)
    fault["enabled"] = False
    assert resume(env, cid, failed).status_code == 200
    active = _wait(env, cid, lambda d: d["conversation"]["phase"] == "starting")
    sid = active["conversation"]["thread_id"]
    assert sid and env.fake.threads == 1 and env.fake.turns == 0
    env.stop_site()
    monkeypatch.setattr(CodexAppServerClient, "start_turn", original)
    env.start_site()
    done = _wait(env, cid, _done)
    assert done["turns"][-1]["status"] == "completed", done["turns"][-1]
    assert done["conversation"]["thread_id"] == sid
    assert env.fake.threads == env.fake.turns == 1
