"""Bounded GLM compaction recovery through a real WebSocket protocol peer."""

import asyncio
import datetime as dt
import json
import time

import pytest

from app.modules.jira_agent.conversations.runner import (
    models as runner_models,
)
from app.modules.jira_agent.conversations.runner import (
    recovery as runner_recovery,
)
from tests.jira_agent import test_jira_agent as base
from tests.jira_agent.test_jira_agent import (
    _done,
    _handover,
    _latest,
    _until,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_agent_result_tool import metax as metax


class CompactingCodex(base.FakeCodex):
    def __init__(self):
        super().__init__()
        self.compact_plan = "manual_complete"
        self.ignore_interrupt = False
        self.rollout = ""
        self.checkpoint_error = ""

    def _result(self, ws, method, params):
        if method == "thread/resume" and (self.rollout or self.checkpoint_error):
            result, error = super()._result(ws, method, params)
            result["thread"]["path"] = "/native/rollout.jsonl"
            return result, error
        if method == "command/exec" and params.get("command", [])[:2] == ["tail", "-c"]:
            if self.checkpoint_error == "rpc":
                return None, {"code": -32000, "message": "checkpoint command unavailable"}
            if self.checkpoint_error == "exit":
                return {"exitCode": 1, "stdout": "", "stderr": "Permission denied"}, None
            return {"exitCode": 0, "stdout": self.rollout, "stderr": ""}, None
        if method == "model/list":
            result, error = super()._result(ws, method, params)
            result["data"].append({**result["data"][0], "model": "GLM-5.3", "isDefault": False})
            return result, error
        if method == "thread/compact/start":
            self.plans.insert(0, self.compact_plan)
            super()._result(ws, "turn/start", params)
            return {}, None
        if method == "turn/interrupt" and self.ignore_interrupt:
            return {}, None
        return super()._result(ws, method, params)

    async def _play(self, params, turn_id, plan):
        if not plan.startswith(("compact_", "manual_")):
            return await super()._play(params, turn_id, plan)
        thread = params["threadId"]
        state = self.turn_state[turn_id]

        async def send(method, item):
            # Codex snapshots contain completed compactions, not ongoing ones.
            if item["type"] != "contextCompaction" or method == "item/completed":
                state["items"] = [i for i in state["items"] if i["id"] != item["id"]] + [item]
            await self._send(
                thread,
                {"method": method, "params": {"threadId": thread, "turnId": turn_id, "item": item}},
            )

        if plan.startswith("compact_"):
            await send(
                "item/completed",
                {
                    "type": "commandExecution",
                    "id": "original-experiment",
                    "command": "completed-original-experiment",
                    "status": "completed",
                    "exitCode": 0,
                    "aggregatedOutput": "evidence already saved",
                },
            )
        item = {"type": "contextCompaction", "id": f"compact_{turn_id}"}
        if plan == "compact_previous_hold":
            await send("item/completed", {**item, "id": "previous-compaction"})
        if plan == "compact_missed_hold":
            # Codex can begin compaction while the site is disconnected. The
            # ongoing compaction is absent from its turns/list snapshot.
            await self._subscriber[thread].close()
            self.rollout = json.dumps(
                {
                    "timestamp": dt.datetime.now(dt.UTC).isoformat(),
                    "type": "response_item",
                    "metadata": {"compaction_output": True},
                    "payload": {"type": "reasoning"},
                }
            )
            await self._interrupts[turn_id].wait()
            state["status"] = "interrupted"
            await self._send(
                thread,
                {"method": "turn/completed", "params": {"threadId": thread, "turn": dict(state)}},
            )
            return
        await send("item/started", item)
        if plan in ("compact_disconnect", "compact_disconnect_idle", "compact_previous_hold"):
            # Let the website persist the start before losing the connection.
            await asyncio.sleep(0.1)
            await self._subscriber[thread].close()
            if plan != "compact_previous_hold":
                await send("item/completed", item)
                if plan == "compact_disconnect":
                    return await super()._play(params, turn_id, "gate")
                if await self._released(turn_id):
                    return await super()._play(params, turn_id, "complete")
        if plan.endswith("hold"):
            await self._interrupts[turn_id].wait()
            status = "interrupted"
        elif plan.endswith("gate") and not await self._released(turn_id):
            status = "interrupted"
        elif plan == "manual_fail":
            state["error"] = {"message": "compaction stream failed"}
            status = "failed"
        else:
            await send("item/completed", item)
            status = "completed"
            if plan.startswith("compact_"):
                return await super()._play(params, turn_id, "complete")
            # An ordinary summary must never be parsed as the final task result.
            await self._send(
                thread,
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": thread,
                        "turnId": turn_id,
                        "item": {
                            "type": "agentMessage",
                            "id": "summary",
                            "text": "Checkpoint, not a result.",
                        },
                    },
                },
            )
        state["status"] = status
        await self._send(
            thread,
            {"method": "turn/completed", "params": {"threadId": thread, "turn": dict(state)}},
        )


@pytest.fixture()
def compact(request, monkeypatch):
    monkeypatch.setattr(base, "FakeCodex", CompactingCodex)
    monkeypatch.setattr(runner_models, "GLM_COMPACTION_SECONDS", 0.35)
    monkeypatch.setattr(runner_models, "INTERRUPT_GRACE_SECONDS", 0.5)
    value = request.getfixturevalue("env")
    value.as_user("carol")
    value.fake.plans = ["compact_hold", "complete"]
    return value


def start(compact, model="GLM-5.3"):
    return _handover(compact, model=model, effort="high", post_comment=False)["conversation"]["id"]


def test_timeout_retries_only_compaction_and_continues_same_business_turn(compact):
    cid = start(compact)
    detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert len(detail["turns"]) == 1
    assert compact.fake.threads == 1
    assert len(compact.fake.params("thread/compact/start")) == 1
    starts = compact.fake.params("turn/start")
    assert len(starts) == 2 and "上下文压缩已完成" in starts[1]["input"][0]["text"]
    assert starts[1]["model"] == "GLM-5.3" and starts[1]["effort"] == "high"
    assert not compact.jira.comments
    assert not any("Checkpoint" in str(e["payload"]) for e in detail["events"])


@pytest.mark.parametrize("plan", ["manual_hold", "manual_fail"])
def test_second_compaction_failure_stops_without_replaying_task(compact, plan):
    compact.fake.compact_plan = plan
    cid = start(compact)
    detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "failed"
    assert _latest(detail)["failure_kind"] == "model"
    assert len(compact.fake.params("thread/compact/start")) == 1
    assert len(compact.fake.params("turn/start")) == 1
    assert not compact.fake._running_turn("thr_1")


def test_later_timeout_cannot_replenish_recovery_budget(compact):
    compact.fake.plans = ["compact_hold", "compact_hold"]
    cid = start(compact)
    detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "failed"
    assert len(compact.fake.params("thread/compact/start")) == 1
    assert not compact.fake._running_turn("thr_1")


def test_unconfirmed_interrupt_does_not_start_compaction(compact):
    compact.fake.ignore_interrupt = True
    cid = start(compact)
    detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "failed"
    assert not compact.fake.params("thread/compact/start")
    compact.fake.ignore_interrupt = False
    compact.fake._loop.call_soon_threadsafe(compact.fake._interrupts["turn_1"].set)


@pytest.mark.parametrize("manual", [False, True])
def test_cancel_during_compaction_never_starts_continuation(compact, monkeypatch, manual):
    monkeypatch.setattr(runner_models, "GLM_COMPACTION_SECONDS", 0.5 if manual else 30)
    compact.fake.compact_plan = "manual_hold"
    cid = start(compact)
    if manual:
        _until(lambda: compact.fake.turns == 2)
    else:
        _wait(
            compact,
            cid,
            lambda d: any(e["payload"].get("text") == "正在压缩上下文" for e in d["events"]),
        )
    response = compact.client.post(f"/api/jira-agent/conversations/{cid}/cancel")
    assert response.status_code == 200, response.text
    assert _latest(_wait(compact, cid, _done))["status"] == "cancelled"
    assert len(compact.fake.params("turn/start")) == 1
    assert not compact.fake._running_turn("thr_1")


def test_other_models_are_not_subject_to_glm_timeout(compact):
    cid = start(compact, "test-model")
    _wait(compact, cid, lambda d: any(e["item_id"] == "original-experiment" for e in d["events"]))
    time.sleep(0.6)
    assert not compact.fake.params("turn/interrupt")
    assert compact.client.post(f"/api/jira-agent/conversations/{cid}/cancel").status_code == 200
    _wait(compact, cid, _done)


def test_restart_during_manual_compaction_reattaches_without_second_request(compact, monkeypatch):
    compact.fake.compact_plan = "manual_gate"
    cid = start(compact)
    _until(lambda: compact.fake.turns == 2)
    monkeypatch.setattr(runner_models, "GLM_COMPACTION_SECONDS", 5)
    compact.stop_site()
    compact.start_site()
    compact.fake.release()
    detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert len(compact.fake.params("thread/compact/start")) == 1
    assert len(compact.fake.params("turn/start")) == 2


def test_normal_compaction_does_not_trigger_recovery(compact):
    compact.fake.plans = ["compact_complete"]
    cid = start(compact)
    assert _latest(_wait(compact, cid, _done))["status"] == "completed"
    assert not compact.fake.params("thread/compact/start")


def test_metax_continuation_preserves_dynamic_result_tool(compact, metax):
    metax.fake.plans = ["compact_hold", "result_tool"]
    cid = _handover(
        metax, model_provider="metax", model="GLM-5.3", effort="max", post_comment=False
    )["conversation"]["id"]
    detail = _wait(metax, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert len(metax.fake.params("thread/compact/start")) == 1
    assert len(metax.fake.params("thread/start")) == 1
    assert metax.replies[-1]["success"] is True
    assert not metax.jira.comments


def test_restart_keeps_original_compaction_start_time(compact, monkeypatch):
    monkeypatch.setattr(runner_models, "GLM_COMPACTION_SECONDS", 30)
    cid = start(compact)
    _wait(
        compact,
        cid,
        lambda d: any(e["payload"].get("text") == "正在压缩上下文" for e in d["events"]),
    )
    compact.stop_site()
    # Time spent while the website is stopped still belongs to this attempt.
    time.sleep(0.4)
    monkeypatch.setattr(runner_models, "GLM_COMPACTION_SECONDS", 0.35)
    compact.start_site()
    detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert len(compact.fake.params("thread/compact/start")) == 1


def test_original_turn_deadline_does_not_trigger_compaction_retry(compact, monkeypatch):
    monkeypatch.setattr(runner_models, "GLM_COMPACTION_SECONDS", 30)
    compact.conf.write_text(
        compact.conf.read_text().replace("TURN_TIMEOUT_SECONDS = 600", "TURN_TIMEOUT_SECONDS = 1")
    )
    cid = start(compact)
    detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "failed"
    assert not compact.fake.params("thread/compact/start")


@pytest.mark.parametrize("plan", ["compact_disconnect", "compact_disconnect_idle"])
def test_missed_completion_does_not_interrupt_resumed_experiment(compact, plan):
    compact.fake.plans = [plan]
    cid = start(compact)
    _until(lambda: len(compact.fake.params("thread/resume")) > 0)
    try:
        time.sleep(0.6)
        assert not compact.fake.params("turn/interrupt")
    finally:
        compact.fake.release()
        detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert not compact.fake.params("thread/compact/start")


def test_previous_compaction_does_not_clear_current_timer(compact):
    compact.fake.plans = ["compact_previous_hold", "complete"]
    cid = start(compact)
    assert _latest(_wait(compact, cid, _done))["status"] == "completed"
    assert len(compact.fake.params("thread/compact/start")) == 1


@pytest.mark.parametrize("error", ["rpc", "exit"])
def test_checkpoint_read_failure_does_not_stop_reattachment(compact, error):
    compact.fake.checkpoint_error = error
    compact.fake.plans = ["disconnect"]
    cid = start(compact)
    detail = _wait(
        compact,
        cid,
        lambda d: (
            _done(d)
            or any(
                e["payload"].get("text") == "已重新接管执行服务上仍在运行的本轮"
                for e in d["events"]
            )
        ),
    )
    try:
        assert _latest(detail)["status"] == "running", _latest(detail)["error"]
        assert not compact.fake.params("turn/interrupt")
        assert len(compact.fake.params("turn/start")) == 1
    finally:
        compact.fake.release()
    assert _latest(_wait(compact, cid, _done))["status"] == "completed"
    assert not compact.jira.comments


def test_compaction_started_offline_is_detected_and_retried(compact):
    compact.fake.plans = ["compact_missed_hold", "complete"]
    cid = start(compact)
    detail = _wait(compact, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert len(compact.fake.params("thread/compact/start")) == 1
    assert len(compact.fake.params("turn/start")) == 2
    assert any(
        e["payload"].get("text") == "接管时发现未完成的上下文压缩，已恢复计时"
        for e in detail["events"]
    )
    assert any(
        p["command"] == ["tail", "-c", "1048576", "--", "/native/rollout.jsonl"]
        for p in compact.fake.params("command/exec")
    )


@pytest.mark.parametrize(
    "ending", ["compacted", "ordinary", "turn_aborted", "task_complete", "task_started"]
)
def test_completed_or_superseded_compaction_is_not_restored(ending):
    records = [
        {
            "timestamp": "2026-11-18T07:37:19Z",
            "type": "response_item",
            "metadata": {"compaction_output": True},
        },
        {
            "timestamp": "2026-11-18T08:27:42Z",
            "type": "response_item",
            "metadata": {"compaction_output": True},
        },
    ]
    text = "partial JSON\n" + "\n".join(json.dumps(item) for item in records)
    start = dt.datetime.fromisoformat(records[0]["timestamp"]).timestamp()
    assert runner_recovery.rollout_compaction_started(text, start) == start
    assert runner_recovery.rollout_compaction_started(text, start + 86400) == 0
    final = {
        "timestamp": "2026-11-18T08:28:00Z",
        "type": "response_item"
        if ending == "ordinary"
        else "compacted"
        if ending == "compacted"
        else "event_msg",
        "payload": {"type": ending},
    }
    assert runner_recovery.rollout_compaction_started(text + "\n" + json.dumps(final), start) == 0
