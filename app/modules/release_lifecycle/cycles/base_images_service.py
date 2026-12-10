"""Cycle base images service."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.api.errors import DomainValidationError
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.modules.platform.public import log_audit
from app.modules.release_lifecycle.apps.domain.container_image import parse_base_image_reference
from app.modules.release_lifecycle.cycles import crud_service
from app.modules.release_lifecycle.cycles import repo as releases_repo


def _clean_image(image: dict[str, Any]) -> dict[str, str]:
    if "reference" in image:
        return {
            **parse_base_image_reference(image["reference"]),
            "note": str(image.get("note") or "").strip(),
        }
    clean = {key: str(image.get(key) or "").strip() for key in ("name", "image", "digest", "note")}
    if not clean["name"]:
        raise ValueError("基础镜像名称不能为空")
    return clean


def save_base_image(
    conn: sqlite3.Connection,
    release_id: str,
    image: dict[str, Any],
    *,
    user: str,
    role: str,
) -> list[dict[str, Any]]:
    """Add (no ``id``) or update a base image; allowed until publication."""
    crud_service.require_rm(role)
    clean = _clean_image(image)
    ts = beijing_timestamp()
    with transaction(conn):
        crud_service.require_open(crud_service.get_release(conn, release_id))
        if image.get("id"):
            current = releases_repo.get_base_image(conn, int(image["id"]))
            if not current or current["release_id"] != release_id:
                raise KeyError(f"Unknown base image: {image['id']}")
            releases_repo.update_base_image(conn, int(image["id"]), clean)
            message = f"修改基础镜像「{clean['name']}」"
        else:
            releases_repo.insert_base_image(conn, release_id, clean)
            message = f"新增基础镜像「{clean['name']}」"
        log_audit(
            conn,
            message,
            ts=ts,
            user=user,
            role=role,
            release_id=release_id,
            event="base_image",
            detail=clean,
        )
    return releases_repo.list_base_images(conn, release_id)


def delete_base_image(
    conn: sqlite3.Connection,
    release_id: str,
    image_id: int,
    *,
    user: str,
    role: str,
) -> list[dict[str, Any]]:
    crud_service.require_rm(role)
    release = crud_service.get_release(conn, release_id)
    crud_service.require_open(release)
    current = releases_repo.get_base_image(conn, image_id)
    if not current or current["release_id"] != release_id:
        raise KeyError(f"Unknown base image: {image_id}")
    used = releases_repo.count_active_entries_for_base_image(conn, image_id)
    if used:
        raise DomainValidationError(f"有 {used} 个报名选择了该基础镜像，不能删除")
    with transaction(conn):
        releases_repo.delete_base_image(conn, image_id)
        log_audit(
            conn,
            f"删除基础镜像「{current['name']}」",
            ts=beijing_timestamp(),
            user=user,
            role=role,
            release_id=release_id,
            event="base_image",
        )
    return releases_repo.list_base_images(conn, release_id)
