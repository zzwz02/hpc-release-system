"""Cycle publish and unlock orchestration."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.modules.platform.public import log_audit
from app.modules.release_lifecycle.apps import catalog_service
from app.modules.release_lifecycle.apps.domain import publication_manifest
from app.modules.release_lifecycle.apps.repo import app_info_repo, apps_repo, official_repo
from app.modules.release_lifecycle.artifacts import repo as artifacts_repo
from app.modules.release_lifecycle.artifacts import service as artifact_service
from app.modules.release_lifecycle.cycles import crud_service
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles.domain import cycles as cycles_domain
from app.modules.release_lifecycle.cycles.domain import phases
from app.modules.release_lifecycle.entries import repo as entries_repo
from app.modules.release_lifecycle.qa import verdict_service
from app.modules.release_lifecycle.qa.domain import delivery_images


def publish(
    conn: sqlite3.Connection,
    release_id: str,
    *,
    user: str,
    role: str,
) -> dict[str, Any]:
    """Record results, write official versions, lock, generate final docs."""
    crud_service.require_rm(role)
    released, failed = [], []
    with transaction(conn, immediate=True):
        release = crud_service.release_detail(conn, release_id)
        phases.require_can(release, "publish", "QA 截止后才能发布")
        ts = beijing_timestamp()
        for entry in entries_repo.list_for_release(conn, release_id):
            result = cycles_domain.publish_result(entry["qa_status"])
            known = cycles_domain.known_issues_at_publish(
                entry["known_issues"], entry["qa_status"], entry["qa_note"]
            )
            entries_repo.update_entry(
                conn,
                entry["id"],
                {"result": result, "known_issues": known},
                updated_at=ts,
                updated_by=user,
            )
            if result == cycles_domain.RESULT_RELEASED:
                app = apps_repo.get_app(conn, entry["app_id"]) or {"id": entry["app_id"]}
                version = app_info_repo.get_version(conn, entry["locked_version_id"])
                if not version or version["app_id"] != entry["app_id"]:
                    raise ValueError(
                        f"{entry['app_id']}：报名锁定的 app_info 快照缺失或归属不符，"
                        "无法封存发布测试清单"
                    )
                images = delivery_images.recorded(
                    entry.get("deliverable_images") or [],
                    entry["deliverable_image"],
                    entry["deliverable_digest"],
                    entry["deliverable_commit"],
                )
                manifest = publication_manifest.capture(
                    app=app,
                    app_name=catalog_service.app_name(app),
                    release=release,
                    entry={**entry, "result": result, "known_issues": known},
                    version=version,
                    images=images,
                    published_at=ts,
                    published_by=user,
                )
                official_repo.insert_official(
                    conn,
                    {
                        "app_id": entry["app_id"],
                        "release_id": release_id,
                        "entry_id": entry["id"],
                        "version": entry["target_version"],
                        "app_info_version_id": entry["locked_version_id"],
                        "image": entry["deliverable_image"],
                        "digest": entry["deliverable_digest"],
                        "images": images,
                        "released_at": ts,
                        "test_manifest": manifest,
                    },
                )
                released.append(entry["app_id"])
            else:
                failed.append(entry["app_id"])
        for pending in entries_repo.list_scope_requests(conn, release_id):
            if pending["status"] == cycles_domain.SCOPE_PENDING:
                entries_repo.close_scope_request(
                    conn,
                    pending["id"],
                    status=cycles_domain.SCOPE_CLOSED,
                    decided_by=user,
                    decided_at=ts,
                    note="版本已发布",
                )
        verdict_service.lock_release_builds(conn, release, ts=ts, user=user, role=role)
        releases_repo.lock_release(conn, release_id, locked_at=ts, locked_by=user)
        artifacts = artifact_service.generate_final_artifacts(conn, release_id)
        log_audit(
            conn,
            f"发布「{release['name']}」：发布 {len(released)} 个，发布失败 {len(failed)} 个",
            ts=ts,
            user=user,
            role=role,
            release_id=release_id,
            event="publish",
            detail={"released": released, "failed": failed},
        )
    return {"released": released, "failed": failed, "artifacts": artifacts}


def unlock(
    conn: sqlite3.Connection,
    release_id: str,
    *,
    reason: str,
    user: str,
    role: str,
) -> dict[str, Any]:
    """Reopen a published cycle for corrections (audited)."""
    crud_service.require_rm(role)
    if not (reason or "").strip():
        raise ValueError("解锁必须填写原因")
    with transaction(conn, immediate=True):
        release = crud_service.get_release(conn, release_id)
        phases.require_can(release, "unlock", "版本未发布，无需解锁")
        ts = beijing_timestamp()
        for entry in entries_repo.list_for_release(conn, release_id):
            entries_repo.update_entry(
                conn, entry["id"], {"result": ""}, updated_at=ts, updated_by=user
            )
        official_repo.delete_for_release(conn, release_id)
        artifacts_repo.delete_final_artifacts(conn, release_id)
        releases_repo.unlock_release(conn, release_id)
        log_audit(
            conn,
            f"解锁「{release['name']}」以更正：{reason.strip()}",
            ts=ts,
            user=user,
            role=role,
            release_id=release_id,
            event="unlock",
        )
    return {"ok": True}
