"""app_info.json syncing (single App, bulk sync, and background job runner)."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.core.api.errors import ApiError, DomainValidationError
from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.db.sqlite import transaction
from app.core.identity import prefetch_manifests
from app.core.timeutil import beijing_timestamp
from app.integrations import gerrit
from app.integrations.read_session import read_session
from app.modules.platform.public import send_notification
from app.modules.release_lifecycle.apps import catalog_service
from app.modules.release_lifecycle.apps.repo import apps_repo
from app.modules.release_lifecycle.apps.sync_job import AppInfoSyncJobRegistry
from app.modules.release_lifecycle.cycles.domain.cycles import CICD_RUNNING
from app.modules.release_lifecycle.entries import service as entries_service

logger = logging.getLogger(__name__)

APP_INFO_SYNC_WORKERS = 16


def _read_sync_app(app: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """Fetch a consistent branch-head/file pair without touching SQLite."""
    result: dict[str, Any] = {"app": app, "checked_at": beijing_timestamp()}
    try:
        with read_session() as batch:
            url, branch, source = batch.memo(
                ("sync-target", app["git_url"], app["git_branch"], app.get("cicd_repo_type")),
                lambda: catalog_service.app_info_fetch_target(app),
            )
            remote = gerrit.gerrit_remote_url(url)
            head = batch.memo(
                ("sync-head", remote, branch),
                lambda: gerrit.head_commit(url, branch, project_root=settings.db_path.parent),
            )
            raw = None
            if head != app.get("sync_head_commit") or force:
                raw = batch.memo(
                    ("sync-file", remote, head),
                    lambda: gerrit.fetch_app_info_at(
                        url, head, project_root=settings.db_path.parent
                    ),
                )
                try:
                    json.loads(raw)
                except ValueError as exc:
                    raise DomainValidationError(f"app_info.json 不是合法 JSON：{exc}") from exc
            result.update(head=head, raw=raw, source=source)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc) or type(exc).__name__
    return result


def _check_sync_source(current: dict[str, Any], initial: dict[str, Any], head: str) -> None:
    if any(
        current.get(key) != initial.get(key) for key in ("git_url", "git_branch", "cicd_repo_type")
    ):
        raise DomainValidationError("App 的仓库或分支已变化，请重新同步 app_info")
    if initial["cicd_status"] == CICD_RUNNING and current["cicd_status"] != CICD_RUNNING:
        raise DomainValidationError("App 已停止运行，未保存同步结果")
    if current.get("sync_head_commit") not in (initial.get("sync_head_commit"), head):
        raise DomainValidationError("另一次同步已更新 app_info，请重新检查，未覆盖新结果")


def sync_app(
    conn: sqlite3.Connection,
    app_id: str,
    *,
    user: str,
    force: bool = False,
    _prepared: dict | None = None,
    _release_id: str | None = None,
) -> dict[str, Any]:
    """Store app_info at a new commit, or skip saving an unchanged commit."""
    app = (
        _prepared["app"]
        if _prepared is not None
        else catalog_service.get_app_or_raise(conn, app_id)
    )
    prepared = _read_sync_app(app, force=force) if _prepared is None else _prepared
    ts = prepared["checked_at"]
    try:
        if "error" in prepared:
            raise DomainValidationError(prepared["error"])
        head, raw, source = prepared["head"], prepared["raw"], prepared["source"]
        with transaction(conn, immediate=True):
            if _release_id is not None:
                catalog_service.require_bulk_sync_release(conn, _release_id)
            _check_sync_source(
                catalog_service.get_app_or_raise(conn, app_id), prepared["app"], head
            )
            if raw is None:
                apps_repo.update_sync_state(conn, app_id, checked_at=ts, error="")
                version_id = None
            else:
                version_id = catalog_service.store_app_info(
                    conn,
                    app_id,
                    raw,
                    commit_id=head,
                    source=source,
                    user=user,
                    on_version_stored=entries_service.on_app_info_version,
                )
                apps_repo.update_sync_state(conn, app_id, checked_at=ts, error="", head_commit=head)
        if raw is None:
            return {"app_id": app_id, "status": "unchanged", "commit_id": head}
        return {
            "app_id": app_id,
            "status": "updated" if version_id else "unchanged",
            "commit_id": head,
            "version_id": version_id,
        }
    except Exception as exc:  # noqa: BLE001
        if _release_id is not None and isinstance(exc, ApiError):
            raise
        message = str(exc) or exc.__class__.__name__
        with transaction(conn, immediate=True):
            if _release_id is not None:
                catalog_service.require_bulk_sync_release(conn, _release_id)
            current = apps_repo.get_app(conn, app_id)
            if current is not None:
                try:
                    _check_sync_source(
                        current,
                        prepared["app"],
                        str(prepared.get("head", app.get("sync_head_commit")) or ""),
                    )
                except DomainValidationError:
                    pass
                else:
                    apps_repo.update_sync_state(conn, app_id, checked_at=ts, error=message)
        return {"app_id": app_id, "status": "error", "error": message}


def sync_all(
    conn: sqlite3.Connection,
    *,
    release_id: str,
    user: str,
    force: bool = False,
) -> dict[str, Any]:
    """Sync running Apps only while the selected cycle is accepting signups."""
    catalog_service.require_bulk_sync_release(conn, release_id)
    apps = [app for app in apps_repo.list_apps(conn) if app["cicd_status"] == CICD_RUNNING]
    results = []
    stopped = ""
    with read_session() as batch, ThreadPoolExecutor(max_workers=APP_INFO_SYNC_WORKERS) as pool:
        prefetch_manifests({app["git_url"] for app in apps})
        for start in range(0, len(apps), APP_INFO_SYNC_WORKERS):
            try:
                pending = []
                for previous in apps[start : start + APP_INFO_SYNC_WORKERS]:
                    catalog_service.require_bulk_sync_release(conn, release_id)
                    app = catalog_service.get_app_or_raise(conn, previous["id"])
                    if app["cicd_status"] != CICD_RUNNING:
                        continue
                    pending.append(
                        (app["id"], pool.submit(batch.run, _read_sync_app, app, force=force))
                    )
                for app_id, future in pending:
                    results.append(
                        sync_app(
                            conn,
                            app_id,
                            user=user,
                            force=force,
                            _prepared=future.result(),
                            _release_id=release_id,
                        )
                    )
            except ApiError as exc:
                stopped = str(exc)
                break
    failed = [result for result in results if result["status"] == "error"]
    if failed:
        names = {app["id"]: catalog_service.app_name(app) for app in apps_repo.list_apps(conn)}
        lines = [
            f"- {names.get(r['app_id'], r['app_id'])}：{r['error'][:120]}" for r in failed[:30]
        ]
        more = f"\n…另有 {len(failed) - 30} 个" if len(failed) > 30 else ""
        send_notification(
            conn,
            "app_info_sync_failed",
            f"app_info 同步失败 {len(failed)} 个 App：\n" + "\n".join(lines) + more,
        )
    return {
        "checked": len(results),
        "updated": sum(1 for r in results if r["status"] == "updated"),
        "failed": len(failed),
        "results": results,
        **({"error": stopped} if stopped else {}),
    }


def sync_status(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Per-App sync state for the RM status page (problems first)."""
    rows = []
    for app in apps_repo.list_apps(conn):
        rows.append(
            {
                "app_id": app["id"],
                "name": catalog_service.app_name(app),
                "cicd_status": app["cicd_status"],
                "git_url": app["git_url"],
                "git_branch": app["git_branch"],
                "head_commit": app["sync_head_commit"],
                "checked_at": app["sync_checked_at"],
                "error": app["sync_error"],
            }
        )
    rows.sort(
        key=lambda row: (
            not row["error"],
            row["cicd_status"] != CICD_RUNNING,
            row["name"].lower(),
        )
    )
    return rows


def sync_all_state(job_registry: AppInfoSyncJobRegistry) -> dict[str, Any]:
    return job_registry.get_state()


def start_sync_all(
    conn: sqlite3.Connection,
    *,
    release_id: str,
    user: str,
    job_registry: AppInfoSyncJobRegistry,
) -> dict[str, Any]:
    release = catalog_service.require_bulk_sync_release(conn, release_id)
    started, state = job_registry.try_begin(
        release_id=release_id, release_name=release["name"], user=user
    )
    if not started:
        return state

    def _run() -> None:
        bg_conn = open_main_db(settings.db_path)
        summary: dict[str, Any] | None = None
        try:
            summary = sync_all(bg_conn, release_id=release_id, user=user)
            summary.pop("results", None)
        except Exception as exc:  # noqa: BLE001
            logger.exception("app_info 全部同步失败")
            summary = {"error": str(exc)}
        finally:
            bg_conn.close()
            job_registry.finish(summary)

    thread = threading.Thread(target=_run, name="app-info-sync-all", daemon=True)
    job_registry.track_thread(thread)
    thread.start()
    return job_registry.get_state()
