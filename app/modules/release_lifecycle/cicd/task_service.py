"""CICD App-backed task read models, payload validation, and request apply logic."""

from __future__ import annotations

import sqlite3
import threading
from typing import Any

from app.core.api.errors import DomainValidationError
from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.db.sqlite import run_after_commit, transaction
from app.core.identity import (
    repo_storage_path,
    repo_to_git_identity,
    same_identity,
    validate_repo_path_input,
)
from app.core.timeutil import beijing_timestamp
from app.integrations import gerrit
from app.integrations import jira as jira_integration
from app.modules.platform.public import display_name_map, log_audit, roles_for_capability
from app.modules.release_lifecycle.apps import catalog_service, sync_service
from app.modules.release_lifecycle.apps.domain import app_info as app_info_domain
from app.modules.release_lifecycle.apps.domain.app_profile import DOC_TARGET_DEFAULT
from app.modules.release_lifecycle.apps.domain.textutil import normalize_name, order_chips
from app.modules.release_lifecycle.apps.repo import app_info_repo, apps_repo
from app.modules.release_lifecycle.cicd.domain import cicd_config as cicd_config_domain
from app.modules.release_lifecycle.cicd.domain import cicd_requests as cicd_requests_domain
from app.modules.release_lifecycle.cicd.repo import cicd_repo
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles.domain.cycles import CICD_RUNNING, CICD_STOPPED
from app.modules.release_lifecycle.entries import repo as entries_repo

CICD_APPROVER_ROLES = frozenset(roles_for_capability("cicd.request.approve"))
CICD_CREATE_ROLES = frozenset(roles_for_capability("cicd.request.submit"))
CICD_DELIVER_ROLES = frozenset(roles_for_capability("cicd.delivery.confirm"))
CICD_RETURN_ROLES = frozenset(roles_for_capability("cicd.delivery.return"))

CICD_STATUSES = (CICD_RUNNING, CICD_STOPPED)

_PAYLOAD_FIELDS = frozenset(
    {
        "app_name",
        "app_version",
        "repo_type",
        "repo_name",
        "branch",
        "build_product",
        "community_artifact",
        "build_image",
        "test_timeout",
        "owner_username",
        "status",
        "notes",
        "doc_target",
        "app_type",
    }
)


def register_jira_db_lookup() -> None:
    jira_integration.register_legacy_db_lookup(
        lambda conn, task_id: (apps_repo.get_app(conn, task_id) or {}).get("official_name") or "",
        apps_repo.has_official_name,
    )


def validate_payload_fields(payload: dict) -> None:
    for field in payload or {}:
        if field not in _PAYLOAD_FIELDS:
            raise DomainValidationError(f"不支持的 CICD 字段：{field}")


def get_request_or_raise(conn: sqlite3.Connection, req_id: int) -> dict:
    row = cicd_repo.get_raw_request(conn, req_id)
    if not row:
        raise DomainValidationError("申请不存在")
    return row


def strip_request(r: dict) -> dict:
    if r.get("app_id") and not r.get("task_id"):
        r["task_id"] = r["app_id"]
    return r


def request_out(conn: sqlite3.Connection, req_id: int) -> dict:
    return strip_request(get_request_or_raise(conn, req_id))


def open_status_request(conn: sqlite3.Connection, app_id: str) -> dict | None:
    """The App's open start/stop request with its ``target_status``, if any."""
    rows = cicd_repo.open_modifies_on_field(conn, app_id, "status")
    if not rows:
        return None
    row = dict(rows[0])
    _, row["target_status"] = cicd_requests_domain.status_change(row)
    return row


def open_signup_names(conn: sqlite3.Connection, app_id: str) -> list[str]:
    names = []
    for entry in entries_repo.open_active_entries_for_app(conn, app_id):
        release = releases_repo.get_release_row(conn, entry["release_id"])
        names.append(release["name"] if release else entry["release_id"])
    return names


def find_app_by_identity(conn: sqlite3.Connection, git_url: str, git_branch: str) -> dict | None:
    for row in apps_repo.list_app_identities(conn):
        if same_identity(row["git_url"], row["git_branch"], git_url, git_branch):
            return row
    return None


def _app_cicd_tasks(conn: sqlite3.Connection) -> list[dict]:
    latest_ids = app_info_repo.latest_version_ids(conn)
    pending = cicd_repo.pending_task_ids(conn)
    delivery = cicd_repo.delivery_pending_task_ids(conn)
    display = display_name_map(conn)
    tasks = []
    for app in apps_repo.list_apps(conn):
        owners = app.get("owners") or []
        owner = owners[0] if owners else ""
        version = app_info_repo.get_version(conn, latest_ids.get(app["id"]))
        app_version = ""
        if version:
            app_version = str(version["raw"].get("app_version") or "")
        tasks.append(
            {
                "id": app["id"],
                "app_id": app["id"],
                "app_name": catalog_service.app_name(app),
                "app_version": app_version,
                "repo_type": cicd_config_domain.normalize_repo_type(app.get("cicd_repo_type")),
                "repo_name": app.get("git_url", ""),
                "branch": app.get("git_branch", ""),
                "build_product": [],
                "community_artifact": cicd_config_domain.normalize_community_artifacts(
                    app.get("cicd_community_artifact")
                ),
                "build_image": app.get("cicd_build_image", ""),
                "test_timeout": cicd_config_domain.normalize_test_timeout(
                    app.get("cicd_test_timeout")
                ),
                "owner_username": owner,
                "owner_display": display.get(owner, owner),
                "status": app.get("cicd_status", CICD_RUNNING),
                "notes": app.get("cicd_notes", ""),
                "created_at": app.get("created_at", ""),
                "updated_at": app.get("created_at", ""),
                "has_pending": app["id"] in pending,
                "has_pending_delivery": app["id"] in delivery,
            }
        )
    return tasks


def attach_task_info(conn: sqlite3.Connection, items: list[dict]) -> None:
    tasks = {task["id"]: task for task in _app_cicd_tasks(conn)}
    for item in items:
        if item.get("app_id") and not item.get("task_id"):
            item["task_id"] = item["app_id"]
        task = tasks.get(item.get("app_id") or item.get("task_id") or "")
        if task:
            item["task_app_name"] = task["app_name"]
            item["task_app_version"] = task["app_version"]
            item["task_repo_name"] = task["repo_name"]
            item["task_branch"] = task["branch"]
            item["task_status"] = task["status"]
        else:
            payload = cicd_requests_domain.payload_object(item)
            item["task_app_name"] = payload.get("app_name", "")
            item["task_app_version"] = payload.get("app_version", "")
            item["task_repo_name"] = payload.get("repo_name", "")
            item["task_branch"] = payload.get("branch", "")
            item["task_status"] = payload.get("status", "")


def _new_app_id(conn: sqlite3.Connection, official_name: str, repo_name: str) -> str:
    base = normalize_name(official_name) or normalize_name(repo_name.rsplit("/", 1)[-1]) or "app"
    used = apps_repo.all_app_ids(conn)
    candidate, index = base, 2
    while candidate in used:
        candidate = f"{base}_{index}"
        index += 1
    return candidate


def _sync_in_background(app_id: str) -> None:
    """Fetch a new App's app_info without blocking the request."""
    if not settings.app_info_sync_enabled:
        return

    def _run() -> None:
        conn = open_main_db(settings.db_path)
        try:
            sync_service.sync_app(conn, app_id, user="system")
        finally:
            conn.close()

    threading.Thread(target=_run, name=f"app-info-sync-{app_id}", daemon=True).start()


def _apply_create(
    conn: sqlite3.Connection,
    req: dict,
    payload: dict,
    *,
    user: str,
    role: str,
    ts: str,
) -> str:
    repo_type = cicd_config_domain.normalize_repo_type(payload.get("repo_type"))
    repo_name = str(payload.get("repo_name") or "").strip().lstrip("/")
    branch = str(payload.get("branch") or "").strip()
    storage_type = "repo" if repo_type == "repo" or repo_name.endswith(".xml") else "git"
    git_url = repo_storage_path(storage_type, repo_name)
    if storage_type == "git":
        _, resolved_branch = repo_to_git_identity("git", repo_name, branch, refresh_manifest=False)
        branch = resolved_branch or branch
    existing = find_app_by_identity(conn, git_url, branch)
    if existing:
        raise DomainValidationError(
            f"该 Gerrit URL + branch 已存在 app（{existing['id']}），申请不能生效"
        )
    app_id = _new_app_id(conn, str(payload.get("app_name") or ""), repo_name)
    owner = str(payload.get("owner_username") or req["submitter"]).strip()
    catalog_service.create_app(
        conn,
        app_id=app_id,
        official_name=str(payload.get("app_name") or app_id).strip(),
        git_url=git_url,
        git_branch=branch,
        owners=[owner] if owner else [],
        doc_target=str(payload.get("doc_target") or DOC_TARGET_DEFAULT),
        app_type=str(payload.get("app_type") or ""),
        created_by=req["submitter"],
        ts=ts,
    )
    apps_repo.update_cicd_config(
        conn,
        app_id,
        cicd_config_domain.normalize_app_config(
            {
                "cicd_repo_type": repo_type,
                "cicd_community_artifact": payload.get("community_artifact"),
                "cicd_build_image": payload.get("build_image", ""),
                "cicd_test_timeout": payload.get("test_timeout", ""),
                "cicd_notes": payload.get("notes", ""),
            }
        ),
    )
    cicd_repo.link_request_app(conn, req["id"], app_id)
    log_audit(
        conn,
        f"CICD 新建申请 #{req['id']} 生效，创建 App",
        ts=ts,
        user=user,
        role=role,
        app_id=app_id,
        event="create_app",
    )
    run_after_commit(conn, lambda: _sync_in_background(app_id))
    return app_id


def _apply_modify(
    conn: sqlite3.Connection,
    req: dict,
    payload: dict,
    *,
    user: str,
    role: str,
    ts: str,
) -> str:
    app_id = str(req.get("app_id") or req.get("task_id") or "")
    app = apps_repo.get_app(conn, app_id) if app_id else None
    if not app:
        raise DomainValidationError("CICD 修改申请缺少有效 app_id")
    config_updates: dict[str, Any] = {}
    git_url, git_branch = None, None
    for field, change in payload.items():
        if not isinstance(change, dict):
            continue
        if field == "repo_name":
            git_url = str(change.get("new") or "").strip()
        elif field == "branch":
            git_branch = str(change.get("new") or "").strip()
        elif field == "status":
            continue
        else:
            app_field = cicd_config_domain.CICD_PAYLOAD_FIELD_TO_APP_FIELD.get(field)
            if app_field:
                config_updates[app_field] = change.get("new")
    config_updates = cicd_config_domain.normalize_app_config(config_updates)
    if git_url is not None or git_branch is not None:
        next_type = cicd_config_domain.normalize_repo_type(
            config_updates.get("cicd_repo_type") or app.get("cicd_repo_type")
        )
        url = app["git_url"]
        if git_url is not None:
            storage_type = "repo" if next_type == "repo" or git_url.endswith(".xml") else "git"
            url = repo_storage_path(storage_type, git_url)
        branch = git_branch if git_branch is not None else app["git_branch"]
        collision = apps_repo.find_identity_collision(conn, url, branch, exclude_id=app_id)
        if collision:
            raise DomainValidationError(
                f"该 Gerrit URL + branch 已被 app {collision['id']} 占用，不能改成相同值"
            )
        apps_repo.update_identity(conn, app_id, git_url=url, git_branch=branch)
    apps_repo.update_cicd_config(conn, app_id, config_updates)
    _, target = cicd_requests_domain.status_change(req, payload)
    if target:
        if target == CICD_STOPPED:
            signed_up = open_signup_names(conn, app_id)
            if signed_up:
                raise DomainValidationError(
                    f"该 App 仍报名了未发布的版本（{'、'.join(signed_up)}），"
                    "停止申请不能生效；请先撤回报名"
                )
        catalog_service.set_cicd_status(
            conn, app_id, target, user=user, role=role, ts=ts, request_id=req["id"]
        )
    return app_id


def apply_request(conn: sqlite3.Connection, req: dict, *, user: str, role: str, ts: str) -> str:
    payload = dict(cicd_requests_domain.payload_object(req))
    validate_payload_fields(payload)
    if req["request_type"] == "create":
        return _apply_create(conn, req, payload, user=user, role=role, ts=ts)
    return _apply_modify(conn, req, payload, user=user, role=role, ts=ts)


def get_cicd_config() -> dict[str, str]:
    return {"jira_browse_url": jira_integration.browse_url()}


def list_tasks(conn: sqlite3.Connection, *, status_filter: str | None = None) -> list[dict]:
    tasks = _app_cicd_tasks(conn)
    if status_filter in CICD_STATUSES:
        tasks = [task for task in tasks if task["status"] == status_filter]
    return tasks


def get_task_history(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    items = cicd_repo.list_requests(
        conn,
        task_id=task_id,
        status_filter="approved",
        approver_roles=CICD_APPROVER_ROLES,
    )
    attach_task_info(conn, items)
    return [strip_request(r) for r in items]


def get_notifications(conn: sqlite3.Connection, username: str, role: str) -> dict:
    return cicd_repo.notification_counts(
        conn,
        username,
        role,
        approver_roles=CICD_APPROVER_ROLES,
        delivery_roles=CICD_RETURN_ROLES,
    )


def mark_visited(conn: sqlite3.Connection, username: str) -> None:
    with transaction(conn):
        cicd_repo.mark_notification_visited(conn, username, beijing_timestamp())


def preview_app_info(
    conn: sqlite3.Connection,
    *,
    repo_type: str,
    repo_name: str,
    branch: str,
    submitter_role: str,
    _fetch_fn: Any = None,
) -> dict:
    """Resolve identity, reject duplicates, and fetch app_info for preview."""
    if submitter_role not in CICD_CREATE_ROLES:
        raise PermissionError("只有 Owner、RM 可以预览 Gerrit app_info")
    repo_name = (repo_name or "").strip().lstrip("/")
    branch = (branch or "").strip()
    if not repo_name:
        raise ValueError("repo_name 不能为空，请检查 repo_name / branch")
    if not branch:
        raise ValueError("branch 不能为空，请检查 repo_name / branch")
    repo_type = cicd_config_domain.normalize_repo_type(repo_type)
    validate_repo_path_input(repo_type, repo_name)
    existing = find_app_by_identity(conn, repo_name, branch)
    if existing:
        raise DomainValidationError(
            f"该 Gerrit URL + branch 已存在 app（{existing['id']}），"
            "请直接修改已有 app，不能重复创建"
        )
    is_manifest = repo_name.endswith(".xml")
    git_url, git_branch = repo_to_git_identity(
        repo_type, repo_name, branch, refresh_manifest=is_manifest
    )
    base: dict = {"git_url": git_url, "git_branch": git_branch, "needs_network": is_manifest}
    if not git_url or not git_branch:
        return {
            **base,
            "app_info_unavailable": True,
            "app_info_error": (
                f"manifest 路径需要联网解析（Gerrit 不可达），无法确定 repo 身份 ({repo_name})"
            ),
        }
    existing = find_app_by_identity(conn, git_url, git_branch)
    if existing:
        raise DomainValidationError(
            f"该 Gerrit URL + branch 已存在 app（{existing['id']}），"
            "请直接修改已有 app，不能重复创建"
        )
    if _fetch_fn is None:
        _fetch_fn = gerrit.fetch_app_info
    try:
        raw_json, commit_id = _fetch_fn(git_url, git_branch, project_root=settings.db_path.parent)
        parsed = app_info_domain.parse_app_info(raw_json)
    except Exception as exc:  # noqa: BLE001
        return {**base, "app_info_unavailable": True, "app_info_error": str(exc)}
    community = parsed.get("community_artifacts", {})
    return {
        **base,
        "app_info_unavailable": False,
        "app_info_error": None,
        "app_version": parsed.get("app_version", ""),
        "x86_chips": ",".join(order_chips(parsed.get("x86_chips", []))),
        "arm_chips": ",".join(order_chips(parsed.get("arm_chips", []))),
        "python_label": ",".join(parsed.get("python_labels", [])),
        "pytorch_label": ",".join(parsed.get("pytorch_labels", [])),
        "os": ",".join(parsed.get("build_os", [])),
        "arch": ",".join(parsed.get("build_arches", [])),
        "community_release_status": community.get("release_status", ""),
        "community_artifact": community.get("artifact_types", []),
        "dependencies": app_info_domain.declared_dependencies(parsed.get("raw") or {}),
        "commit_id": commit_id,
    }
