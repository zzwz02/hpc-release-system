"""Malformed final results request one correction without creating a new task."""

import copy
import json

import pytest

from app.modules.jira_agent.conversations.domain import schema as domain
from app.modules.jira_agent.conversations.runner import models as runner_models
from tests.jira_agent.test_jira_agent import (
    RESULT,
    _done,
    _handover,
    _latest,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_agent_result_tool import COMMENT
from tests.jira_agent.test_jira_testing import (
    setup as setup,
)
from tests.jira_agent.test_jira_testing import (
    start,
)


@pytest.mark.parametrize(
    "field,value",
    [
        ("fix", "候选修复说明"),
        ("ownership", "应用组"),
        ("reproduction", True),
        ("evidence", ["原案验证"]),
        ("comment", "已完成"),
        ("conclusion", []),
        ("action_required", {}),
        ("artifacts", [42]),
    ],
)
def test_result_types_are_checked_before_business_rules(field, value):
    with pytest.raises(ValueError, match=field):
        domain.parse_result(
            json.dumps({**RESULT, "comment": COMMENT, field: value}), schema=domain.RESULT_SCHEMA
        )


@pytest.mark.parametrize("testing", [False, True])
@pytest.mark.parametrize(
    "field,value",
    [
        ("fix", "候选修复说明"),
        ("ownership", "应用组"),
        ("evidence", ["原案验证"]),
        ("fix", {"description": ""}),
    ],
)
def test_invalid_result_is_repaired_in_the_same_turn(setup, testing, field, value):
    env, _, _, case = setup
    env.fake.result_overrides = [{field: value}]
    cid = (
        start(env, case)["runs"][0]["conversation_id"]
        if testing
        else _handover(env, post_comment=False)["conversation"]["id"]
    )
    detail = _wait(env, cid, _done)
    turn = _latest(detail)
    assert turn["status"] == "completed", turn["error"]
    assert turn["delivery_status"] == "complete"
    assert turn["result"][field] == RESULT[field]
    assert len(detail["turns"]) == 1 and len(env.fake.params("thread/start")) == 1
    requests = env.fake.params("turn/start")
    assert len(requests) == 2
    assert requests[0]["threadId"] == requests[1]["threadId"]
    for key in ("outputSchema", "model", "effort"):
        assert requests[0].get(key) == requests[1].get(key)
    prompt = requests[-1]["input"][0]["text"]
    assert field in prompt and "校验反馈" in prompt
    assert "不要重新调查、实验、下载或修改报告" in prompt
    assert "submit_result" not in prompt
    assert "REVIEW_ONLY_CRITERIA" not in prompt and "SECRET_REFERENCE_RESULT" not in prompt
    assert not env.jira.comments


@pytest.mark.parametrize("testing", [False, True])
def test_invalid_result_stops_after_one_repair(setup, testing):
    env, _, _, case = setup
    env.fake.result_overrides = [{"fix": "候选修复说明"}] * 2
    cid = (
        start(env, case)["runs"][0]["conversation_id"]
        if testing
        else _handover(env, post_comment=False)["conversation"]["id"]
    )
    detail = _wait(env, cid, _done)
    turn = _latest(detail)
    assert turn["status"] == "failed" and turn["failure_kind"] == "response"
    assert "fix" in turn["error"] and "结论校验失败" in turn["error"]
    assert "object has no attribute" not in turn["error"]
    assert len(env.fake.params("turn/start")) == 2
    assert len(detail["turns"]) == 1
    assert sum(e["item_id"].startswith("result-repair:") for e in detail["events"]) == 1
    assert any(e["kind"] == "command" for e in detail["events"])
    assert detail["conversation"]["workspace"] + "/artifacts/fix.patch" in env.fake.files
    assert not env.jira.comments


@pytest.mark.parametrize("action", ["restart", "cancel"])
def test_result_repair_survives_restart_and_can_be_cancelled(env, monkeypatch, action):
    monkeypatch.setattr(runner_models, "RECOVERY_BACKOFF_SECONDS", 2)
    env.fake.result_overrides = [{"fix": "候选修复说明"}]
    if action == "cancel":
        env.fake.plans = ["complete", "hold"]
    cid = _handover(env, post_comment=False)["conversation"]["id"]
    _wait(env, cid, lambda d: any(e["item_id"].startswith("result-repair:") for e in d["events"]))
    if action == "restart":
        env.stop_site()
        env.start_site()
    else:
        _wait(
            env,
            cid,
            lambda d: (
                len(env.fake.params("turn/start")) == 2 and d["conversation"]["phase"] == "running"
            ),
        )
        assert env.client.post(f"/api/jira-agent/conversations/{cid}/cancel").status_code == 200
    turn = _latest(_wait(env, cid, _done))
    assert turn["status"] == ("completed" if action == "restart" else "cancelled")
    assert len(env.fake.params("turn/start")) == 2


def test_repair_keeps_frozen_test_schema_after_site_restart(setup, monkeypatch):
    env, _, _, case = setup
    monkeypatch.setattr(runner_models, "RECOVERY_BACKOFF_SECONDS", 2)
    env.fake.result_overrides = [{"fix": "候选修复说明"}]
    cid = start(env, case)["runs"][0]["conversation_id"]
    _wait(env, cid, lambda d: any(e["item_id"].startswith("result-repair:") for e in d["events"]))
    env.stop_site()
    schema = copy.deepcopy(domain.RESULT_SCHEMA)
    schema["required"].append("future_field")
    schema["properties"]["future_field"] = {"type": "string"}
    monkeypatch.setattr(domain, "RESULT_SCHEMA", schema)
    env.start_site()
    turn = _latest(_wait(env, cid, _done))
    assert turn["status"] == "completed", turn["error"]
    requests = env.fake.params("turn/start")
    assert len(requests) == 2 and requests[0]["outputSchema"] == requests[1]["outputSchema"]
    assert "future_field" not in requests[1]["outputSchema"]["required"]
