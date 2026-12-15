"""Versioned _schema_migrations tests for main, jira_agent, and assistant DBs."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app import db_registries as reg
from app.core.db.migrations import run_migrations
from app.core.db.registries import default_has_existing_tables

_DDL_DML_PREFIXES = ("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP")


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_main_db_migrations_fresh_existing_idempotent_and_checksum(tmp_path: Path) -> None:
    reg.reset_init_state()
    try:
        # Case A: fresh DB
        fresh_path = tmp_path / "main_fresh.db"
        conn = reg.connect(fresh_path)
        try:
            tables = _table_names(conn)
            assert "_schema_migrations" in tables
            assert {
                "users",
                "apps",
                "releases",
                "entries",
                "audit",
                "llm_settings",
                "auto_weekly_report_checkpoints",
                "auto_weekly_report_schedule",
                "auto_weekly_report_members",
            } <= tables
            applied = conn.execute(
                "SELECT version, name, checksum FROM _schema_migrations ORDER BY version"
            ).fetchall()
            assert [(r["version"], r["name"]) for r in applied] == [
                (1, "baseline_schema"),
                (2, "platform_llm_settings"),
                (3, "auto_weekly_report_state"),
                (4, "auto_weekly_report_members"),
            ]
            assert applied[0]["checksum"] == reg.MAIN_MIGRATIONS[0].checksum
            assert applied[1]["checksum"] == reg.MAIN_MIGRATIONS[1].checksum
            assert applied[2]["checksum"] == reg.MAIN_MIGRATIONS[2].checksum
            assert applied[3]["checksum"] == reg.MAIN_MIGRATIONS[3].checksum
        finally:
            conn.close()

        # Idempotency: second open executes zero DDL/DML statements
        traced: list[str] = []
        raw = sqlite3.connect(fresh_path)
        try:
            raw.set_trace_callback(traced.append)
            run_migrations(
                raw,
                "main",
                reg.MAIN_MIGRATIONS,
                has_existing_tables=default_has_existing_tables,
                verify_tables=("users", "apps", "releases", "entries", "audit"),
            )
        finally:
            raw.close()
        assert not any(stmt.lstrip().upper().startswith(_DDL_DML_PREFIXES) for stmt in traced), (
            traced
        )

        # Case B: simulated pre-existing DB without _schema_migrations
        legacy_path = tmp_path / "main_legacy.db"
        raw_legacy = sqlite3.connect(legacy_path)
        try:
            raw_legacy.executescript(
                """
                CREATE TABLE users (
                    username TEXT PRIMARY KEY,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL
                );
                INSERT INTO users(username, password_hash, role) VALUES ('legacy_u', 'h', 'Owner');
                """
            )
            raw_legacy.commit()
        finally:
            raw_legacy.close()

        reg.reset_init_state()
        migrated = reg.connect(legacy_path)
        try:
            tables = _table_names(migrated)
            assert "_schema_migrations" in tables
            assert {"users", "apps", "releases", "entries", "audit", "qa_logs"} <= tables
            assert "display_name" in _column_names(migrated, "users")
            assert (
                migrated.execute("SELECT role FROM users WHERE username = 'legacy_u'").fetchone()[
                    "role"
                ]
                == "Owner"
            )
            versions = [
                r["version"]
                for r in migrated.execute(
                    "SELECT version FROM _schema_migrations ORDER BY version"
                ).fetchall()
            ]
            assert versions == [1, 2, 3, 4]
            assert "llm_settings" in tables
            assert "auto_weekly_report_checkpoints" in tables
            assert "auto_weekly_report_schedule" in tables
            assert "auto_weekly_report_members" in tables
        finally:
            migrated.close()

        # Checksum mismatch raises RuntimeError
        raw_corrupt = sqlite3.connect(fresh_path)
        try:
            raw_corrupt.execute(
                "UPDATE _schema_migrations SET checksum = 'bad-checksum' WHERE version = 1"
            )
            raw_corrupt.commit()
        finally:
            raw_corrupt.close()

        reg.reset_init_state()
        with pytest.raises(RuntimeError, match="checksum mismatch"):
            reg.connect(fresh_path)
    finally:
        reg.reset_init_state()


def test_jira_agent_db_migrations_fresh_existing_idempotent_and_checksum(tmp_path: Path) -> None:
    reg.reset_jira_agent_init_state()
    try:
        # Case A: fresh DB
        fresh_path = tmp_path / "jira_fresh.db"
        fresh_url = f"sqlite:///{fresh_path.as_posix()}"
        conn = reg.connect_jira_agent(fresh_url)
        try:
            tables = _table_names(conn)
            assert "_schema_migrations" in tables
            assert {
                "jira_agent_conversations",
                "jira_agent_turns",
                "jira_agent_events",
                "jira_learning_jobs",
                "jira_test_cases",
                "jira_agent_usage",
            } <= tables
            applied = conn.execute(
                "SELECT version, name, checksum FROM _schema_migrations"
            ).fetchall()
            assert [(r["version"], r["name"]) for r in applied] == [(1, "baseline_schema")]
            assert applied[0]["checksum"] == reg.JIRA_AGENT_MIGRATIONS[0].checksum
        finally:
            conn.close()

        # Idempotency: zero DDL/DML on re-check
        traced: list[str] = []
        raw = sqlite3.connect(fresh_path)
        try:
            raw.set_trace_callback(traced.append)
            run_migrations(
                raw,
                "jira_agent",
                reg.JIRA_AGENT_MIGRATIONS,
                has_existing_tables=default_has_existing_tables,
                verify_tables=reg.JIRA_AGENT_REGISTRY.verify_tables,
            )
        finally:
            raw.close()
        assert not any(stmt.lstrip().upper().startswith(_DDL_DML_PREFIXES) for stmt in traced), (
            traced
        )

        # Case B: pre-existing unversioned DB missing columns & carrying legacy table
        legacy_path = tmp_path / "jira_legacy.db"
        raw_legacy = sqlite3.connect(legacy_path)
        try:
            raw_legacy.executescript(
                """
                CREATE TABLE jira_agent_conversations (
                    id TEXT PRIMARY KEY,
                    issue_key TEXT NOT NULL,
                    issue_summary TEXT NOT NULL DEFAULT '',
                    agent_group TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    thread_id TEXT NOT NULL DEFAULT '',
                    workspace TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    close_reason TEXT NOT NULL DEFAULT '',
                    thread_archived INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    closed_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE jira_agent_ssh_keys (id TEXT PRIMARY KEY);
                """
            )
            raw_legacy.commit()
        finally:
            raw_legacy.close()

        reg.reset_jira_agent_init_state()
        migrated = reg.connect_jira_agent(f"sqlite:///{legacy_path.as_posix()}")
        try:
            tables = _table_names(migrated)
            assert "_schema_migrations" in tables
            assert "jira_agent_ssh_keys" not in tables
            assert "source_kind" in _column_names(migrated, "jira_agent_conversations")
            assert "executor_binding_json" in _column_names(migrated, "jira_agent_conversations")
            assert [
                r["version"]
                for r in migrated.execute("SELECT version FROM _schema_migrations").fetchall()
            ] == [1]
        finally:
            migrated.close()

        # Checksum mismatch raises RuntimeError
        raw_corrupt = sqlite3.connect(fresh_path)
        try:
            raw_corrupt.execute(
                "UPDATE _schema_migrations SET checksum = 'bad-checksum' WHERE version = 1"
            )
            raw_corrupt.commit()
        finally:
            raw_corrupt.close()

        reg.reset_jira_agent_init_state()
        with pytest.raises(RuntimeError, match="checksum mismatch"):
            reg.connect_jira_agent(fresh_url)
    finally:
        reg.reset_jira_agent_init_state()


def test_assistant_db_migrations_fresh_existing_idempotent_and_checksum(tmp_path: Path) -> None:
    reg.reset_assistant_init_state()
    try:
        # Case A: fresh DB
        fresh_path = tmp_path / "assistant_fresh.db"
        fresh_url = f"sqlite:///{fresh_path.as_posix()}"
        conn = reg.connect_assistant(fresh_url)
        try:
            tables = _table_names(conn)
            assert "_schema_migrations" in tables
            assert {
                "assistant_conversations",
                "assistant_messages",
                "assistant_conversation_state",
            } <= tables
            applied = conn.execute(
                "SELECT version, name, checksum FROM _schema_migrations"
            ).fetchall()
            assert [(r["version"], r["name"]) for r in applied] == [(1, "baseline_schema")]
            assert applied[0]["checksum"] == reg.ASSISTANT_MIGRATIONS[0].checksum
        finally:
            conn.close()

        # Idempotency: zero DDL/DML on re-check
        traced: list[str] = []
        raw = sqlite3.connect(fresh_path)
        try:
            raw.set_trace_callback(traced.append)
            run_migrations(
                raw,
                "assistant",
                reg.ASSISTANT_MIGRATIONS,
                has_existing_tables=default_has_existing_tables,
                verify_tables=reg.ASSISTANT_REGISTRY.verify_tables,
            )
        finally:
            raw.close()
        assert not any(stmt.lstrip().upper().startswith(_DDL_DML_PREFIXES) for stmt in traced), (
            traced
        )

        # Case B: pre-existing unversioned DB missing summarized_until_sequence & assistant_messages
        legacy_path = tmp_path / "assistant_legacy.db"
        raw_legacy = sqlite3.connect(legacy_path)
        try:
            raw_legacy.executescript(
                """
                CREATE TABLE assistant_conversations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '新会话',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    deleted_at TEXT NOT NULL DEFAULT '',
                    message_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE assistant_conversation_state (
                    conversation_id TEXT PRIMARY KEY,
                    rolling_summary TEXT NOT NULL DEFAULT '',
                    slots_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );
                """
            )
            raw_legacy.commit()
        finally:
            raw_legacy.close()

        reg.reset_assistant_init_state()
        migrated = reg.connect_assistant(f"sqlite:///{legacy_path.as_posix()}")
        try:
            tables = _table_names(migrated)
            assert "_schema_migrations" in tables
            assert "assistant_messages" in tables
            assert "summarized_until_sequence" in _column_names(
                migrated, "assistant_conversation_state"
            )
            assert [
                r["version"]
                for r in migrated.execute("SELECT version FROM _schema_migrations").fetchall()
            ] == [1]
        finally:
            migrated.close()

        # Checksum mismatch raises RuntimeError
        raw_corrupt = sqlite3.connect(fresh_path)
        try:
            raw_corrupt.execute(
                "UPDATE _schema_migrations SET checksum = 'bad-checksum' WHERE version = 1"
            )
            raw_corrupt.commit()
        finally:
            raw_corrupt.close()

        reg.reset_assistant_init_state()
        with pytest.raises(RuntimeError, match="checksum mismatch"):
            reg.connect_assistant(fresh_url)
    finally:
        reg.reset_assistant_init_state()


def _index_names(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
    }


def test_jira_agent_case_b_stripped_legacy_columns_and_indexes(tmp_path: Path) -> None:
    reg.reset_jira_agent_init_state()
    try:
        # Case A fresh DB still receives all reconciled indexes.
        fresh_conn = reg.connect_jira_agent(f"sqlite:///{(tmp_path / 'fresh.db').as_posix()}")
        try:
            assert {
                "uq_jira_test_resume",
                "uq_jira_learning_revision",
                "uq_learning_request",
            } <= _index_names(fresh_conn)
        finally:
            fresh_conn.close()

        # Case B legacy DB missing resume_from, revision_of_proposal_id, requested_by, request_id.
        legacy_path = tmp_path / "stripped_jira_legacy.db"
        raw = sqlite3.connect(legacy_path)
        try:
            raw.executescript(
                """
                CREATE TABLE jira_agent_conversations (
                    id TEXT PRIMARY KEY,
                    issue_key TEXT NOT NULL,
                    agent_group TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE jira_agent_turns (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    trigger TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    input_text TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE jira_learning_jobs (
                    id TEXT PRIMARY KEY,
                    issue_key TEXT NOT NULL,
                    agent_group TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    created_at TEXT NOT NULL
                );
                """
            )
            raw.commit()
        finally:
            raw.close()

        reg.reset_jira_agent_init_state()
        migrated = reg.connect_jira_agent(f"sqlite:///{legacy_path.as_posix()}")
        try:
            assert "resume_from" in _column_names(migrated, "jira_agent_turns")
            assert {
                "revision_of_proposal_id",
                "requested_by",
                "request_id",
            } <= _column_names(migrated, "jira_learning_jobs")
            assert {
                "uq_jira_test_resume",
                "uq_jira_learning_revision",
                "uq_learning_request",
            } <= _index_names(migrated)
        finally:
            migrated.close()
    finally:
        reg.reset_jira_agent_init_state()


def test_main_case_b_stripped_cicd_task_requests_delivery_status(tmp_path: Path) -> None:
    reg.reset_init_state()
    try:
        # Case A fresh DB still receives idx_cicd_task_requests_status_delivery.
        fresh_conn = reg.connect(tmp_path / "main_fresh_idx.db")
        try:
            assert "idx_cicd_task_requests_status_delivery" in _index_names(fresh_conn)
        finally:
            fresh_conn.close()

        # Case B legacy DB missing delivery_status on cicd_task_requests.
        legacy_path = tmp_path / "main_stripped_cicd.db"
        raw = sqlite3.connect(legacy_path)
        try:
            raw.executescript(
                """
                CREATE TABLE users (
                    username TEXT PRIMARY KEY,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL
                );
                CREATE TABLE cicd_task_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL DEFAULT '',
                    request_type TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    submitter TEXT NOT NULL,
                    submitter_role TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            raw.commit()
        finally:
            raw.close()

        reg.reset_init_state()
        migrated = reg.connect(legacy_path)
        try:
            assert "delivery_status" in _column_names(migrated, "cicd_task_requests")
            assert "idx_cicd_task_requests_status_delivery" in _index_names(migrated)
        finally:
            migrated.close()
    finally:
        reg.reset_init_state()


def test_memory_db_double_open_runs_migrations_each_time() -> None:
    reg.reset_init_state()
    reg.reset_assistant_init_state()
    try:
        c1 = reg.connect(":memory:")
        c2 = reg.connect(":memory:")
        try:
            assert {"users", "apps", "releases"} <= _table_names(c1)
            assert {"users", "apps", "releases"} <= _table_names(c2)
        finally:
            c1.close()
            c2.close()

        a1 = reg.connect_assistant("sqlite:///:memory:")
        a2 = reg.connect_assistant("sqlite:///:memory:")
        try:
            assert {"assistant_conversations", "assistant_messages"} <= _table_names(a1)
            assert {"assistant_conversations", "assistant_messages"} <= _table_names(a2)
        finally:
            a1.close()
            a2.close()
    finally:
        reg.reset_init_state()
        reg.reset_assistant_init_state()


def test_interrupted_mid_baseline_still_runs_case_b(tmp_path: Path) -> None:
    db_path = tmp_path / "interrupted.db"
    raw = sqlite3.connect(db_path)
    try:
        raw.executescript(
            """
            CREATE TABLE _schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                checksum TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            CREATE TABLE users (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL
            );
            """
        )
        raw.commit()
    finally:
        raw.close()

    reg.reset_init_state()
    try:
        migrated = reg.connect(db_path)
        try:
            assert "display_name" in _column_names(migrated, "users")
            assert "llm_settings" in _table_names(migrated)
            assert "auto_weekly_report_checkpoints" in _table_names(migrated)
            assert "auto_weekly_report_schedule" in _table_names(migrated)
            assert "auto_weekly_report_members" in _table_names(migrated)
            assert [
                r["version"]
                for r in migrated.execute(
                    "SELECT version FROM _schema_migrations ORDER BY version"
                ).fetchall()
            ] == [1, 2, 3, 4]
        finally:
            migrated.close()
    finally:
        reg.reset_init_state()


def test_main_db_upgrades_v1_to_v2_llm_settings(tmp_path: Path) -> None:
    """An existing v1 migrated DB upgrades cleanly to v2 without losing existing rows."""
    db_path = tmp_path / "main_v1.db"
    raw = sqlite3.connect(db_path)
    raw.row_factory = sqlite3.Row
    try:
        run_migrations(
            raw,
            "main",
            (reg.MAIN_MIGRATIONS[0],),
            has_existing_tables=default_has_existing_tables,
            verify_tables=("users", "apps", "releases", "entries", "audit"),
        )
        raw.execute(
            "INSERT INTO users(username, password_hash, role) VALUES ('existing_v1', 'h', 'RM')"
        )
        raw.commit()
        assert "llm_settings" not in _table_names(raw)
    finally:
        raw.close()

    reg.reset_init_state()
    try:
        upgraded = reg.connect(db_path)
        try:
            assert "llm_settings" in _table_names(upgraded)
            assert "auto_weekly_report_checkpoints" in _table_names(upgraded)
            assert "auto_weekly_report_schedule" in _table_names(upgraded)
            assert "auto_weekly_report_members" in _table_names(upgraded)
            assert (
                upgraded.execute(
                    "SELECT role FROM users WHERE username = 'existing_v1'"
                ).fetchone()["role"]
                == "RM"
            )
            versions = [
                r["version"]
                for r in upgraded.execute(
                    "SELECT version FROM _schema_migrations ORDER BY version"
                ).fetchall()
            ]
            assert versions == [1, 2, 3, 4]
        finally:
            upgraded.close()
    finally:
        reg.reset_init_state()


def test_main_db_upgrades_v2_to_v3_auto_weekly_report_state(tmp_path: Path) -> None:
    """An existing v2 migrated DB upgrades cleanly to v3 without losing existing rows."""
    db_path = tmp_path / "main_v2.db"
    raw = sqlite3.connect(db_path)
    raw.row_factory = sqlite3.Row
    try:
        run_migrations(
            raw,
            "main",
            reg.MAIN_MIGRATIONS[:2],
            has_existing_tables=default_has_existing_tables,
            verify_tables=("users", "apps", "releases", "entries", "audit"),
        )
        raw.execute(
            "INSERT INTO users(username, password_hash, role) VALUES ('existing_v2', 'h', 'RM')"
        )
        raw.commit()
        assert "auto_weekly_report_checkpoints" not in _table_names(raw)
        assert "auto_weekly_report_schedule" not in _table_names(raw)
    finally:
        raw.close()

    reg.reset_init_state()
    try:
        upgraded = reg.connect(db_path)
        try:
            assert "auto_weekly_report_checkpoints" in _table_names(upgraded)
            assert "auto_weekly_report_schedule" in _table_names(upgraded)
            assert "auto_weekly_report_members" in _table_names(upgraded)
            assert (
                upgraded.execute(
                    "SELECT role FROM users WHERE username = 'existing_v2'"
                ).fetchone()["role"]
                == "RM"
            )
            versions = [
                r["version"]
                for r in upgraded.execute(
                    "SELECT version FROM _schema_migrations ORDER BY version"
                ).fetchall()
            ]
            assert versions == [1, 2, 3, 4]
        finally:
            upgraded.close()
    finally:
        reg.reset_init_state()


def test_main_db_upgrades_v3_to_v4_auto_weekly_report_members(tmp_path: Path) -> None:
    """An existing v3 migrated DB upgrades cleanly to v4 without losing existing rows."""
    db_path = tmp_path / "main_v3.db"
    raw = sqlite3.connect(db_path)
    raw.row_factory = sqlite3.Row
    try:
        run_migrations(
            raw,
            "main",
            reg.MAIN_MIGRATIONS[:3],
            has_existing_tables=default_has_existing_tables,
            verify_tables=("users", "apps", "releases", "entries", "audit"),
        )
        raw.execute(
            "INSERT INTO users(username, password_hash, role) VALUES ('existing_v3', 'h', 'RM')"
        )
        raw.commit()
        assert "auto_weekly_report_members" not in _table_names(raw)
    finally:
        raw.close()

    reg.reset_init_state()
    try:
        upgraded = reg.connect(db_path)
        try:
            assert "auto_weekly_report_members" in _table_names(upgraded)
            assert (
                upgraded.execute(
                    "SELECT role FROM users WHERE username = 'existing_v3'"
                ).fetchone()["role"]
                == "RM"
            )
            versions = [
                r["version"]
                for r in upgraded.execute(
                    "SELECT version FROM _schema_migrations ORDER BY version"
                ).fetchall()
            ]
            assert versions == [1, 2, 3, 4]
        finally:
            upgraded.close()
    finally:
        reg.reset_init_state()
