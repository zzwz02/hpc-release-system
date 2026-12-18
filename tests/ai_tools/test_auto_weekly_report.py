"""Automatic report acquisition, evidence coverage, review, persistence and HTTP contract."""

from __future__ import annotations

import datetime as dt
import io
import json
import threading
import time
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.core.config import settings
from app.core.db.sqlite import transaction
from app.db_registries import connect
from app.integrations import jira, llm
from app.main import create_app
from app.modules.ai_tools.mcp import repo as mcp_repo
from app.modules.ai_tools.weekly_report import auto_repo as repo
from app.modules.ai_tools.weekly_report import auto_service as service
from app.modules.ai_tools.weekly_report.attachments import Evidence, text_from
from app.modules.ai_tools.weekly_report.domain import auto_weekly_report as rules
from app.modules.ai_tools.weekly_report.domain import personal_weekly_report as personal_rules
from app.modules.ai_tools.weekly_report.jira_reader import Reader
from app.modules.platform.public import (
    ALL_ROLES,
    require_login,
    roles_for_capability,
    roles_for_tab,
)

OPTS = {
    "group": "pde_hpc",
    "since": "2026-10-11 00:00",
    "until": "2026-10-18 03:00",
    "report_date": "2026-10-16",
}
EPICS = [{"key": "PHS-10", "name": "平台研发"}]


def issue(key="PHS-1"):
    return {
        "key": key,
        "epic_key": "PHS-10",
        "linked_main": [],
        "fields": {
            "summary": "求解器性能",
            "created": "2026-10-01T10:00:00.000+0800",
            "status": {"name": "In Progress"},
            "description": "研发背景",
            "assignee": {"name": "alice", "displayName": "测试同事"},
            "comment": {
                "comments": [
                    {
                        "id": "1",
                        "created": "2026-10-15T10:00:00.000+0800",
                        "updated": "2026-10-15T10:00:00.000+0800",
                        "body": "18 个用例已全部通过，耗时为 A100 的 1.5 倍；精度仍有卡点；"
                        "下一步修复精度，需要协调跨团队修复资源",
                    }
                ],
                "total": 1,
            },
            "attachment": [],
            "issuelinks": [],
        },
        "changelog": {"histories": [], "total": 0},
    }


def payload():
    return {
        "highlights": [
            {"tag": tag, "text": text, "keys": ["PHS-1"]}
            for tag, text in [
                ("研发进展", "18 个用例通过，耗时为 A100 的 1.5 倍"),
                ("卡点", "精度问题待修复"),
                ("需支持", "需协调精度修复资源"),
            ]
        ],
        "customers": [],
        "customer_support": [],
        "epics": [
            {
                "key": "PHS-10",
                "projects": [
                    {
                        "name": "求解器",
                        "keys": ["PHS-1"],
                        "items": [
                            {
                                "text": "18 个用例通过，耗时为 A100 的 1.5 倍；精度问题待修复",
                                "keys": ["PHS-1"],
                            }
                        ],
                    }
                ],
            }
        ],
        "other": [],
        "omitted": [],
        "notes": ["来源为工单最新评论"],
    }


def saved(conn, report_id="older", **overrides):
    report = {
        **OPTS,
        "id": report_id,
        "created_by": "rm",
        "created_at": "2026-10-16 18:00:00",
        "markdown": "历史周报分类",
        "notes": "来源说明",
        "llm": {},
        "evidence": {},
        **overrides,
    }
    with transaction(conn):
        repo.replace(conn, report)
    return report


def wait(registry, job_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = registry.get(job_id)
        if result["status"] != "running":
            return result
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def test_beijing_default_window_and_options(monkeypatch):
    expected = rules.defaults(dt.datetime(2026, 10, 25, 16))
    assert expected == {
        "group": "pde_hpc",
        "since": "2026-10-18 00:00",
        "until": "2026-10-25 03:00",
        "report_date": "2026-10-23",
    }
    assert rules.defaults(dt.datetime(2026, 10, 23, 15))["until"] == "2026-10-23 15:00"
    monkeypatch.setattr(rules, "beijing_now", lambda: dt.datetime(2026, 10, 25, 16))
    assert rules.options(
        group="pde_hpc",
        report_date="2026-10-16",
        since="2026-01-01 00:00",
        until="2026-10-30 00:00",
    ) == OPTS
    for changes in [
        {"group": 'x") OR status=Done'},
        {"report_date": "2026-10-17"},
        {"report_date": "2026-11-06"},
    ]:
        with pytest.raises(ValueError):
            rules.options(**{"group": OPTS["group"], "report_date": OPTS["report_date"], **changes})


def test_render_enforces_real_sources_and_covers_all_issues():
    markdown, notes = rules.render(payload(), OPTS, [issue()], EPICS)
    assert "### 平台研发（PHS-10）" in markdown
    assert "## 第二部分：内部研发 Weekly Update" in markdown
    assert "PHS-1" in notes and "2026-10-16" in markdown
    invalid = payload()
    invalid["epics"][0]["projects"][0]["items"][0]["keys"] = ["PHS-999"]
    with pytest.raises(ValueError, match="不存在的工单"):
        rules.render(invalid, OPTS, [issue()], EPICS)
    with pytest.raises(ValueError, match="工单未覆盖"):
        rules.render(payload(), OPTS, [issue(), issue("PHS-2")], EPICS)
    invalid = payload()
    invalid["customers"] = [deepcopy(invalid["epics"][0]["projects"][0])]
    invalid["customers"][0]["name"] = "某客户"
    with pytest.raises(ValueError, match="多个项目"):
        rules.render(invalid, OPTS, [issue()], EPICS)
    invalid = payload()
    invalid["highlights"][0]["text"] = "长" * 58
    with pytest.raises(ValueError, match="含标签后"):
        rules.render(invalid, OPTS, [issue()], EPICS)


def test_substantive_ignores_sorting_only():
    raw = issue()
    raw["fields"]["comment"] = {"comments": []}
    raw["changelog"] = {"histories": [{"items": [{"field": "Rank"}]}]}
    assert not rules.substantive(raw, OPTS)
    raw["changelog"]["histories"][0]["items"].append({"field": "status"})
    assert rules.substantive(raw, OPTS)


def test_paginated_collection_parent_epic_and_end_filter(monkeypatch):
    parent = issue("PHS-2")
    parent["fields"]["parent"] = {"key": "PHS-10", "fields": {"summary": "平台研发"}}
    raw = issue()
    raw["fields"]["parent"] = {"key": "PHS-2", "fields": {"summary": "求解器父单"}}
    raw["fields"]["comment"] = {"comments": [], "total": 2}
    raw["changelog"] = {"histories": [], "total": 2}
    calls = []

    def get(path):
        calls.append(path)
        if path.startswith("/rest/api/2/search?"):
            query = parse_qs(urlsplit(path).query)
            start = int(query["startAt"][0])
            if "issuetype = Epic" in query["jql"][0]:
                return {
                    "issues": [{"key": "PHS-10", "fields": {"summary": "平台研发"}}],
                    "total": 1,
                }
            return {"issues": [deepcopy(raw if start == 0 else parent)], "total": 2}
        if path.endswith("/field"):
            return []
        if "/comment?" in path:
            offset = int(parse_qs(urlsplit(path).query)["startAt"][0])
            comment = deepcopy(issue()["fields"]["comment"]["comments"][0])
            if offset:
                comment.update(id="2", updated="2026-10-18T10:00:00.000+0800")
            return {"comments": [comment], "total": 2}
        if "/changelog?" in path:
            offset = int(parse_qs(urlsplit(path).query)["startAt"][0])
            return {
                "values": [
                    {
                        "created": "2026-10-15T10:00:00.000+0800"
                        if not offset
                        else "2026-10-18T10:00:00.000+0800",
                        "items": [{"field": "status"}],
                    }
                ],
                "total": 2,
            }
        if "/group/member?" in path:
            return {"values": [], "total": 0}
        raise AssertionError(path)

    reader = Reader(llm.CancelToken())
    # Keep reader.get checking cancellation in separate tests; simulate paginated API here.
    monkeypatch.setattr(reader, "get", get)
    issues, epics, _ = reader.collect(OPTS, lambda _: None)
    assert len(issues) == 2 and epics == EPICS
    assert issues[0]["epic_key"] == "PHS-10"
    assert issues[0]["linked_main"][0]["key"] == "PHS-2"
    assert len(issues[0]["fields"]["comment"]["comments"]) == 1
    assert len(issues[0]["changelog"]["histories"]) == 1
    assert any("窗口后编辑" in w for w in reader.warnings)
    assert any("startAt=1" in p for p in calls)


def test_attachment_table_preserves_empty_result_cells_and_limits(monkeypatch):
    book = Workbook()
    book.active.append(["用例", "性能", "精度"])
    book.active.append(["case1", "通过", None])
    stream = io.BytesIO()
    book.save(stream)
    text = text_from(stream.getvalue(), ".xlsx")
    assert "case1 | 通过 | " in text
    raw = issue()
    raw["fields"]["attachment"] = [{"filename": "huge.pdf", "size": 11 * 1024 * 1024}]
    warnings = []
    monkeypatch.setattr(
        jira,
        "download_attachment",
        lambda *_a, **_kw: pytest.fail("should not download oversized file"),
    )
    assert Evidence(llm.CancelToken(), llm.LlmMeter(), warnings).read(raw) == []
    assert "未读取" in warnings[0]


def test_service_draft_review_repair_and_prior_classification(temp_db, monkeypatch):
    saved(temp_db, report_date="2026-10-09")
    monkeypatch.setattr(Reader, "collect", lambda *_a: ([issue()], EPICS, []))
    calls = []
    initial = payload()
    initial["epics"][0]["projects"][0]["items"][0]["text"] = "长" * 70

    def ask(system, prompt, **kwargs):
        calls.append(prompt)
        assert isinstance(kwargs["cancel"], llm.CancelToken)
        assert not kwargs["cancel"].cancelled
        if prompt.startswith("连接检查"):
            return {"ok": True}
        if "提取本周事实" in prompt:
            return {"facts": "18 个用例通过，耗时为 A100 的 1.5 倍；精度仍有卡点"}
        if "独立评审" in prompt and "原始材料片段" in prompt:
            return {"findings": ["严重 PHS-1：需支持没有来源，应改为客户进展并保留精度卡点"]}
        if "独立评审：" in prompt:
            result = payload()
            result["highlights"][2] = {"tag": "客户进展", "text": "用例验证完成", "keys": ["PHS-1"]}
            return result
        if "必须修正" in prompt:
            return payload()
        return initial

    monkeypatch.setattr(llm, "ask_json", ask)
    token = llm.CancelToken()
    result = service.generate(
        temp_db, OPTS, cancel=token, meter=llm.LlmMeter(), progress=lambda _: None
    )
    assert "18 个用例" in result["markdown"] and "需支持" not in result["markdown"]
    assert any("历史周报分类" in c for c in calls)
    assert any("原始材料片段" in c for c in calls)
    assert "独立评审 1 条" in result["notes"]
    assert result["evidence"]["previous_id"] == "older"
    assert repo.list_reports(temp_db)[0]["id"] == "older"  # service has no write side effects


@pytest.fixture()
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "main.db")
    conf = tmp_path / "runtime.conf"
    conf.write_text(
        "[jira]\nBASE_URL=https://jira.test\nTOKEN=test-token\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "runtime_conf_path", conf)
    current = {"username": "rm", "role": "RM"}
    app = create_app()
    app.dependency_overrides[require_login] = lambda: current.copy()
    client = TestClient(app)
    assert (
        client.post(
            "/api/platform/llm/save",
            json={"base_url": "http://llm.test/v1", "model": "test-model"},
        ).status_code
        == 200
    )
    registry = app.state.context.auto_weekly_report_jobs
    return client, current, registry


@pytest.mark.parametrize("role", ALL_ROLES)
def test_permissions(site, role):
    client, current, _ = site
    current["role"] = role
    view = role in roles_for_tab("weekly-report")
    run = role in roles_for_capability("weekly-report.run")
    assert client.get("/api/weekly-report/auto/reports").status_code == (200 if view else 403)
    assert client.get("/api/weekly-report/auto/reports/missing").status_code == (
        404 if view else 403
    )
    assert client.get("/api/weekly-report/auto/reports/missing/export").status_code == (
        404 if view else 403
    )
    assert client.get("/api/weekly-report/auto/jobs").status_code == (200 if run else 403)
    assert client.get("/api/weekly-report/auto/schedule").status_code == (200 if run else 403)
    if not run:
        assert (
            client.post(
                "/api/weekly-report/auto/schedule/save",
                json={
                    "enabled": True,
                    "jira_group": "pde_hpc",
                    "weekday": 6,
                    "hour": 3,
                    "minute": 0,
                },
            ).status_code
            == 403
        )
    assert client.get("/api/weekly-report/auto/checkpoints").status_code == (200 if run else 403)
    assert client.post(
        f"/api/weekly-report/auto/checkpoints/{OPTS['report_date']}/resume", json={}
    ).status_code == (404 if run else 403)
    assert (
        client.delete(f"/api/weekly-report/auto/checkpoints/{OPTS['report_date']}").status_code
        == (404 if run else 403)
    )
    assert client.post("/api/weekly-report/auto/jobs/missing/watch", json={}).status_code == (
        404 if run else 403
    )
    assert client.post("/api/weekly-report/auto/jobs/missing/cancel", json={}).status_code == (
        404 if run else 403
    )
    assert client.put(
        "/api/weekly-report/auto/reports/missing",
        json={"markdown": "draft", "notes": "", "revision": 1},
    ).status_code == (404 if run else 403)
    if not run:
        assert client.post("/api/weekly-report/auto/generate", json=OPTS).status_code == 403


def test_generate_history_edit_conflict_and_export(site, monkeypatch):
    client, current, registry = site
    monkeypatch.setattr(
        service,
        "generate",
        lambda *_a, **_kw: {
            "markdown": "# 已生成周报",
            "notes": "来源 PHS-1",
            "evidence": {"issues": []},
            "llm": {},
        },
    )
    first = client.post("/api/weekly-report/auto/generate", json=OPTS)
    assert first.status_code == 200
    finished = wait(registry, first.json()["id"])
    assert finished["status"] == "completed"
    report_id = finished["report_id"]
    assert report_id == "2026-W42"
    stream = client.post(f"/api/weekly-report/auto/jobs/{first.json()['id']}/watch", json={})
    assert json.loads(stream.text.splitlines()[-1])["report_id"] == report_id
    report = client.get(f"/api/weekly-report/auto/reports/{report_id}").json()
    assert report["markdown"] == "# 已生成周报" and report["revision"] == 1
    changes = {"markdown": "# 用户调整分类", "notes": "来源 PHS-1", "revision": 1}
    updated = client.put(f"/api/weekly-report/auto/reports/{report_id}", json=changes)
    assert updated.status_code == 200 and updated.json()["revision"] == 2
    assert (
        client.put(
            f"/api/weekly-report/auto/reports/{report_id}", json={**changes, "markdown": "覆盖"}
        ).status_code
        == 409
    )
    current["role"] = "Owner"
    export = client.get(f"/api/weekly-report/auto/reports/{report_id}/export")
    assert "# 用户调整分类" in export.text and "交付说明" in export.text
    assert "filename*=UTF-8''" in export.headers["content-disposition"]
    assert len(client.get("/api/weekly-report/auto/reports").json()["reports"]) == 1


def test_cancellation_duplicate_start_and_failed_generation_preserve_history(site, monkeypatch):
    client, current, registry = site
    conn = connect(settings.db_path)
    saved(conn)
    conn.close()
    entered, release = threading.Event(), threading.Event()

    def generate(*_a, **kwargs):
        entered.set()
        assert release.wait(3)
        # Even a worker returning a result after cancellation must never save it.
        return {"markdown": "cancelled output", "notes": "", "evidence": {}, "llm": {}}

    monkeypatch.setattr(service, "generate", generate)
    job_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
    assert entered.wait(3)
    assert client.post("/api/weekly-report/auto/generate", json=OPTS).status_code == 409
    assert (
        client.post(
            "/api/weekly-report/auto/generate", json={**OPTS, "group": "another_group"}
        ).status_code
        == 409
    )
    assert client.get("/api/weekly-report/auto/reports/older").json()["markdown"] == "历史周报分类"
    assert client.post(f"/api/weekly-report/auto/jobs/{job_id}/cancel", json={}).status_code == 200
    release.set()
    assert wait(registry, job_id)["status"] == "cancelled"

    def fail(*_a, **_kw):
        raise ValueError("未通过来源校验")

    monkeypatch.setattr(service, "generate", fail)
    second = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
    assert wait(registry, second)["status"] == "failed"
    reports = client.get("/api/weekly-report/auto/reports").json()["reports"]
    assert [r["id"] for r in reports] == ["older"]
    assert client.get("/api/weekly-report/auto/reports/older").json()["markdown"] == "历史周报分类"


def test_missing_llm_configuration_visible_before_start(site, monkeypatch, tmp_path):
    client, _, _ = site
    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM llm_settings")
        conn.commit()
    finally:
        conn.close()
    response = client.post("/api/weekly-report/auto/generate", json=OPTS)
    assert response.status_code == 400 and "平台配置 → 通用大模型" in response.json()["error"]
    assert client.get("/api/weekly-report/auto/jobs").json()["jobs"] == []


def test_member_fallback_does_not_attribute_outsider_assignees(monkeypatch):
    reader = Reader(llm.CancelToken())
    raw = issue()
    raw["fields"]["assignee"] = {"name": "outsider", "displayName": "外部门"}

    def search(jql, fields="*all", expand=""):
        if "issuetype = Epic" in jql:
            return [{"key": "PHS-10", "fields": {"summary": "平台研发"}}]
        if "-180d" in jql:
            if fields == "creator":
                return [
                    {
                        "key": "PHS-5",
                        "fields": {"creator": {"name": "alice", "displayName": "本组成员"}},
                    }
                ]
            return []
        return [deepcopy(raw)]

    monkeypatch.setattr(reader, "search", search)

    def get(path):
        if path.endswith("/field"):
            return [{"id": "epic", "schema": {"custom": ":gh-epic-link"}}]
        if "/group/member?" in path:
            raise RuntimeError("HTTP 403")
        raise AssertionError(path)

    raw["fields"]["epic"] = "PHS-10"
    monkeypatch.setattr(reader, "get", get)
    _, _, members = reader.collect(OPTS, lambda _: None)
    assert [m["name"] for m in members] == ["alice"]
    assert "180 天" in reader.warnings[-1]


def test_regeneration_replaces_only_its_week_and_invalidates_old_editor(site, monkeypatch):
    client, current, registry = site
    conn = connect(settings.db_path)
    saved(conn, "previous-week", report_date="2026-10-09")
    conn.close()

    def generate(_conn, opts, **_kwargs):
        return {
            "markdown": f"# {opts['group']} 新周报",
            "notes": f"{opts['since']} 交付说明",
            "evidence": {"group": opts["group"]},
            "llm": {"calls": 3 if opts["group"] == "pde_hpc" else 5},
        }

    monkeypatch.setattr(service, "generate", generate)
    job_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
    first = wait(registry, job_id)
    assert first["status"] == "completed"
    report_id = first["report_id"]
    assert (
        client.put(
            f"/api/weekly-report/auto/reports/{report_id}",
            json={"markdown": "手动修改", "notes": "手工说明", "revision": 1},
        ).status_code
        == 200
    )
    current["username"] = "another-rm"
    changed = {"group": "another_group", "report_date": OPTS["report_date"]}
    job_id = client.post("/api/weekly-report/auto/generate", json=changed).json()["id"]
    second = wait(registry, job_id)
    assert second["status"] == "completed" and second["report_id"] == report_id
    reports = client.get("/api/weekly-report/auto/reports").json()["reports"]
    assert len(reports) == 2 and {r["report_date"] for r in reports} == {"2026-10-09", "2026-10-16"}
    assert reports[0]["week_key"] == "2026-W42"
    assert reports[0]["week_label"] == "2026 W42（10月12日-10月18日）"
    detail = client.get(f"/api/weekly-report/auto/reports/{report_id}").json()
    assert detail["week_key"] == "2026-W42"
    assert detail["week_label"] == "2026 W42（10月12日-10月18日）"
    assert client.get("/api/weekly-report/auto/reports/2026-W42").json()["id"] == report_id
    assert detail["revision"] == 3
    assert detail["created_by"] == "another-rm" and detail["jira_group"] == "another_group"
    assert detail["since"] == OPTS["since"] and detail["markdown"] == "# another_group 新周报"
    assert detail["notes"] == f"{OPTS['since']} 交付说明"
    assert detail["evidence"] == {"group": "another_group"} and detail["llm"] == {"calls": 5}
    assert (
        client.get("/api/weekly-report/auto/reports/previous-week").json()["markdown"]
        == "历史周报分类"
    )
    assert (
        client.put(
            f"/api/weekly-report/auto/reports/{report_id}",
            json={"markdown": "迟到的编辑", "notes": "", "revision": 2},
        ).status_code
        == 409
    )


@pytest.mark.parametrize("failure", [ValueError("未通过校验"), llm.LLMCancelled("已中止")])
def test_no_incomplete_report_is_saved_for_a_new_week(site, monkeypatch, failure):
    client, _, registry = site
    entered, release = threading.Event(), threading.Event()

    def generate(*_a, **_kw):
        entered.set()
        assert release.wait(3)
        raise failure

    monkeypatch.setattr(service, "generate", generate)
    job_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
    try:
        assert entered.wait(3)
        assert client.get("/api/weekly-report/auto/reports").json()["reports"] == []
    finally:
        release.set()
    assert wait(registry, job_id)["status"] in {"cancelled", "failed"}
    assert client.get("/api/weekly-report/auto/reports").json()["reports"] == []


def test_overwrite_and_audit_rollback_together(site, monkeypatch):
    from app.modules.ai_tools.weekly_report import auto_jobs as jobs

    client, _, registry = site
    conn = connect(settings.db_path)
    saved(conn)
    before = repo.get(conn, "older")
    conn.close()
    monkeypatch.setattr(
        service,
        "generate",
        lambda *_a, **_kw: {"markdown": "新内容", "notes": "新说明", "evidence": {}, "llm": {}},
    )

    def fail_audit(*_a, **_kw):
        raise RuntimeError("模拟写入失败")

    monkeypatch.setattr(jobs, "log_audit", fail_audit)
    job_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
    assert wait(registry, job_id)["status"] == "failed"
    conn = connect(settings.db_path)
    assert repo.get(conn, "older") == before
    assert len(repo.list_reports(conn)) == 1
    conn.close()


def test_legacy_per_run_records_migrate_to_latest_per_week(temp_db, tmp_path):
    import sqlite3

    ddl = temp_db.execute(
        "SELECT sql FROM sqlite_master WHERE name='auto_weekly_reports'"
    ).fetchone()["sql"]
    path = tmp_path / "legacy-reports.db"
    legacy = sqlite3.connect(path)
    legacy.execute(ddl)
    rows = [
        ("first", "2026-10-16", "2026-10-16 17:00:00"),
        ("second", "2026-10-16", "2026-10-16 18:00:00"),
        ("latest-tie", "2026-10-16", "2026-10-16 18:00:00"),
        ("previous-week", "2026-10-09", "2026-10-09 18:00:00"),
    ]
    for report_id, friday, created in rows:
        legacy.execute(
            """INSERT INTO auto_weekly_reports
            (id,jira_group,since,until,report_date,created_by,created_at,markdown,notes)
            VALUES (?,'pde_hpc','2026-10-01 12:00','2026-10-17 00:00',?,'rm',?,?,'source')""",
            (report_id, friday, created, report_id),
        )
    legacy.commit()
    legacy.close()
    conn = connect(path)
    assert [r["id"] for r in repo.list_reports(conn)] == ["2026-W42", "2026-W41"]
    assert repo.get(conn, "latest-tie")["markdown"] == "latest-tie"
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("""INSERT INTO auto_weekly_reports SELECT
            'duplicate',jira_group,since,until,report_date,created_by,created_at,markdown,notes,
            evidence_json,llm_json,revision,legacy_id
            FROM auto_weekly_reports WHERE id='2026-W42'""")
    conn.rollback()
    conn.close()


def test_image_timeout_reports_filename_and_skips_later_images_but_reads_text(monkeypatch):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(buffer, format="PNG")
    raw = issue()
    raw["fields"]["attachment"] = [
        {
            "filename": "first.png",
            "content": "image-first",
            "size": len(buffer.getvalue()),
            "created": "2026-10-15T12:00:00+0800",
        },
        {
            "filename": "second.png",
            "content": "image-second",
            "size": len(buffer.getvalue()),
            "created": "2026-10-15T11:00:00+0800",
        },
        {
            "filename": "result.txt",
            "content": "text",
            "size": 4,
            "created": "2026-10-15T10:00:00+0800",
        },
    ]
    downloads, calls, progress, warnings = [], [], [], []

    def download(url, **_kwargs):
        downloads.append(url)
        return buffer.getvalue() if url.startswith("image") else b"18/18 passed"

    def ask(system, prompt, **kwargs):
        calls.append(kwargs)
        assert kwargs["timeout"] == 30 and kwargs["attempts"] == 1
        raise llm.LLMTimeoutError("timeout")

    monkeypatch.setattr(jira, "download_attachment", download)
    monkeypatch.setattr(llm, "ask_json", ask)
    result = Evidence(llm.CancelToken(), llm.LlmMeter(), warnings, progress=progress.append).read(
        raw
    )
    assert len(calls) == 1 and downloads == ["image-first", "text"]
    assert result == [{"filename": "result.txt", "text": "18/18 passed"}]
    assert any("识别图片 PHS-1/first.png（最多 30 秒）" in msg for msg in progress)
    assert any("second.png" in warning and "已停用" in warning for warning in warnings)
    assert any("first.png" in warning and "未识别" in warning for warning in warnings)


def test_image_cancellation_stops_the_job_instead_of_skipping_evidence(monkeypatch):
    from PIL import Image

    stream = io.BytesIO()
    Image.new("RGB", (16, 16)).save(stream, format="PNG")
    raw = issue()
    raw["fields"]["attachment"] = [{"filename": "result.png", "content": "image", "size": 10}]
    monkeypatch.setattr(jira, "download_attachment", lambda *_a, **_kw: stream.getvalue())

    def ask(*_a, **_kwargs):
        raise llm.LLMCancelled("cancelled")

    monkeypatch.setattr(llm, "ask_json", ask)
    warnings = []
    with pytest.raises(llm.LLMCancelled):
        Evidence(llm.CancelToken(), llm.LlmMeter(), warnings).read(raw)
    assert warnings == []


def test_model_preflight_failure_stops_before_jira_acquisition(temp_db, monkeypatch):
    def collect(*_a, **_kwargs):
        pytest.fail("JIRA should not be fetched after a failed model preflight")

    def ask(*_a, **kwargs):
        assert kwargs["timeout"] == 15 and kwargs["attempts"] == 1
        raise llm.LLMTimeoutError("LLM connection timed out")

    monkeypatch.setattr(Reader, "collect", collect)
    monkeypatch.setattr(llm, "ask_json", ask)
    stages = []
    with pytest.raises(llm.LLMTimeoutError):
        service.generate(
            temp_db, OPTS, cancel=llm.CancelToken(), meter=llm.LlmMeter(), progress=stages.append
        )
    assert stages == ["检查模型服务连接"]
    assert repo.list_reports(temp_db) == []


def test_parallel_sources_bounds_requests_and_preserves_source_order():
    barrier = threading.Barrier(service.LLM_WORKERS)
    lock = threading.Lock()
    active = maximum = 0
    entries = [{"key": f"PHS-{i}", "index": i} for i in range(service.LLM_WORKERS * 3)]

    def work(entry, phase_cancel):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        try:
            barrier.wait(timeout=3)
            time.sleep(0.005 * (service.LLM_WORKERS - entry["index"] % service.LLM_WORKERS))
            return entry["index"]
        finally:
            with lock:
                active -= 1

    result = service.parallel_sources(
        entries, work, label="提炼", cancel=llm.CancelToken(), progress=lambda _: None
    )
    assert result == list(range(len(entries)))
    assert maximum == service.LLM_WORKERS


def test_parallel_sources_failure_cancels_sibling_calls_without_cancelling_parent():
    parent = llm.CancelToken()
    barrier = threading.Barrier(service.LLM_WORKERS)
    stopped = []

    def work(entry, phase_cancel):
        barrier.wait(timeout=3)
        if entry["index"] == 0:
            raise ValueError("source failed")
        deadline = time.monotonic() + 3
        while not phase_cancel.cancelled and time.monotonic() < deadline:
            time.sleep(0.005)
        assert phase_cancel.cancelled
        stopped.append(entry["index"])
        raise llm.LLMCancelled("sibling stopped")

    with pytest.raises(ValueError, match="source failed"):
        service.parallel_sources(
            [{"key": str(i), "index": i} for i in range(service.LLM_WORKERS)],
            work,
            label="复核",
            cancel=parent,
            progress=lambda _: None,
        )
    assert len(stopped) == service.LLM_WORKERS - 1 and not parent.cancelled


def test_unexpected_exception_reports_stage_and_logs_masked_traceback(site, monkeypatch, caplog):
    client, _, registry = site

    def boom(_conn, _opts, *, progress, **_kwargs):
        progress("正在查询 JIRA 工单")
        raise TypeError("unexpected header Bearer secret-token-value-12345")

    monkeypatch.setattr(service, "generate", boom)
    with caplog.at_level("ERROR", logger="app.modules.ai_tools.weekly_report.auto_jobs"):
        job_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
        finished = wait(registry, job_id)

    assert finished["status"] == "failed"
    expected_msg = f"在「正在查询 JIRA 工单」阶段失败（TypeError），任务编号 {job_id}"
    assert finished["error"] == expected_msg
    assert finished["message"] == expected_msg
    assert "secret-token-value-12345" not in finished["error"]

    records = [r.getMessage() for r in caplog.records if job_id in r.getMessage()]
    assert len(records) == 1
    assert "正在查询 JIRA 工单" in records[0]
    assert "TypeError: unexpected header Bearer [已打码]" in records[0]
    assert "secret-token-value-12345" not in records[0]


def test_checkpoint_resume_skips_completed_stages_and_clears_on_completion(site, monkeypatch):
    client, current, registry = site
    conn = connect(settings.db_path)
    saved(conn, markdown="已有本周周报")
    conn.close()

    issue_a = issue("PHS-1")
    issue_b = issue("PHS-2")
    issue_b["fields"]["summary"] = "编译器优化"
    reader_calls = 0

    def collect(self, opts, progress):
        nonlocal reader_calls
        reader_calls += 1
        progress("正在查询 JIRA 工单")
        return [issue_a, issue_b], EPICS, []

    monkeypatch.setattr(Reader, "collect", collect)
    fail_second_extract = True
    extract_calls = []

    def ask(system, prompt, **kwargs):
        if prompt.startswith("连接检查"):
            return {"ok": True}
        if "提取本周事实" in prompt:
            if "PHS-2" in prompt and fail_second_extract:
                raise llm.LLMTimeoutError("LLM 调用超过 480 秒，已断开连接")
            key = "PHS-2" if "PHS-2" in prompt else "PHS-1"
            extract_calls.append(key)
            return {"facts": f"{key}：18 个用例通过，耗时为 A100 的 1.5 倍"}
        if "独立评审" in prompt and "原始材料片段" in prompt:
            return {"findings": []}
        result = payload()
        result["epics"][0]["projects"][0]["keys"] = ["PHS-1", "PHS-2"]
        result["epics"][0]["projects"][0]["items"][0]["keys"] = ["PHS-1", "PHS-2"]
        result["highlights"][0]["keys"] = ["PHS-1", "PHS-2"]
        return result

    monkeypatch.setattr(llm, "ask_json", ask)
    with monkeypatch.context():
        job_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
        failed = wait(registry, job_id)
    assert failed["status"] == "failed"
    assert "在「提炼 JIRA 结论" in failed["error"]
    assert "LLM 调用超过 480 秒，已断开连接" in failed["error"]
    assert reader_calls == 1
    assert extract_calls == ["PHS-1"]
    # Existing report is untouched on failure.
    assert client.get("/api/weekly-report/auto/reports/older").json()["markdown"] == "已有本周周报"

    checkpoints = client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"]
    assert len(checkpoints) == 1
    cp = checkpoints[0]
    assert cp["report_date"] == OPTS["report_date"]
    assert cp["status"] == "failed"
    assert cp["progress"] == {
        "evidence_ready": True,
        "total_chunks": 2,
        "facts_done": 1,
        "draft_ready": False,
        "draft_generated": False,
        "reviews_done": 0,
        "revision_generated": False,
    }

    fail_second_extract = False
    current["username"] = "another-rm"
    resumed = client.post(
        f"/api/weekly-report/auto/checkpoints/{OPTS['report_date']}/resume", json={}
    )
    assert resumed.status_code == 200
    assert resumed.json()["resumed"] is True
    finished = wait(registry, resumed.json()["id"])
    assert finished["status"] == "completed"
    # JIRA was NOT re-queried and PHS-1 was NOT re-extracted.
    assert reader_calls == 1
    assert extract_calls == ["PHS-1", "PHS-2"]
    assert client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"] == []
    report = client.get(f"/api/weekly-report/auto/reports/{finished['report_id']}").json()
    assert report["id"] == "older" and report["revision"] == 2
    assert "已有本周周报" not in report["markdown"]


def test_checkpoint_cancel_clear_restart_and_interrupted_recovery(site, monkeypatch):
    client, _, registry = site
    monkeypatch.setattr(Reader, "collect", lambda *_a, **_kw: ([issue("PHS-1")], EPICS, []))
    entered_extract = threading.Event()
    release_extract = threading.Event()

    def ask(system, prompt, **kwargs):
        if prompt.startswith("连接检查"):
            return {"ok": True}
        if "提取本周事实" in prompt:
            entered_extract.set()
            assert release_extract.wait(3)
            raise llm.LLMCancelled("cancelled")
        if "独立评审" in prompt and "原始材料片段" in prompt:
            return {"findings": []}
        return payload()

    monkeypatch.setattr(llm, "ask_json", ask)
    job_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
    try:
        assert entered_extract.wait(3)
        assert (
            client.delete(f"/api/weekly-report/auto/checkpoints/{OPTS['report_date']}").status_code
            == 409
        )
        assert (
            client.post(f"/api/weekly-report/auto/jobs/{job_id}/cancel", json={}).status_code == 200
        )
    finally:
        release_extract.set()
    cancelled = wait(registry, job_id)
    assert cancelled["status"] == "cancelled"
    assert "已保留进度" in cancelled["message"]
    checkpoints = client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"]
    assert len(checkpoints) == 1 and checkpoints[0]["status"] == "cancelled"

    # Simulate an ungraceful process restart while checkpoint was marked 'running'.
    conn = connect(settings.db_path)
    with transaction(conn):
        repo.update_checkpoint_status(
            conn,
            OPTS["report_date"],
            status="running",
            stage="正在按客户和 Epic 编写初稿",
            error="",
            updated_by="rm",
            updated_at="2026-10-16 19:00:00",
            elapsed_seconds=12,
            llm={"calls": 2},
        )
    conn.close()
    interrupted = client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"]
    assert interrupted[0]["status"] == "interrupted" and interrupted[0]["running"] is False

    # DELETE clears the checkpoint and records audit.
    assert (
        client.delete(f"/api/weekly-report/auto/checkpoints/{OPTS['report_date']}").status_code
        == 200
    )
    assert client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"] == []
    assert (
        client.delete(f"/api/weekly-report/auto/checkpoints/{OPTS['report_date']}").status_code
        == 404
    )

    # Fresh POST /generate replaces any leftover checkpoint from scratch.
    conn = connect(settings.db_path)
    with transaction(conn):
        repo.save_checkpoint(
            conn,
            {
                **OPTS,
                "status": "failed",
                "stage": "提炼 JIRA 结论",
                "error": "old error",
                "created_by": "rm",
                "updated_by": "rm",
                "created_at": "2026-10-16 18:00:00",
                "updated_at": "2026-10-16 18:05:00",
                "elapsed_seconds": 30,
                "llm": {"calls": 3},
                "state": {"evidence_ready": True, "evidence": []},
            },
        )
    conn.close()
    monkeypatch.setattr(
        service,
        "generate",
        lambda *_a, **kw: (
            assert_no_checkpoint(kw.get("checkpoint")),
            {"markdown": "# 全新生成", "notes": "新说明", "evidence": {}, "llm": {}},
        )[1],
    )
    fresh_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
    assert wait(registry, fresh_id)["status"] == "completed"
    assert client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"] == []


def assert_no_checkpoint(checkpoint):
    assert checkpoint is None


def test_llm_timeout_preserves_stage_and_logs_warning(site, monkeypatch, caplog):
    client, _, registry = site

    def timeout_on_draft(_conn, _opts, *, progress, **_kwargs):
        progress("正在按客户和 Epic 编写初稿")
        raise llm.LLMTimeoutError("LLM 连续 180 秒无输出，已断开连接")

    monkeypatch.setattr(service, "generate", timeout_on_draft)
    with caplog.at_level("WARNING", logger="app.modules.ai_tools.weekly_report.auto_jobs"):
        job_id = client.post("/api/weekly-report/auto/generate", json=OPTS).json()["id"]
        finished = wait(registry, job_id)

    assert finished["status"] == "failed"
    assert (
        finished["error"]
        == "在「正在按客户和 Epic 编写初稿」阶段失败：LLM 连续 180 秒无输出，已断开连接"
    )
    assert finished["message"] == finished["error"]
    assert any(
        job_id in r.getMessage() and "正在按客户和 Epic 编写初稿" in r.getMessage()
        for r in caplog.records
    )


def test_schedule_config_save_and_sunday_0300_tick(site, monkeypatch):
    client, _, registry = site

    # Default schedule is enabled every Sunday 03:00 for pde_hpc.
    initial = client.get("/api/weekly-report/auto/schedule")
    assert initial.status_code == 200
    data = initial.json()
    assert data["enabled"] is True
    assert data["jira_group"] == "pde_hpc"
    assert data["weekday"] == 6 and data["weekday_label"] == "周日"
    assert data["hour"] == 3 and data["minute"] == 0
    assert data["next_run_at"]

    # Manual POST /generate ignores arbitrary since/until and derives [Sun 00:00, Sun 03:00].
    seen_opts = []
    monkeypatch.setattr(
        service,
        "generate",
        lambda _conn, opts, **_kw: (
            seen_opts.append(opts),
            {"markdown": "# 周报", "notes": "说明", "evidence": {}, "llm": {}},
        )[1],
    )
    manual_id = client.post(
        "/api/weekly-report/auto/generate",
        json={"group": "pde_hpc", "report_date": OPTS["report_date"], "since": "2020-01-01 00:00"},
    ).json()["id"]
    assert wait(registry, manual_id)["status"] == "completed"
    assert seen_opts[-1] == OPTS

    # Before Sunday 03:00 or outside the 4-hour (03:00-07:00) retry window: does not trigger.
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 13, 2, 59)) is None
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 13, 7, 0)) is None

    # Sunday 2026-12-13 03:00 triggers Friday 2026-12-11, [2026-12-06 00:00, 2026-12-13 03:00).
    triggered = registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 0))
    assert triggered is not None
    assert triggered["options"] == {
        "group": "pde_hpc",
        "since": "2026-12-06 00:00",
        "until": "2026-12-13 03:00",
        "report_date": "2026-12-11",
    }
    assert wait(registry, triggered["id"])["status"] == "completed"
    # Second tick in the same week does not re-trigger.
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 5)) is None

    after = client.get("/api/weekly-report/auto/schedule").json()
    assert after["last_scheduled_report_date"] == "2026-12-11"
    assert after["last_status"] == "completed"
    assert after["last_job_id"] == triggered["id"]

    # Saving custom schedule updates defaults group and respects enabled=False.
    saved_sched = client.post(
        "/api/weekly-report/auto/schedule/save",
        json={"enabled": False, "jira_group": "custom_group", "weekday": 6, "hour": 3, "minute": 0},
    )
    assert saved_sched.status_code == 200
    assert saved_sched.json()["enabled"] is False
    assert saved_sched.json()["next_run_at"] == ""
    assert client.get("/api/weekly-report/auto/defaults").json()["group"] == "custom_group"
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 20, 3, 0)) is None

    # Re-enable and verify missing LLM config records a visible failure without crashing.
    assert (
        client.post(
            "/api/weekly-report/auto/schedule/save",
            json={
                "enabled": True,
                "jira_group": "custom_group",
                "weekday": 6,
                "hour": 3,
                "minute": 0,
            },
        ).status_code
        == 200
    )
    conn = connect(settings.db_path)
    with transaction(conn):
        conn.execute("DELETE FROM llm_settings")
    conn.close()
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 20, 3, 0)) is None
    failed_sched = client.get("/api/weekly-report/auto/schedule").json()
    assert failed_sched["last_scheduled_report_date"] == "2026-12-18"
    assert failed_sched["last_status"] == "failed"
    assert "平台配置 → 通用大模型" in failed_sched["last_error"]


def test_schedule_retries_for_four_hours_with_checkpoint_resume_until_success(site, monkeypatch):
    client, _, registry = site
    attempts = []
    cancel_run_started = threading.Event()

    def fake_generate(_conn, opts, *, cancel=None, checkpoint=None, on_checkpoint=None, **_kw):
        attempts.append((opts["report_date"], checkpoint is not None))
        attempt_no = len(attempts)
        if opts["report_date"] == "2026-12-25":
            cancel_run_started.set()
            for _ in range(200):
                if cancel is not None and cancel.cancelled:
                    raise llm.LLMCancelled("自动周报已中止")
                time.sleep(0.01)
            raise AssertionError("expected cancellation")
        if attempt_no == 1:
            raise llm.LLMTimeoutError("LLM 请求超时")
        if attempt_no == 2:
            if on_checkpoint is not None:
                on_checkpoint(
                    {
                        "schema_version": 1,
                        "evidence_ready": True,
                        "issues_count": 1,
                        "keep_summary": [{"key": "PHS-1", "summary": "s"}],
                        "skipped": [],
                        "epics": EPICS,
                        "members": [],
                        "warnings": [],
                        "previous_id": None,
                        "previous_markdown": "",
                        "evidence": [{"key": "PHS-1", "part": 1, "text": "{}"}],
                        "facts_by_chunk": {},
                        "draft_ready": False,
                        "reviews_by_chunk": {},
                    }
                )
            raise RuntimeError("LLM 临时不可用")
        if opts["report_date"] == "2026-12-11":
            return {"markdown": "# 周报", "notes": "说明", "evidence": {}, "llm": {}}
        raise RuntimeError("LLM 持续不可用")

    monkeypatch.setattr(service, "generate", fake_generate)

    # 1. Attempt 1 at 03:00:00 fails; 03:01:00 is skipped due to cooldown; 03:02:00 retries.
    job1 = registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 0, 0))
    assert job1 is not None and job1["resumed"] is False
    assert wait(registry, job1["id"])["status"] == "failed"
    assert client.get("/api/weekly-report/auto/schedule").json()["last_status"] == "failed"
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 1, 0)) is None

    # 2. Attempt 2 saves an evidence_ready checkpoint then fails; 03:05:00 resumes & succeeds.
    job2 = registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 2, 0))
    assert job2 is not None and job2["resumed"] is False
    assert wait(registry, job2["id"])["status"] == "failed"

    job3 = registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 5, 0))
    assert job3 is not None and job3["resumed"] is True
    assert wait(registry, job3["id"])["status"] == "completed"
    assert attempts == [("2026-12-11", False), ("2026-12-11", False), ("2026-12-11", True)]

    sched = client.get("/api/weekly-report/auto/schedule").json()
    assert sched["last_scheduled_report_date"] == "2026-12-11"
    assert sched["last_status"] == "completed"
    assert client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"] == []
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 10, 0)) is None

    # 3. Persistent failure keeps retrying up to 06:58 and stops at 07:00.
    job_a = registry.schedule_tick(now=dt.datetime(2026, 12, 20, 3, 0, 0))
    assert job_a is not None
    assert wait(registry, job_a["id"])["status"] == "failed"
    job_b = registry.schedule_tick(now=dt.datetime(2026, 12, 20, 6, 58, 0))
    assert job_b is not None
    assert wait(registry, job_b["id"])["status"] == "failed"
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 20, 7, 0, 0)) is None

    # 4. Manually cancelling a scheduled run stops retrying within the 4-hour window.
    job_c = registry.schedule_tick(now=dt.datetime(2026, 12, 27, 3, 0, 0))
    assert job_c is not None
    assert cancel_run_started.wait(2)
    assert client.post(f"/api/weekly-report/auto/jobs/{job_c['id']}/cancel").status_code == 200
    assert wait(registry, job_c["id"])["status"] == "cancelled"
    cancelled_sched = client.get("/api/weekly-report/auto/schedule").json()
    assert cancelled_sched["last_scheduled_report_date"] == "2026-12-25"
    assert cancelled_sched["last_status"] == "cancelled"
    assert registry.schedule_tick(now=dt.datetime(2026, 12, 27, 3, 20, 0)) is None

    # 5. Pure rule edge cases: midnight crossing & stale running row recovery after restart.
    sunday_night = {"enabled": True, "jira_group": "pde_hpc", "weekday": 6, "hour": 22, "minute": 0}
    assert rules.due_scheduled_run(sunday_night, now=dt.datetime(2026, 12, 21, 1, 30)) is not None
    assert rules.due_scheduled_run(sunday_night, now=dt.datetime(2026, 12, 21, 2, 0)) is None

    stale_running = {
        "enabled": True,
        "jira_group": "pde_hpc",
        "weekday": 6,
        "hour": 3,
        "minute": 0,
        "last_scheduled_report_date": "2026-12-18",
        "last_status": "running",
        "last_triggered_at": "2026-12-20 03:00:00",
    }
    assert (
        rules.due_scheduled_run(
            stale_running, now=dt.datetime(2026, 12, 20, 3, 5), active_run=True
        )
        is None
    )
    assert (
        rules.due_scheduled_run(
            stale_running, now=dt.datetime(2026, 12, 20, 3, 5), active_run=False
        )
        is not None
    )


def test_render_validation_reports_item_location_width_and_issue_key():
    bad = payload()
    bad["customer_support"] = [
        {"text": "正常条目", "keys": ["PHS-1"]},
        {"text": "超长条目" * 16, "keys": ["PHS-1"]},
    ]
    bad["epics"][0]["projects"][0]["items"][0]["text"] = "发现问题已报 MC3-18181 待修复"
    with pytest.raises(ValueError) as exc_info:
        rules.render(bad, OPTS, [issue()], EPICS)
    msg = str(exc_info.value)
    assert "其他客户支持 第 2 条 超过 60 字上限（当前 64 字，请精简至少 4 字）" in msg
    assert "求解器 第 1 条 正文不应包含工单号（MC3-18181）" in msg


def test_review_and_extract_normalize_variants_and_retry_invalid_shapes(temp_db, monkeypatch):
    assert service.normalize_review_findings({"findings": None}) == []
    assert service.normalize_review_findings({"findings": "无问题"}) == []
    assert service.normalize_review_findings(
        {"findings": [{"严重程度": "高", "单号": "PHS-1", "问题": "说过头"}]}
    ) == ["严重程度：高；单号：PHS-1；问题：说过头"]
    assert service.normalize_review_findings({"wrong": []}) is None
    assert service.normalize_extracted_facts({"facts": ["第一点", "第二点"]}) == "第一点\n第二点"

    monkeypatch.setattr(Reader, "collect", lambda *_a, **_kw: ([issue("PHS-1")], EPICS, []))
    extract_attempts = 0
    review_attempts = 0
    revision_prompts = []

    def ask(system, prompt, **kwargs):
        nonlocal extract_attempts, review_attempts
        if "独立评审：" in prompt:
            revision_prompts.append(prompt)
        if prompt.startswith("连接检查"):
            return {"ok": True}
        if "提取本周事实" in prompt:
            extract_attempts += 1
            if extract_attempts == 1:
                return {"unexpected": "shape"}
            return {"facts": ["18 个用例通过，耗时为 A100 的 1.5 倍"]}
        if "独立评审" in prompt and "原始材料片段" in prompt:
            review_attempts += 1
            if review_attempts == 1:
                return {"findings": 123}
            return {"findings": [{"严重程度": "中", "单号": "PHS-1", "建议": "保持一致"}]}
        return payload()

    monkeypatch.setattr(llm, "ask_json", ask)
    res = service.generate(
        temp_db, OPTS, cancel=llm.CancelToken(), meter=llm.LlmMeter(), progress=lambda _: None
    )
    assert extract_attempts == 2
    assert review_attempts == 2
    assert any("严重程度：中；单号：PHS-1；建议：保持一致" in text for text in revision_prompts)
    assert "独立评审 1 条" in res["notes"]
    assert {"reviews", "facts", "member_snapshots"}.isdisjoint(res["evidence"])


def test_final_validation_still_saves_annotated_report_when_issues_persist(site, monkeypatch):
    client, _, registry = site
    monkeypatch.setattr(
        Reader, "collect", lambda *_a, **_kw: ([issue("PHS-1"), issue("PHS-2")], EPICS, [])
    )
    stubborn = payload()
    stubborn["customer_support"] = [{"text": "超长说明" * 17, "keys": ["PHS-2"]}]
    stubborn["epics"][0]["projects"][0]["items"][0]["text"] = "发现问题已报 MC3-18181 待修复"

    def ask(system, prompt, **kwargs):
        if prompt.startswith("连接检查"):
            return {"ok": True}
        if "提取本周事实" in prompt:
            return {"facts": "18 个用例通过，耗时为 A100 的 1.5 倍"}
        if "独立评审" in prompt and "原始材料片段" in prompt:
            return {"findings": ["中 PHS-1：补充说明"]}
        return deepcopy(stubborn)

    monkeypatch.setattr(llm, "ask_json", ask)
    job_id = client.post(
        "/api/weekly-report/auto/generate",
        json={"group": OPTS["group"], "report_date": OPTS["report_date"]},
    ).json()["id"]
    finished = wait(registry, job_id)
    assert finished["status"] == "completed"
    assert "项校验提示，请核对修改" in finished["message"]
    assert client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"] == []

    detail = client.get(f"/api/weekly-report/auto/reports/{finished['report_id']}").json()
    assert "自动校验提示" in detail["markdown"]
    assert "其他客户支持 第 1 条 超过 60 字上限" in detail["markdown"]
    assert "求解器 第 1 条 正文不应包含工单号（MC3-18181）" in detail["markdown"]
    assert "## 最终校验提示（未通过项）" in detail["notes"]
    assert len(detail["evidence"]["validation_warnings"]) == 2


@pytest.mark.parametrize("member_username", [None, "alice"])
def test_mcp_publications_are_personal_evidence_before_member_filter(
    temp_db, tmp_path, monkeypatch, member_username
):
    conf = tmp_path / "mapping.conf"
    conf.write_text("[jira_agent_users]\nowner1=alice\n", encoding="utf-8")
    monkeypatch.setattr(settings, "runtime_conf_path", conf)
    temp_db.execute(
        "INSERT INTO users(username, role, password_hash, display_name) "
        "VALUES ('owner1', 'Owner', '', 'Alice')"
    )
    for key, cid, username, status in [
        ("PHS-1", 1, "owner1", "ok"),
        ("PHS-1", "2", "bob", "ok"),
        ("PHS-2", "3", "owner1", "ok"),
        ("PHS-1", "4", "owner1", "error"),
        ("PHS-1", "5", "owner1", "ok"),
    ]:
        mcp_repo.insert_log(
            temp_db,
            {
                "created_at": "2026-10-15 10:00:00",
                "username": username,
                "kind": "tool",
                "category": "jira",
                "tool": "jira_add_comment",
                "target_type": "jira_issue",
                "target": key,
                "extra_json": json.dumps({"comment_id": cid}),
                "status": status,
            },
        )
    raw = issue()
    raw["fields"]["assignee"] = {"name": "carol" if member_username else "alice"}
    footer = "\n\n----\n_由 Alice (owner1)（owner1） 通过发布系统 MCP 发布_"
    template = raw["fields"]["comment"]["comments"][0]
    bot = {"name": "jira-bot", "displayName": "机器人"}
    comments = [
        {**template, "id": str(i), "author": bot, "updateAuthor": bot, "body": text}
        for i, text in enumerate(
            ["完成优化" + footer, "Bob 的进展", "其他工单", "伪造署名" + footer, "上周旧评论"], 1
        )
    ]
    comments[-1]["created"] = "2026-10-10T10:00:00.000+0800"
    raw["fields"]["comment"]["comments"] = comments
    monkeypatch.setattr(
        Reader, "collect", lambda *_: ([raw], EPICS, [{"name": "alice"}, {"name": "bob"}])
    )
    bundle = service._collect_evidence_bundle(
        temp_db,
        OPTS,
        cancel=llm.CancelToken(),
        meter=llm.LlmMeter(),
        progress=lambda _: None,
        member_username=member_username,
    )
    roster = {m["username"]: m for m in bundle["member_roster"]}
    assert roster["alice"]["active_keys"] == ["PHS-1"]
    assert not roster["alice"]["assigned_only_keys"]
    if not member_username:
        assert roster["bob"]["active_keys"] == ["PHS-1"]
        overall = json.loads(bundle["evidence"][0]["text"])["comments"]
        assert (
            overall[0]["author"]
            == overall[0]["updateAuthor"]
            == {
                "name": "alice",
                "displayName": "Alice",
            }
        )
        assert overall[0]["body"] == "完成优化"
        assert overall[1]["author"]["name"] == "bob"
    entries, summaries = personal_rules.build_member_evidence_packet(
        "alice", bundle["member_snapshots"]
    )
    assert summaries[0]["involvement"] == "active"
    (own,) = entries[0]["primary_evidence"]["member_comments"]
    assert own["author"] == own["update_author"] == "alice"
    assert own["body"] == "完成优化"
    others = entries[0]["background_context"]["other_comments"]
    assert [item["author"] for item in others] == ["bob", "jira-bot", "jira-bot", "jira-bot"]


def test_personal_weekly_report_domain_splits_primary_vs_background_and_renders():
    shared_issue = issue("PHS-1")
    shared_issue["fields"]["assignee"] = {"name": "m00932", "displayName": "Xiangrong Yi"}
    shared_issue["fields"]["comment"] = {
        "comments": [
            {
                "id": "1",
                "author": {"name": "m00932", "displayName": "Xiangrong Yi"},
                "created": "2026-10-15T10:00:00.000+0800",
                "updated": "2026-10-15T10:00:00.000+0800",
                "body": "完成算子优化，吞吐提升 20%",
            },
            {
                "id": "2",
                "author": {"name": "zhawu", "displayName": "Zhao Wu"},
                "created": "2026-10-15T12:00:00.000+0800",
                "updated": "2026-10-15T12:00:00.000+0800",
                "body": "补充回归验证通过",
            },
        ],
        "total": 2,
    }
    shared_issue["changelog"] = {
        "histories": [
            {
                "author": {"name": "zhawu", "displayName": "Zhao Wu"},
                "created": "2026-10-15T12:05:00.000+0800",
                "items": [{"field": "status", "fromString": "In Progress", "toString": "Done"}],
            }
        ]
    }
    snap = personal_rules.build_member_issue_snapshot(
        shared_issue, [], OPTS, {"PHS-10": "平台研发"}
    )
    roster = personal_rules.build_member_roster(
        [snap],
        [
            {"name": "m00932", "displayName": "Xiangrong Yi"},
            {"name": "zhawu", "displayName": "Zhao Wu"},
            {"name": "luli", "displayName": "Lu Li"},
        ],
        names_map={"m00932": "易向荣", "zhawu": "吴钊", "luli": "李路"},
        db_names={},
    )
    by_user = {item["username"]: item for item in roster}
    assert by_user["m00932"]["display_name"] == "易向荣"
    assert by_user["m00932"]["active_keys"] == ["PHS-1"]
    assert by_user["zhawu"]["active_keys"] == ["PHS-1"]
    assert by_user["luli"]["active_keys"] == []

    entries, summaries = personal_rules.build_member_evidence_packet("m00932", [snap])
    assert len(entries) == 1
    assert entries[0]["involvement"] == "active"
    assert [c["body"] for c in entries[0]["primary_evidence"]["member_comments"]] == [
        "完成算子优化，吞吐提升 20%"
    ]
    assert entries[0]["primary_evidence"]["member_changes"] == []
    assert [c["body"] for c in entries[0]["background_context"]["other_comments"]] == [
        "补充回归验证通过"
    ]
    assert len(entries[0]["background_context"]["other_changes"]) == 1

    md, notes = personal_rules.render_personal(
        {
            "summary": "本周推进算子性能优化。",
            "sections": [
                {
                    "category": "内部研发",
                    "projects": [
                        {
                            "name": "求解器算子优化",
                            "keys": ["PHS-1"],
                            "items": [{"text": "完成算子优化，吞吐提升 20%", "keys": ["PHS-1"]}],
                        }
                    ],
                }
            ],
            "risks": [],
            "next_steps": [{"text": "继续跟进后续压测", "keys": ["PHS-1"]}],
            "omitted": [],
            "notes": ["仅统计本人更新部分"],
        },
        opts=OPTS,
        member=by_user["m00932"],
        issues=summaries,
    )
    assert "# 个人周报 2026-10-16 · 易向荣" in md
    assert "## 内部研发" in md
    assert "本人有更新（主证据）" in notes


def test_scheduled_overall_then_personal_resume_and_manual_isolation(site, monkeypatch):
    client, _, registry = site
    issue1 = issue("PHS-1")
    issue1["fields"]["assignee"] = {"name": "alice", "displayName": "Alice"}
    issue1["fields"]["comment"]["comments"][0]["author"] = {
        "name": "alice",
        "displayName": "Alice",
    }
    issue2 = issue("PHS-2")
    issue2["fields"]["assignee"] = {"name": "bob", "displayName": "Bob"}
    issue2["fields"]["comment"]["comments"][0]["author"] = {"name": "bob", "displayName": "Bob"}
    monkeypatch.setattr(
        Reader,
        "collect",
        lambda *_a, **_kw: (
            [issue1, issue2],
            EPICS,
            [
                {"name": "alice", "displayName": "Alice"},
                {"name": "bob", "displayName": "Bob"},
                {"name": "carol", "displayName": "Carol"},
            ],
        ),
    )

    fail_bob = {"active": True}
    personal_calls = []

    def ask(system, prompt, **kwargs):
        if prompt.startswith("连接检查"):
            return {"ok": True}
        if "提取本周事实" in prompt:
            return {"facts": "18 个用例通过，耗时为 A100 的 1.5 倍"}
        if "独立评审" in prompt and "原始材料片段" in prompt:
            return {"findings": []}
        if "个人工作周报助手" in system:
            if '"username": "bob"' in prompt:
                personal_calls.append("bob")
                if fail_bob["active"]:
                    raise RuntimeError("LLM 临时中断")
                return {
                    "summary": "Bob 本周推进 PHS-2。",
                    "sections": [
                        {
                            "category": "内部研发",
                            "projects": [
                                {
                                    "name": "求解器",
                                    "keys": ["PHS-2"],
                                    "items": [{"text": "完成 PHS-2 验证", "keys": ["PHS-2"]}],
                                }
                            ],
                        }
                    ],
                    "risks": [],
                    "next_steps": [],
                    "omitted": [],
                    "notes": [],
                }
            personal_calls.append("alice")
            return {
                "summary": "Alice 本周推进 PHS-1。",
                "sections": [
                    {
                        "category": "内部研发",
                        "projects": [
                            {
                                "name": "求解器",
                                "keys": ["PHS-1"],
                                "items": [{"text": "完成 PHS-1 优化", "keys": ["PHS-1"]}],
                            }
                        ],
                    }
                ],
                "risks": [],
                "next_steps": [],
                "omitted": [],
                "notes": [],
            }
        # Overall report payload covering both PHS-1 and PHS-2.
        overall = payload()
        overall["epics"][0]["projects"][0]["keys"] = ["PHS-1", "PHS-2"]
        overall["epics"][0]["projects"][0]["items"].append(
            {"text": "Bob 完成 PHS-2 验证", "keys": ["PHS-2"]}
        )
        return overall

    monkeypatch.setattr(llm, "ask_json", ask)

    # Scheduled attempt 1 at 03:00:00 saves overall + alice, fails on bob, keeps checkpoint.
    job1 = registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 0, 0))
    assert job1 is not None
    assert wait(registry, job1["id"])["status"] == "failed"
    reports = client.get("/api/weekly-report/auto/reports").json()["reports"]
    assert len(reports) == 1
    rep_id = reports[0]["id"]
    detail = client.get(f"/api/weekly-report/auto/reports/{rep_id}").json()
    assert "member_snapshots" not in detail["evidence"]
    roster_map = {item["username"]: item for item in detail["member_roster"]}
    assert roster_map["alice"]["has_report"] is True
    assert roster_map["bob"]["has_report"] is False
    assert roster_map["carol"]["has_report"] is False

    conn = connect(settings.db_path)
    try:
        overall = repo.get(conn, rep_id)["evidence"]
        assert {"reviews", "facts", "member_snapshots"}.isdisjoint(overall)
        assert overall["issues"][0] == {"key": "PHS-1", "summary": "求解器性能"}
        alice = repo.get_member_report(conn, rep_id, "alice")["evidence"]
        assert "snapshot" not in alice
        assert alice["issues"][0]["involvement"] == "active"
        checkpoint = repo.get_checkpoint(conn, "2026-12-11")
        state = checkpoint["state"]
        assert state["member_snapshots"] and state["overall_saved"]
        assert {"evidence", "facts_by_chunk", "reviews_by_chunk", "draft"}.isdisjoint(state)
        progress = service.summarize_checkpoint(checkpoint, running=False)["progress"]
        assert progress["facts_done"] == 2
    finally:
        conn.close()

    # Retry at 03:02:00 skips overall & alice, only generates bob, and finishes cleanly.
    fail_bob["active"] = False
    personal_calls.clear()
    job2 = registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 2, 0))
    assert job2 is not None and job2["resumed"] is True
    assert wait(registry, job2["id"])["status"] == "completed"
    assert personal_calls == ["bob"]
    assert "checkpoint_state" not in registry.jobs[job2["id"]]
    assert client.get("/api/weekly-report/auto/checkpoints").json()["checkpoints"] == []

    # Manual overall regeneration does NOT generate personal reports and preserves existing ones.
    personal_calls.clear()
    manual_id = client.post(
        "/api/weekly-report/auto/generate",
        json={"group": "pde_hpc", "report_date": "2026-12-11"},
    ).json()["id"]
    assert wait(registry, manual_id)["status"] == "completed"
    assert personal_calls == []
    assert (
        client.get(f"/api/weekly-report/auto/reports/{rep_id}/members/alice").status_code == 200
    )


def test_personal_report_permissions_edit_and_self_generate(site, monkeypatch):
    client, current, registry = site
    issue1 = issue("PHS-1")
    issue1["fields"]["assignee"] = {"name": "alice_jira", "displayName": "Alice"}
    issue1["fields"]["comment"]["comments"][0]["author"] = {
        "name": "alice_jira",
        "displayName": "Alice",
    }
    issue2 = issue("PHS-2")
    issue2["fields"]["assignee"] = {"name": "bob", "displayName": "Bob"}
    issue2["fields"]["comment"]["comments"][0]["author"] = {"name": "bob", "displayName": "Bob"}

    monkeypatch.setattr(
        Reader,
        "collect",
        lambda *_a, **_kw: (
            [issue1, issue2],
            EPICS,
            [
                {"name": "alice_jira", "displayName": "Alice"},
                {"name": "bob", "displayName": "Bob"},
            ],
        ),
    )

    def ask(system, prompt, **kwargs):
        if prompt.startswith("连接检查"):
            return {"ok": True}
        if "提取本周事实" in prompt:
            return {"facts": "18 个用例通过"}
        if "独立评审" in prompt and "原始材料片段" in prompt:
            return {"findings": []}
        if "个人工作周报助手" in system:
            key = "PHS-1" if '"username": "alice_jira"' in prompt else "PHS-2"
            return {
                "summary": f"完成 {key}",
                "sections": [
                    {
                        "category": "内部研发",
                        "projects": [
                            {
                                "name": "求解器",
                                "keys": [key],
                                "items": [{"text": f"完成 {key} 开发", "keys": [key]}],
                            }
                        ],
                    }
                ],
                "risks": [],
                "next_steps": [],
                "omitted": [],
                "notes": [],
            }
        overall = payload()
        overall["epics"][0]["projects"][0]["keys"] = ["PHS-1", "PHS-2"]
        overall["epics"][0]["projects"][0]["items"].append(
            {"text": "Bob 完成 PHS-2", "keys": ["PHS-2"]}
        )
        return overall

    monkeypatch.setattr(llm, "ask_json", ask)

    # RM generates overall report (without personal reports).
    overall_job = client.post(
        "/api/weekly-report/auto/generate",
        json={"group": "pde_hpc", "report_date": OPTS["report_date"]},
    ).json()["id"]
    rep_id = wait(registry, overall_job)["report_id"]

    # Configure jira_agent_users mapping so Owner "owner1" maps to JIRA "alice_jira".
    conf = settings.runtime_conf_path
    conf.write_text(
        conf.read_text(encoding="utf-8") + "\n[jira_agent_users]\nowner1=alice_jira\n",
        encoding="utf-8",
    )

    # Switch to Owner "owner1": can view overall, generate & edit own ("alice_jira"),
    # blocked (403) from generating/editing "bob" or editing overall.
    current.update({"username": "owner1", "role": "Owner"})
    detail_owner = client.get(f"/api/weekly-report/auto/reports/{rep_id}").json()
    roster_owner = {item["username"]: item for item in detail_owner["member_roster"]}
    assert roster_owner["alice_jira"]["is_self"] is True
    assert roster_owner["alice_jira"]["can_manage"] is True
    assert roster_owner["bob"]["is_self"] is False
    assert roster_owner["bob"]["can_manage"] is False

    assert (
        client.post(f"/api/weekly-report/auto/reports/{rep_id}/members/bob/generate").status_code
        == 403
    )
    assert (
        client.put(
            f"/api/weekly-report/auto/reports/{rep_id}",
            json={"markdown": "# 篡改", "notes": "n", "revision": 1},
        ).status_code
        == 403
    )

    own_job = client.post(
        f"/api/weekly-report/auto/reports/{rep_id}/members/alice_jira/generate"
    )
    assert own_job.status_code == 200
    own_job_id = own_job.json()["id"]
    deadline = time.time() + 5
    while time.time() < deadline:
        st = client.get(f"/api/weekly-report/auto/personal-jobs/{own_job_id}").json()
        if st["status"] != "running":
            break
        time.sleep(0.02)
    assert st["status"] == "completed"

    own_doc = client.get(f"/api/weekly-report/auto/reports/{rep_id}/members/alice_jira").json()
    assert own_doc["can_manage"] is True and own_doc["is_self"] is True
    assert "完成 PHS-1 开发" in own_doc["markdown"]

    edited = client.put(
        f"/api/weekly-report/auto/reports/{rep_id}/members/alice_jira",
        json={"markdown": "# 手工更新", "notes": "补充", "revision": own_doc["revision"]},
    )
    assert edited.status_code == 200
    assert edited.json()["revision"] == own_doc["revision"] + 1
    assert (
        client.put(
            f"/api/weekly-report/auto/reports/{rep_id}/members/alice_jira",
            json={"markdown": "# 冲突", "notes": "x", "revision": own_doc["revision"]},
        ).status_code
        == 409
    )
    exported = client.get(
        f"/api/weekly-report/auto/reports/{rep_id}/members/alice_jira/export"
    )
    assert exported.status_code == 200 and "# 手工更新" in exported.text

    # Switch to RM: can generate & edit bob's personal report; QA cannot access at all.
    current.update({"username": "rm", "role": "RM"})
    bob_job = client.post(
        f"/api/weekly-report/auto/reports/{rep_id}/members/bob/generate"
    )
    assert bob_job.status_code == 200
    bob_job_id = bob_job.json()["id"]
    deadline = time.time() + 5
    while time.time() < deadline:
        st = client.get(f"/api/weekly-report/auto/personal-jobs/{bob_job_id}").json()
        if st["status"] != "running":
            break
        time.sleep(0.02)
    assert st["status"] == "completed"

    current.update({"username": "owner1", "role": "Owner"})
    bob_read_by_owner = client.get(f"/api/weekly-report/auto/reports/{rep_id}/members/bob")
    assert bob_read_by_owner.status_code == 200
    assert bob_read_by_owner.json()["can_manage"] is False
    assert (
        client.put(
            f"/api/weekly-report/auto/reports/{rep_id}/members/bob",
            json={"markdown": "# 越权", "notes": "n", "revision": 1},
        ).status_code
        == 403
    )

    current.update({"username": "qa1", "role": "QA"})
    assert (
        client.get(f"/api/weekly-report/auto/reports/{rep_id}/members/alice_jira").status_code
        == 403
    )


def test_historical_report_exposes_fallback_roster_and_preserves_overall_evidence(
    site, monkeypatch
):
    client, current, _ = site
    conn = connect(settings.db_path)
    saved(
        conn,
        report_id="legacy-1",
        markdown="# 历史整体周报",
        evidence={"issues": [{"key": "PHS-1", "summary": "s"}]},
    )
    conn.close()

    # RM sees fallback roster from names.md even without re-running overall report.
    detail_rm = client.get("/api/weekly-report/auto/reports/legacy-1").json()
    rm_roster = {item["username"]: item for item in detail_rm["member_roster"]}
    assert "m00932" in rm_roster
    assert rm_roster["m00932"]["display_name"] == "易向荣"
    assert rm_roster["m00932"]["can_manage"] is True
    assert rm_roster["m00932"]["has_report"] is False

    # Owner unlisted in names.md still appears first with is_self=True and can_manage=True.
    current.update({"username": "owner_unlisted", "role": "Owner"})
    detail_owner = client.get("/api/weekly-report/auto/reports/legacy-1").json()
    assert detail_owner["member_roster"][0]["username"] == "owner_unlisted"
    assert detail_owner["member_roster"][0]["is_self"] is True
    assert detail_owner["member_roster"][0]["can_manage"] is True
    owner_roster = {item["username"]: item for item in detail_owner["member_roster"]}
    assert owner_roster["m00932"]["can_manage"] is False

    # A personal run should leave historical overall evidence and markdown intact.
    current.update({"username": "rm", "role": "RM"})
    shared_issue = issue("PHS-1")
    shared_issue["fields"]["assignee"] = {"name": "m00932", "displayName": "Xiangrong Yi"}
    shared_issue["fields"]["comment"]["comments"][0]["author"] = {
        "name": "m00932",
        "displayName": "Xiangrong Yi",
    }
    monkeypatch.setattr(
        Reader,
        "collect",
        lambda *_a, **_kw: (
            [shared_issue],
            EPICS,
            [{"name": "m00932", "displayName": "Xiangrong Yi"}],
        ),
    )

    def ask(system, prompt, **kwargs):
        if prompt.startswith("连接检查"):
            return {"ok": True}
        return {
            "summary": "易向荣本周完成 PHS-1 性能优化。",
            "sections": [
                {
                    "category": "内部研发",
                    "projects": [
                        {
                            "name": "求解器",
                            "keys": ["PHS-1"],
                            "items": [{"text": "完成 18 个用例验证", "keys": ["PHS-1"]}],
                        }
                    ],
                }
            ],
            "risks": [],
            "next_steps": [],
            "omitted": [],
            "notes": [],
        }

    monkeypatch.setattr(llm, "ask_json", ask)
    job = client.post("/api/weekly-report/auto/reports/legacy-1/members/m00932/generate")
    assert job.status_code == 200
    job_id = job.json()["id"]
    deadline = time.time() + 5
    while time.time() < deadline:
        st = client.get(f"/api/weekly-report/auto/personal-jobs/{job_id}").json()
        if st["status"] != "running":
            break
        time.sleep(0.02)
    assert st["status"] == "completed"

    personal = client.get("/api/weekly-report/auto/reports/legacy-1/members/m00932")
    assert personal.status_code == 200
    assert "易向荣" in personal.json()["markdown"]

    after = client.get("/api/weekly-report/auto/reports/legacy-1").json()
    assert after["markdown"] == "# 历史整体周报"
    assert after["evidence"] == detail_rm["evidence"]
    after_roster = {item["username"]: item for item in after["member_roster"]}
    assert after_roster["m00932"]["active_count"] == 1
    assert after_roster["m00932"]["has_report"] is True


def test_personal_before_overall_reads_fresh_jira_and_rejects_stale_revision(site, monkeypatch):
    client, current, registry = site
    current.update(username="alice", role="Owner")
    api = "/api/weekly-report/auto"
    endpoint = f"{api}/personal-generate"
    body = {"group": "pde_hpc", "report_date": OPTS["report_date"], "username": "Alice"}
    calls = []
    gate = threading.Event()
    entered = threading.Event()

    def collect(_reader, opts, progress):
        calls.append(opts.copy())
        row = issue()
        row["fields"]["assignee"] = {"name": "bob"}
        row["fields"]["comment"]["comments"][0].update(
            author={"name": "alice"}, body=f"第{len(calls)}次查询"
        )
        other = issue("PHS-98765")
        other["fields"]["assignee"] = {"name": "bob"}
        return [row, other], EPICS, [{"name": "alice"}]

    def ask(system, prompt, **kwargs):
        if prompt.startswith("连接检查"):
            return {"ok": True}
        assert f"第{len(calls)}次查询" in prompt
        assert "PHS-98765" not in prompt
        if len(calls) == 3:
            entered.set()
            assert gate.wait(5)
        return {
            "summary": f"采集{len(calls)}",
            "sections": [
                {
                    "category": "内部研发",
                    "projects": [
                        {
                            "name": "求解器",
                            "keys": ["PHS-1"],
                            "items": [{"text": "验证通过", "keys": ["PHS-1"]}],
                        }
                    ],
                }
            ],
        }

    def terminal(response):
        assert response.status_code == 200
        job_id = response.json()["id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = registry.get_personal_job(job_id, current)
            if job["status"] != "running":
                return job
            time.sleep(0.01)
        raise AssertionError("personal job did not finish")

    monkeypatch.setattr(Reader, "collect", collect)
    monkeypatch.setattr(llm, "ask_json", ask)
    assert client.post(endpoint, json={**body, "username": "bob"}).status_code == 403
    first = terminal(client.post(endpoint, json=body))
    assert first["status"] == "completed", first
    assert first["report_id"] == "2026-W42"
    week = f"{api}/reports/2026-W42"
    member = f"{week}/members/alice"
    (summary,) = client.get(f"{api}/reports").json()["reports"]
    assert summary["id"] == "2026-W42" and not summary["has_overall"]
    assert not client.get(week).json()["has_overall"]
    assert client.get(f"{week}/export").status_code == 404
    doc = client.get(member).json()
    assert doc["id"] == "2026-W42-alice" and doc["revision"] == 1
    assert "snapshot" not in doc["evidence"]
    assert client.post(endpoint, json=body).status_code == 409
    assert terminal(client.post(endpoint, json={**body, "revision": 1}))["status"] == "completed"
    latest = client.get(member).json()
    assert len(calls) == 2 and "采集2" in latest["markdown"]
    assert latest["revision"] == 2 and latest["id"] == doc["id"]
    running = client.post(endpoint, json={**body, "revision": 2})
    try:
        assert entered.wait(5)
        assert client.post(endpoint, json={**body, "revision": 2}).status_code == 409
        assert client.put(member, json={"revision": 2, "markdown": "手改", "notes": ""}).is_success
    finally:
        gate.set()
    assert terminal(running)["status"] == "failed"
    assert client.get(member).json()["markdown"] == "手改"
    conn = connect(settings.db_path)
    try:
        assert repo.get(conn, "2026-W42") is None
        evidence = repo.get_member_report(conn, "2026-W42", "alice")["evidence"]
        assert "snapshot" not in evidence
        assert evidence["issues"] == [
            {"key": "PHS-1", "summary": "求解器性能", "involvement": "active"}
        ]
        assert "第2次查询" not in json.dumps(evidence, ensure_ascii=False)
    finally:
        conn.close()


def test_schedule_after_overall_failure_and_manual_insert_during_generation(site, monkeypatch):
    client, current, registry = site
    started = threading.Event()
    release = threading.Event()
    calls = []
    api = "/api/weekly-report/auto"
    roster = [{"username": name, "active_keys": ["PHS-1"]} for name in ("alice", "bob", "carol")]

    def overall(_conn, opts, **kwargs):
        kwargs["on_checkpoint"](
            {
                "evidence_ready": True,
                "member_roster": roster,
                "member_snapshots": [{"key": "PHS-1"}],
            }
        )
        raise RuntimeError("整体周报失败")

    def personal(_opts, member, _snapshots, **kwargs):
        name = member["username"]
        calls.append(name)
        if name == "bob":
            raise RuntimeError("Bob 生成失败")
        if name == "alice":
            started.set()
            assert release.wait(5)
        return {"markdown": "定时内容", "notes": "", "evidence": {}, "llm": {}}

    monkeypatch.setattr(service, "generate", overall)
    monkeypatch.setattr(service, "generate_personal_report", personal)
    job = registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3))
    assert job
    conn = connect(settings.db_path)
    try:
        assert started.wait(5)
        with transaction(conn, immediate=True):
            service.save_generated_member(
                conn,
                job["options"],
                roster[0],
                {"markdown": "手工保存", "notes": "备注", "evidence": {}, "llm": {}},
                current,
                insert_only=False,
            )
    finally:
        conn.close()
        release.set()
    assert wait(registry, job["id"])["status"] == "failed"
    assert sorted(calls) == ["alice", "bob", "carol"]
    week = f"{api}/reports/2026-W50"
    assert client.get(week).json()["has_overall"] is False
    alice = client.get(f"{week}/members/alice").json()
    assert alice["markdown"] == "手工保存" and alice["revision"] == 1
    assert client.get(f"{week}/members/carol").json()["markdown"] == "定时内容"
    assert client.get(f"{week}/members/bob").status_code == 404
    calls.clear()
    retry = registry.schedule_tick(now=dt.datetime(2026, 12, 13, 3, 2))
    assert retry and retry["resumed"]
    assert wait(registry, retry["id"])["status"] == "failed"
    assert calls == ["bob"]
