"""Release lifecycle schema assets and Case B baseline reconciler."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.core.config import settings
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.modules.platform.public import log_audit

BASELINE_SQL_PATH = Path(__file__).resolve().with_name("baseline.sql")

_LEGACY_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("release_build_versions", "deleted_at", "TEXT NOT NULL DEFAULT ''"),
    ("entries", "build_locked", "INTEGER NOT NULL DEFAULT 0 CHECK (build_locked IN (0, 1))"),
    ("entries", "build_lock_revision", "INTEGER NOT NULL DEFAULT 0"),
    ("entries", "build_lock_updated_at", "TEXT NOT NULL DEFAULT ''"),
    ("entries", "build_lock_updated_by", "TEXT NOT NULL DEFAULT ''"),
    ("entries", "deliverable_images_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("qa_test_reports", "release_id", "TEXT REFERENCES releases(id) ON DELETE CASCADE"),
    ("official_versions", "images_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("official_versions", "test_manifest_json", "TEXT"),
    ("apps", "cicd_repo_type", "TEXT NOT NULL DEFAULT ''"),
    ("apps", "cicd_community_artifact", "TEXT NOT NULL DEFAULT ''"),
    ("apps", "cicd_build_image", "TEXT NOT NULL DEFAULT ''"),
    ("apps", "cicd_test_timeout", "TEXT NOT NULL DEFAULT ''"),
    ("apps", "cicd_notes", "TEXT NOT NULL DEFAULT ''"),
    ("cicd_task_requests", "approval_mode", "TEXT NOT NULL DEFAULT 'immediate'"),
    ("cicd_task_requests", "delivery_status", "TEXT NOT NULL DEFAULT ''"),
    ("cicd_task_requests", "jira_id", "TEXT NOT NULL DEFAULT ''"),
    ("cicd_task_requests", "jira_auto_created", "INTEGER NOT NULL DEFAULT 0"),
    ("cicd_task_requests", "delivered_by", "TEXT NOT NULL DEFAULT ''"),
    ("cicd_task_requests", "delivered_at", "TEXT NOT NULL DEFAULT ''"),
    ("cicd_task_requests", "returned_reason", "TEXT NOT NULL DEFAULT ''"),
    ("cicd_task_requests", "returned_at", "TEXT NOT NULL DEFAULT ''"),
    ("cicd_task_requests", "app_id", "TEXT REFERENCES apps(id) ON DELETE CASCADE"),
    ("cicd_tasks", "community_artifact", "TEXT NOT NULL DEFAULT '[]'"),
    ("cicd_tasks", "app_id", "TEXT REFERENCES apps(id) ON DELETE SET NULL"),
    ("cicd_task_requests", "origin", "TEXT NOT NULL DEFAULT 'cicd_workbench'"),
    ("qa_logs", "content", "BLOB"),
)


def load_baseline_sql() -> str:
    """Return the SQL DDL for the 21 release_lifecycle tables."""
    return BASELINE_SQL_PATH.read_text(encoding="utf-8")


def _migrate_published_build_locks(conn: sqlite3.Connection) -> None:
    """Existing final cycles must also stop builds after this feature is installed."""
    ts = beijing_timestamp()
    for entry in conn.execute(
        "SELECT e.id, e.app_id, e.release_id, r.name "
        "FROM entries e JOIN releases r ON r.id=e.release_id "
        "WHERE r.released_locked=1 AND e.build_locked=0"
    ).fetchall():
        conn.execute(
            "UPDATE entries SET build_locked=1, build_lock_revision=build_lock_revision+1, "
            "build_lock_updated_at=?, build_lock_updated_by='system' WHERE id=?",
            (ts, entry["id"]),
        )
        log_audit(
            conn,
            f"补齐已发布版本「{entry['name']}」的 {entry['app_id']} 构建锁定",
            ts=ts,
            user="system",
            role="system",
            app_id=entry["app_id"],
            release_id=entry["release_id"],
            event="qa_build_lock",
            detail=[{"field": "build_locked", "label": "构建锁定", "old": False, "new": True}],
        )


def _migrate_official_versions(conn: sqlite3.Connection) -> None:
    """Retire revision history and enforce one final record per App/cycle."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(official_versions)")}
    unique_index = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' "
        "AND name='idx_official_versions_app_release'"
    ).fetchone()
    if "withdrawn" not in columns and unique_index:
        return
    with transaction(conn, immediate=True):
        conn.execute("DROP INDEX IF EXISTS idx_official_versions_app")
        if "withdrawn" in columns:
            conn.execute("DELETE FROM official_versions WHERE withdrawn <> 0")
            conn.execute("ALTER TABLE official_versions DROP COLUMN withdrawn")
        conn.execute(
            "DELETE FROM official_versions "
            "WHERE release_id IN (SELECT id FROM releases WHERE released_locked=0)"
        )
        conn.execute(
            "DELETE FROM official_versions WHERE id NOT IN "
            "(SELECT MAX(id) FROM official_versions GROUP BY app_id,release_id)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_official_versions_app_release "
            "ON official_versions(app_id,release_id)"
        )


def _migrate_repo_manifest_paths(conn: sqlite3.Connection) -> None:
    """Restore repo-type Apps that were overwritten with a resolved Git URL."""
    hpc_project = settings.gerrit_hpc_project.strip("/")
    manifest_project = settings.gerrit_manifest_project.strip("/")
    manifest_prefixes = (
        f"{hpc_project}/{manifest_project}/",
        f"{manifest_project}/",
    )
    apps = conn.execute(
        """
        SELECT id, git_url, git_branch
        FROM apps
        WHERE cicd_repo_type = 'repo'
          AND git_url NOT LIKE '%.xml'
        """
    ).fetchall()
    for app in apps:
        manifest_path = ""
        manifest_branch = ""
        rows = conn.execute(
            """
            SELECT request_type, payload, status, approval_mode, delivery_status
            FROM cicd_task_requests
            WHERE COALESCE(app_id, task_id) = ?
              AND request_type IN ('create', 'modify')
            ORDER BY id
            """,
            (app["id"],),
        ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except (TypeError, ValueError):
                continue
            applied = row["status"] == "approved" and (
                row["approval_mode"] != "dispatch_spd" or row["delivery_status"] == "delivered"
            )
            created_app = (
                row["request_type"] == "create" and payload.get("_cicd_first_action") == "created"
            )
            if not applied and not created_app:
                continue
            repo_name = payload.get("repo_name")
            branch = payload.get("branch")
            if row["request_type"] == "modify":
                repo_name = repo_name.get("new") if isinstance(repo_name, dict) else None
                branch = branch.get("new") if isinstance(branch, dict) else None
            candidate = str(repo_name or "").strip().lstrip("/")
            for prefix in manifest_prefixes:
                if candidate.startswith(prefix):
                    candidate = candidate[len(prefix) :]
                    break
            if candidate.endswith(".xml"):
                manifest_path = candidate
            candidate_branch = str(branch or "").strip()
            if candidate_branch:
                manifest_branch = candidate_branch
        if manifest_path and (
            manifest_path != app["git_url"] or manifest_branch != app["git_branch"]
        ):
            conn.execute(
                "UPDATE apps SET git_url = ?, git_branch = ? WHERE id = ?",
                (
                    manifest_path,
                    manifest_branch or settings.gerrit_manifest_branch,
                    app["id"],
                ),
            )


def _migrate_qa_log_files(conn: sqlite3.Connection) -> None:
    """Copy pre-cutover QA log files into ``qa_logs.content``."""
    columns = {
        row["name"] if isinstance(row, sqlite3.Row) else row[1]
        for row in conn.execute("PRAGMA table_info(qa_logs)")
    }
    if "content" not in columns or "storage_path" not in columns:
        return

    rows = conn.execute(
        "SELECT release_id, storage_path FROM qa_logs WHERE content IS NULL AND storage_path <> ''"
    ).fetchall()
    for row in rows:
        release_id = row["release_id"] if isinstance(row, sqlite3.Row) else row[0]
        storage_path = row["storage_path"] if isinstance(row, sqlite3.Row) else row[1]
        path = Path(storage_path)
        try:
            if not path.is_file():
                continue
            content = path.read_bytes()
        except OSError:
            continue
        conn.execute(
            "UPDATE qa_logs SET content = ? WHERE release_id = ? AND content IS NULL",
            (content, release_id),
        )


def reconcile_baseline(conn: sqlite3.Connection, *, legacy_snapshots: bool = False) -> None:
    """Idempotent Case A/B reconciler for release_lifecycle tables, indexes, and data."""
    from app.modules.release_lifecycle.schema import legacy_monthly_snapshot

    for tbl, col, col_def in _LEGACY_COLUMNS:
        try:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_def}")
        except sqlite3.OperationalError:
            pass

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_cicd_task_requests_status_delivery "
        "ON cicd_task_requests(status, delivery_status)"
    )

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_qa_test_reports_release "
        "ON qa_test_reports(release_id) WHERE release_id IS NOT NULL"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS qa_test_reports_delete_results "
        "BEFORE DELETE ON qa_test_reports BEGIN "
        "DELETE FROM qa_test_results WHERE report_id=OLD.id; END"
    )
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_cicd_tasks_app_id_unique "
            "ON cicd_tasks(app_id) WHERE app_id IS NOT NULL"
        )
    except sqlite3.OperationalError:
        pass

    _migrate_repo_manifest_paths(conn)
    _migrate_qa_log_files(conn)
    if legacy_snapshots:
        legacy_monthly_snapshot.convert_snapshots(conn)
    _migrate_official_versions(conn)
    _migrate_published_build_locks(conn)


def prepare_legacy_snapshots(conn: sqlite3.Connection) -> bool:
    """Detect and rebuild legacy monthly snapshot tables if present."""
    from app.modules.release_lifecycle.schema import legacy_monthly_snapshot

    legacy_snapshots = legacy_monthly_snapshot.needs_migration(conn)
    if legacy_snapshots:
        legacy_monthly_snapshot.rebuild_tables(conn)
    return legacy_snapshots


def apply_baseline(conn: sqlite3.Connection, *, legacy_snapshots: bool = False) -> None:
    """Execute release_lifecycle baseline DDL and reconcile legacy data."""
    conn.executescript(load_baseline_sql())
    reconcile_baseline(conn, legacy_snapshots=legacy_snapshots)


def apply_v6_coverage(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS coverage_policies (
        mode TEXT NOT NULL, revision INTEGER NOT NULL, rules TEXT NOT NULL,
        updated_at TEXT NOT NULL, updated_by TEXT NOT NULL,
        PRIMARY KEY(mode, revision))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS coverage_catalogs (
        scope TEXT PRIMARY KEY, captured_at TEXT NOT NULL, payload TEXT NOT NULL)""")
