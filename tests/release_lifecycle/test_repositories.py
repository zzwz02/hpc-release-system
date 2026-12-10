"""Unit tests for app/repositories/*.py — Phase 1 repository layer.

Uses app.db.connection.connect() with an in-memory or temp-file DB so
impl-testbase's conftest fixtures are not required (we call connect directly).
Tests are intentionally narrow: SQL correctness and data shapes, no
business logic.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from app.core.db import sqlite as base
from app.core.timeutil import beijing_timestamp
from app.db_registries import connect, reset_init_state
from app.modules.platform.admin import audit_repo
from app.modules.platform.auth import repo as sessions_repo
from app.modules.platform.auth import repo as users_repo
from app.modules.platform.notifications import repo as notification_channels_repo
from app.modules.platform.wiki import repo as wiki_repo
from app.modules.release_lifecycle.apps.repo import (
    app_info_repo,
    apps_repo,
    official_repo,
)
from app.modules.release_lifecycle.artifacts import repo as artifacts_repo
from app.modules.release_lifecycle.cicd.repo import cicd_repo
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles import repo as schedule_repo
from app.modules.release_lifecycle.entries import repo as entries_repo
from app.modules.release_lifecycle.qa.repo import qa_repo

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def fresh_conn():
    """Open a fresh in-memory DB with full Phase 0 schema."""
    reset_init_state()
    conn = connect(":memory:")
    return conn


# ---------------------------------------------------------------------------
# base.py
# ---------------------------------------------------------------------------


class TestBase:
    def test_loads_json_empty(self):
        assert base.loads_json(None, []) == []
        assert base.loads_json("", {}) == {}

    def test_loads_json_parses(self):
        assert base.loads_json('{"a": 1}', {}) == {"a": 1}

    def test_dumps_json_sorted(self):
        result = base.dumps_json({"z": 1, "a": 2})
        assert result == '{"a": 2, "z": 1}'

    def test_new_id_format(self):
        nid = base.new_id("sched")
        assert nid.startswith("sched_")
        assert len(nid) == 6 + 12  # "sched_" + 12 hex chars


# ---------------------------------------------------------------------------
# apps_repo.py
# ---------------------------------------------------------------------------


class TestAppsRepo:
    def setup_method(self):
        self.conn = fresh_conn()

    def teardown_method(self):
        self.conn.close()

    def _make_app(self, app_id="test-app", git_url="ssh://gerrit/repo", branch="main"):
        return {
            "id": app_id,
            "git_url": git_url,
            "git_branch": branch,
            "aliases": ["Test App"],
            "created_by": "testuser",
            "created_at": beijing_timestamp(),
        }

    def test_save_and_get_app(self):
        app = self._make_app()
        apps_repo.insert_app(self.conn, app)
        self.conn.commit()
        result = apps_repo.get_app(self.conn, "test-app")
        assert result is not None
        assert result["id"] == "test-app"
        assert result["git_url"] == "ssh://gerrit/repo"
        assert result["aliases"] == ["Test App"]  # aliases_json deserialized
        assert result["cicd_repo_type"] == ""
        assert result["cicd_community_artifact"] == ""
        assert result["cicd_build_image"] == ""
        assert result["cicd_test_timeout"] == ""

    def test_get_app_missing(self):
        assert apps_repo.get_app(self.conn, "nonexistent") is None

    def test_find_by_identity(self):
        app = self._make_app(git_url="ssh://gerrit/hpc_foo", branch="maca")
        apps_repo.insert_app(self.conn, app)
        self.conn.commit()
        found = apps_repo.find_by_identity(self.conn, "ssh://gerrit/hpc_foo", "maca")
        assert found is not None
        assert found["id"] == "test-app"

    def test_find_by_identity_no_match(self):
        assert apps_repo.find_by_identity(self.conn, "ssh://gerrit/other", "main") is None

    def test_find_by_identity_wrong_branch(self):
        app = self._make_app(git_url="ssh://gerrit/hpc_foo", branch="maca")
        apps_repo.insert_app(self.conn, app)
        self.conn.commit()
        assert apps_repo.find_by_identity(self.conn, "ssh://gerrit/hpc_foo", "master") is None

    def test_list_apps(self):
        for i in range(3):
            apps_repo.insert_app(
                self.conn,
                self._make_app(app_id=f"app-{i}", git_url=f"ssh://gerrit/repo{i}", branch="main"),
            )
        self.conn.commit()
        apps = apps_repo.list_apps(self.conn)
        assert len(apps) == 3

    def test_delete_app(self):
        apps_repo.insert_app(self.conn, self._make_app())
        self.conn.commit()
        apps_repo.delete_app(self.conn, "test-app")
        self.conn.commit()
        assert apps_repo.get_app(self.conn, "test-app") is None

    def test_all_app_ids(self):
        for i in range(2):
            apps_repo.insert_app(
                self.conn,
                self._make_app(app_id=f"a{i}", git_url=f"url{i}", branch="main"),
            )
        self.conn.commit()
        ids = apps_repo.all_app_ids(self.conn)
        assert {"a0", "a1"} == ids

    def test_aliases_sorted_and_deduped(self):
        app = self._make_app()
        app["aliases"] = ["Z", "A", "Z"]
        apps_repo.insert_app(self.conn, app)
        self.conn.commit()
        result = apps_repo.get_app(self.conn, "test-app")
        assert result["aliases"] == ["A", "Z"]


# ---------------------------------------------------------------------------
# releases_repo.py
# ---------------------------------------------------------------------------


class TestReleasesRepo:
    def setup_method(self):
        self.conn = fresh_conn()

    def teardown_method(self):
        self.conn.close()

    def _rel(self, rid="r1", name="2099-01"):
        return {
            "id": rid,
            "name": name,
            "signup_deadline": "2099-01-01 23:59",
            "qa_deadline": "2099-01-26 23:59",
            "release_date": "2099-01-31",
            "created_at": beijing_timestamp(),
            "created_by": "rm",
        }

    def test_insert_and_get(self):
        releases_repo.insert_release(self.conn, self._rel())
        self.conn.commit()
        row = releases_repo.get_release_row(self.conn, "r1")
        assert row is not None
        assert row["name"] == "2099-01"
        assert row["signup_deadline"] == "2099-01-01 23:59"
        assert row["released_locked"] is False

    def test_get_missing(self):
        assert releases_repo.get_release_row(self.conn, "nope") is None

    def test_list_releases_is_oldest_first(self):
        for i in range(3):
            releases_repo.insert_release(self.conn, self._rel(rid=f"r{i}", name=f"2099-0{i + 1}"))
        self.conn.commit()
        assert [row["id"] for row in releases_repo.list_release_rows(self.conn)] == [
            "r0",
            "r1",
            "r2",
        ]

    def test_name_exists_can_exclude_one_cycle(self):
        releases_repo.insert_release(self.conn, self._rel())
        self.conn.commit()
        assert releases_repo.name_exists(self.conn, "2099-01") is True
        assert releases_repo.name_exists(self.conn, "2099-01", exclude_id="r1") is False
        assert releases_repo.name_exists(self.conn, "other") is False

    def test_lock_and_unlock(self):
        releases_repo.insert_release(self.conn, self._rel())
        self.conn.commit()
        releases_repo.lock_release(self.conn, "r1", locked_at="2026-01-01 00:00:00", locked_by="rm")
        self.conn.commit()
        row = releases_repo.get_release_row(self.conn, "r1")
        assert row["released_locked"] is True
        assert row["released_locked_by"] == "rm"
        releases_repo.unlock_release(self.conn, "r1")
        self.conn.commit()
        row = releases_repo.get_release_row(self.conn, "r1")
        assert row["released_locked"] is False
        assert row["released_locked_at"] == ""

    def test_update_settings(self):
        releases_repo.insert_release(self.conn, self._rel())
        self.conn.commit()
        releases_repo.update_settings(
            self.conn,
            "r1",
            name="2099-02",
            signup_deadline="2099-02-01 23:59",
            qa_deadline="2099-02-23 23:59",
            release_date="2099-02-28",
        )
        self.conn.commit()
        row = releases_repo.get_release_row(self.conn, "r1")
        assert (row["name"], row["release_date"]) == ("2099-02", "2099-02-28")

    def test_environment_rows_are_replaced_in_order(self):
        releases_repo.insert_release(self.conn, self._rel())
        self.conn.commit()
        releases_repo.replace_environment(
            self.conn,
            "r1",
            [
                {"component": "MACA", "version": "3.0", "note": ""},
                {"component": "driver", "version": "1.2", "note": "n"},
            ],
        )
        self.conn.commit()
        rows = releases_repo.list_environment(self.conn, "r1")
        assert [row["component"] for row in rows] == ["MACA", "driver"]
        releases_repo.replace_environment(
            self.conn, "r1", [{"component": "MACA", "version": "4.0"}]
        )
        self.conn.commit()
        rows = releases_repo.list_environment(self.conn, "r1")
        assert len(rows) == 1 and rows[0]["version"] == "4.0"

    def test_base_images_crud_and_digest_lookup(self):
        releases_repo.insert_release(self.conn, self._rel())
        self.conn.commit()
        image_id = releases_repo.insert_base_image(
            self.conn,
            "r1",
            {"name": "base", "image": "hpc/base:1", "digest": "sha256:aa", "note": ""},
        )
        self.conn.commit()
        assert releases_repo.get_base_image(self.conn, image_id)["name"] == "base"
        assert [
            row["id"] for row in releases_repo.base_images_by_digest(self.conn, "sha256:aa")
        ] == [image_id]
        releases_repo.update_base_image(
            self.conn, image_id, {"name": "base2", "image": "hpc/base:2", "digest": "", "note": "x"}
        )
        self.conn.commit()
        assert releases_repo.list_base_images(self.conn, "r1")[0]["name"] == "base2"
        releases_repo.delete_base_image(self.conn, image_id)
        self.conn.commit()
        assert releases_repo.list_base_images(self.conn, "r1") == []

    def test_delete_release(self):
        releases_repo.insert_release(self.conn, self._rel())
        self.conn.commit()
        releases_repo.delete_release(self.conn, "r1")
        self.conn.commit()
        assert releases_repo.get_release_row(self.conn, "r1") is None


# ---------------------------------------------------------------------------
# app_info_repo.py / entries_repo.py / official_repo.py
# ---------------------------------------------------------------------------


class TestMonthlyRepos:
    def setup_method(self):
        self.conn = fresh_conn()
        self.conn.execute(
            "INSERT INTO releases(id, name, created_at) VALUES ('r1', '2099-01', '2026-01-01')"
        )
        self.conn.execute(
            "INSERT INTO apps(id, git_url, git_branch, created_at)"
            " VALUES ('app1', 'url', 'maca', '2026-01-01')"
        )
        self.conn.commit()

    def teardown_method(self):
        self.conn.close()

    def _version(self, app_version="1.0", app_id="app1") -> int:
        raw = {"app_name": "app1", "app_version": app_version, "app_dependency": ["mcpy"]}
        return app_info_repo.insert_version(
            self.conn,
            app_id=app_id,
            commit_id="c" * 8,
            content_hash=app_version,
            raw_json=json.dumps(raw),
            source="test",
            fetched_at="2026-01-01 00:00:00",
            fetched_by="rm",
        )

    def test_versions_are_listed_newest_first_with_latest_lookup(self):
        first = self._version("1.0")
        second = self._version("2.0")
        self.conn.commit()
        assert app_info_repo.latest_version(self.conn, "app1")["id"] == second
        assert app_info_repo.latest_version_ids(self.conn) == {"app1": second}
        assert [v["id"] for v in app_info_repo.list_versions(self.conn, "app1")] == [second, first]
        assert app_info_repo.get_version(self.conn, first)["raw"]["app_version"] == "1.0"
        assert app_info_repo.get_version(self.conn, None) is None

    def test_dependencies_are_replaced(self):
        app_info_repo.replace_dependencies(self.conn, "app1", ["mcpy", "sdk"])
        self.conn.commit()
        assert app_info_repo.dependencies_by_app(self.conn) == {"app1": ["mcpy", "sdk"]}
        app_info_repo.replace_dependencies(self.conn, "app1", ["sdk"])
        self.conn.commit()
        assert app_info_repo.dependencies_by_app(self.conn) == {"app1": ["sdk"]}

    def _entry(self, **fields) -> int:
        entry = {
            "release_id": "r1",
            "app_id": "app1",
            "target_version": "1.0",
            "planned_features": "f",
            "excluded_tests": ["a"],
            "created_at": "2026-01-01 00:00:00",
            "created_by": "rm",
        }
        entry.update(fields)
        return entries_repo.insert_entry(self.conn, entry)

    def test_entry_round_trip_and_json_columns(self):
        entry_id = self._entry()
        self.conn.commit()
        entry = entries_repo.get_entry(self.conn, entry_id)
        assert entry["status"] == "active"
        assert entry["excluded_tests"] == ["a"]
        assert entry["qa_status"] == "not_checked"
        assert entries_repo.find_entry(self.conn, "r1", "app1")["id"] == entry_id
        assert entries_repo.find_entry(self.conn, "r1", "other") is None

    def test_update_entry_rejects_unknown_columns(self):
        entry_id = self._entry()
        with pytest.raises(KeyError):
            entries_repo.update_entry(
                self.conn, entry_id, {"nonsense": 1}, updated_at="t", updated_by="rm"
            )

    def test_listing_respects_withdrawn_and_open_cycles(self):
        entry_id = self._entry()
        self.conn.commit()
        assert len(entries_repo.list_for_release(self.conn, "r1")) == 1
        assert len(entries_repo.open_active_entries_for_app(self.conn, "app1")) == 1
        entries_repo.update_entry(
            self.conn, entry_id, {"status": "withdrawn"}, updated_at="t", updated_by="rm"
        )
        self.conn.commit()
        assert entries_repo.list_for_release(self.conn, "r1") == []
        assert len(entries_repo.list_for_release(self.conn, "r1", include_withdrawn=True)) == 1
        assert entries_repo.open_active_entries_for_app(self.conn, "app1") == []

    def test_published_cycles_are_not_open_signups(self):
        self._entry()
        self.conn.execute("UPDATE releases SET released_locked = 1 WHERE id = 'r1'")
        self.conn.commit()
        assert entries_repo.open_active_entries_for_app(self.conn, "app1") == []

    def test_entries_are_found_by_delivered_digest(self):
        entry_id = self._entry()
        entries_repo.update_entry(
            self.conn,
            entry_id,
            {"deliverable_digest": "sha256:ab"},
            updated_at="t",
            updated_by="qa",
        )
        self.conn.commit()
        assert [e["id"] for e in entries_repo.by_digest(self.conn, "sha256:ab")] == [entry_id]

    def test_scope_requests_lifecycle(self):
        entry_id = self._entry()
        version_id = self._version()
        request_id = entries_repo.insert_scope_request(
            self.conn,
            entry_id=entry_id,
            base_version_id=version_id,
            target_version_id=version_id,
            additions=["新增测试 x"],
            created_at="2026-01-01 00:00:00",
        )
        self.conn.commit()
        pending = entries_repo.pending_scope_request(self.conn, entry_id)
        assert pending["id"] == request_id
        assert pending["additions"] == ["新增测试 x"]
        assert [r["id"] for r in entries_repo.list_scope_requests(self.conn, "r1")] == [request_id]
        entries_repo.close_scope_request(
            self.conn,
            request_id,
            status="rejected",
            decided_by="qa",
            decided_at="2026-01-02 00:00:00",
            note="no",
        )
        self.conn.commit()
        assert entries_repo.pending_scope_request(self.conn, entry_id) is None
        rejected = entries_repo.last_rejected_request(self.conn, entry_id, version_id)
        assert rejected["decision_note"] == "no"

    def test_official_versions_are_unique_per_cycle_and_deleted_on_unlock(self):
        entry_id = self._entry()
        version_id = self._version()
        record = {
            "app_id": "app1",
            "release_id": "r1",
            "entry_id": entry_id,
            "version": "1.0",
            "app_info_version_id": version_id,
            "image": "img",
            "digest": "sha256:cc",
            "released_at": "2026-01-01 00:00:00",
        }
        official_repo.insert_official(self.conn, record)
        releases_repo.lock_release(self.conn, "r1", locked_at="2026-01-01 00:00:00", locked_by="rm")
        self.conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            official_repo.insert_official(self.conn, {**record, "version": "2.0"})
        self.conn.rollback()
        current = official_repo.current_by_app(self.conn)
        assert current["app1"]["version"] == "1.0"
        assert current["app1"]["release_name"] == "2099-01"
        assert [row["version"] for row in official_repo.history_for_app(self.conn, "app1")] == [
            "1.0"
        ]
        assert len(official_repo.by_digest(self.conn, "sha256:cc")) == 1
        official_repo.delete_for_release(self.conn, "r1")
        releases_repo.unlock_release(self.conn, "r1")
        self.conn.commit()
        assert official_repo.current_by_app(self.conn) == {}


# ---------------------------------------------------------------------------
# notification_channels_repo.py
# ---------------------------------------------------------------------------


class TestNotificationChannelsRepo:
    def setup_method(self):
        self.conn = fresh_conn()

    def teardown_method(self):
        self.conn.close()

    def test_save_is_an_upsert_per_kind(self):
        assert notification_channels_repo.get_channel(self.conn, "scope_request") is None
        notification_channels_repo.save_channel(
            self.conn,
            "scope_request",
            enabled=True,
            access_token="tok",
            secret="sec",
            at_user_ids=["u1"],
            updated_at="2026-01-01 00:00:00",
            updated_by="rm",
        )
        self.conn.commit()
        channel = notification_channels_repo.get_channel(self.conn, "scope_request")
        assert channel["enabled"] is True
        assert channel["access_token"] == "tok"
        assert channel["at_user_ids"] == ["u1"]
        notification_channels_repo.save_channel(
            self.conn,
            "scope_request",
            enabled=False,
            access_token="tok2",
            secret="sec",
            at_user_ids=[],
            updated_at="2026-01-02 00:00:00",
            updated_by="rm",
        )
        self.conn.commit()
        channels = notification_channels_repo.list_channels(self.conn)
        assert set(channels) == {"scope_request"}
        assert channels["scope_request"]["enabled"] is False
        assert channels["scope_request"]["access_token"] == "tok2"


# ---------------------------------------------------------------------------
# artifacts_repo.py
# ---------------------------------------------------------------------------


class TestArtifactsRepo:
    def setup_method(self):
        self.conn = fresh_conn()
        self.conn.execute(
            "INSERT INTO releases(id, name, created_at) VALUES ('r1', 'v1', '2026-01-01')"
        )
        self.conn.commit()

    def teardown_method(self):
        self.conn.close()

    def test_upsert_and_get(self):
        artifacts_repo.upsert_artifact(
            self.conn,
            "r1",
            "manual",
            name="manual.md",
            content="# Hello",
            generated_at="2026-01-01 00:00:00",
        )
        self.conn.commit()
        result = artifacts_repo.get_artifact(self.conn, "r1", "manual")
        assert result is not None
        assert result["content"] == "# Hello"
        assert result["final"] == 0

    def test_upsert_replaces(self):
        artifacts_repo.upsert_artifact(
            self.conn, "r1", "csv", name="a.csv", content="old", generated_at="t1"
        )
        artifacts_repo.upsert_artifact(
            self.conn, "r1", "csv", name="a.csv", content="new", generated_at="t2"
        )
        self.conn.commit()
        result = artifacts_repo.get_artifact(self.conn, "r1", "csv")
        assert result["content"] == "new"

    def test_missing_artifact(self):
        assert artifacts_repo.get_artifact(self.conn, "r1", "nope") is None

    def test_delete_draft_artifacts(self):
        artifacts_repo.upsert_artifact(
            self.conn, "r1", "draft", name="d", content="c", generated_at="t", final=0
        )
        artifacts_repo.upsert_artifact(
            self.conn, "r1", "final_art", name="f", content="c", generated_at="t", final=1
        )
        self.conn.commit()
        artifacts_repo.delete_draft_artifacts(self.conn, "r1")
        self.conn.commit()
        assert artifacts_repo.get_artifact(self.conn, "r1", "draft") is None
        assert artifacts_repo.get_artifact(self.conn, "r1", "final_art") is not None

    def test_has_final_artifacts(self):
        assert artifacts_repo.has_final_artifacts(self.conn, "r1") is False
        artifacts_repo.upsert_artifact(
            self.conn, "r1", "x", name="x", content="c", generated_at="t", final=1
        )
        self.conn.commit()
        assert artifacts_repo.has_final_artifacts(self.conn, "r1") is True


# ---------------------------------------------------------------------------
# audit_repo.py
# ---------------------------------------------------------------------------


class TestAuditRepo:
    def setup_method(self):
        self.conn = fresh_conn()

    def teardown_method(self):
        self.conn.close()

    def test_log_and_read(self):
        audit_repo.log_audit(
            self.conn,
            "test message",
            ts="2026-01-01 00:00:00",
            user="rm",
            role="RM",
            app_id="app1",
            release_id="r1",
            event="create_app",
            detail={"key": "value"},
        )
        self.conn.commit()
        entries = audit_repo.app_audit_log(self.conn, "app1")
        assert len(entries) == 1
        assert entries[0]["message"] == "test message"
        assert entries[0]["detail"] == {"key": "value"}  # parsed from JSON

    def test_log_with_string_detail(self):
        audit_repo.log_audit(
            self.conn,
            "msg",
            ts="2026-01-01 00:00:00",
            user="u",
            role="RM",
            detail="plain string",
        )
        self.conn.commit()
        entries = audit_repo.app_audit_log(self.conn, "")
        assert entries[0]["detail"] == []  # empty string → []

    def test_release_filter(self):
        audit_repo.log_audit(
            self.conn,
            "r1 msg",
            ts="t1",
            user="u",
            role="R",
            app_id="app1",
            release_id="r1",
            event="e",
        )
        audit_repo.log_audit(
            self.conn,
            "r2 msg",
            ts="t2",
            user="u",
            role="R",
            app_id="app1",
            release_id="r2",
            event="e",
        )
        self.conn.commit()
        entries = audit_repo.app_audit_log(self.conn, "app1", "r1")
        assert len(entries) == 1
        assert entries[0]["message"] == "r1 msg"


# ---------------------------------------------------------------------------
# users_repo.py
# ---------------------------------------------------------------------------


class TestUsersRepo:
    def setup_method(self):
        self.conn = fresh_conn()

    def teardown_method(self):
        self.conn.close()

    def test_get_seeded_user(self):
        """Default users are seeded by init_db."""
        user = users_repo.get_user(self.conn, "rm")
        assert user is not None
        assert user["role"] == "RM"
        spd = users_repo.get_user(self.conn, "spd_test")
        assert spd is not None
        assert spd["role"] == "SPD"

    def test_default_users_are_backfilled_for_existing_db(self, tmp_path):
        """Missing built-in users are added even when users table is non-empty."""
        db_path = tmp_path / "old.db"
        raw = sqlite3.connect(db_path)
        raw.execute(
            "CREATE TABLE users ("
            "username TEXT PRIMARY KEY, "
            "password_hash TEXT NOT NULL DEFAULT '', "
            "role TEXT NOT NULL"
            ")"
        )
        raw.execute("INSERT INTO users(username, password_hash, role) VALUES ('rm', 'x', 'RM')")
        raw.commit()
        raw.close()

        reset_init_state()
        conn = connect(db_path)
        try:
            spd = users_repo.get_user(conn, "spd_test")
            assert spd is not None
            assert spd["role"] == "SPD"
        finally:
            conn.close()

    def test_insert_and_get(self):
        users_repo.insert_user(self.conn, username="alice", password_hash="hx", role="Owner")
        self.conn.commit()
        user = users_repo.get_user(self.conn, "alice")
        assert user["role"] == "Owner"
        assert user["auth_source"] == "local"

    def test_update_role(self):
        users_repo.insert_user(self.conn, username="bob", password_hash="hx", role="Guest")
        self.conn.commit()
        users_repo.update_user_role(self.conn, "bob", role="Owner")
        self.conn.commit()
        assert users_repo.get_user(self.conn, "bob")["role"] == "Owner"

    def test_delete_user(self):
        users_repo.insert_user(self.conn, username="charlie", password_hash="hx", role="Guest")
        self.conn.commit()
        users_repo.delete_user(self.conn, "charlie")
        self.conn.commit()
        assert users_repo.get_user(self.conn, "charlie") is None

    def test_display_names_for(self):
        users_repo.insert_user(
            self.conn, username="d1", password_hash="x", role="QA", display_name="Alice"
        )
        users_repo.insert_user(
            self.conn, username="d2", password_hash="x", role="QA", display_name="Bob"
        )
        self.conn.commit()
        result = users_repo.display_names_for(self.conn, ["d1", "d2", "unknown"])
        assert result == {"d1": "Alice", "d2": "Bob"}


# ---------------------------------------------------------------------------
# sessions_repo.py
# ---------------------------------------------------------------------------


class TestSessionsRepo:
    def setup_method(self):
        self.conn = fresh_conn()

    def teardown_method(self):
        self.conn.close()

    def test_create_and_get(self):
        sessions_repo.create_session(
            self.conn, token="tok123", username="rm", created_at="2026-01-01 00:00:00"
        )
        self.conn.commit()
        session = sessions_repo.get_session(self.conn, "tok123")
        assert session is not None
        assert session["username"] == "rm"
        assert session["role"] == "RM"  # joined from users

    def test_get_missing(self):
        assert sessions_repo.get_session(self.conn, "nope") is None

    def test_delete_session(self):
        sessions_repo.create_session(self.conn, token="t", username="rm", created_at="now")
        self.conn.commit()
        sessions_repo.delete_session(self.conn, "t")
        self.conn.commit()
        assert sessions_repo.get_session(self.conn, "t") is None


# ---------------------------------------------------------------------------
# qa_repo.py
# ---------------------------------------------------------------------------


class TestQaRepo:
    def setup_method(self):
        self.conn = fresh_conn()
        self.conn.execute(
            "INSERT INTO releases(id, name, created_at) VALUES ('r1', 'v1', '2026-01-01')"
        )
        self.conn.commit()

    def teardown_method(self):
        self.conn.close()

    def test_upsert_and_get(self):
        qa_repo.upsert_qa_log(
            self.conn,
            "r1",
            filename="qa.pdf",
            content=b"pdf-content",
            uploaded_at="2026-01-01 00:00:00",
            uploaded_by="qa",
        )
        self.conn.commit()
        result = qa_repo.get_qa_log(self.conn, "r1")
        assert result is not None
        assert result["filename"] == "qa.pdf"
        assert result["size_bytes"] == len(b"pdf-content")
        assert qa_repo.get_qa_log_content(self.conn, "r1") == (
            b"pdf-content",
            "qa.pdf",
        )

    def test_get_missing(self):
        assert qa_repo.get_qa_log(self.conn, "r1") is None

    def test_upsert_replaces(self):
        qa_repo.upsert_qa_log(
            self.conn, "r1", filename="old.pdf", content=b"old", uploaded_at="t1", uploaded_by="qa"
        )
        qa_repo.upsert_qa_log(
            self.conn, "r1", filename="new.pdf", content=b"new", uploaded_at="t2", uploaded_by="qa"
        )
        self.conn.commit()
        result = qa_repo.get_qa_log(self.conn, "r1")
        assert result["filename"] == "new.pdf"
        assert qa_repo.get_qa_log_content(self.conn, "r1") == (b"new", "new.pdf")


# ---------------------------------------------------------------------------
# schedule_repo.py
# ---------------------------------------------------------------------------


class TestScheduleRepo:
    def setup_method(self):
        self.conn = fresh_conn()

    def teardown_method(self):
        self.conn.close()

    def test_insert_and_list(self):
        schedule_repo.insert_schedule_entry(
            self.conn,
            entry_id="s1",
            version="3.8.0",
            branch_cut_at="2026-01-01",
            release_at="2026-02-01",
            note="Test",
            created_at="2026-01-01 00:00:00",
            created_by="rm",
        )
        self.conn.commit()
        entries = schedule_repo.list_schedule(self.conn)
        assert len(entries) == 1
        assert entries[0]["version"] == "3.8.0"

    def test_get_entry(self):
        schedule_repo.insert_schedule_entry(
            self.conn,
            entry_id="s1",
            version="3.8.0",
            branch_cut_at="",
            release_at="",
            note="",
            created_at="t",
            created_by="rm",
        )
        self.conn.commit()
        entry = schedule_repo.get_schedule_entry(self.conn, "s1")
        assert entry is not None
        assert entry["id"] == "s1"

    def test_delete_entry(self):
        schedule_repo.insert_schedule_entry(
            self.conn,
            entry_id="s1",
            version="3.8.0",
            branch_cut_at="",
            release_at="",
            note="",
            created_at="t",
            created_by="rm",
        )
        self.conn.commit()
        deleted = schedule_repo.delete_schedule_entry(self.conn, "s1")
        self.conn.commit()
        assert deleted is True
        assert schedule_repo.get_schedule_entry(self.conn, "s1") is None

    def test_delete_missing(self):
        assert schedule_repo.delete_schedule_entry(self.conn, "nope") is False


# ---------------------------------------------------------------------------
# cicd_repo.py
# ---------------------------------------------------------------------------


class TestCicdRepo:
    def setup_method(self):
        self.conn = fresh_conn()
        # Insert a user and app for FK references
        self.conn.execute(
            "INSERT INTO apps(id, git_url, git_branch, created_at)"
            " VALUES ('app1', 'url', 'main', 't')"
        )
        self.conn.commit()

    def teardown_method(self):
        self.conn.close()

    def test_insert_request_and_get(self):
        req_id = cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="modify",
            payload={"notes": {"old": "", "new": "test"}},
            submitter="rm",
            submitted_at=beijing_timestamp(),
            status="pending",
        )
        self.conn.commit()
        req = cicd_repo.get_request(self.conn, req_id)
        assert req is not None
        assert req["request_type"] == "modify"
        assert req["payload"] == {"notes": {"old": "", "new": "test"}}
        assert req["app_id"] == "app1"

    def test_has_open_modify_on_field_true(self):
        cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="modify",
            payload={"status": {"old": "running", "new": "stopped"}},
            submitter="rm",
            submitted_at=beijing_timestamp(),
            status="pending",
        )
        self.conn.commit()
        assert cicd_repo.has_open_modify_on_field(self.conn, "app1", "status") is True
        assert cicd_repo.has_open_modify_on_field(self.conn, "app1", "notes") is False

    def test_has_open_modify_on_field_false_after_approval(self):
        req_id = cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="modify",
            payload={"status": {"old": "running", "new": "stopped"}},
            submitter="rm",
            submitted_at=beijing_timestamp(),
            status="pending",
        )
        self.conn.commit()
        cicd_repo.update_request(self.conn, req_id, status="approved")
        self.conn.commit()
        assert cicd_repo.has_open_modify_on_field(self.conn, "app1", "status") is False

    def test_has_open_modify_on_field_true_during_delivery(self):
        req_id = cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="modify",
            payload={"status": {"old": "stopped", "new": "running"}},
            submitter="rm",
            submitted_at=beijing_timestamp(),
            status="pending",
        )
        cicd_repo.update_request(
            self.conn,
            req_id,
            status="approved",
            delivery_status="pending",
        )
        self.conn.commit()
        assert cicd_repo.has_open_modify_on_field(self.conn, "app1", "status") is True

    def test_has_open_modify_on_field_true_after_delivery_returned(self):
        req_id = cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="modify",
            payload={"status": {"old": "stopped", "new": "running"}},
            submitter="rm",
            submitted_at=beijing_timestamp(),
            status="pending",
        )
        cicd_repo.update_request(
            self.conn,
            req_id,
            status="approved",
            delivery_status="returned",
        )
        self.conn.commit()
        assert cicd_repo.has_open_modify_on_field(self.conn, "app1", "status") is True

    def test_pending_task_ids(self):
        cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="modify",
            payload={},
            submitter="rm",
            submitted_at=beijing_timestamp(),
            status="pending",
        )
        self.conn.commit()
        ids = cicd_repo.pending_task_ids(self.conn)
        assert "app1" in ids

    def test_origin_column_defaults(self):
        req_id = cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="create",
            payload={},
            submitter="rm",
            submitted_at=beijing_timestamp(),
        )
        self.conn.commit()
        req = cicd_repo.get_request(self.conn, req_id)
        assert req["origin"] == "cicd_workbench"

    def test_origin_column_records_the_submitting_page(self):
        req_id = cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="modify",
            payload={"status": {"old": "running", "new": "stopped"}},
            submitter="rm",
            submitted_at=beijing_timestamp(),
            origin="app_workbench",
        )
        self.conn.commit()
        req = cicd_repo.get_request(self.conn, req_id)
        assert req["origin"] == "app_workbench"

    def test_list_requests_since_cutoff(self):
        """since_cutoff uses pre-computed Beijing timestamp (DA C5 fix)."""
        cicd_repo.insert_request(
            self.conn,
            task_id="app1",
            app_id="app1",
            request_type="modify",
            payload={},
            submitter="rm",
            submitted_at="2026-01-01 00:00:00",
        )
        self.conn.commit()
        # With a cutoff after submission → empty
        results = cicd_repo.list_requests(
            self.conn,
            since_cutoff="2026-06-01 00:00:00",
            approver_roles=frozenset({"RM"}),
        )
        assert results == []
        # With a cutoff before submission → returns result
        results2 = cicd_repo.list_requests(
            self.conn,
            since_cutoff="2025-01-01 00:00:00",
            approver_roles=frozenset({"RM"}),
        )
        assert len(results2) == 1

    def test_mark_notification_visited(self):
        cicd_repo.mark_notification_visited(self.conn, "rm", "2026-01-01 00:00:00")
        self.conn.commit()
        counts = cicd_repo.notification_counts(
            self.conn,
            "rm",
            "Owner",
            approver_roles=frozenset({"RM"}),
            delivery_roles=frozenset({"SPD"}),
        )
        assert counts["last_visited_at"] == "2026-01-01 00:00:00"

    def test_legacy_task_crud_helpers_removed(self):
        for name in [
            "next_cicd_id",
            "get_task",
            "list_tasks",
            "tasks_for_app",
            "find_tasks_by_identity",
            "create_task",
            "apply_modify_fields",
            "update_task_app_id",
            "task_history",
        ]:
            assert not hasattr(cicd_repo, name)


# ---------------------------------------------------------------------------
# wiki_repo.py
# ---------------------------------------------------------------------------


class TestWikiRepo:
    def setup_method(self):
        self.conn = fresh_conn()

    def teardown_method(self):
        self.conn.close()

    def test_insert_and_list(self):
        wiki_repo.insert_article(
            self.conn,
            article_id="w1",
            title="Test",
            body_md="# body",
            pinned=0,
            created_by="rm",
            created_at="2026-01-01 00:00:00",
        )
        self.conn.commit()
        articles = wiki_repo.list_articles(self.conn)
        assert len(articles) == 1
        assert articles[0]["title"] == "Test"
        assert articles[0]["pinned"] is False

    def test_get_article(self):
        wiki_repo.insert_article(
            self.conn,
            article_id="w1",
            title="Test",
            body_md="body",
            pinned=0,
            created_by="rm",
            created_at="t",
        )
        self.conn.commit()
        article = wiki_repo.get_article(self.conn, "w1")
        assert article is not None
        assert article["id"] == "w1"

    def test_soft_delete(self):
        wiki_repo.insert_article(
            self.conn,
            article_id="w1",
            title="Test",
            body_md="",
            pinned=0,
            created_by="rm",
            created_at="t",
        )
        self.conn.commit()
        wiki_repo.soft_delete_article(self.conn, "w1", deleted_by="rm", deleted_at="t2")
        self.conn.commit()
        # not visible in normal list
        assert wiki_repo.list_articles(self.conn) == []
        # but visible when include_deleted=True
        all_arts = wiki_repo.list_articles(self.conn, include_deleted=True)
        assert len(all_arts) == 1
        assert all_arts[0]["deleted"] is True

    def test_get_deleted_returns_none(self):
        wiki_repo.insert_article(
            self.conn,
            article_id="w1",
            title="Test",
            body_md="",
            pinned=0,
            created_by="rm",
            created_at="t",
        )
        wiki_repo.soft_delete_article(self.conn, "w1", deleted_by="rm", deleted_at="t2")
        self.conn.commit()
        assert wiki_repo.get_article(self.conn, "w1") is None


# ---------------------------------------------------------------------------
# identity.py (domain layer)
# ---------------------------------------------------------------------------


class TestIdentity:
    def test_normalize_git_url_short(self):
        from app.core.identity import RESOLVED_REPO_BASE, normalize_git_url

        result = normalize_git_url("hpc_hpl")
        assert result == f"{RESOLVED_REPO_BASE}/hpc_hpl"

    def test_normalize_git_url_absolute(self):
        from app.core.identity import RESOLVED_REPO_BASE, normalize_git_url

        url = f"{RESOLVED_REPO_BASE}/hpc_hpl"
        assert normalize_git_url(url) == url

    def test_normalize_git_url_empty(self):
        from app.core.identity import normalize_git_url

        assert normalize_git_url("") == ""

    def test_normalize_git_url_git_at(self):
        from app.core.identity import normalize_git_url

        url = "git@github.com:org/repo.git"
        assert normalize_git_url(url) == url

    def test_same_identity_short_vs_full(self):
        from app.core.identity import RESOLVED_REPO_BASE, same_identity

        short = "hpc_hpl"
        full = f"{RESOLVED_REPO_BASE}/hpc_hpl"
        assert same_identity(short, "main", full, "main") is True

    def test_same_identity_different_branch(self):
        from app.core.identity import same_identity

        assert same_identity("hpc_hpl", "main", "hpc_hpl", "maca") is False

    def test_same_identity_empty_url(self):
        from app.core.identity import same_identity

        assert same_identity("", "main", "hpc_hpl", "main") is False

    def test_repo_to_git_identity_git_type(self):
        from app.core.identity import RESOLVED_REPO_BASE, repo_to_git_identity

        url, branch = repo_to_git_identity("git", "hpc_test", "maca")
        assert url == f"{RESOLVED_REPO_BASE}/hpc_test"
        assert branch == "maca"

    def test_repo_to_git_identity_absolute(self):
        from app.core.identity import RESOLVED_REPO_BASE, repo_to_git_identity

        full = f"{RESOLVED_REPO_BASE}/hpc_test"
        url, branch = repo_to_git_identity("git", full, "main")
        assert url == full
        assert branch == "main"
