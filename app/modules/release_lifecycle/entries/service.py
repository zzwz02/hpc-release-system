"""Signup entries, scope following, and QA scope-expansion approvals."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core import runtime_config
from app.core.api.errors import AuthzError, DomainValidationError
from app.core.db.sqlite import run_after_commit, transaction
from app.core.timeutil import beijing_timestamp
from app.modules.platform.public import has_capability, log_audit, send_notification
from app.modules.release_lifecycle.apps import catalog_service
from app.modules.release_lifecycle.apps.repo import app_info_repo, apps_repo
from app.modules.release_lifecycle.cicd.domain import cicd_requests as cicd_requests_domain
from app.modules.release_lifecycle.cicd.repo import cicd_repo
from app.modules.release_lifecycle.cycles import crud_service
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles.domain import cycles as cycles_domain
from app.modules.release_lifecycle.cycles.domain import phases
from app.modules.release_lifecycle.entries import repo as entries_repo
from app.modules.release_lifecycle.qa.domain import delivery_images
from app.modules.release_lifecycle.qa.domain import qa as qa_domain

ENTRY_FIELD_LABELS = {
    "base_image_id": "基础镜像",
    "target_version": "目标版本",
    "planned_features": "计划 feature",
    "excluded_tests": "去掉的测试项",
    "actual_delivery": "实际交付",
    "known_issues": "已知问题",
    "locked_version_id": "锁定的 app_info 版本",
    "status": "报名状态",
}


def _detail(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"field": key, "label": ENTRY_FIELD_LABELS.get(key, key), "old": old.get(key), "new": value}
        for key, value in new.items()
        if old.get(key) != value
    ]


def _open_status_request(conn: sqlite3.Connection, app_id: str) -> dict | None:
    rows = cicd_repo.open_modifies_on_field(conn, app_id, "status")
    if not rows:
        return None
    row = dict(rows[0])
    _, row["target_status"] = cicd_requests_domain.status_change(row)
    return row


def entry_view(
    conn: sqlite3.Connection,
    entry: dict[str, Any],
    *,
    latest_version_id: int | None = None,
) -> dict[str, Any]:
    """Entry with its locked app_info summary and effective test scope."""
    view = dict(entry)
    locked = app_info_repo.get_version(conn, entry.get("locked_version_id"))
    summary = catalog_service.version_summary(locked)
    excluded = set(entry.get("excluded_tests") or [])
    view["locked_app_info"] = summary
    view["delivery_builds"] = delivery_images.builds(locked["raw"]) if locked else []
    view["delivery_revision"] = delivery_images.revision(entry)
    view["deliverable_images"] = delivery_images.recorded(
        entry.get("deliverable_images") or [],
        entry.get("deliverable_image", ""),
        entry.get("deliverable_digest", ""),
        entry.get("deliverable_commit", ""),
    )
    view["scope_tests"] = [
        {**test, "excluded": test["path"] in excluded} for test in (summary or {}).get("tests", [])
    ]
    view["pending_scope_request"] = entries_repo.pending_scope_request(conn, entry["id"])
    if latest_version_id is None:
        latest = app_info_repo.latest_version(conn, entry["app_id"])
        latest_version_id = latest["id"] if latest else None
    view["behind_latest"] = bool(
        latest_version_id and entry.get("locked_version_id") != latest_version_id
    )
    return view


def list_entry_views(
    conn: sqlite3.Connection,
    release_id: str,
    *,
    include_withdrawn: bool = True,
) -> list[dict[str, Any]]:
    latest_ids = app_info_repo.latest_version_ids(conn)
    return [
        entry_view(conn, entry, latest_version_id=latest_ids.get(entry["app_id"]))
        for entry in entries_repo.list_for_release(
            conn, release_id, include_withdrawn=include_withdrawn
        )
    ]


def _get_entry(conn: sqlite3.Connection, entry_id: int) -> dict[str, Any]:
    entry = entries_repo.get_entry(conn, entry_id)
    if not entry:
        raise KeyError(f"Unknown entry: {entry_id}")
    return entry


def has_open_signup(conn: sqlite3.Connection, app_id: str) -> list[str]:
    """Names of unpublished cycles where *app_id* has an active signup."""
    names = []
    for entry in entries_repo.open_active_entries_for_app(conn, app_id):
        release = releases_repo.get_release_row(conn, entry["release_id"])
        names.append(release["name"] if release else entry["release_id"])
    return names


def _validate_base_image(
    conn: sqlite3.Connection, release_id: str, base_image_id: Any
) -> int | None:
    if base_image_id in (None, "", 0):
        return None
    image = releases_repo.get_base_image(conn, int(base_image_id))
    if not image or image["release_id"] != release_id:
        raise ValueError("所选基础镜像不属于该版本")
    return int(image["id"])


def _validate_excluded(summary: dict[str, Any] | None, excluded: list[str]) -> list[str]:
    paths = {test["path"] for test in (summary or {}).get("tests", [])}
    unknown = [path for path in excluded if path not in paths]
    if unknown:
        raise ValueError("未知的测试项：" + "、".join(unknown))
    return sorted(set(excluded))


def signup_batch(
    conn: sqlite3.Connection,
    release_id: str,
    app_ids: Any,
    *,
    user: str,
    role: str,
) -> list[dict[str, Any]]:
    """Sign up owned Apps together, using each latest app_info's defaults."""
    if (
        not isinstance(app_ids, list)
        or not app_ids
        or any(not isinstance(app_id, str) or not app_id.strip() for app_id in app_ids)
    ):
        raise ValueError("请选择要报名的 App")
    entries = []
    with transaction(conn):
        phases.require_can(
            crud_service.get_release(conn, release_id), "signup", "报名已截止，不能新增报名"
        )
        for app_id in dict.fromkeys(app_ids):
            app = apps_repo.get_app(conn, app_id)
            if not app:
                raise ValueError("所选 App 已不存在，请刷新列表")
            catalog_service.require_app_editor(app, user, role)
            if not catalog_service.is_owner(app, user):
                raise AuthzError("批量报名只能选择自己负责的 App")
            latest = catalog_service.version_summary(app_info_repo.latest_version(conn, app_id))
            if not latest or not latest["app_version"].strip():
                raise DomainValidationError(
                    f"{catalog_service.app_name(app)}：请先同步包含 app_version 的 app_info"
                )
            try:
                entries.append(
                    signup(
                        conn,
                        release_id,
                        app_id,
                        base_image_id=None,
                        target_version=latest["app_version"],
                        planned_features="",
                        excluded_tests=[],
                        user=user,
                        role=role,
                    )
                )
            except (ValueError, DomainValidationError) as exc:
                raise DomainValidationError(f"{catalog_service.app_name(app)}：{exc}") from exc
    return entries


def signup(
    conn: sqlite3.Connection,
    release_id: str,
    app_id: str,
    *,
    base_image_id: Any,
    target_version: str,
    planned_features: str,
    excluded_tests: list[str],
    user: str,
    role: str,
) -> dict[str, Any]:
    """Sign *app_id* up for the cycle (or re-sign a withdrawn entry)."""
    release = crud_service.get_release(conn, release_id)
    phases.require_can(release, "signup", "报名已截止，不能新增报名")
    app = catalog_service.get_app_or_raise(conn, app_id)
    catalog_service.require_app_editor(app, user, role)
    if not (target_version or "").strip():
        raise ValueError("请填写目标版本")
    latest = app_info_repo.latest_version(conn, app_id)
    if not latest:
        raise DomainValidationError("该 App 还没有 app_info，请先在 App 工作台同步 app_info")
    summary = catalog_service.version_summary(latest)
    excluded = _validate_excluded(summary, list(excluded_tests or []))
    ts = beijing_timestamp()
    with transaction(conn):
        app = catalog_service.get_app_or_raise(conn, app_id)
        if app["cicd_status"] != cycles_domain.CICD_RUNNING:
            raise DomainValidationError("该 App 的 CICD 已停止，需先申请启动 CICD 并生效后才能报名")
        stop_request = _open_status_request(conn, app_id)
        if stop_request and stop_request["target_status"] == cycles_domain.CICD_STOPPED:
            raise DomainValidationError(
                f"该 App 有未处理完的停止 CICD 申请 #{stop_request['id']}，不能报名"
            )
        fields = {
            "base_image_id": _validate_base_image(conn, release_id, base_image_id),
            "target_version": target_version.strip(),
            "planned_features": (planned_features or "").strip(),
            "excluded_tests": excluded,
            "locked_version_id": latest["id"],
        }
        existing = entries_repo.find_entry(conn, release_id, app_id)
        if existing and existing["status"] == cycles_domain.ENTRY_ACTIVE:
            raise DomainValidationError("该 App 已报名本版本")
        if existing:
            entries_repo.update_entry(
                conn,
                existing["id"],
                {
                    **fields,
                    "status": cycles_domain.ENTRY_ACTIVE,
                    "actual_delivery": "",
                    "known_issues": "",
                    "qa_status": qa_domain.QA_STATUS_DEFAULT,
                    "qa_note": "",
                    "deliverable_image": "",
                    "deliverable_digest": "",
                    "deliverable_commit": "",
                    "deliverable_images": [],
                    "result": "",
                },
                updated_at=ts,
                updated_by=user,
            )
            entry_id = existing["id"]
        else:
            entry_id = entries_repo.insert_entry(
                conn,
                {
                    "release_id": release_id,
                    "app_id": app_id,
                    **fields,
                    "created_at": ts,
                    "created_by": user,
                },
            )
        log_audit(
            conn,
            f"报名「{release['name']}」：目标版本 {fields['target_version']}",
            ts=ts,
            user=user,
            role=role,
            app_id=app_id,
            release_id=release_id,
            event="signup",
            detail=_detail({}, fields),
        )
    return entry_view(conn, _get_entry(conn, entry_id))


def update_entry(
    conn: sqlite3.Connection,
    entry_id: int,
    changes: dict[str, Any],
    *,
    user: str,
    role: str,
) -> dict[str, Any]:
    """Owner/RM edits to an entry, gated by phase."""
    entry = _get_entry(conn, entry_id)
    if entry["status"] != cycles_domain.ENTRY_ACTIVE:
        raise DomainValidationError("该报名已撤回")
    release = crud_service.get_release(conn, entry["release_id"])
    crud_service.require_open(release)
    app = catalog_service.get_app_or_raise(conn, entry["app_id"])
    catalog_service.require_app_editor(app, user, role)
    allowed = {
        "base_image_id",
        "target_version",
        "planned_features",
        "excluded_tests",
        "actual_delivery",
        "known_issues",
    }
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"不支持的字段：{', '.join(sorted(unknown))}")
    update: dict[str, Any] = {}
    plan_keys = {"base_image_id", "target_version", "planned_features"} & set(changes)
    if plan_keys:
        phases.require_can(
            release, "edit_entry_plan", "报名已截止，基础镜像、目标版本和计划 feature 不能再修改"
        )
        if "base_image_id" in changes:
            update["base_image_id"] = _validate_base_image(
                conn, release["id"], changes["base_image_id"]
            )
        if "target_version" in changes:
            if not str(changes["target_version"] or "").strip():
                raise ValueError("请填写目标版本")
            update["target_version"] = str(changes["target_version"]).strip()
        if "planned_features" in changes:
            update["planned_features"] = str(changes["planned_features"] or "").strip()
    if "excluded_tests" in changes:
        summary = catalog_service.version_summary(
            app_info_repo.get_version(conn, entry["locked_version_id"])
        )
        new_excluded = set(_validate_excluded(summary, list(changes["excluded_tests"] or [])))
        old_excluded = set(entry["excluded_tests"])
        if new_excluded - old_excluded:
            phases.require_can(release, "exclude_tests", "当前阶段不能修改测试范围")
        if old_excluded - new_excluded:
            phases.require_can(
                release,
                "include_tests",
                "报名已截止，测试范围只能删减，不能恢复已去掉的测试项",
            )
        update["excluded_tests"] = sorted(new_excluded)
    for key in ("actual_delivery", "known_issues"):
        if key in changes:
            phases.require_can(release, "edit_deliverable", "当前阶段不能修改交付内容")
            update[key] = str(changes[key] or "").strip()
    if not update:
        return entry_view(conn, entry)
    ts = beijing_timestamp()
    with transaction(conn):
        entries_repo.update_entry(conn, entry_id, update, updated_at=ts, updated_by=user)
        log_audit(
            conn,
            "修改报名：" + "、".join(sorted(update)),
            ts=ts,
            user=user,
            role=role,
            app_id=entry["app_id"],
            release_id=entry["release_id"],
            event="update_entry",
            detail=_detail(entry, update),
        )
    return entry_view(conn, _get_entry(conn, entry_id))


def withdraw(
    conn: sqlite3.Connection,
    entry_id: int,
    *,
    user: str,
    role: str,
) -> dict[str, Any]:
    with transaction(conn, immediate=True):
        return _withdraw(conn, entry_id, user=user, role=role)


def _withdraw(conn: sqlite3.Connection, entry_id: int, *, user: str, role: str) -> dict[str, Any]:
    entry = _get_entry(conn, entry_id)
    if entry["status"] != cycles_domain.ENTRY_ACTIVE:
        raise DomainValidationError("该报名已撤回")
    release = crud_service.get_release(conn, entry["release_id"])
    phases.require_can(release, "withdraw", "版本已发布，不能撤回报名")
    app = catalog_service.get_app_or_raise(conn, entry["app_id"])
    catalog_service.require_app_editor(app, user, role)
    ts = beijing_timestamp()
    with transaction(conn):
        entries_repo.update_entry(
            conn,
            entry_id,
            {"status": cycles_domain.ENTRY_WITHDRAWN},
            updated_at=ts,
            updated_by=user,
        )
        pending = entries_repo.pending_scope_request(conn, entry_id)
        if pending:
            entries_repo.close_scope_request(
                conn,
                pending["id"],
                status=cycles_domain.SCOPE_CLOSED,
                decided_by=user,
                decided_at=ts,
                note="报名已撤回",
            )
        log_audit(
            conn,
            f"撤回「{release['name']}」的报名",
            ts=ts,
            user=user,
            role=role,
            app_id=entry["app_id"],
            release_id=entry["release_id"],
            event="withdraw",
        )
    return entry_view(conn, _get_entry(conn, entry_id))


def _scope_request_message(
    conn: sqlite3.Connection, entry: dict[str, Any], additions: list[str]
) -> str:
    app = apps_repo.get_app(conn, entry["app_id"]) or {"id": entry["app_id"]}
    release = releases_repo.get_release_row(conn, entry["release_id"]) or {
        "name": entry["release_id"]
    }
    base = runtime_config.section("site").get("PUBLIC_BASE_URL", "").rstrip("/")
    link = f"\n处理入口：{base}/qa?release_id={entry['release_id']}" if base else ""
    return (
        f"【测试范围扩大申请】{catalog_service.app_name(app)}（{release['name']}）"
        f"在报名截止后更新了 app_info，扩大了测试范围：\n- " + "\n- ".join(additions) + link
    )


def on_app_info_version(conn: sqlite3.Connection, app_id: str, version_id: int) -> None:
    """React to a new app_info version of *app_id* (inside the caller's transaction)."""
    new_parsed = catalog_service.parse_version(app_info_repo.get_version(conn, version_id)) or {}
    ts = beijing_timestamp()
    notices: list[str] = []
    for entry in entries_repo.open_active_entries_for_app(conn, app_id):
        release = crud_service.get_release(conn, entry["release_id"])
        locked = app_info_repo.get_version(conn, entry["locked_version_id"])
        decision, additions = cycles_domain.follow_decision(
            before_signup_deadline=release["phase"] == phases.SIGNUP,
            locked_parsed=catalog_service.parse_version(locked),
            new_parsed=new_parsed,
            excluded=entry["excluded_tests"],
        )
        pending = entries_repo.pending_scope_request(conn, entry["id"])
        if decision == "follow":
            new_paths = {test["path"] for test in new_parsed.get("tests", [])}
            entries_repo.update_entry(
                conn,
                entry["id"],
                {
                    "locked_version_id": version_id,
                    "excluded_tests": [p for p in entry["excluded_tests"] if p in new_paths],
                },
                updated_at=ts,
                updated_by="system",
            )
            if pending:
                entries_repo.close_scope_request(
                    conn,
                    pending["id"],
                    status=cycles_domain.SCOPE_CLOSED,
                    decided_by="system",
                    decided_at=ts,
                    note="新的 app_info 不再扩大测试范围，申请自动关闭",
                )
            log_audit(
                conn,
                "报名条目跟随新的 app_info",
                ts=ts,
                app_id=app_id,
                release_id=entry["release_id"],
                event="entry_follow_app_info",
                detail={"from_version": entry["locked_version_id"], "to_version": version_id},
            )
            continue
        if pending and pending["additions"] == additions:
            entries_repo.close_scope_request(
                conn,
                pending["id"],
                status=cycles_domain.SCOPE_SUPERSEDED,
                decided_by="system",
                decided_at=ts,
                note=f"被 app_info 版本 {version_id} 取代",
            )
            entries_repo.insert_scope_request(
                conn,
                entry_id=entry["id"],
                base_version_id=entry["locked_version_id"],
                target_version_id=version_id,
                additions=additions,
                created_at=ts,
            )
            continue
        rejected = entries_repo.last_rejected_request(conn, entry["id"], entry["locked_version_id"])
        if rejected and rejected["additions"] == additions:
            if pending:
                entries_repo.close_scope_request(
                    conn,
                    pending["id"],
                    status=cycles_domain.SCOPE_SUPERSEDED,
                    decided_by="system",
                    decided_at=ts,
                    note=f"被 app_info 版本 {version_id} 取代",
                )
            continue
        if pending:
            entries_repo.close_scope_request(
                conn,
                pending["id"],
                status=cycles_domain.SCOPE_SUPERSEDED,
                decided_by="system",
                decided_at=ts,
                note=f"被 app_info 版本 {version_id} 取代",
            )
        entries_repo.insert_scope_request(
            conn,
            entry_id=entry["id"],
            base_version_id=entry["locked_version_id"],
            target_version_id=version_id,
            additions=additions,
            created_at=ts,
        )
        log_audit(
            conn,
            "app_info 扩大测试范围，已提交 QA 审批：" + "；".join(additions),
            ts=ts,
            app_id=app_id,
            release_id=entry["release_id"],
            event="scope_request",
        )
        notices.append(_scope_request_message(conn, entry, additions))
    if notices:
        for message in notices:
            run_after_commit(conn, lambda m=message: send_notification(conn, "scope_request", m))


def decide_scope_request(
    conn: sqlite3.Connection,
    request_id: int,
    *,
    approve: bool,
    note: str,
    user: str,
    role: str,
) -> dict[str, Any]:
    if not has_capability(role, "app.app_info.expand_qa_scope"):
        raise AuthzError("只有 QA 可以审批测试范围扩大")
    request = entries_repo.get_scope_request(conn, request_id)
    if not request:
        raise KeyError(f"Unknown scope request: {request_id}")
    if request["status"] != cycles_domain.SCOPE_PENDING:
        raise DomainValidationError("该申请已处理")
    entry = _get_entry(conn, request["entry_id"])
    release = crud_service.get_release(conn, entry["release_id"])
    phases.require_can(release, "decide_scope_request", "当前阶段不能审批测试范围扩大")
    if not approve and not (note or "").strip():
        raise ValueError("拒绝必须填写理由")
    ts = beijing_timestamp()
    status = cycles_domain.SCOPE_APPROVED if approve else cycles_domain.SCOPE_REJECTED
    with transaction(conn):
        entries_repo.close_scope_request(
            conn,
            request_id,
            status=status,
            decided_by=user,
            decided_at=ts,
            note=(note or "").strip(),
        )
        if approve:
            new_parsed = (
                catalog_service.parse_version(
                    app_info_repo.get_version(conn, request["target_version_id"])
                )
                or {}
            )
            new_paths = {test["path"] for test in new_parsed.get("tests", [])}
            entries_repo.update_entry(
                conn,
                entry["id"],
                {
                    "locked_version_id": request["target_version_id"],
                    "excluded_tests": [p for p in entry["excluded_tests"] if p in new_paths],
                },
                updated_at=ts,
                updated_by=user,
            )
        log_audit(
            conn,
            f"{'同意' if approve else '拒绝'}测试范围扩大：" + "；".join(request["additions"]),
            ts=ts,
            user=user,
            role=role,
            app_id=entry["app_id"],
            release_id=entry["release_id"],
            event="scope_decision",
            detail={"request_id": request_id, "note": note},
        )
    app = apps_repo.get_app(conn, entry["app_id"]) or {"id": entry["app_id"]}
    send_notification(
        conn,
        "scope_decision",
        f"【范围扩大审批结果】{catalog_service.app_name(app)}（{release['name']}）："
        f"QA {user} {'同意' if approve else '拒绝'}了测试范围扩大"
        + (f"，理由：{note.strip()}" if (note or "").strip() else ""),
    )
    return entries_repo.get_scope_request(conn, request_id) or {}


def list_scope_requests(conn: sqlite3.Connection, release_id: str) -> list[dict[str, Any]]:
    rows = entries_repo.list_scope_requests(conn, release_id)
    names = {app["id"]: catalog_service.app_name(app) for app in apps_repo.list_apps(conn)}
    for row in rows:
        row["app_name"] = names.get(row["app_id"], row["app_id"])
    return rows
