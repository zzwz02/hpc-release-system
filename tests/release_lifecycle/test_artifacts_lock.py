"""Artifact lock/unlock, draft preview, test-scope CSV, and profile description limit tests."""

from __future__ import annotations

import csv
import io

import pytest
from fastapi.testclient import TestClient

from app.core.api.errors import DomainValidationError
from app.main import create_app
from app.modules.platform.public import (
    ALL_ROLES,
    get_db,
    has_capability,
    require_login,
    roles_for_tab,
)
from app.modules.release_lifecycle.apps import catalog_service
from app.modules.release_lifecycle.apps.domain import app_info as app_info_domain
from app.modules.release_lifecycle.apps.domain.app_profile import (
    app_description_count,
    normalize_app_description,
)
from app.modules.release_lifecycle.artifacts import service as artifact_service
from app.modules.release_lifecycle.cycles import publish_service as cycle_service
from app.modules.release_lifecycle.entries import service as entries_service
from tests.conftest import (
    close_qa,
    make_app_info,
    seed_app,
    seed_cycle,
    seed_legacy_qa,
    seed_signup,
)


@pytest.fixture()
def api(temp_db):
    app = create_app()
    current = {"user": {"username": "rm", "role": "RM", "display_name": "RM"}}

    def override_db():
        yield temp_db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[require_login] = lambda: current["user"]
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, lambda user: current.update(user=user)


def test_get_test_scope_csv_excludes_withdrawn_and_excluded_tests(temp_db, api) -> None:
    conn = temp_db
    client, set_user = api
    conn.execute(
        "INSERT INTO users(username, password_hash, role, display_name) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name",
        ("owner_a", "hash", "Owner", "Owner A"),
    )
    conn.commit()
    seed_app(
        conn,
        "alpha",
        official_name="Alpha",
        git_url="ssh://gerrit/alpha",
        git_branch="main",
        owners=["owner_a"],
        app_info=make_app_info(
            app_name="alpha",
            app_version="2.0",
            tests={"sanity": ["c500"], "perf": ["c500", "x301"]},
        ),
    )
    seed_app(conn, "withdrawn_app", official_name="WithdrawnApp", owners=["owner_a"])
    release_id = seed_cycle(conn, name="2099-03")
    seed_signup(conn, release_id, "alpha", target_version="2.0", excluded_tests=["perf"])
    withdrawn_entry = seed_signup(conn, release_id, "withdrawn_app", target_version="1.0")
    entries_service.withdraw(conn, withdrawn_entry["id"], user="rm", role="RM")

    csv_text, filename = artifact_service.get_test_scope_csv(conn, release_id)
    assert filename == "test_scope_2099-03.csv"
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) == 1
    assert rows[0]["app_name"] == "Alpha"
    assert rows[0]["version"] == "2.0"
    assert rows[0]["owners"] == "Owner A"
    assert rows[0]["test"] == "sanity"
    assert rows[0]["chips"] == "c500"
    assert rows[0]["command"] == "alpha sanity"

    resp = client.get("/api/artifacts/test-scope.csv", params={"release_id": release_id})
    assert resp.status_code == 200
    assert resp.content.startswith(b"\xef\xbb\xbf")
    assert 'filename="test_scope_2099-03.csv"' in resp.headers["content-disposition"]
    assert "Alpha" in resp.text
    assert "WithdrawnApp" not in resp.text

    assert client.get("/api/artifacts/test-scope.csv").status_code == 400
    set_user({"username": "owner_a", "role": "Owner", "display_name": "Owner A"})
    assert (
        client.get("/api/artifacts/test-scope.csv", params={"release_id": release_id}).status_code
        == 403
    )


def test_draft_preview_vs_final_lock_and_unlock_artifacts(temp_db, api) -> None:
    conn = temp_db
    client, _ = api
    seed_app(
        conn,
        "manual_ok",
        official_name="ManualOK",
        doc_target="manual",
        app_info=make_app_info(app_name="manual_ok", app_version="1.0"),
    )
    seed_app(
        conn,
        "ai_ok",
        official_name="AiOK",
        doc_target="ai4sci",
        app_info=make_app_info(app_name="ai_ok", app_version="1.0"),
    )
    seed_app(
        conn,
        "blocked",
        official_name="BlockedApp",
        doc_target="manual",
        app_info=make_app_info(app_name="blocked", app_version="1.0"),
    )
    release_id = seed_cycle(conn, name="2099-04")
    seed_signup(conn, release_id, "manual_ok", target_version="1.0")
    seed_signup(conn, release_id, "ai_ok", target_version="1.0")
    seed_signup(conn, release_id, "blocked", target_version="1.0")
    seed_legacy_qa(
        conn,
        release_id,
        [
            {"app_id": "manual_ok", "status": "has_issues", "issue_note": "偶发超时"},
            {"app_id": "ai_ok", "status": "qa_passed", "issue_note": ""},
            {"app_id": "blocked", "status": "cannot_release", "issue_note": "严重故障"},
        ],
    )

    # Final artifacts cannot be generated before publish/lock.
    with pytest.raises(DomainValidationError, match="Final artifacts require"):
        artifact_service.generate_final_artifacts(conn, release_id)
    assert (
        client.post(
            "/api/artifacts/generate",
            json={"release_id": release_id, "final": True},
        ).status_code
        == 400
    )

    # Draft preview includes releasable manual + ai4sci apps, excludes cannot_release.
    drafts = artifact_service.generate_artifacts(conn, release_id, user="rm", role="RM")
    assert "ManualOK" in drafts["release_note"]
    assert "AiOK" in drafts["release_note"]
    assert "BlockedApp" not in drafts["release_note"]
    assert "ManualOK" in drafts["manual"]
    assert "QA 备注：偶发超时" in drafts["manual"]
    assert "AiOK" not in drafts["manual"]
    assert "AiOK" in drafts["ai4sci"]
    assert "ManualOK" not in drafts["ai4sci"]
    assert conn.execute("SELECT COUNT(*) FROM artifacts WHERE final = 1").fetchone()[0] == 0

    # Publish writes final=1 artifacts and blocks subsequent draft regeneration.
    close_qa(conn, release_id)
    cycle_service.publish(conn, release_id, user="rm", role="RM")
    assert conn.execute("SELECT COUNT(*) FROM artifacts WHERE final = 1").fetchone()[0] == 4
    with pytest.raises(DomainValidationError, match="已发布"):
        artifact_service.generate_artifacts(conn, release_id, user="rm", role="RM")
    assert (
        client.post("/api/artifacts/generate", json={"release_id": release_id}).status_code == 400
    )

    # Unlock clears final artifacts and allows draft generation again.
    cycle_service.unlock(conn, release_id, reason="重新生成", user="rm", role="RM")
    assert conn.execute("SELECT COUNT(*) FROM artifacts WHERE final = 1").fetchone()[0] == 0
    regenerated = client.post("/api/artifacts/generate", json={"release_id": release_id})
    assert regenerated.status_code == 200
    assert set(regenerated.json()["artifacts"]) == {"release_note", "manual", "ai4sci", "data"}


@pytest.mark.parametrize("role", ALL_ROLES)
def test_artifact_http_download_and_generate_role_gates(temp_db, api, role: str) -> None:
    conn = temp_db
    client, set_user = api
    seed_app(conn, "app1", official_name="AppOne")
    release_id = seed_cycle(conn, name="2099-05")
    seed_signup(conn, release_id, "app1", target_version="1.0")
    seed_legacy_qa(conn, release_id, [{"app_id": "app1", "status": "qa_passed", "issue_note": ""}])
    artifact_service.generate_artifacts(conn, release_id, user="rm", role="RM")
    artifact_service.generate_manager_review(conn, release_id, user="rm", role="RM")

    set_user({"username": role.lower(), "role": role, "display_name": role})

    gen_resp = client.post("/api/artifacts/generate", json={"release_id": release_id})
    assert gen_resp.status_code == (200 if has_capability(role, "artifact.generate") else 403)

    pub_resp = client.get("/api/artifacts/release_note", params={"release_id": release_id})
    if role in roles_for_tab("artifacts"):
        assert pub_resp.status_code == 200
        assert pub_resp.headers["x-artifact-name"] == "release_note.md"
        assert pub_resp.headers["x-artifact-generated-at"]
        assert "AppOne" in pub_resp.text
    else:
        assert pub_resp.status_code == 403

    mr_resp = client.get("/api/artifacts/manager_review", params={"release_id": release_id})
    if role not in roles_for_tab("artifacts") or not has_capability(role, "artifact.view.internal"):
        assert mr_resp.status_code == 403
    else:
        assert mr_resp.status_code == 200
        assert mr_resp.content.startswith(b"\xef\xbb\xbf")
        assert "AppOne" in mr_resp.text


def test_get_missing_artifact_returns_404(temp_db, api) -> None:
    _, _ = temp_db, api
    client, _ = api
    release_id = seed_cycle(temp_db, name="2099-06")
    resp = client.get("/api/artifacts/release_note", params={"release_id": release_id})
    assert resp.status_code == 404


def test_normalize_app_description_counts_words_cjk_and_punctuation(temp_db, api) -> None:
    assert normalize_app_description("  简短描述  ") == "简短描述"
    assert app_description_count("hello world，中国!") == 6
    thirty = " ".join(f"word{i}" for i in range(30))
    thirty_one = " ".join(f"word{i}" for i in range(31))
    assert normalize_app_description(thirty) == thirty
    with pytest.raises(ValueError, match="30"):
        normalize_app_description(thirty_one)

    app_id = seed_app(temp_db, owners=["owner_test"])
    with pytest.raises(ValueError, match="30"):
        catalog_service.update_profile(
            temp_db,
            app_id,
            {"description": thirty_one},
            user="owner_test",
            role="Owner",
        )
    client, set_user = api
    set_user({"username": "owner_test", "role": "Owner", "display_name": "Owner"})
    bad = client.post(
        "/api/apps/profile",
        json={"app_id": app_id, "fields": {"description": thirty_one}},
    )
    assert bad.status_code == 400
    assert "30" in bad.json()["error"]


def test_app_info_parse_excludes_weekly_disabled_and_separates_arm_chips() -> None:
    weekly = {
        "app_version": "22",
        "app_name": "amber",
        "app_build": {
            "ubuntu20.04_amd64": {
                "build_target": "release",
                "arch": "amd64",
                "supported_chip": ["c500"],
                "enabled": True,
            }
        },
        "app_test": {
            "daily_test": {
                "test_cmd": "bash daily.sh",
                "supported_chip": {"c500": ["ubuntu20.04_amd64"]},
                "enabled": True,
                "test_period": "daily",
            },
            "weekly_test": {
                "test_cmd": "bash weekly.sh",
                "supported_chip": {"c500": ["ubuntu20.04_amd64"]},
                "enabled": True,
                "test_period": "weekly",
            },
        },
    }
    parsed_weekly = app_info_domain.parse_app_info(weekly)
    paths = [t["path"] for t in parsed_weekly["tests"]]
    assert "daily_test" in paths
    assert "weekly_test" not in paths

    disabled_and_arm = {
        "app_version": "22",
        "app_name": "amber",
        "app_build": {
            "ubuntu20.04_amd64": {
                "build_target": "release",
                "arch": "amd64",
                "supported_chip": ["c500", "x301"],
                "enabled": True,
            },
            "ubuntu20.04_aarch64": {
                "build_target": "release",
                "arch": "aarch64",
                "supported_chip": ["c600"],
                "enabled": True,
            },
            "disabled_env": {
                "build_target": "release",
                "arch": "amd64",
                "supported_chip": ["n300"],
                "enabled": False,
            },
        },
        "app_test": {},
    }
    parsed = app_info_domain.parse_app_info(disabled_and_arm)
    assert parsed["x86_chips"] == ["C500", "X301"]
    assert parsed["arm_chips"] == ["C600"]
    assert "N300" not in parsed["x86_chips"]
