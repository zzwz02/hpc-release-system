"""Regression cases for daily interception, release baseline changes and independent SPD triggers."""

from datetime import date

import pytest
from fastapi import Response

from app.core.api.errors import ApiError
from app.core.timeutil import beijing_now
from app.modules.release_lifecycle.coverage import router as coverage
from app.modules.release_lifecycle.coverage.catalog import save, policy, capture
from app.modules.release_lifecycle.coverage.reconcile import candidates, reconcile

ID = dict(
    git_url="hpc_demo", git_branch="master", maca_project="maca", arch="x86", maca_version="v"
)
STAMP = "2026-12-19T01:00:00"


def setup_data():
    rules = {
        chip: dict(
            enabled=True,
            project="maca" if chip != "X201" else "hpcc",
            ecc_off=True,
            apps=[] if chip != "X201" else ["hpl"],
        )
        for chip in ("C500", "X301", "N300", "X201")
    }
    info = dict(
        app_name="demo",
        app_build={
            "ub": dict(
                os="ubuntu20.04",
                arch="amd64",
                build_target="dbg, release",
                supported_chip=list(rules),
            )
        },
        app_test={
            "one": dict(supported_chip={"C500": ["ub"]}, img_target="release"),
            "eight": dict(
                supported_chip={"C500": ["ub"]}, test_gres="host_1x8", img_target="release"
            ),
        },
    )
    app = dict(
        id="demo",
        official_name="Demo",
        owners=[],
        info=info,
        commit_id="a" * 40,
        locked=False,
        **ID,
    )
    return dict(policy=dict(rules=rules), apps=[app]), dict(
        builds=[], events=[], images=[], failures=[], mysql=[], batches=[]
    )


def build(data, n=10, status="success", commit="a", stamp=STAMP):
    b = dict(
        ID,
        job_name="Demo_Release",
        build_number=n,
        status=status,
        started_at=stamp,
        source_kind="git",
        source_revision=commit * 40,
        published=status == "success",
    )
    data["builds"].append(b)
    if status == "success":
        data["images"].append(
            dict(
                b,
                image_tag=f"v-ubuntu20.04-amd64-{n}",
                image_alias="ub",
                image_target="release",
                image_digest=f"sha256:{n}",
            )
        )
    return b


def result(data, case="one", num=10, when="2026-12-19T03:00:00", status="Passed"):
    data["batches"].append(
        dict(
            ID,
            job_name="Demo_Test",
            build_number=20,
            build_started_at=when,
            chip="c500",
            image_alias="ub",
            platform="ub20_x86",
            ecc_state="ON",
            cases=[dict(name=case, status=status, image_digest=f"sha256:{num}")],
        )
    )


def report(catalog, data, mode="master", proj="maca"):
    return next(
        r
        for r in reconcile(catalog, data, mode, "v", mode == "release")["rows"]
        if r["project"] == proj
    )


def test_skips_never_owe_retests():
    cat, d = setup_data()
    build(d, status="skipped")
    r = report(cat, d)
    assert r["status"] == "skipped" and r["history"][0]["items"] == []
    assert len(r["planned"]) == 2


def test_latest_success_survives_later_skip_and_old_results():
    cat, d = setup_data()
    build(d)
    result(d, "one", when="2026-12-19T01:10:00")
    result(d, "eight", when="2026-12-19T01:10:00")
    build(d, 11, commit="b", stamp="2026-12-19T02:00:00")
    result(d, num=11)
    result(d, "eight", num=10)
    build(d, 12, "skipped", stamp="2026-12-19T04:00:00")
    r = report(cat, d)
    assert r["status"] == "partial" and r["current"] == 1
    assert [h["status"] for h in r["history"]] == ["skipped", "partial", "complete"]
    assert r["history"][1]["items"][1]["resource"] == "host_1x8"


def test_aborted_timeout_and_case_failures_count_once():
    cat, d = setup_data()
    build(d)
    result(d, status="Timeout")
    result(d, "eight", status="Aborted")
    result(d, "eight", status="Aborted")
    r = report(cat, d)
    assert r["status"] == "complete" and len(r["history"][0]["items"]) == 2


def test_ordinary_failure_does_not_explain_eight_cards():
    cat, d = setup_data()
    build(d)
    d["events"].append(
        dict(
            ID,
            job_name="Demo_Test",
            build_number=21,
            phase="test_start",
            chip="c500",
            started_at=STAMP,
        )
    )
    d["failures"].append(
        dict(
            ID,
            job_name="Demo_Test",
            build_number=21,
            chip="c500",
            job_type="test",
            record_source="pipeline_diagnosis",
            failed_stage="install maca",
            created_at=STAMP,
        )
    )
    r = report(cat, d)
    assert r["status"] == "prep_failed"
    assert [i["missing"] for i in r["history"][0]["items"]] == [
        "任务失败，平台待核实",
        "未发现启动记录",
    ]


def test_period_release_disabled_whitelist_ecc():
    cat, _ = setup_data()
    rules = coverage.catalog.default_rules()
    info = cat["apps"][0]["info"]
    info["app_test"] = {
        name: dict(supported_chip={k: ["ub"] for k in rules}, test_eccoff=True, **kw)
        for name, kw in [
            ("a", {}),
            ("b", {"enabled": False}),
            ("c", {"test_period": "weekly"}),
            ("d", {"ignore_release": True}),
        ]
    }
    get = lambda p, m: candidates(info, rules, p, "x86", m)[2]
    assert len(get("maca", "master")) == 8
    assert [(i["chip"], i["ecc"]) for i in get("maca", "release")] == [
        ("C500", "ON"),
        ("C500", "OFF"),
        ("X301", "ON"),
        ("N300", "ON"),
    ]
    assert not get("hpcc", "master")
    info["app_name"] = "hpl"
    assert len(get("hpcc", "release")) == 2


def test_release_changed_never_credits_previous_commit():
    cat, d = setup_data()
    build(d)
    result(d)
    result(d, "eight")
    cat["apps"][0]["commit_id"] = "b" * 40
    r = report(cat, d, "release")
    assert r["status"] == "changed" and r["current"] == -1
    assert r["history"][0]["status"] == "complete"
    build(d, 11, "failure", "b", "2026-12-20T01:00:00")
    assert report(cat, d, "release")["status"] == "failure"


def test_partial_artifacts_never_establish_success():
    cat, d = setup_data()
    build(d)
    d["builds"][0]["status"] = "failure"
    assert report(cat, d)["status"] == "failure"
    d["builds"] = []
    assert report(cat, d)["status"] == "history"


def test_missing_image_target_and_build_only():
    cat, d = setup_data()
    build(d)
    d["images"][0]["image_target"] = "dbg"
    assert report(cat, d)["status"] == "no_images"
    cat["apps"][0]["info"]["app_test"] = {}
    assert report(cat, d)["status"] == "no_tests"


def test_no_cross_project_or_cross_version_results():
    cat, d = setup_data()
    build(d)
    result(d)
    result(d, "eight")
    d["batches"][0]["maca_project"] = "hpcc"
    d["batches"][1]["maca_version"] = "v-old"
    assert report(cat, d)["status"] == "no_start"


@pytest.mark.parametrize("mode", ["master", "release"])
def test_board_owner_scope_uses_roster_even_without_builds(temp_db, monkeypatch, mode):
    source, data = setup_data()
    source.update(estimated=False, captured_at=STAMP)
    demo = source["apps"][0]
    demo["owners"] = ["dev2"]
    source["apps"].append(dict(demo, id="other", git_url="hpc_other", owners=["co", "dev"]))
    build(data)
    monkeypatch.setattr(coverage.catalog, "capture", lambda *_: source)
    monkeypatch.setattr(
        coverage,
        "releases",
        lambda _: [dict(id="r", sealed=False, versions=[dict(name="v", enabled=True)])],
    )
    monkeypatch.setattr(
        coverage.cicd_agent_client, "_request_agent_payload", lambda *args, **kwargs: (200, data)
    )

    def load(role="Owner", username="dev", **params):
        return coverage.board(
            Response(),
            mode=mode,
            day=date(2026, 1, 1),
            version="v",
            user={"username": username, "role": role},
            conn=temp_db,
            **params,
        )

    mine = load()
    assert mine["scope"] == "mine" and mine["total_apps"] == 1
    assert {row["app_id"] for row in mine["rows"]} == {"other"}
    assert {row["status"] for row in mine["rows"]} == {
        "no_build" if mode == "master" else "pending_build"
    }
    assert load(username="co", scope="mine")["rows"] == mine["rows"]
    assert load(username="unassigned")["rows"] == []
    assert load(username="unassigned")["total_apps"] == 0
    full = load(scope="all")
    assert full["scope"] == "all" and full["total_apps"] == 2
    assert {row["app_id"] for row in full["rows"]} == {"demo", "other"}
    for role in ("RM", "QA", "SPD"):
        assert load(role)["rows"] == full["rows"]
        assert load(role, scope="mine")["scope"] == "all"


def save_rules(db, mode, revision, rules):
    return coverage.update_policy(
        mode, coverage.Edit(revision=revision, rules=rules), {"username": "rm"}, db
    )


def test_chip_changes_are_mode_specific_and_use_saved_list(temp_db):
    today = beijing_now().date()
    initial = capture(temp_db, today)["policy"]
    rules = initial["rules"]
    rules.pop("C500")
    rules[" x401-a "] = dict(project="maca", enabled=True, ecc_off=False, apps=["Demo", "demo"])
    saved = save_rules(temp_db, "master", 0, rules)
    assert saved["revision"] == 1 and saved["updated_by"] == "rm"
    assert saved["rules"]["X401-A"]["apps"] == ["demo"]
    assert saved["rules"]["X201"]["apps"] == ["hpcg", "hpl", "pyfr", "vasp-openacc"]
    assert "C500" in saved["presets"] and "C500" not in saved["rules"]
    assert coverage.read_policy("master", {}, temp_db) == saved
    assert capture(temp_db, today)["policy"]["rules"] == saved["rules"]
    assert policy(temp_db, "release")["rules"] == saved["presets"]

    cat, _ = setup_data()
    info = cat["apps"][0]["info"]
    info["app_build"]["ub"]["supported_chip"].append("x401-a")
    info["app_test"]["eight"]["supported_chip"]["X401-A"] = ["ub"]
    plan = candidates(info, saved["rules"], "maca", "x86", "master")[2]
    assert [(item["chip"], item["resource"]) for item in plan] == [("X401-A", "host_1x8")]
    with pytest.raises(ApiError) as err:
        save_rules(temp_db, "master", 0, {})
    assert err.value.status_code == 409
    save_rules(temp_db, "master", 1, {})
    assert policy(temp_db, "master")["rules"] == {}
    assert capture(temp_db, today)["policy"]["rules"] == {}


def test_deleting_a_chip_preserves_sealed_release_snapshots(temp_db):
    today = beijing_now().date()
    frozen = capture(temp_db, today, "r", True)
    rules = policy(temp_db, "release")["rules"]
    del rules["X201"]
    save_rules(temp_db, "release", 0, rules)
    assert "X201" not in capture(temp_db, today, "open")["policy"]["rules"]
    assert "X201" in frozen["policy"]["rules"]
    assert capture(temp_db, today, "r", True) == frozen


@pytest.mark.parametrize("chip", ["X301", "N300"])
@pytest.mark.parametrize("mode", ["master", "release"])
def test_ecc_off_follows_saved_chip_policy_and_case_setting(temp_db, chip, mode):
    cat, _ = setup_data()
    info = cat["apps"][0]["info"]
    for case in info["app_test"].values():
        case["supported_chip"] = {chip: ["ub"]}
    info["app_test"]["eight"]["test_eccoff"] = True

    def expected_cases():
        rules = policy(temp_db, mode)["rules"]
        return [(i["case"], i["ecc"]) for i in candidates(info, rules, "maca", "x86", mode)[2]]

    on_only = [("one", "ON"), ("eight", "ON")]
    assert expected_cases() == on_only
    rules = policy(temp_db, mode)["rules"]
    rules[chip]["ecc_off"] = True
    saved = save_rules(temp_db, mode, 0, rules)
    assert saved["rules"][chip]["ecc_off"]
    assert not saved["presets"][chip]["ecc_off"]
    assert expected_cases() == [*on_only, ("eight", "OFF")]
    other_mode = "release" if mode == "master" else "master"
    assert not policy(temp_db, other_mode)["rules"][chip]["ecc_off"]
    rules[chip]["ecc_off"] = False
    save_rules(temp_db, mode, 1, rules)
    assert expected_cases() == on_only


def test_chip_validation_preserves_name_and_project_constraints(temp_db):
    rules = policy(temp_db, "master")["rules"]
    new = rules["C500"]
    for invalid in (
        {"C500": new, " c500 ": new},
        {"X 401": new},
        {" ": new},
        {"A" * 65: new},
        {"X201": new},
    ):
        with pytest.raises(ApiError) as err:
            save_rules(temp_db, "master", 0, invalid)
        assert err.value.status_code == 422
    assert policy(temp_db, "master")["revision"] == 0


def test_policy_isolation_and_optimistic_lock(temp_db):
    m = policy(temp_db, "master")
    m["rules"]["N300"]["enabled"] = False
    assert save(temp_db, "master", 0, m["rules"], "test")["revision"] == 1
    assert policy(temp_db, "release")["rules"]["N300"]["enabled"]
    with pytest.raises(ValueError):
        save(temp_db, "master", 0, m["rules"], "test")


def test_capture_respects_stopped_and_release_enrollment(temp_db):
    c = temp_db
    for i, st in (("x", "running"), ("y", "stopped")):
        c.execute("INSERT INTO apps(id,git_url,cicd_status) VALUES(?,?,?)", (i, i, st))
    c.commit()
    assert [a["id"] for a in capture(c, date(2026, 1, 1))["apps"]] == ["x"]


def test_release_prefers_matching_success_over_later_skip_and_other_commit():
    cat, d = setup_data()
    build(d)
    result(d, "one", when="2026-12-19T01:10:00")
    build(d, 11, "skipped", "a", "2026-12-19T02:00:00")
    build(d, 12, "success", "b", "2026-12-20T01:00:00")
    r = report(cat, d, "release")
    assert r["current"] == 2
    assert r["status"] == "partial"


def test_only_eight_card_plan_is_unaffected_by_ordinary_task_failure():
    cat, d = setup_data()
    del cat["apps"][0]["info"]["app_test"]["one"]
    build(d)
    d["events"].append(
        dict(
            ID,
            job_name="Demo_Test",
            build_number=21,
            phase="test_start",
            chip="c500",
            started_at=STAMP,
        )
    )
    d["failures"].append(
        dict(
            ID,
            job_name="Demo_Test",
            build_number=21,
            chip="c500",
            job_type="test",
            record_source="pipeline_diagnosis",
            failed_stage="install maca",
            created_at=STAMP,
        )
    )
    assert report(cat, d)["status"] == "no_start"


def test_today_policy_saved_into_daily_snapshot(temp_db):
    today = beijing_now().date()
    current = capture(temp_db, today)
    rules = current["policy"]["rules"]
    rules["C500"]["enabled"] = False
    saved = save(temp_db, "master", 0, rules, "rm")
    assert capture(temp_db, today)["policy"] == saved


def test_mysql_cannot_override_known_resource_mismatch():
    cat, d = setup_data()
    build(d)
    d["events"].append(
        dict(
            ID,
            job_name="Demo_Test",
            build_number=20,
            phase="test_start",
            chip="c500",
            started_at=STAMP,
        )
    )
    result(d, "eight")
    d["mysql"].append(
        dict(
            ID,
            job_name="Demo_Test",
            name="eight",
            chip="C500",
            platform="ub20_x86",
            ecc_state="ON",
            image_digest="sha256:10",
            app_name="demo",
            started_at=STAMP,
            status="Passed",
        )
    )
    r = report(cat, d)
    assert r["status"] == "no_results"
    assert r["history"][0]["items"][1]["missing"] == "未发现启动记录"


def test_unassigned_preparation_failure_is_a_clue_only():
    cat, d = setup_data()
    build(d)
    d["failures"].append(
        dict(
            ID,
            id=3936,
            job_name="Demo_Test",
            build_number=21,
            chip="c500",
            job_type="test",
            record_source="pipeline_diagnosis",
            failed_stage="set pri_mem",
            created_at=STAMP,
        )
    )
    r = report(cat, d)
    assert r["status"] == "test_failed"
    assert all("#3936，资源和平台待核实" in i["missing"] for i in r["history"][0]["items"])


def test_one_mysql_row_cannot_cover_two_aliases_with_the_same_digest():
    cat, d = setup_data()
    build(d)
    info = cat["apps"][0]["info"]
    info["app_build"]["another"] = info["app_build"]["ub"]
    info["app_test"]["one"]["supported_chip"]["C500"].append("another")
    d["images"].append(dict(d["images"][0], image_alias="another"))
    d["mysql"].append(
        dict(
            ID,
            job_name="Demo_Test",
            name="one",
            chip="C500",
            platform="ub20_x86",
            ecc_state="ON",
            image_digest="sha256:10",
            app_name="demo",
            started_at=STAMP,
            status="Passed",
        )
    )
    r = report(cat, d)
    assert len(r["history"][0]["items"]) == 3
    assert r["status"] == "no_start"


def test_task_aborted_does_not_count_as_an_aborted_case():
    cat, d = setup_data()
    build(d)
    result(d, "one", status="Timeout")
    d["events"].append(
        dict(
            ID,
            job_name="Demo_Test",
            build_number=21,
            phase="test_start",
            chip="c500",
            resource="host_1x8",
            started_at=STAMP,
            task_result="ABORTED",
            task_url="https://jenkins.invalid/21/",
        )
    )
    r = report(cat, d)
    assert r["status"] == "partial"
    one, eight = r["history"][0]["items"]
    assert one["cicd"] == "Timeout" and "task_aborted" not in one
    assert eight["task_aborted"] and eight["test_number"] == 21
    assert eight["missing"] == "任务已中止，未收到用例结果"
    assert not eight.get("mysql") and not eight.get("cicd")


def test_reporting_error_explains_database_only_records():
    cat, d = setup_data()
    build(d)
    d["events"].append(
        dict(
            ID,
            job_name="Demo_Test",
            build_number=21,
            phase="test_start",
            chip="c500",
            resource="host_1x8",
            started_at=STAMP,
            task_result="SUCCESS",
            report_error="URLError",
            task_url="https://jenkins.invalid/21/",
        )
    )
    d["mysql"].append(
        dict(
            ID,
            job_name="Demo_Test",
            name="eight",
            chip="C500",
            platform="ub20_x86",
            ecc_state="ON",
            image_digest="sha256:10",
            app_name="demo",
            started_at=STAMP,
            status="Passed",
        )
    )
    r = report(cat, d)
    one, eight = r["history"][0]["items"]
    assert "report_error" not in one
    assert (
        eight["mysql"] == "Passed" and eight["report_error"] == "URLError" and not eight.get("cicd")
    )
