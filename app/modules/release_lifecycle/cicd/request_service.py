"""CICD request submission, review, cancellation, and JIRA dispatch."""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
from typing import Any

from app.core.api.errors import DomainValidationError
from app.core.db.sqlite import transaction
from app.core.identity import repo_to_git_identity, same_identity, validate_repo_path_input
from app.core.timeutil import beijing_now, beijing_timestamp
from app.integrations import jira as jira_integration
from app.modules.release_lifecycle.apps import catalog_service
from app.modules.release_lifecycle.apps.domain.app_profile import normalize_doc_target
from app.modules.release_lifecycle.apps.repo import apps_repo
from app.modules.release_lifecycle.cicd import task_service
from app.modules.release_lifecycle.cicd.domain import cicd_config as cicd_config_domain
from app.modules.release_lifecycle.cicd.domain import cicd_requests as cicd_requests_domain
from app.modules.release_lifecycle.cicd.repo import cicd_repo
from app.modules.release_lifecycle.cycles.domain.cycles import CICD_RUNNING, CICD_STOPPED

logger = logging.getLogger(__name__)

_MUTABLE_FIELDS = frozenset(
    {
        "repo_type",
        "repo_name",
        "branch",
        "community_artifact",
        "build_image",
        "test_timeout",
        "notes",
        "status",
    }
)


def _open_create_for_identity(conn: sqlite3.Connection, repo_name: str, branch: str) -> dict | None:
    for row in cicd_repo.list_open_create_requests(conn):
        payload = cicd_requests_domain.payload_object(row)
        if same_identity(
            str(payload.get("repo_name") or ""),
            str(payload.get("branch") or ""),
            repo_name,
            branch,
        ):
            return row
    return None


def _replaceable_pending_modifies(conn: sqlite3.Connection, app_id: str) -> list[dict]:
    return [
        row
        for row in cicd_repo.list_pending_modifies(conn, app_id)
        if cicd_requests_domain.is_replaceable(row)
        and not cicd_requests_domain.has_status_change(row)
    ]


def _validate_modify_repo_input(conn: sqlite3.Connection, app_id: str, payload: dict) -> None:
    if "repo_name" not in payload and "repo_type" not in payload:
        return
    app = apps_repo.get_app(conn, app_id) or {}
    type_change = payload.get("repo_type")
    name_change = payload.get("repo_name")
    next_type = cicd_config_domain.normalize_repo_type(
        type_change.get("new") if isinstance(type_change, dict) else app.get("cicd_repo_type")
    )
    next_name = str(
        name_change.get("new") if isinstance(name_change, dict) else app.get("git_url") or ""
    ).strip()
    if not next_name:
        raise ValueError("repo_name 不能为空，请检查 repo_name / branch")
    validate_repo_path_input(next_type, next_name)


def list_requests(
    conn: sqlite3.Connection,
    *,
    username: str | None = None,
    role: str = "Owner",
    task_id: str | None = None,
    status_filter: str | None = None,
    since_days: int | None = None,
    exclude_cancelled: bool = False,
) -> list[dict]:
    since_cutoff: str | None = None
    if since_days:
        since_cutoff = (beijing_now() - dt.timedelta(days=since_days)).strftime("%Y-%m-%d %H:%M:%S")
    items = cicd_repo.list_requests(
        conn,
        username=username,
        role=role,
        task_id=task_id,
        status_filter=status_filter,
        since_cutoff=since_cutoff,
        exclude_cancelled=exclude_cancelled,
        approver_roles=task_service.CICD_APPROVER_ROLES,
    )
    task_service.attach_task_info(conn, items)
    return [task_service.strip_request(r) for r in items]


def ensure_can_open_modify_request(
    conn: sqlite3.Connection, app_id: str, *, status_request: bool
) -> None:
    """Reject a new modify request while another workflow on the App is open."""
    jira_req = cicd_repo.get_open_jira_modify(conn, app_id)
    if jira_req:
        raise DomainValidationError(
            f"已有 Jira 申请 #{jira_req['id']} / {jira_req['jira_id']} 正在交付，"
            "不能提交新的 CICD 修改。请先让 SPD 退回需求，再由 RM 在待交付页拒绝旧申请。"
        )
    status_req = task_service.open_status_request(conn, app_id)
    if status_req:
        kind = "启动/停止" if status_request else "运行/停止状态"
        raise DomainValidationError(
            f"该 App 已有{kind}申请 #{status_req['id']} 未完成，不能提交新的 CICD 修改；"
            "请先等待该申请处理完成"
        )


def submit_request(
    conn: sqlite3.Connection,
    *,
    task_id: str | None,
    request_type: str,
    payload: dict,
    submitter: str,
    submitter_role: str,
    submitter_display: str = "",
    source: str = "cicd_workbench",
    replace_open: bool = False,
) -> dict:
    """Submit a CICD modify request (config change or start/stop)."""
    if submitter_role not in task_service.CICD_CREATE_ROLES:
        raise PermissionError("只有 Owner、RM 可以提交 CICD 任务申请")
    if request_type != "modify":
        raise DomainValidationError("新建 App 请使用「新增 App」申请")
    if source != "app_workbench":
        raise DomainValidationError("CICD 配置修改请从 App 工作台的 CICD tab 提交")
    task_service.validate_payload_fields(payload)
    app = apps_repo.get_app(conn, task_id) if task_id else None
    if not app:
        raise DomainValidationError("CICD 修改申请必须关联有效 App")
    app_id = app["id"]
    catalog_service.require_app_editor(app, submitter, submitter_role)
    unsupported = set(payload) - _MUTABLE_FIELDS
    if unsupported:
        raise DomainValidationError(
            f"App 工作台 CICD tab 只能修改 CICD 配置字段；不支持：{'、'.join(sorted(unsupported))}"
        )
    if not payload:
        raise DomainValidationError("CICD 配置没有任何字段发生变化")
    is_status = "status" in payload
    if is_status:
        if set(payload) != {"status"}:
            raise DomainValidationError("启动/停止 CICD 需单独提交，不能与配置修改一起提交")
        change = payload["status"]
        target = str((change or {}).get("new") or "").strip() if isinstance(change, dict) else ""
        if target not in task_service.CICD_STATUSES:
            raise ValueError("CICD 状态只能是 running 或 stopped")
        if target == app["cicd_status"]:
            raise DomainValidationError(f"该 App 的 CICD 已是 {target}")
        payload = {"status": {"old": app["cicd_status"], "new": target}}
    _validate_modify_repo_input(conn, app_id, payload)
    ts = beijing_timestamp()
    with transaction(conn):
        ensure_can_open_modify_request(conn, app_id, status_request=is_status)
        if is_status and payload["status"]["new"] == CICD_STOPPED:
            signed_up = task_service.open_signup_names(conn, app_id)
            if signed_up:
                raise DomainValidationError(
                    f"该 App 已报名未发布的版本（{'、'.join(signed_up)}），要停止 CICD 请先撤回报名"
                )
        replaceable = [] if is_status else _replaceable_pending_modifies(conn, app_id)
        if replaceable and not replace_open:
            ids = "、".join(f"#{row['id']}" for row in replaceable)
            raise DomainValidationError(
                f"该 app 已有待审批 CICD 修改申请 {ids}；"
                "继续提交将取消旧申请并只保留当前改动，请确认后重试"
            )
        req_id = cicd_repo.insert_request(
            conn,
            task_id=app_id,
            app_id=app_id,
            request_type="modify",
            payload=payload,
            submitter=submitter,
            submitter_display=submitter_display,
            submitted_at=ts,
        )
        cancelled = []
        for old in replaceable:
            cancelled.append(int(old["id"]))
            cicd_repo.update_request(
                conn,
                old["id"],
                status="cancelled",
                reviewer=submitter,
                reviewed_at=ts,
                review_note=f"被新的 CICD 修改申请 #{req_id} 替代",
            )
    result = task_service.request_out(conn, req_id)
    if cancelled:
        result["cancelled_request_ids"] = cancelled
    return result


def submit_new_app(
    conn: sqlite3.Connection,
    *,
    official_name: str,
    repo_type: str,
    repo_name: str,
    branch: str,
    doc_target: str,
    app_type: str,
    config: dict,
    submitter: str,
    submitter_role: str,
    submitter_display: str = "",
) -> dict:
    """Submit a create request.  The App itself appears when it takes effect."""
    if submitter_role not in task_service.CICD_CREATE_ROLES:
        raise PermissionError("只有 Owner、RM 可以申请新增 App")
    official_name = (official_name or "").strip()
    if not official_name:
        raise ValueError("必须提供 app 名称（official_name）")
    repo_type = cicd_config_domain.normalize_repo_type(repo_type)
    repo_name = (repo_name or "").strip().lstrip("/")
    branch = (branch or "").strip()
    if not branch:
        raise ValueError("branch 不能为空，请检查 repo_name / branch")
    validate_repo_path_input(repo_type, repo_name)
    git_url, git_branch = repo_to_git_identity(
        repo_type, repo_name, branch, refresh_manifest=repo_name.endswith(".xml")
    )
    if not git_url or not git_branch:
        raise ValueError(
            "无法解析 repo 身份（repo_name 为空或 .xml manifest 解析失败），"
            "请检查 repo_name / branch"
        )
    community = cicd_config_domain.normalize_community_artifacts(
        config.get("cicd_community_artifact") or config.get("community_artifact")
    )
    payload = {
        "app_name": official_name,
        "repo_type": repo_type,
        "repo_name": repo_name,
        "branch": branch,
        "doc_target": normalize_doc_target(doc_target),
        "app_type": (app_type or "").strip(),
        "app_version": str(config.get("app_version") or ""),
        "build_product": config.get("build_product") or [],
        "community_artifact": community,
        "build_image": str(
            config.get("cicd_build_image") or config.get("build_image") or ""
        ).strip(),
        "test_timeout": cicd_config_domain.normalize_test_timeout(
            config.get("cicd_test_timeout") or config.get("test_timeout")
        ),
        "owner_username": submitter,
        "status": CICD_RUNNING,
        "notes": str(config.get("cicd_notes") or config.get("notes") or "").strip(),
    }
    ts = beijing_timestamp()
    with transaction(conn):
        for url, br in ((repo_name, branch), (git_url, git_branch)):
            existing = task_service.find_app_by_identity(conn, url, br)
            if existing:
                raise DomainValidationError(
                    f"该 Gerrit URL + branch 已存在 app（{existing['id']}），"
                    "请直接修改已有 app，不能重复创建"
                )
        open_create = _open_create_for_identity(conn, repo_name, branch)
        if open_create:
            raise DomainValidationError(
                f"该 Gerrit URL + branch 已有未完成的新增 App 申请 #{open_create['id']}"
            )
        req_id = cicd_repo.insert_request(
            conn,
            task_id=None,
            app_id=None,
            request_type="create",
            payload=payload,
            submitter=submitter,
            submitter_display=submitter_display,
            submitted_at=ts,
        )
    return {
        "ok": True,
        "git_url": git_url,
        "git_branch": git_branch,
        "request": task_service.request_out(conn, req_id),
    }


def _payload_context_value(payload: dict, key: str) -> str:
    value = payload.get(key)
    if isinstance(value, dict):
        value = value.get("old") or value.get("new") or ""
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value or "").strip()


def _jira_task_context(
    conn: sqlite3.Connection,
    *,
    request_type: str,
    task_id: str | None,
    app_id: str | None,
    payload: dict,
) -> dict[str, str]:
    context = {
        key: _payload_context_value(payload, key)
        for key in ("app_name", "app_version", "repo_type", "repo_name", "branch")
    }
    app_ref = app_id or task_id or str(payload.get("app_id") or "").strip()
    if app_ref:
        task = next(
            (
                item
                for item in task_service.list_tasks(conn)
                if item.get("id") == app_ref or item.get("app_id") == app_ref
            ),
            None,
        )
        if task:
            task_context = {
                "app_name": str(task.get("app_name") or ""),
                "app_version": str(task.get("app_version") or ""),
                "repo_type": str(task.get("repo_type") or ""),
                "repo_name": str(task.get("repo_name") or ""),
                "branch": str(task.get("branch") or ""),
            }
            if request_type == "create":
                context = {**task_context, **{k: v for k, v in context.items() if v}}
            else:
                context = {**context, **{k: v for k, v in task_context.items() if v}}
    return {key: value for key, value in context.items() if value}


def _maybe_create_dispatch_jira(
    conn: sqlite3.Connection,
    *,
    request_id: int,
    review_note: str,
) -> tuple[str, str]:
    task_service.register_jira_db_lookup()
    try:
        jcfg = jira_integration.load_config()
        if not jcfg:
            return (
                "",
                "未配置 JIRA：release_system.conf 的 [jira] 需要 BASE_URL 和 TOKEN",
            )
        row = cicd_repo.get_request(conn, request_id)
        if not row:
            return "", ""
        payload_dict = row["payload"]
        task_context = _jira_task_context(
            conn,
            request_type=row["request_type"],
            task_id=row["task_id"],
            app_id=row["app_id"],
            payload=payload_dict,
        )
        app_name = str(
            payload_dict.get("app_name")
            or task_context.get("app_name")
            or (
                ((apps_repo.get_app(conn, row["task_id"]) or {}).get("official_name") or "")
                if row["task_id"]
                else ""
            )
        ).strip()
        append_create = (
            apps_repo.has_official_name(conn, app_name)
            if row["request_type"] == "create" and app_name
            else False
        )
        title = jira_integration.compute_title(
            request_type=row["request_type"],
            payload=payload_dict,
            task_id=row["task_id"],
            task_context=task_context,
            append_create=append_create,
            lookup_app_name=lambda tid: (
                (apps_repo.get_app(conn, tid) or {}).get("official_name") or ""
            ),
        )
        desc = jira_integration.build_description(
            request_id=request_id,
            request_type=row["request_type"],
            payload=payload_dict,
            task_id=row["task_id"],
            submitter=row["submitter"],
            title=title,
            review_note=review_note,
            task_context=task_context,
            field_labels=cicd_config_domain.CICD_PAYLOAD_CONFIG_LABELS,
        )
        return jira_integration.create_issue(title, desc, jira_config=jcfg), ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("Jira auto-create failed: %s", exc)
        return "", str(exc) or exc.__class__.__name__


def approve_and_dispatch(
    conn: sqlite3.Connection,
    req_id: int,
    *,
    reviewer: str,
    reviewer_role: str,
    review_note: str = "",
    approval_mode: str = "immediate",
    jira_id: str = "",
    jira_auto_created: int = 0,
) -> dict:
    """HTTP approval orchestration including optional JIRA auto-creation."""
    jira_error = ""
    if jira_auto_created and approval_mode == "dispatch_spd" and not jira_id:
        jira_id, jira_error = _maybe_create_dispatch_jira(
            conn, request_id=req_id, review_note=review_note
        )
    req = approve_request(
        conn,
        req_id,
        reviewer=reviewer,
        reviewer_role=reviewer_role,
        review_note=review_note,
        approval_mode=approval_mode,
        jira_id=jira_id,
        jira_auto_created=jira_auto_created,
    )
    response: dict[str, Any] = {"ok": True, "request": req}
    if jira_error:
        response["jira_error"] = jira_error
    return response


def approve_request(
    conn: sqlite3.Connection,
    req_id: int,
    *,
    reviewer: str,
    reviewer_role: str,
    review_note: str = "",
    approval_mode: str = "immediate",
    jira_id: str = "",
    jira_auto_created: int = 0,
) -> dict:
    """Approve: apply now (``immediate``) or after SPD delivery (``dispatch_spd``)."""
    if reviewer_role not in task_service.CICD_APPROVER_ROLES:
        raise PermissionError("只有 RM 可以审批 CICD 任务申请")
    req = task_service.get_request_or_raise(conn, req_id)
    if req["status"] != "pending":
        raise DomainValidationError(f"申请状态为 {req['status']}，无法审批")
    is_self = 1 if reviewer == req["submitter"] else 0
    ts = beijing_timestamp()
    with transaction(conn):
        if approval_mode == "dispatch_spd":
            cicd_repo.update_request(
                conn,
                req_id,
                status="approved",
                reviewer=reviewer,
                reviewed_at=ts,
                review_note=review_note,
                approval_mode="dispatch_spd",
                delivery_status="pending",
                jira_id=jira_id,
                jira_auto_created=jira_auto_created,
                is_self_approved=is_self,
            )
        else:
            cicd_repo.update_request(
                conn,
                req_id,
                status="approved",
                reviewer=reviewer,
                reviewed_at=ts,
                review_note=review_note,
                approval_mode="immediate",
                is_self_approved=is_self,
            )
            task_service.apply_request(conn, req, user=reviewer, role=reviewer_role, ts=ts)
    return task_service.request_out(conn, req_id)


def reject_request(
    conn: sqlite3.Connection,
    req_id: int,
    *,
    reviewer: str,
    reviewer_role: str,
    review_note: str,
) -> dict:
    if reviewer_role not in task_service.CICD_APPROVER_ROLES:
        raise PermissionError("只有 RM 可以拒绝 CICD 任务申请")
    if not (review_note or "").strip():
        raise ValueError("拒绝必须填写理由")
    req = task_service.get_request_or_raise(conn, req_id)
    if req["status"] != "pending":
        raise DomainValidationError(f"申请状态为 {req['status']}，无法拒绝")
    with transaction(conn):
        cicd_repo.update_request(
            conn,
            req_id,
            status="rejected",
            reviewer=reviewer,
            reviewed_at=beijing_timestamp(),
            review_note=review_note.strip(),
        )
    return task_service.request_out(conn, req_id)


def cancel_request(conn: sqlite3.Connection, req_id: int, *, username: str, role: str) -> dict:
    req = task_service.get_request_or_raise(conn, req_id)
    if req["status"] != "pending":
        raise DomainValidationError(f"申请状态为 {req['status']}，只有 pending 状态可以取消")
    if req["submitter"] != username and role not in task_service.CICD_APPROVER_ROLES:
        raise PermissionError("只有提交人或 RM 可以取消申请")
    with transaction(conn):
        cicd_repo.update_request(
            conn,
            req_id,
            status="cancelled",
            reviewed_at=beijing_timestamp(),
        )
    return task_service.request_out(conn, req_id)
