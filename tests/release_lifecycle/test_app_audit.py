"""App audit diff helpers and /api/apps/audit access tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.modules.platform.public import get_db, require_login
from app.modules.release_lifecycle.apps import catalog_service, state_service
from app.modules.release_lifecycle.apps.domain import audit_diff
from app.modules.release_lifecycle.qa import verdict_service as qa_service
from tests.conftest import make_app_info, seed_app, seed_cycle, seed_signup, store_app_info


def test_test_docs_diff_reports_field_changes_and_additions() -> None:
    before = [{"id": "t1", "path": "scf", "dataset": "old", "content": "c"}]
    after = [
        {"id": "t1", "path": "scf", "dataset": "new", "content": "c"},
        {"id": "t2", "path": "relax", "owner_added": True},
    ]
    changes = audit_diff.test_docs_diff(before, after)
    labels = {c["label"] for c in changes}
    assert "scf · 测试数据集" in labels
    assert any("relax" in lbl and "新增" in lbl for lbl in labels)
    ds = next(c for c in changes if c["label"] == "scf · 测试数据集")
    assert (ds["old"], ds["new"]) == ("old", "new")


def test_field_diff_and_fmt_audit_value() -> None:
    assert audit_diff.fmt_audit_value(None) == ""
    assert audit_diff.fmt_audit_value(["a", "b"]) == "a, b"
    assert audit_diff.fmt_audit_value(True) == "是"
    assert audit_diff.fmt_audit_value(False) == "否"
    changes = audit_diff.field_diff(
        {"official_name": "Old", "owners": ["a"]},
        {"official_name": "New", "owners": ["a"]},
        {"official_name": "官方名称", "owners": "Owner"},
    )
    assert changes == [{"field": "official_name", "label": "官方名称", "old": "Old", "new": "New"}]


def test_app_info_and_profile_audit_carries_detail_and_filters_by_release(temp_db) -> None:
    conn = temp_db
    app_id = seed_app(conn, owners=["owner_a"])
    rel1 = seed_cycle(conn, name="2099-01")
    rel2 = seed_cycle(
        conn,
        name="2099-02",
        signup_deadline="2099-02-01 23:59",
        qa_deadline="2099-02-23 23:59",
        release_date="2099-02-28",
    )
    seed_signup(conn, rel1, app_id)
    seed_signup(conn, rel2, app_id)
    qa_service.set_qa_status_batch(
        conn, rel2, [{"app_id": app_id, "status": "qa_passed"}], user="qa", role="QA"
    )
    store_app_info(conn, app_id, make_app_info(app_version="2.0", chips=["c500", "n300"]))
    catalog_service.update_profile(
        conn,
        app_id,
        {"description": "更新后的描述"},
        user="owner_a",
        role="Owner",
    )

    all_entries = state_service.get_app_audit(
        conn, app_id=app_id, release_id="", username="rm", role="RM"
    )
    r1_events = {
        e["event"]
        for e in state_service.get_app_audit(
            conn, app_id=app_id, release_id=rel1, username="rm", role="RM"
        )
    }
    r2_events = {
        e["event"]
        for e in state_service.get_app_audit(
            conn, app_id=app_id, release_id=rel2, username="rm", role="RM"
        )
    }
    assert "signup" in r1_events
    assert "qa_set_status" not in r1_events
    assert "qa_set_status" in r2_events
    assert len(all_entries) > len(r1_events)
    assert len(all_entries) > len(r2_events)
    profile_entries = [e for e in all_entries if e["event"] == "update_app_profile"]
    assert profile_entries and profile_entries[0]["detail"]


@pytest.mark.parametrize(
    "username,role,expected",
    [
        ("rm", "RM", 200),
        ("admin", "Admin", 200),
        ("qa", "QA", 200),
        ("owner_a", "Owner", 200),
        ("other_owner", "Owner", 403),
        ("spd", "SPD", 403),
        ("guest", "Guest", 403),
    ],
)
def test_http_app_audit_access_control(temp_db, username: str, role: str, expected: int) -> None:
    app_id = seed_app(temp_db, owners=["owner_a"])
    release_id = seed_cycle(temp_db)
    seed_signup(temp_db, release_id, app_id, target_version="1.0")

    app = create_app()
    app.dependency_overrides[get_db] = lambda: temp_db
    app.dependency_overrides[require_login] = lambda: {
        "username": username,
        "role": role,
        "display_name": username,
    }
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/api/apps/audit", params={"app_id": app_id, "release_id": release_id})
        assert resp.status_code == expected
        if expected == 200:
            entries = resp.json()["entries"]
            assert any(entry["event"] == "signup" for entry in entries)
