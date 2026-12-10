"""App deletion service (release_lifecycle domain operation)."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from app.core.api.errors import DomainValidationError
from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.db.sqlite import backup_sqlite, transaction
from app.core.timeutil import beijing_timestamp
from app.modules.platform.public import log_audit
from app.modules.release_lifecycle.apps.repo import apps_repo
from app.modules.release_lifecycle.artifacts import repo as artifacts_repo
from app.modules.release_lifecycle.cicd.repo import cicd_repo
from app.modules.release_lifecycle.entries import repo as entries_repo


def _backup_database() -> Path:
    """Create a timestamped SQLite backup file beside the main DB."""
    stamp = time.strftime("%Y%m%d%H%M%S")
    backup = settings.db_path.parent / f"release_system_admin_backup_{stamp}.sqlite"
    if settings.db_path.exists():
        backup_sqlite(settings.db_path, backup)
    return backup


def delete_app(
    conn: sqlite3.Connection,
    app_id: str,
    *,
    confirm: str,
    actor: str,
) -> dict:
    """Delete an app after confirmation and online backup."""
    if confirm != app_id:
        raise DomainValidationError("删除确认必须等于 app_id")

    conn.close()
    backup = _backup_database()

    fresh_conn = open_main_db(settings.db_path)
    try:
        app = apps_repo.get_app(fresh_conn, app_id)
        if not app:
            raise KeyError(f"Unknown app: {app_id}")
        published = entries_repo.published_release_names_for_app(fresh_conn, app_id)
        if published:
            raise DomainValidationError(
                "App is used by published releases and cannot be deleted: " + ", ".join(published)
            )
        with transaction(fresh_conn):
            cicd_repo.delete_requests_for_app(fresh_conn, app_id)
            for release_id in entries_repo.release_ids_for_app(fresh_conn, app_id):
                artifacts_repo.delete_draft_artifacts(fresh_conn, release_id)
            apps_repo.delete_app(fresh_conn, app_id)
            log_audit(
                fresh_conn,
                f"删除 app：{app_id}",
                ts=beijing_timestamp(),
                user=actor,
                role="Admin",
                app_id=app_id,
                event="delete_app",
            )
    finally:
        fresh_conn.close()

    return {"ok": True, "deleted": app, "backup": backup.name}
