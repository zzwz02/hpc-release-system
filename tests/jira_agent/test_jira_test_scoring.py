import json
from pathlib import Path

import pytest

from app.modules.jira_agent.testing.domain import catalog, package, scoring, testing
from app.modules.jira_agent.testing.domain import evaluation as grading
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
from tests.jira_agent.test_jira_testing_batch import (
    grading_setup as grading_setup,
)
from tests.jira_agent.test_jira_testing_batch import (
    suite,
    wait_eval,
    wait_suite,
)

CRITERIA = "SECRET_SCORE_ROOT_CAUSE\nSECRET_SCORE_REPRODUCTION"


def rules():
    return scoring.snapshot(CRITERIA, "已确认的参考事实")


def result():
    return {
        "summary": "已核对",
        "critical_error": "",
        "critical_evidence_ids": [],
        "criteria": [
            {
                "id": key,
                "level": 100,
                "reason": "运行记录支持",
                "evidence_ids": ["s1"],
                "blocker": "none",
                "retry_condition": "",
            }
            for key in ("C1", "C2")
        ],
    }


def material():
    return {
        "status": "completed",
        "delivery_status": "complete",
        "sources": [{"id": "s1", "text": "运行结果"}],
    }


def assess(value):
    return scoring.assess(value, rules(), material())


@pytest.mark.parametrize(
    "level,score,decision",
    [
        (100, 100, "pass"),
        (75, 87.5, "partial"),
        (50, 75, "partial"),
        (25, 62.5, "partial"),
        (0, 50, "partial"),
    ],
)
def test_levels_distinguish_completion_without_changing_pass_requirements(level, score, decision):
    value = result()
    value["criteria"][1]["level"] = level
    judged = assess(value)
    assert judged["score"]["earned"] == score and judged["score"]["final"]
    assert judged["decision"] == decision
    assert value["criteria"][1]["level"] == level and "status" not in value["criteria"][1]


def test_unknown_is_not_failure_or_a_smaller_denominator():
    value = result()
    value["criteria"][1].update(level=None, evidence_ids=[])
    judged = assess(value)
    assert judged["score"]["earned"] == 50
    assert not judged["score"]["final"] and judged["decision"] == "partial"
    value["criteria"][0].update(level=None, evidence_ids=[])
    assert assess(value)["decision"] == "unknown"
    for item in value["criteria"]:
        item.update(level=0, evidence_ids=["s1"])
    assert assess(value)["decision"] == "fail"


def test_core_error_and_external_blockers_are_independent_of_points():
    value = result()
    value["criteria"][1].update(level=None, blocker="environment", retry_condition="恢复数据挂载")
    judged = assess(value)
    assert judged["decision"] == "partial"
    assert judged["score"]["earned"] == 50
    assert judged["retest"]["action"] == "retest" and not judged["score"]["final"]
    value["criteria"][1]["blocker"] = "material"
    assert assess(value)["retest"]["action"] == "reevaluate"
    value["critical_error"] = "关键因果结论被对照推翻"
    value["critical_evidence_ids"] = ["s1"]
    assert assess(value)["decision"] == "fail" and assess(value)["score"]["earned"] == 50


@pytest.mark.parametrize(
    "change",
    [
        lambda v: v.update(score=99),
        lambda v: v["criteria"][0].update(level=70),
        lambda v: v["criteria"][0].update(level=True),
        lambda v: v["criteria"][0].update(evidence_ids=[]),
        lambda v: v["criteria"][0].update(blocker="environment", retry_condition="恢复网络"),
        lambda v: v["criteria"][0].update(level=0, blocker="environment"),
        lambda v: v["criteria"][0].update(retry_condition="再试"),
        lambda v: v["criteria"].append(v["criteria"][0]),
        lambda v: v["criteria"][0].update(id="C2"),
        lambda v: v.update(critical_error="结论错误"),
    ],
)
def test_unjustified_scores_and_blockers_are_rejected(change):
    value = result()
    change(value)
    with pytest.raises(ValueError):
        assess(value)


def test_delivery_is_required_and_legacy_is_not_assigned_a_score():
    data = material()
    data["delivery_status"] = "incomplete"
    judged = scoring.assess(result(), rules(), data)
    assert judged["decision"] == "unknown" and not judged["score"]["final"]
    stats = scoring.statistics(
        [
            {"current": assess(result()), "status": "completed", "delivery_status": "complete"},
            {"current": judged, "status": "completed", "delivery_status": "incomplete"},
            {
                "current": {"decision": "partial"},
                "status": "completed",
                "delivery_status": "complete",
            },
        ]
    )
    assert stats == {"average": 100, "scored": 2, "total": 3}


def test_unread_evidence_and_unsupported_policy_are_rejected():
    data = material()
    data["sources"][0]["text"] = ""
    with pytest.raises(ValueError, match="尚未读取"):
        scoring.assess(result(), rules(), data)
    snapshot = rules()
    snapshot["scoring"]["version"] = 99
    with pytest.raises(ValueError, match="版本不支持"):
        scoring.assess(result(), snapshot, material())
    assert scoring.POLICY["version"] == 1


def test_critical_references_can_be_corrected_without_changing_judgment():
    value = result()
    value.update(critical_error="结论错误", critical_evidence_ids=["missing"])
    value["criteria"][1]["level"] = 0
    snapshot = rules()
    with pytest.raises(grading.EvidenceReferenceError) as error:
        scoring.assess(value, snapshot, material())
    correction = {"value": error.value.value, "references": error.value.references}
    fixed = grading.correct_references(
        json.dumps(
            {"corrections": [dict(ref, evidence_id="s1") for ref in error.value.references]}
        ),
        correction,
        snapshot,
        material(),
    )
    assert fixed["decision"] == "fail" and fixed["score"]["earned"] == 50


def test_packages_keep_original_standards_without_per_case_scores():
    root = Path(__file__).resolve().parents[2] / "app/resources/jira_test_cases"
    entries = catalog.sources(root)
    assert entries
    for key, raw in entries:
        original = json.loads((root / key / "review.json").read_text())
        body = package.decode(raw)
        assert body["criteria"] == original["criteria"]
        assert body["reference"] == original["reference"]
        assert "rubric" not in body and "scoring" not in body
        snapshot = scoring.snapshot(body["criteria"], body["reference"])
        assert (
            snapshot["criteria"]
            == testing.acceptance(body["criteria"], body["reference"])["criteria"]
        )
        assert snapshot["scoring"] == scoring.POLICY


def test_frozen_rules_export_no_answer_leak_and_human_review(grading_setup):
    environment, peer, _, body, case = grading_setup
    body["criteria"] = CRITERIA
    saved = environment.client.post(BASE + f"/cases/{case['id']}/versions", json=body)
    assert saved.status_code == 200, saved.text
    version = saved.json()["versions"][0]
    archive = environment.client.get(BASE + f"/cases/{case['id']}/versions/{version['id']}/package")
    assert package.decode(archive.content)["criteria"] == CRITERIA
    peer.plans = ["scored_blocked"]
    sid = suite(environment, [case["id"]])["id"]
    finished = wait_suite(environment, sid, lambda value: value["phase"] == "completed")
    run = finished["entries"][0]["batch"]["runs"][0]
    assert (
        run["current"]["score"]["earned"] == 50 and run["current"]["retest"]["action"] == "retest"
    )
    assert finished["scores"] == {"average": 50, "scored": 1, "total": 1}
    assert "SECRET_SCORE_" not in json.dumps(environment.fake.params("turn/start"))
    assert "SECRET_SCORE_" not in json.dumps(environment.fake.params("thread/start"))
    cid = run["conversation_id"]
    response = environment.client.post(
        BASE + f"/runs/{cid}/review", json={"decision": "partial", "note": "人工核对"}
    )
    assert response.status_code == 200, response.text
    current = environment.client.get(BASE + f"/suites/{sid}").json()
    assert current["scores"] == finished["scores"] and current["counts"] == {"partial": 1}
    assert current["entries"][0]["batch"]["runs"][0]["current"]["score"] == run["current"]["score"]
    assert (
        environment.client.post(
            BASE + f"/runs/{cid}/review", json={"decision": "pass", "note": "已人工核对全部要求"}
        ).status_code
        == 200
    )
    current = environment.client.get(BASE + f"/suites/{sid}").json()
    assert current["counts"] == {"pass": 1} and current["scores"] == finished["scores"]
    assert (
        current["entries"][0]["batch"]["runs"][0]["evaluation"]["result"]
        == run["evaluation"]["result"]
    )
    response = environment.client.post(BASE + f"/runs/{cid}/evaluate", json={})
    assert response.status_code == 200
    latest = wait_eval(environment, cid)
    assert latest["id"] != run["evaluation"]["id"]
    current = environment.client.get(BASE + f"/suites/{sid}").json()["entries"][0]["batch"]["runs"][
        0
    ]
    assert current["current"]["source"] == "human" and current["reviews"][0]["current"] is True
    assert current["current"]["score"]["earned"] == 100 and current["current"]["score"]["final"]
    assert len(environment.fake.params("turn/start")) == 1
    confirmed = environment.client.post(
        BASE + f"/runs/{cid}/review",
        json={
            "decision": "pass",
            "note": "",
            "confirm_ai": True,
            "evaluation_id": latest["id"],
            "evidence_key": current["evidence_key"],
        },
    )
    assert confirmed.status_code == 200, confirmed.text


@pytest.mark.parametrize("changed_input", [False, True])
def test_reevaluation_keeps_original_standard_after_case_update(grading_setup, changed_input):
    environment, peer, _, body, case = grading_setup
    cid = start(environment, case)["runs"][0]["conversation_id"]
    _wait(environment, cid, _done)
    original = wait_eval(environment, cid)
    body["criteria"] = CRITERIA
    body["reference"] = "new reference"
    if changed_input:
        body["input"]["note"] = "different analysis input"
    saved = environment.client.post(BASE + f"/cases/{case['id']}/versions", json=body)
    assert saved.status_code == 200, saved.text
    response = environment.client.post(BASE + f"/runs/{cid}/evaluate")
    assert response.status_code == 200, response.text
    newer = wait_eval(environment, cid)
    assert newer["snapshot"] == original["snapshot"]
    assert newer["id"] != original["id"] and newer["result"]["score"]["earned"] == 100
    assert (
        environment.client.get(BASE + f"/runs/{cid}/evaluations").json()["evaluations"][1]
        == original
    )
    assert len(environment.fake.params("turn/start")) == 1


@pytest.mark.parametrize(
    "scores,total,expected",
    [
        ([100], 2, {"average": 100, "scored": 1, "total": 2}),
        ([100, 50], 2, {"average": 75, "scored": 2, "total": 2}),
        ([0, 0], 2, {"average": 0, "scored": 2, "total": 2}),
        ([], 0, {"average": None, "scored": 0, "total": 0}),
    ],
)
def test_batch_average_uses_available_scores(scores, total, expected):
    runs = [{"current": {"score": {"earned": score, "final": True}}} for score in scores]
    assert scoring.statistics(runs, total) == expected


def test_retest_scores_are_included_in_the_average():
    blocked = result()
    blocked["criteria"][1].update(level=None, blocker="environment", retry_condition="恢复数据挂载")
    runs = [{"current": assess(value)} for value in (result(), blocked)]
    assert runs[-1]["current"]["retest"]["action"] == "retest"
    assert scoring.statistics(runs) == {"average": 75, "scored": 2, "total": 2}


def test_manual_review_can_save_while_evaluation_writes(grading_setup, monkeypatch):
    import concurrent.futures
    import threading

    from app.core.db.registries import open_jira_agent_db as open_db
    from app.modules.jira_agent.testing import evaluation_repo as evaluations

    environment, peer, _, _, case = grading_setup
    cid = start(environment, case)["runs"][0]["conversation_id"]
    evaluation = wait_eval(environment, cid)
    ready = threading.Event()
    written = threading.Event()
    original = evaluations.evidence_key

    def write():
        with open_db() as conn:
            ready.set()
            conn.execute(
                "UPDATE jira_test_evaluations SET finished_at=? WHERE id=?",
                ("2026-11-24 12:00:00", evaluation["id"]),
            )
            conn.commit()
        written.set()

    with (
        concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool,
        monkeypatch.context() as patch,
    ):
        pending = []

        def evidence_key(*args, **kwargs):
            value = original(*args, **kwargs)
            pending.append(pool.submit(write))
            assert ready.wait(2)
            written.wait(0.1)
            return value

        patch.setattr(evaluations, "evidence_key", evidence_key)
        environment.client._transport.raise_server_exceptions = True
        response = environment.client.post(
            BASE + f"/runs/{cid}/review",
            json={"decision": "partial", "note": "人工已核对，仍有必要交付细节未完成"},
        )
        assert response.status_code == 200, response.text
        pending[0].result(timeout=3)
    run = environment.client.get(BASE + f"/cases/{case['id']}/batches").json()["batches"][0][
        "runs"
    ][0]
    assert run["current"]["source"] == "human" and run["current"]["decision"] == "partial"
    assert run["current"]["score"]["earned"] == 100
