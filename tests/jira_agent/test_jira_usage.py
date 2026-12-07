"""Usage correctness through real queue/SQLite/protocol, with no remote model calls."""

import pytest

from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.modules.jira_agent.shared.domain.usage import codex_usage, execution_time, opencode_usage
from tests.jira_agent.test_jira_agent import (
    _done,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_testing import (
    BASE,
    start,
)
from tests.jira_agent.test_jira_testing import (
    setup as setup,
)
from tests.jira_agent.test_jira_testing_resume import resume


def metrics(env, case):
    return env.client.get(BASE + f"/cases/{case['id']}/batches").json()["batches"][0]["runs"][0][
        "metrics"
    ]


def test_codex_cumulative_usage_survives_manual_resume_and_restart(setup):
    env, _, _, case = setup
    env.fake.usage_updates = True
    env.fake.plans = ["stream_error"]
    cid = start(env, case)["runs"][0]["conversation_id"]
    failed = _wait(env, cid, _done)["turns"][-1]
    assert metrics(env, case)["tokens"]["total_tokens"] == 70  # not doubled by duplicate events
    assert resume(env, cid, failed).status_code == 200
    _wait(env, cid, _done)
    value = metrics(env, case)
    assert value["tokens"]["total_tokens"] == 210  # failed 70 + resumed 140, not 70+140+210
    assert value["tokens"]["input_tokens"] == 150
    assert value["tokens"]["output_tokens"] == 60
    assert value["tokens"]["reasoning_tokens"] == 30
    assert value["tokens"]["status"] == "reported"
    assert value["duration_seconds"] is not None
    env.stop_site()
    env.start_site()
    assert metrics(env, case) == value


def test_historical_usage_is_unknown_not_zero(setup):
    env, _, _, case = setup
    cid = start(env, case)["runs"][0]["conversation_id"]
    _wait(env, cid, _done)
    value = metrics(env, case)
    assert value["tokens"] is None and value["duration_seconds"] is not None


def test_usage_remains_partial_if_final_update_was_not_observed(setup):
    env, _, _, case = setup
    env.fake.usage_updates = True
    cid = start(env, case)["runs"][0]["conversation_id"]
    _wait(env, cid, _done)
    with open_jira_agent_db() as conn, transaction(conn):
        conn.execute("UPDATE jira_agent_usage SET finalized=0 WHERE conversation_id=?", (cid,))
    assert metrics(env, case)["tokens"]["status"] == "partial"


def test_native_usage_counts_tool_steps_once_and_excludes_unbound_messages():
    def message(mid, parent, raw):
        return {"info": {"id": mid, "role": "assistant", "parentID": parent, "tokens": raw}}

    raw = {
        "total": 999,
        "input": 100,
        "output": 20,
        "reasoning": 30,
        "cache": {"read": 40, "write": 10},
    }
    first = message("a", "user", raw)
    second = message("b", "user", raw)
    result = opencode_usage([first, first, second, message("other", "outside", raw)], {"user"})
    assert (
        result["total_tokens"] == 400
        and result["input_tokens"] == 300
        and result["output_tokens"] == 100
    )
    assert result["cache_read_tokens"] == 80 and result["reasoning_tokens"] == 60
    assert not result["partial"]
    partial = opencode_usage([first, message("missing", "user", {})], {"user"})
    assert partial["partial"] and partial["total_tokens"] == 200
    assert opencode_usage([message("missing", "user", {})], {"user"}) is None
    assert opencode_usage([message("invalid", "user", "unavailable")], {"user"}) is None
    zero = opencode_usage(
        [
            message(
                "z",
                "user",
                {**raw, "input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
            )
        ],
        {"user"},
    )
    assert zero["total_tokens"] == 0


@pytest.mark.parametrize("bad", [None, -1, True, "100", 1.5])
def test_invalid_usage_is_not_turned_into_zero(bad):
    assert codex_usage({"total": {"inputTokens": bad, "outputTokens": 1, "totalTokens": 2}}) is None


def test_execution_time_excludes_queue_and_manual_resume_wait_and_handles_timezones():
    value = execution_time(
        [
            {
                "status": "failed",
                "started_at": "2026-11-05 08:00:00",
                "finished_at": "2026-11-05T00:01:00Z",
            },
            {
                "status": "completed",
                "started_at": "2026-11-05T01:00:00+00:00",
                "finished_at": "2026-11-05 09:02:03",
            },
            {"status": "cancelled", "started_at": "", "finished_at": "2026-11-05 10:00:00"},
        ]
    )
    assert value == {"duration_seconds": 183, "duration_partial": False, "running": False}
    assert (
        execution_time([{"status": "completed", "started_at": "broken", "finished_at": ""}])[
            "duration_seconds"
        ]
        is None
    )
