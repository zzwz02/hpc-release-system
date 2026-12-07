"""SPD delivery workflow for dispatched CICD requests."""

from __future__ import annotations

import sqlite3

from app.core.api.errors import DomainValidationError
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.modules.release_lifecycle.cicd import task_service
from app.modules.release_lifecycle.cicd.repo import cicd_repo


def list_deliveries(
    conn: sqlite3.Connection,
    *,
    status_filter: str | None = None,
    role: str = "SPD",
    submitter: str | None = None,
) -> list[dict]:
    items = cicd_repo.list_deliveries(conn, status_filter=status_filter, submitter=submitter)
    task_service.attach_task_info(conn, items)
    return [task_service.strip_request(r) for r in items]


def deliver_request(
    conn: sqlite3.Connection, req_id: int, *, deliverer: str, deliverer_role: str
) -> dict:
    if deliverer_role not in task_service.CICD_DELIVER_ROLES:
        raise PermissionError("只有 SPD、RM 可以标记已交付")
    req = task_service.get_request_or_raise(conn, req_id)
    if req.get("delivery_status") not in ("pending", "returned"):
        raise DomainValidationError(
            f"该申请的交付状态为 '{req.get('delivery_status')}'，无法标记已交付"
        )
    ts = beijing_timestamp()
    with transaction(conn):
        task_service.apply_request(conn, req, user=deliverer, role=deliverer_role, ts=ts)
        cicd_repo.update_request(
            conn,
            req_id,
            delivery_status="delivered",
            delivered_by=deliverer,
            delivered_at=ts,
        )
    return task_service.request_out(conn, req_id)


def return_delivery(
    conn: sqlite3.Connection,
    req_id: int,
    *,
    returner: str,
    returner_role: str,
    reason: str,
) -> dict:
    if returner_role not in task_service.CICD_RETURN_ROLES:
        raise PermissionError("只有 SPD 可以退回交付申请")
    if not (reason or "").strip():
        raise ValueError("退回必须填写原因")
    req = task_service.get_request_or_raise(conn, req_id)
    if req.get("delivery_status") != "pending":
        raise DomainValidationError(f"该申请的交付状态为 '{req.get('delivery_status')}'，无法退回")
    with transaction(conn):
        cicd_repo.update_request(
            conn,
            req_id,
            delivery_status="returned",
            returned_reason=reason.strip(),
            returned_at=beijing_timestamp(),
        )
    return task_service.request_out(conn, req_id)


def reject_returned_request(
    conn: sqlite3.Connection,
    req_id: int,
    *,
    reviewer: str,
    reviewer_role: str,
    review_note: str,
) -> dict:
    if reviewer_role not in task_service.CICD_APPROVER_ROLES:
        raise PermissionError("只有 RM 可以拒绝已退回的交付申请")
    if not (review_note or "").strip():
        raise ValueError("拒绝必须填写理由")
    req = task_service.get_request_or_raise(conn, req_id)
    if req.get("status") != "approved" or req.get("delivery_status") != "returned":
        raise DomainValidationError("只有已退回的待交付申请可以拒绝")
    with transaction(conn):
        cicd_repo.update_request(
            conn,
            req_id,
            status="rejected",
            reviewer=reviewer,
            reviewed_at=beijing_timestamp(),
            review_note=review_note.strip(),
            delivery_status="",
        )
    return task_service.request_out(conn, req_id)


def re_dispatch_request(
    conn: sqlite3.Connection, req_id: int, *, actor: str, actor_role: str
) -> dict:
    if actor_role not in task_service.CICD_APPROVER_ROLES:
        raise PermissionError("只有 RM 可以重新下发")
    req = task_service.get_request_or_raise(conn, req_id)
    if req.get("delivery_status") != "returned":
        raise DomainValidationError(
            f"该申请的交付状态为 '{req.get('delivery_status')}'，只有 returned 状态可以重新下发"
        )
    with transaction(conn):
        cicd_repo.update_request(conn, req_id, delivery_status="pending")
    return task_service.request_out(conn, req_id)


def apply_returned_request(
    conn: sqlite3.Connection, req_id: int, *, actor: str, actor_role: str
) -> dict:
    if actor_role not in task_service.CICD_APPROVER_ROLES:
        raise PermissionError("只有 RM 可以直接生效")
    req = task_service.get_request_or_raise(conn, req_id)
    if req.get("delivery_status") not in ("pending", "returned"):
        raise DomainValidationError(
            f"该申请的交付状态为 '{req.get('delivery_status')}'，无法直接生效"
        )
    ts = beijing_timestamp()
    with transaction(conn):
        task_service.apply_request(conn, req, user=actor, role=actor_role, ts=ts)
        cicd_repo.update_request(
            conn,
            req_id,
            delivery_status="delivered",
            delivered_by=actor,
            delivered_at=ts,
            approval_mode="immediate",
        )
    return task_service.request_out(conn, req_id)
