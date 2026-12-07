"""Monthly cycle CRUD and phase read helpers."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.api.errors import AuthzError, DomainValidationError
from app.core.db.sqlite import new_id, transaction
from app.core.timeutil import beijing_timestamp
from app.modules.platform.public import has_capability, log_audit
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles.domain import cycles as cycles_domain
from app.modules.release_lifecycle.cycles.domain import phases


def with_phase(release: dict[str, Any]) -> dict[str, Any]:
    release["phase"] = phases.current_phase(release)
    return release


def get_release(conn: sqlite3.Connection, release_id: str) -> dict[str, Any]:
    release = releases_repo.get_release_row(conn, release_id)
    if not release:
        raise KeyError(f"Unknown release: {release_id}")
    return with_phase(release)


def list_releases(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """All cycles, oldest first, each with phase and entry counts."""
    counts = releases_repo.list_entry_stats(conn)
    result = []
    for release in releases_repo.list_release_rows(conn):
        stats = counts.get(release["id"], {})
        release["entry_count"] = int(stats.get("entry_count") or 0)
        release["released_count"] = int(stats.get("released_count") or 0)
        result.append(with_phase(release))
    return result


def release_detail(conn: sqlite3.Connection, release_id: str) -> dict[str, Any]:
    release = get_release(conn, release_id)
    release["environment"] = releases_repo.list_environment(conn, release_id)
    release["base_images"] = releases_repo.list_base_images(conn, release_id)
    return release


def require_rm(role: str) -> None:
    if not has_capability(role, "release.manage"):
        raise AuthzError("RM role required")


def require_open(release: dict[str, Any]) -> None:
    if release.get("released_locked"):
        raise DomainValidationError(f"版本「{release['name']}」已发布，只读")


def create_cycle(
    conn: sqlite3.Connection,
    *,
    name: str,
    signup_deadline: str,
    qa_deadline: str,
    release_date: str,
    user: str,
    role: str,
) -> dict[str, Any]:
    """Create an empty cycle, copying the previous cycle's environment rows."""
    require_rm(role)
    name = (name or "").strip()
    if not name:
        raise ValueError("版本名不能为空")
    if releases_repo.name_exists(conn, name):
        raise ValueError(f"版本名「{name}」已存在")
    dates = cycles_domain.normalize_cycle_dates(signup_deadline, qa_deadline, release_date)
    previous = releases_repo.list_release_rows(conn)
    ts = beijing_timestamp()
    release_id = new_id("rel")
    with transaction(conn):
        releases_repo.insert_release(
            conn,
            {"id": release_id, "name": name, **dates, "created_at": ts, "created_by": user},
        )
        if previous:
            rows = releases_repo.list_environment(conn, previous[-1]["id"])
            releases_repo.replace_environment(conn, release_id, rows)
        log_audit(
            conn,
            f"新建版本「{name}」：报名截止 {dates['signup_deadline']}，"
            f"QA 截止 {dates['qa_deadline']}，发布日 {dates['release_date']}",
            ts=ts,
            user=user,
            role=role,
            release_id=release_id,
            event="create_release",
        )
    return {"release_id": release_id}


def update_cycle(
    conn: sqlite3.Connection,
    release_id: str,
    *,
    name: str,
    signup_deadline: str,
    qa_deadline: str,
    release_date: str,
    user: str,
    role: str,
) -> dict[str, Any]:
    require_rm(role)
    release = get_release(conn, release_id)
    require_open(release)
    name = (name or "").strip()
    if not name:
        raise ValueError("版本名不能为空")
    if releases_repo.name_exists(conn, name, exclude_id=release_id):
        raise ValueError(f"版本名「{name}」已存在")
    dates = cycles_domain.normalize_cycle_dates(signup_deadline, qa_deadline, release_date)
    with transaction(conn):
        releases_repo.update_settings(conn, release_id, name=name, **dates)
        log_audit(
            conn,
            f"修改版本设置：{release['name']} -> {name}，报名截止 {dates['signup_deadline']}，"
            f"QA 截止 {dates['qa_deadline']}，发布日 {dates['release_date']}",
            ts=beijing_timestamp(),
            user=user,
            role=role,
            release_id=release_id,
            event="update_release_settings",
        )
    return release_detail(conn, release_id)
