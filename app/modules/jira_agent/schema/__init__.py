"""JIRA Agent SQLite schema assets and Case B baseline reconciler."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from app.core.db.sqlite import ensure_column, loads_json
from app.core.timeutil import beijing_timestamp

BASELINE_SQL_PATH = Path(__file__).resolve().with_name("baseline.sql")

_CYBERSECURITY_RISK_RE = re.compile(r"cyber[\s_-]*security[\s_-]+risk", re.IGNORECASE)

_COLUMN_ADDITIONS: tuple[tuple[str, str, str], ...] = (
    ("jira_agent_model_defaults", "connection_id", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_conversations", "executor_binding_json", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_conversations", "execution_config_json", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_conversations", "execution_snapshot_json", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_conversations", "machine", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_conversations", "model_provider", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_conversations", "machine_used", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_conversations", "source_kind", "TEXT NOT NULL DEFAULT 'jira'"),
    ("jira_agent_comment_publications", "manual", "INTEGER NOT NULL DEFAULT 0"),
    ("jira_agent_comment_drafts", "status", "TEXT NOT NULL DEFAULT 'ready'"),
    ("jira_agent_comment_drafts", "error", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_comment_drafts", "revision", "INTEGER NOT NULL DEFAULT 0"),
    ("jira_agent_comment_drafts", "selected_files_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_agent_turns", "execution_snapshot_json", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_turns", "machines_used_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_agent_turns", "post_comment", "INTEGER NOT NULL DEFAULT 1"),
    ("jira_agent_turns", "model", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_turns", "effort", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_turns", "recovery_attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("jira_agent_turns", "retry_pending", "INTEGER NOT NULL DEFAULT 0"),
    ("jira_agent_turns", "failure_kind", "TEXT NOT NULL DEFAULT ''"),
    ("jira_agent_turns", "resume_from", "TEXT NOT NULL DEFAULT ''"),
    (
        "jira_agent_turns",
        "delivery_status",
        "TEXT NOT NULL DEFAULT '' "
        "CHECK (delivery_status IN ('', 'collecting', 'incomplete', 'complete'))",
    ),
    ("jira_agent_turns", "delivery_errors_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_learning_jobs", "parent_job_id", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "requested_by", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "revision_of_proposal_id", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "revision_feedback_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_learning_jobs", "knowledge_sha256", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "repository_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("jira_learning_jobs", "executor_binding_json", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "title", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "request_id", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "request_hash", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "repository_only", "INTEGER NOT NULL DEFAULT 0"),
    ("jira_learning_jobs", "cancel_requested", "INTEGER NOT NULL DEFAULT 0"),
    ("jira_learning_jobs", "cancelled_at", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_jobs", "phase", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_turns", "snapshot_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("jira_learning_turns", "revision_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_learning_turns", "cancelled_at", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_proposals", "patch_text", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_proposals", "turn_id", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_proposals", "material_gaps_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_learning_proposals", "evidence_notes_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_learning_proposals", "files_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_learning_proposals", "dependencies_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("jira_learning_proposals", "base_commit", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_proposals", "repository_ref", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_proposals", "previous_id", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_proposals", "superseded_by", "TEXT NOT NULL DEFAULT ''"),
    ("jira_learning_proposals", "version", "INTEGER NOT NULL DEFAULT 1"),
    ("jira_learning_proposals", "warnings_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("jira_skill_candidates", "review_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("jira_skill_updates", "candidate_id", "TEXT NOT NULL DEFAULT ''"),
    ("jira_skill_updates", "target_name", "TEXT NOT NULL DEFAULT ''"),
    ("jira_test_evaluations", "retry_count", "INTEGER NOT NULL DEFAULT 0"),
    ("jira_test_evaluations", "retry_at", "TEXT NOT NULL DEFAULT ''"),
)


def load_baseline_sql() -> str:
    """Return the SQL DDL for all 40 tables in ``jira_agent_tasks.db``."""
    return BASELINE_SQL_PATH.read_text(encoding="utf-8")


def _rebuild_test_reviews_if_needed(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'jira_test_reviews'"
    ).fetchone()
    if row is None or "'unknown'" in (row[0] or ""):
        return
    conn.execute(
        """
        CREATE TABLE jira_test_reviews_new (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES jira_test_runs(conversation_id),
            decision TEXT NOT NULL CHECK (
                decision IN (
                    'pass', 'partial', 'fail', 'environment', 'platform', 'cancelled', 'unknown'
                )
            ),
            note TEXT NOT NULL,
            reviewer TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("INSERT INTO jira_test_reviews_new SELECT * FROM jira_test_reviews")
    conn.execute("DROP TABLE jira_test_reviews")
    conn.execute("ALTER TABLE jira_test_reviews_new RENAME TO jira_test_reviews")


def _record_risk_warning(
    conn: sqlite3.Connection,
    conversation_id: str,
    turn_id: str,
    text: str,
) -> None:
    if not _CYBERSECURITY_RISK_RE.search(text or ""):
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO jira_agent_issue_locks
            (issue_key, reason, conversation_id, turn_id, created_at)
        SELECT issue_key, 'cybersecurity_risk', id, ?, ?
        FROM jira_agent_conversations
        WHERE id = ? AND source_kind = 'jira'
        """,
        (turn_id, beijing_timestamp(), conversation_id),
    )


def backfill_issue_locks(conn: sqlite3.Connection) -> None:
    """Backfill cybersecurity risk warning locks from historical turns and events."""
    for row in conn.execute(
        "SELECT conversation_id, id, error FROM jira_agent_turns WHERE lower(error) LIKE '%cyber%'"
    ).fetchall():
        _record_risk_warning(conn, row[0], row[1], row[2])
    for row in conn.execute(
        """
        SELECT conversation_id, turn_id, kind, payload_json
        FROM jira_agent_events
        WHERE kind IN ('error', 'warning', 'status')
          AND lower(payload_json) LIKE '%cyber%'
        """
    ).fetchall():
        payload = loads_json(row[3], {})
        if row[2] in ("error", "warning") or payload.get("status") == "warning":
            _record_risk_warning(conn, row[0], row[1], payload.get("text", ""))


def reconcile_baseline(conn: sqlite3.Connection) -> None:
    """Idempotently reconcile columns, indexes, check constraints, and backfills."""
    for table, column, ddl in _COLUMN_ADDITIONS:
        ensure_column(conn, table, column, ddl)

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_test_resume "
        "ON jira_agent_turns(resume_from) WHERE resume_from != ''"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_learning_revision "
        "ON jira_learning_jobs(revision_of_proposal_id) WHERE revision_of_proposal_id != ''"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_learning_request "
        "ON jira_learning_jobs(requested_by, request_id) WHERE request_id != ''"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_learning_member_issue "
        "ON jira_learning_members(issue_key, job_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_learning_deployment_commit "
        "ON jira_learning_deployment_events(agent_group, commit_sha)"
    )

    conn.execute(
        "INSERT OR IGNORE INTO jira_learning_members(job_id, issue_key, position) "
        "SELECT id, issue_key, 0 FROM jira_learning_jobs"
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO jira_learning_deployment_events
        SELECT d.id, j.agent_group, d.target, d.commit_sha, d.result,
               d.note, d.recorded_by, d.created_at
        FROM jira_learning_deployments d
        JOIN jira_learning_proposals p ON p.id = d.proposal_id
        JOIN jira_learning_jobs j ON j.id = p.job_id
        """
    )

    _rebuild_test_reviews_if_needed(conn)
    # A user-given machine needs a fresh key upload on every hand-over.
    conn.execute("DROP TABLE IF EXISTS jira_agent_ssh_keys")
    backfill_issue_locks(conn)


def apply_baseline(conn: sqlite3.Connection) -> None:
    """Execute baseline DDL and reconcile legacy schemas."""
    conn.executescript(load_baseline_sql())
    reconcile_baseline(conn)
