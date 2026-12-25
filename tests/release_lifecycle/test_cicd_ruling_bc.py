"""App-backed CICD request lifecycle tests.

``apps.id`` is the CICD identity: requests carry ``cicd_task_requests.app_id``
(``task_id`` holds the same id for the existing API field), and a new App row
appears only when its create request takes effect (rule 7).  The legacy
``cicd_tasks`` table may still exist in the schema, but no business rows are
written there.
"""

from __future__ import annotations

import pytest

from app.core.api.errors import DomainValidationError
from app.modules.release_lifecycle.apps.repo import apps_repo
from app.modules.release_lifecycle.cicd import delivery_service, request_service, task_service

APP_NAME = "RulingBCTestApp"
APP_ID = "rulingbctestapp"
REPO_NAME = "hpc_ruling_bc"
BRANCH = "main"

CREATE_CONFIG = {
    "app_version": "1.0",
    "build_product": ["maca"],
    "community_artifact": ["image"],
    "build_image": "hpc/ruling-bc:latest",
    "test_timeout": 40,
    "notes": "ruling-bc test",
}


def task_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM cicd_tasks").fetchone()[0]


def submit_create(conn, *, username: str = "rm", role: str = "RM") -> dict:
    """Submit a create request for the test App (no App row yet)."""
    return request_service.submit_new_app(
        conn,
        official_name=APP_NAME,
        repo_type="git",
        repo_name=REPO_NAME,
        branch=BRANCH,
        doc_target="manual",
        app_type="分子动力学",
        config=dict(CREATE_CONFIG),
        submitter=username,
        submitter_role=role,
        submitter_display=f"{role} display",
    )["request"]


def approve(conn, req_id: int, *, reviewer: str = "rm", role: str = "RM", **kwargs) -> dict:
    return request_service.approve_request(
        conn,
        req_id,
        reviewer=reviewer,
        reviewer_role=role,
        **kwargs,
    )


class TestRulingBCRoles:
    def test_cicd_create_roles_are_owner_and_rm(self):
        assert task_service.CICD_CREATE_ROLES == frozenset({"Owner", "RM"})

    def test_cicd_approver_roles_are_rm_only(self):
        assert task_service.CICD_APPROVER_ROLES == frozenset({"RM"})

    @pytest.mark.parametrize("role", ["Admin", "SPD", "Guest"])
    def test_non_create_roles_cannot_submit(self, temp_db, role):
        with pytest.raises(PermissionError):
            submit_create(temp_db, username=role.lower(), role=role)


class TestAppBackedSubmit:
    @pytest.mark.parametrize("role,username", [("RM", "rm"), ("Owner", "owner_test")])
    def test_allowed_submitters_create_pending_request_without_an_app(
        self, temp_db, role, username
    ):
        req = submit_create(temp_db, username=username, role=role)
        assert req["status"] == "pending"
        assert req["request_type"] == "create"
        assert req["app_id"] is None
        assert req["reviewer"] == ""
        assert req["is_self_approved"] == 0
        # Rule 7: the App appears only when the request takes effect.
        assert apps_repo.list_apps(temp_db) == []
        assert task_count(temp_db) == 0

    def test_duplicate_create_for_the_same_identity_is_rejected(self, temp_db):
        submit_create(temp_db)
        with pytest.raises(DomainValidationError, match="未完成的新增 App 申请"):
            submit_create(temp_db)

    def test_modify_request_needs_an_existing_app(self, temp_db):
        with pytest.raises(DomainValidationError, match="有效 App"):
            request_service.submit_request(
                temp_db,
                task_id="missing-app",
                request_type="modify",
                payload={"notes": {"old": "", "new": "x"}},
                submitter="rm",
                submitter_role="RM",
                source="app_workbench",
            )

    def test_create_through_submit_request_is_refused(self, temp_db):
        with pytest.raises(DomainValidationError, match="新增 App"):
            request_service.submit_request(
                temp_db,
                task_id=None,
                request_type="create",
                payload={"app_name": APP_NAME},
                submitter="rm",
                submitter_role="RM",
                source="app_workbench",
            )


class TestAppBackedApproval:
    def test_rm_approval_creates_the_app_without_a_task_row(self, temp_db):
        req = submit_create(temp_db, username="owner_test", role="Owner")
        approved = approve(temp_db, req["id"], reviewer="rm")
        assert approved["status"] == "approved"
        assert approved["reviewer"] == "rm"
        assert approved["app_id"] == APP_ID
        assert approved["task_id"] == APP_ID
        assert approved["is_self_approved"] == 0
        assert task_count(temp_db) == 0

        app = apps_repo.get_app(temp_db, APP_ID)
        assert app["official_name"] == APP_NAME
        assert app["cicd_status"] == "running"
        assert app["owners"] == ["owner_test"]
        assert app["git_branch"] == BRANCH

    def test_self_approval_sets_audit_flag(self, temp_db):
        req = submit_create(temp_db, username="rm", role="RM")
        approved = approve(temp_db, req["id"], reviewer="rm")
        assert approved["is_self_approved"] == 1

    def test_approval_applies_app_cicd_config(self, temp_db):
        req = submit_create(temp_db)
        approve(temp_db, req["id"], reviewer="rm")
        app = apps_repo.get_app(temp_db, APP_ID)
        assert app["cicd_repo_type"] == "git"
        assert app["cicd_community_artifact"] == "image"
        assert app["cicd_build_image"] == "hpc/ruling-bc:latest"
        assert app["cicd_test_timeout"] == "40"
        assert app["cicd_notes"] == "ruling-bc test"

    def test_dispatch_to_spd_creates_the_app_only_on_delivery(self, temp_db):
        req = submit_create(temp_db)
        dispatched = approve(temp_db, req["id"], reviewer="rm", approval_mode="dispatch_spd")
        assert dispatched["status"] == "approved"
        assert dispatched["delivery_status"] == "pending"
        assert apps_repo.get_app(temp_db, APP_ID) is None

        delivered = delivery_service.deliver_request(
            temp_db, req["id"], deliverer="spd", deliverer_role="SPD"
        )
        assert delivered["delivery_status"] == "delivered"
        assert apps_repo.get_app(temp_db, APP_ID)["cicd_build_image"] == "hpc/ruling-bc:latest"

    def test_rejected_create_leaves_no_app_behind(self, temp_db):
        req = submit_create(temp_db)
        rejected = request_service.reject_request(
            temp_db, req["id"], reviewer="rm", reviewer_role="RM", review_note="不需要"
        )
        assert rejected["status"] == "rejected"
        assert apps_repo.list_apps(temp_db) == []
        # The identity is free again after a rejection.
        assert submit_create(temp_db)["status"] == "pending"

    def test_admin_cannot_approve(self, temp_db):
        req = submit_create(temp_db, username="owner_test", role="Owner")
        with pytest.raises(PermissionError):
            approve(temp_db, req["id"], reviewer="admin", role="Admin")


class TestAppBackedModify:
    def test_config_modify_applies_on_approval(self, temp_db):
        approve(temp_db, submit_create(temp_db)["id"])
        req = request_service.submit_request(
            temp_db,
            task_id=APP_ID,
            request_type="modify",
            payload={"notes": {"old": "ruling-bc test", "new": "changed"}},
            submitter="rm",
            submitter_role="RM",
            source="app_workbench",
        )
        assert req["app_id"] == APP_ID
        approve(temp_db, req["id"])
        assert apps_repo.get_app(temp_db, APP_ID)["cicd_notes"] == "changed"

    def test_config_modify_must_come_from_the_app_workbench(self, temp_db):
        approve(temp_db, submit_create(temp_db)["id"])
        with pytest.raises(DomainValidationError, match="App 工作台"):
            request_service.submit_request(
                temp_db,
                task_id=APP_ID,
                request_type="modify",
                payload={"notes": {"old": "", "new": "x"}},
                submitter="rm",
                submitter_role="RM",
            )


class TestRemovedLegacyTaskOperations:
    def test_transfer_owner_service_removed(self):
        assert not hasattr(task_service, "transfer_owner")

    def test_release_decision_sync_is_removed(self):
        assert not hasattr(task_service, "sync_decision_to_cicd")


class TestOwnerVisibilityForRmSubmittedRequests:
    def test_owner_sees_rm_submitted_request_lifecycle_and_notifications_readonly(self, temp_db):
        from fastapi.testclient import TestClient

        from app.main import create_app
        from app.modules.platform.public import get_db, require_login
        from app.modules.release_lifecycle.cicd.repo import cicd_repo
        from tests.conftest import seed_app

        vesin_id = seed_app(
            temp_db,
            "vesin",
            official_name="Vesin",
            owners=["vesin_owner", "co_owner"],
        )
        other_id = seed_app(
            temp_db,
            "other_app",
            official_name="OtherApp",
            owners=["other_owner"],
        )

        # Anchor Owner notification baseline before RM submits.
        cicd_repo.mark_notification_visited(temp_db, "vesin_owner", "2026-01-01 00:00:00")
        cicd_repo.mark_notification_visited(temp_db, "other_owner", "2026-01-01 00:00:00")
        temp_db.commit()

        # Owner's own pending request should not self-notify.
        own_req = request_service.submit_request(
            temp_db,
            task_id=vesin_id,
            request_type="modify",
            payload={"notes": {"old": "", "new": "self note"}},
            submitter="vesin_owner",
            submitter_role="Owner",
            source="app_workbench",
        )

        # RM zhawu submits a modify request on vesin (replaces vesin_owner's draft).
        rm_req = request_service.submit_request(
            temp_db,
            task_id=vesin_id,
            request_type="modify",
            payload={"notes": {"old": "", "new": "rm note"}},
            submitter="zhawu",
            submitter_role="RM",
            submitter_display="Zhawu",
            source="app_workbench",
            replace_open=True,
        )
        assert own_req["id"] != rm_req["id"]

        # Unrelated request on other_app should never leak to vesin owners.
        request_service.submit_request(
            temp_db,
            task_id=other_id,
            request_type="modify",
            payload={"notes": {"old": "", "new": "other note"}},
            submitter="zhawu",
            submitter_role="RM",
            source="app_workbench",
        )

        app = create_app()
        current_user = {"username": "vesin_owner", "role": "Owner", "display_name": "Vesin Owner"}
        app.dependency_overrides[get_db] = lambda: temp_db
        app.dependency_overrides[require_login] = lambda: current_user

        with TestClient(app) as client:
            # Stage 1: pending (RM submitted, waiting RM approval)
            for owner in ("vesin_owner", "co_owner"):
                current_user["username"] = owner
                resp = client.get(
                    "/api/cicd/requests",
                    params={"only_mine": "1", "include_allowed_actions": "1"},
                )
                assert resp.status_code == 200
                items = resp.json()["requests"]
                ids = {r["id"] for r in items}
                assert rm_req["id"] in ids
                row = next(r for r in items if r["id"] == rm_req["id"])
                assert row["submitter"] == "zhawu"
                assert row["allowed_actions"] == []
                assert all(r["task_id"] != other_id for r in items)

            # Owner receives notification for RM's pending request on owned App.
            current_user["username"] = "vesin_owner"
            notif = client.get("/api/cicd/notifications").json()
            assert notif["count"] == 1

            # Verify Owner's own pending request does NOT self-notify.
            other_own_pending = request_service.submit_request(
                temp_db,
                task_id=other_id,
                request_type="modify",
                payload={"notes": {"old": "", "new": "other self"}},
                submitter="other_owner",
                submitter_role="Owner",
                source="app_workbench",
                replace_open=True,
            )
            assert other_own_pending["status"] == "pending"
            current_user["username"] = "other_owner"
            # Only RM's pending request on other_app triggers notification? It was cancelled by
            # replace_open above, so count must be 0 (no self-notify).
            assert client.get("/api/cicd/notifications").json()["count"] == 0

            # Stage 2: RM approves and dispatches to SPD
            approve(
                temp_db,
                rm_req["id"],
                reviewer="zhawu",
                role="RM",
                approval_mode="dispatch_spd",
                jira_id="HPC-888",
            )
            for owner in ("vesin_owner", "co_owner"):
                current_user["username"] = owner
                resp = client.get(
                    "/api/cicd/deliveries",
                    params={"status": "pending_or_returned", "include_allowed_actions": "1"},
                )
                assert resp.status_code == 200
                deliveries = resp.json()["deliveries"]
                assert [d["id"] for d in deliveries] == [rm_req["id"]]
                assert deliveries[0]["delivery_status"] == "pending"
                assert deliveries[0]["jira_id"] == "HPC-888"
                assert deliveries[0]["allowed_actions"] == []

            current_user["username"] = "other_owner"
            assert client.get("/api/cicd/deliveries?status=pending_or_returned").json() == {
                "deliveries": []
            }

            current_user["username"] = "vesin_owner"
            assert client.get("/api/cicd/notifications").json()["count"] == 1

            # Stage 3: SPD returns delivery
            delivery_service.return_delivery(
                temp_db,
                rm_req["id"],
                returner="spd",
                returner_role="SPD",
                reason="missing image",
            )
            current_user["username"] = "vesin_owner"
            returned = client.get(
                "/api/cicd/deliveries",
                params={"status": "pending_or_returned", "include_allowed_actions": "1"},
            ).json()["deliveries"]
            assert len(returned) == 1
            assert returned[0]["delivery_status"] == "returned"
            assert returned[0]["returned_reason"] == "missing image"
            assert returned[0]["allowed_actions"] == []
            assert client.get("/api/cicd/notifications").json()["count"] == 1

            # Stage 4: SPD delivers
            delivery_service.deliver_request(
                temp_db,
                rm_req["id"],
                deliverer="spd",
                deliverer_role="SPD",
            )
            current_user["username"] = "vesin_owner"
            delivered = client.get(
                "/api/cicd/deliveries",
                params={"status": "delivered", "include_allowed_actions": "1"},
            ).json()["deliveries"]
            assert [d["id"] for d in delivered] == [rm_req["id"]]
            assert delivered[0]["delivery_status"] == "delivered"
            assert delivered[0]["allowed_actions"] == []
            assert client.get("/api/cicd/notifications").json()["count"] == 1

            current_user["username"] = "other_owner"
            assert client.get("/api/cicd/deliveries?status=delivered").json() == {
                "deliveries": []
            }
