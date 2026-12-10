import json
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.api.errors import ApiError, register_error_handlers
from app.modules.platform.public import get_db, require_login
from app.modules.release_lifecycle.cicd import gate_router as release_gate
from app.modules.release_lifecycle.cicd import gate_service as gate
from app.modules.release_lifecycle.cicd.repo import release_gate_repo
from tests.conftest import close_qa, close_signup, seed_app, seed_cycle, seed_signup

SHA = "a" * 40


@pytest.fixture()
def enrolled(temp_db):
    app = seed_app(temp_db, git_url="hpc_testapp", commit_id=SHA)
    release = seed_cycle(temp_db, name="3.10.2")
    entry = seed_signup(temp_db, release, app)
    gate.save_version(
        temp_db,
        release_gate.VersionWrite(maca_version="3.10.2.11", release_id=release),
        {"username": "rm", "role": "RM"},
    )
    return entry


def request(**updates):
    return release_gate.GateCheck(
        **{
            "build_type": "release",
            "maca_version": "3.10.2.11",
            "git_url": "ssh://gerrit.metax-internal.com:29418/PDE/HPC/hpc_testapp.git",
            "git_branch": "maca",
            **updates,
        }
    )


def test_checks_order_exact_versions_and_success(temp_db, enrolled):
    assert (
        gate.check(temp_db, request(maca_version="3.10.2.110"))["reason"] == "version_unauthorized"
    )
    assert gate.check(temp_db, request(git_branch="other"))["decision"] == "skip"
    assert gate.check(temp_db, request())["reason"] == "preflight_passed"
    result = gate.check(
        temp_db,
        request(
            phase="verify", baseline_commit=SHA, actual_commit=SHA, resolved_expected_commit=SHA
        ),
    )
    assert result["reason"] == "passed"
    assert result["evidence"]["code_owner"] == "owner_test"
    assert result["evidence"]["snapshot_id"] == enrolled["locked_version_id"]


def test_lock_precedes_commit_and_withdrawal_skips(temp_db, enrolled):
    temp_db.execute("UPDATE entries SET build_locked=1 WHERE id=?", (enrolled["id"],))
    temp_db.commit()
    result = gate.check(temp_db, request(phase="verify"))
    assert result["reason"] == "build_locked"
    assert result["evidence"]["build_locked"] is True
    assert result["evidence"]["release_locked"] is False
    temp_db.execute("UPDATE entries SET status='withdrawn' WHERE id=?", (enrolled["id"],))
    temp_db.commit()
    assert gate.check(temp_db, request())["decision"] == "skip"


def test_archived_release_distinguished_from_app_lock(temp_db, enrolled):
    temp_db.execute("UPDATE releases SET released_locked=1 WHERE id=?", (enrolled["release_id"],))
    temp_db.commit()
    result = gate.check(temp_db, request())
    assert result["reason"] == "build_locked"
    assert result["evidence"]["build_locked"] is False
    assert result["evidence"]["release_locked"] is True


def test_snapshot_not_global_head_and_no_sync_or_mutation(temp_db, enrolled):
    temp_db.execute("UPDATE apps SET sync_head_commit=? WHERE id=?", ("b" * 40, enrolled["app_id"]))
    temp_db.commit()
    assert gate.check(temp_db, request())["evidence"]["expected_commit"] == SHA
    assert (
        gate.check(
            temp_db,
            request(
                phase="verify",
                baseline_commit=SHA,
                actual_commit="b" * 40,
                resolved_expected_commit=SHA,
            ),
        )["reason"]
        == "commit_mismatch"
    )
    assert (
        temp_db.execute(
            "SELECT commit_id FROM app_info_versions WHERE id=?", (enrolled["locked_version_id"],)
        ).fetchone()[0]
        == SHA
    )


def test_changed_missing_or_unresolvable_baseline_is_not_code_owner_failure(temp_db, enrolled):
    assert (
        gate.check(temp_db, request(phase="verify", baseline_commit="b" * 40))["reason"]
        == "service_error"
    )
    assert (
        gate.check(temp_db, request(phase="verify", baseline_commit=SHA))["reason"]
        == "service_error"
    )
    assert (
        gate.check(
            temp_db, request(phase="verify", baseline_commit=SHA, resolved_expected_commit=SHA)
        )["reason"]
        == "service_error"
    )
    temp_db.execute(
        "UPDATE app_info_versions SET commit_id='' WHERE id=?", (enrolled["locked_version_id"],)
    )
    temp_db.commit()
    assert gate.check(temp_db, request())["reason"] == "service_error"


def test_renamed_release_cannot_authorize_wrong_major_version(temp_db, enrolled):
    temp_db.execute("UPDATE releases SET name='3.10.3' WHERE id=?", (enrolled["release_id"],))
    temp_db.commit()
    assert gate.check(temp_db, request())["reason"] == "service_error"


def test_short_commit_requires_resolved_prefix_not_substring(temp_db, enrolled):
    temp_db.execute(
        "UPDATE app_info_versions SET commit_id='abcdef1' WHERE id=?",
        (enrolled["locked_version_id"],),
    )
    temp_db.commit()
    sha = "abcdef1" + "2" * 33
    assert (
        gate.check(
            temp_db,
            request(
                phase="verify",
                baseline_commit="abcdef1",
                actual_commit=sha,
                resolved_expected_commit=sha,
            ),
        )["decision"]
        == "allow"
    )
    bad = "2" + "abcdef1" + "2" * 32
    assert (
        gate.check(
            temp_db,
            request(
                phase="verify",
                baseline_commit="abcdef1",
                actual_commit=bad,
                resolved_expected_commit=bad,
            ),
        )["reason"]
        == "service_error"
    )


def test_repo_identity_uses_xml_path_and_manifest_branch(temp_db, enrolled):
    temp_db.execute(
        "UPDATE apps SET git_url='APP/slurm/hpc_slurm_25.05.8.xml',git_branch='master',"
        "cicd_repo_type='repo' WHERE id=?",
        (enrolled["app_id"],),
    )
    temp_db.commit()
    result = gate.check(
        temp_db, request(git_url="APP/slurm/hpc_slurm_25.05.8.xml", git_branch="master")
    )
    assert result["evidence"]["expected_commit"] == SHA
    assert (
        gate.check(
            temp_db, request(git_url="APP/slurm/hpc_slurm_25.05.8.xml", git_branch="maca-v25.05.8")
        )["decision"]
        == "skip"
    )


def test_version_change_audited_stale_write_rejected_and_published_cannot_enable(temp_db, enrolled):
    body = release_gate.VersionWrite(
        maca_version="3.10.2.11",
        release_id=enrolled["release_id"],
        enabled=False,
        expected_revision=0,
    )
    gate.save_version(temp_db, body, {"username": "rm", "role": "RM"})
    assert gate.check(temp_db, request())["reason"] == "version_unauthorized"
    with pytest.raises(ApiError):
        gate.save_version(temp_db, body, {"username": "rm", "role": "RM"})
    assert (
        temp_db.execute(
            "SELECT count(*) FROM audit WHERE event='release_build_admission'"
        ).fetchone()[0]
        == 2
    )
    temp_db.execute("UPDATE releases SET released_locked=1 WHERE id=?", (enrolled["release_id"],))
    temp_db.commit()
    with pytest.raises(ValueError):
        gate.save_version(
            temp_db,
            body.model_copy(update={"enabled": True, "expected_revision": 1}),
            {"username": "rm", "role": "RM"},
        )


@pytest.mark.parametrize("advance", [close_signup, close_qa], ids=["signup_closed", "qa_closed"])
def test_unsealed_release_can_add_admission_after_deadlines(temp_db, enrolled, advance):
    advance(temp_db, enrolled["release_id"])
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(release_gate.router)
    app.dependency_overrides[get_db] = lambda: temp_db
    app.dependency_overrides[require_login] = lambda: {"username": "rm", "role": "RM"}
    with TestClient(app) as client:
        releases = client.get("/api/cicd/release-gate/versions").json()["releases"]
        assert any(r["id"] == enrolled["release_id"] and not r["released_locked"] for r in releases)
        response = client.post(
            "/api/cicd/release-gate/versions",
            json={
                "maca_version": "3.10.2.12",
                "release_id": enrolled["release_id"],
            },
        )
        assert response.status_code == 200, response.text
    assert gate.check(temp_db, request(maca_version="3.10.2.12"))["reason"] == "preflight_passed"


@pytest.mark.parametrize(
    "role,status", [("RM", 200), ("SPD", 403), ("Owner", 403), ("QA", 403), ("Admin", 403)]
)
def test_version_write_is_rm_only(temp_db, enrolled, role, status):
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(release_gate.router)
    app.dependency_overrides[get_db] = lambda: temp_db
    app.dependency_overrides[require_login] = lambda: {"username": "actor", "role": role}
    with TestClient(app) as client:
        response = client.post(
            "/api/cicd/release-gate/versions",
            json={"maca_version": "3.10.2.12", "release_id": enrolled["release_id"]},
        )
    assert response.status_code == status, response.text


def test_machine_check_requires_platform_token(temp_db, enrolled):
    from app.modules.platform.auth import token_service as api_token_service

    created = api_token_service.create(
        temp_db, {"username": "owner_test", "role": "Owner"}, "Jenkins"
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(release_gate.router)
    app.dependency_overrides[get_db] = lambda: temp_db
    with TestClient(app) as client:
        for authorization in ("", "Bearer old", "Bearer rsapi_invalid", "Basic cm06cm0="):
            assert (
                client.post(
                    "/api/cicd/release-gate/check",
                    json=request().model_dump(),
                    headers={"Authorization": authorization},
                ).status_code
                == 401
            )
        assert (
            client.post(
                "/api/cicd/release-gate/check",
                json=request().model_dump(),
                headers={"Authorization": "Bearer " + created["token"]},
            ).status_code
            == 200
        )


def test_release_gate_check_root_alias_matches_cicd_endpoint(temp_db, enrolled):
    from app.modules.platform.auth import token_service as api_token_service

    created = api_token_service.create(
        temp_db, {"username": "owner_test", "role": "Owner"}, "Jenkins"
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(release_gate.router)
    app.dependency_overrides[get_db] = lambda: temp_db
    headers = {"Authorization": "Bearer " + created["token"]}
    payload = request(
        phase="verify", baseline_commit=SHA, actual_commit=SHA, resolved_expected_commit=SHA
    ).model_dump()
    with TestClient(app) as client:
        assert client.post("/api/release-gate/check", json=payload).status_code == 401
        r_alias = client.post("/api/release-gate/check", json=payload, headers=headers)
        r_cicd = client.post("/api/cicd/release-gate/check", json=payload, headers=headers)
    assert r_alias.status_code == 200
    assert r_alias.json() == r_cicd.json()
    assert r_alias.json()["decision"] == "allow"
    assert r_alias.json()["reason"] == "passed"


def delete_request(**updates):
    return release_gate.VersionDelete(
        **{"confirm_version": "3.10.2.11", "expected_revision": 0, **updates}
    )


@pytest.mark.parametrize("sealed", [False, True])
def test_delete_revokes_admission_and_keeps_release_entry_and_audit(temp_db, enrolled, sealed):
    temp_db.execute(
        "UPDATE releases SET released_locked=? WHERE id=?", (sealed, enrolled["release_id"])
    )
    temp_db.commit()
    release_before = tuple(
        temp_db.execute("SELECT * FROM releases WHERE id=?", (enrolled["release_id"],)).fetchone()
    )
    entry_before = tuple(
        temp_db.execute("SELECT * FROM entries WHERE id=?", (enrolled["id"],)).fetchone()
    )
    result = gate.delete_version(
        temp_db, "3.10.2.11", delete_request(), {"username": "rm", "role": "RM"}
    )
    assert result["versions"] == []
    assert release_gate_repo.get_version(temp_db, "3.10.2.11") is None
    assert gate.check(temp_db, request())["reason"] == "version_unauthorized"
    deleted = release_gate_repo.get_version(temp_db, "3.10.2.11", include_deleted=True)
    assert deleted["deleted_at"] and not deleted["enabled"] and deleted["revision"] == 1
    assert (
        tuple(
            temp_db.execute(
                "SELECT * FROM releases WHERE id=?", (enrolled["release_id"],)
            ).fetchone()
        )
        == release_before
    )
    assert (
        tuple(temp_db.execute("SELECT * FROM entries WHERE id=?", (enrolled["id"],)).fetchone())
        == entry_before
    )
    audit = temp_db.execute(
        "SELECT * FROM audit WHERE event='release_build_admission' ORDER BY id DESC"
    ).fetchone()
    assert audit["user"] == "rm" and audit["role"] == "RM"
    detail = json.loads(audit["detail"])
    assert detail["action"] == "deleted" and detail["before"]["maca_version"] == "3.10.2.11"
    assert detail["after"]["deleted_at"]


def test_delete_exact_confirmation_stale_revision_and_recreation(temp_db, enrolled):
    user = {"username": "rm", "role": "RM"}
    for wrong in ["3.10.2", "3.10.2.110", " 3.10.2.11"]:
        with pytest.raises(ValueError):
            gate.delete_version(temp_db, "3.10.2.11", delete_request(confirm_version=wrong), user)
    write = release_gate.VersionWrite(
        maca_version="3.10.2.11",
        release_id=enrolled["release_id"],
        enabled=False,
        expected_revision=0,
    )
    gate.save_version(temp_db, write, user)
    with pytest.raises(ApiError) as err:
        gate.delete_version(temp_db, "3.10.2.11", delete_request(), user)
    assert err.value.status_code == 409
    gate.delete_version(temp_db, "3.10.2.11", delete_request(expected_revision=1), user)
    with pytest.raises(ApiError) as err:
        gate.delete_version(temp_db, "3.10.2.11", delete_request(expected_revision=1), user)
    assert err.value.status_code == 404
    # A stale editor cannot revive the deleted row; a new entry is explicit.
    with pytest.raises(ApiError):
        gate.save_version(temp_db, write.model_copy(update={"expected_revision": 2}), user)
    gate.save_version(
        temp_db, write.model_copy(update={"expected_revision": -1, "enabled": True}), user
    )
    assert release_gate_repo.get_version(temp_db, "3.10.2.11")["revision"] == 3
    assert gate.check(temp_db, request())["decision"] == "allow"
    with pytest.raises(ApiError):
        gate.delete_version(temp_db, "3.10.2.11", delete_request(expected_revision=1), user)


@pytest.mark.parametrize("role", ["Owner", "SPD", "QA"])
def test_delete_api_requires_rm(temp_db, enrolled, role):
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(release_gate.router)
    app.dependency_overrides[get_db] = lambda: temp_db
    with TestClient(app) as client:
        url = "/api/cicd/release-gate/versions/3.10.2.11"
        assert client.request("DELETE", url, json=delete_request().model_dump()).status_code == 401
        app.dependency_overrides[require_login] = lambda: {"username": "owner_test", "role": role}
        assert client.request("DELETE", url, json=delete_request().model_dump()).status_code == 403
        assert release_gate_repo.get_version(temp_db, "3.10.2.11")["enabled"]
        app.dependency_overrides[require_login] = lambda: {"username": "rm", "role": "RM"}
        assert client.request("DELETE", url, json={"expected_revision": 0}).status_code == 422
        assert (
            client.request(
                "DELETE", url, json=delete_request(confirm_version="3.10.2").model_dump()
            ).status_code
            == 400
        )
        assert client.request("DELETE", url, json=delete_request().model_dump()).status_code == 200


def test_delete_and_audit_are_atomic(temp_db, enrolled):
    with (
        patch.object(gate, "log_audit", side_effect=RuntimeError("audit unavailable")),
        pytest.raises(RuntimeError),
    ):
        gate.delete_version(
            temp_db, "3.10.2.11", delete_request(), {"username": "rm", "role": "RM"}
        )
    assert release_gate_repo.get_version(temp_db, "3.10.2.11")["enabled"]


def test_old_database_adds_deletion_column_without_changing_admission(temp_db, enrolled):
    from app.db_registries import init_db

    temp_db.execute("ALTER TABLE release_build_versions DROP COLUMN deleted_at")
    temp_db.commit()
    init_db(temp_db)
    init_db(temp_db)
    row = release_gate_repo.get_version(temp_db, "3.10.2.11")
    assert row["deleted_at"] == "" and row["revision"] == 0 and row["enabled"]
    assert gate.check(temp_db, request())["decision"] == "allow"
