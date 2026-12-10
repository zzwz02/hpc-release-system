"""App catalog: identity, CICD status, optional profile, app_info, dependencies."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections.abc import Callable
from typing import Any

from app.core.api.errors import ApiError, AuthzError, DomainValidationError, NotFoundError
from app.core.db.sqlite import transaction
from app.core.identity import repo_to_git_identity
from app.core.timeutil import beijing_timestamp
from app.modules.platform.public import has_capability, log_audit
from app.modules.release_lifecycle.apps import publication_service
from app.modules.release_lifecycle.apps.domain import app_info as app_info_domain
from app.modules.release_lifecycle.apps.domain import publication_manifest
from app.modules.release_lifecycle.apps.domain.app_profile import (
    APP_META_LABELS,
    display_name,
    normalize_app_description,
    normalize_doc_target,
)
from app.modules.release_lifecycle.apps.domain.audit_diff import field_diff
from app.modules.release_lifecycle.apps.repo import (
    app_info_repo,
    apps_repo,
    official_repo,
)
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles.domain import phases
from app.modules.release_lifecycle.cycles.domain.cycles import CICD_RUNNING, CICD_STOPPED
from app.modules.release_lifecycle.entries import repo as entries_repo
from app.modules.release_lifecycle.qa.domain import delivery_images

PROFILE_TEXT_FIELDS = (
    "official_name",
    "type",
    "official_url",
    "description",
    "doc_target",
)
PROFILE_JSON_FIELDS = ("doc", "community", "sanity", "test_docs")


def parse_version(version: dict[str, Any] | None) -> dict[str, Any] | None:
    """Parsed app_info of a stored version (None when there is no version)."""
    if not version:
        return None
    return app_info_domain.parse_app_info(version["raw"])


def version_summary(version: dict[str, Any] | None) -> dict[str, Any] | None:
    """Compact, UI-facing description of one app_info version."""
    if not version:
        return None
    parsed = parse_version(version) or {}
    return {
        "id": version["id"],
        "commit_id": version.get("commit_id", ""),
        "fetched_at": version.get("fetched_at", ""),
        "source": version.get("source", ""),
        "app_version": parsed.get("app_version", ""),
        "x86_chips": parsed.get("x86_chips", []),
        "arm_chips": parsed.get("arm_chips", []),
        "build_os": parsed.get("build_os", []),
        "build_arches": parsed.get("build_arches", []),
        "python_labels": parsed.get("python_labels", []),
        "pytorch_labels": parsed.get("pytorch_labels", []),
        "tests": [
            {
                "path": test["path"],
                "command": test["command"],
                "supported_chips": test.get("supported_chips", []),
                "arch_list": test.get("arch_list", []),
                "platforms": test.get("platforms", []),
            }
            for test in parsed.get("tests", [])
        ],
        "community": parsed.get("community_artifacts", {}),
        "dependencies": app_info_domain.declared_dependencies(version["raw"]),
    }


def app_name(app: dict[str, Any]) -> str:
    aliases = app.get("aliases") or []
    return str(app.get("official_name") or (aliases[0] if aliases else app["id"]))


def list_app_views(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """All Apps with profile, CICD status, latest app_info and official version."""
    officials = official_repo.current_by_app(conn)
    deps = app_info_repo.dependencies_by_app(conn)
    latest_ids = app_info_repo.latest_version_ids(conn)
    views = []
    for app in apps_repo.list_apps(conn):
        latest = app_info_repo.get_version(conn, latest_ids.get(app["id"]))
        summary = version_summary(latest)
        official = officials.get(app["id"])
        view = dict(app)
        view["name"] = display_name(app_name(app), (summary or {}).get("app_version", ""))
        view["latest_app_info"] = summary
        view["dependencies"] = deps.get(app["id"], [])
        view["dependency_declared"] = bool(summary and summary["dependencies"] is not None)
        view["official"] = (
            {
                "release_id": official["release_id"],
                "release_name": official["release_name"],
                "version": official["version"],
                "image": official["image"],
                "digest": official["digest"],
                "images": delivery_images.recorded(
                    official["images"], official["image"], official["digest"]
                ),
                "released_at": official["released_at"],
            }
            if official
            else None
        )
        views.append(view)
    return views


def get_app_or_raise(conn: sqlite3.Connection, app_id: str) -> dict[str, Any]:
    app = apps_repo.get_app(conn, app_id)
    if not app:
        raise KeyError(f"Unknown app: {app_id}")
    return app


def get_app_summary(conn: sqlite3.Connection, app_id: str) -> dict[str, Any] | None:
    """Read-only summary of one App for external module facades."""
    app = apps_repo.get_app(conn, app_id)
    if not app:
        return None
    latest = app_info_repo.latest_version(conn, app_id)
    summary = version_summary(latest)
    return {
        "id": app["id"],
        "name": app_name(app),
        "official_name": app.get("official_name", ""),
        "git_url": app.get("git_url", ""),
        "git_branch": app.get("git_branch", ""),
        "cicd_status": app.get("cicd_status", ""),
        "owners": list(app.get("owners") or []),
        "app_version": (summary or {}).get("app_version", ""),
    }


def is_owner(app: dict[str, Any], username: str) -> bool:
    return username in (app.get("owners") or [])


def require_app_editor(app: dict[str, Any], username: str, role: str) -> None:
    """RM may edit any App; Owner only Apps they own."""
    if has_capability(role, "app.edit.any"):
        return
    if has_capability(role, "app.edit.owned") and is_owner(app, username):
        return
    raise AuthzError("只有该 App 的 Owner 或 RM 可以修改")


def app_detail(conn: sqlite3.Connection, app_id: str) -> dict[str, Any]:
    """Version history and official-version history of one App."""
    get_app_or_raise(conn, app_id)
    history = official_repo.history_for_app(conn, app_id)
    for record in history:
        record["images"] = delivery_images.recorded(
            record["images"], record["image"], record["digest"]
        )
    return {
        "app_info_versions": app_info_repo.list_versions(conn, app_id),
        "official_versions": history,
    }


def get_version_summary(conn: sqlite3.Connection, version_id: int) -> dict[str, Any]:
    version = app_info_repo.get_version(conn, version_id)
    if not version:
        raise KeyError(f"Unknown app_info version: {version_id}")
    summary = version_summary(version) or {}
    summary["app_id"] = version["app_id"]
    summary["raw"] = version["raw"]
    return summary


def update_profile(
    conn: sqlite3.Connection,
    app_id: str,
    fields: dict[str, Any],
    *,
    user: str,
    role: str,
) -> dict[str, Any]:
    """Save optional profile fields.  Owners list is RM-only."""
    app = get_app_or_raise(conn, app_id)
    require_app_editor(app, user, role)
    allowed = set(PROFILE_TEXT_FIELDS) | set(PROFILE_JSON_FIELDS) | {"owners"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"不支持的字段：{', '.join(sorted(unknown))}")
    rm_only = {"owners", "official_name", "sanity"} & set(fields)
    if rm_only and not has_capability(role, "app.edit.rm_fields"):
        raise AuthzError("只有 RM 可以修改 Owner、官方名称和 Sanity")
    update: dict[str, Any] = {}
    for key in PROFILE_TEXT_FIELDS:
        if key in fields:
            value = str(fields[key] or "").strip()
            if key == "description":
                value = normalize_app_description(value)
            if key == "doc_target":
                value = normalize_doc_target(value)
            update[key] = value
    for key in PROFILE_JSON_FIELDS:
        if key in fields:
            value = fields[key]
            expected = list if key == "test_docs" else dict
            if not isinstance(value, expected):
                raise ValueError(f"{key} 格式错误")
            update[key] = value
    if "owners" in fields:
        owners = fields["owners"]
        if isinstance(owners, str):
            owners = [item.strip() for item in owners.replace("，", ",").split(",")]
        update["owners"] = sorted({str(item).strip() for item in owners or [] if str(item).strip()})
    if update.get("official_name", "x") == "":
        raise ValueError("官方名称不能为空")
    before = {key: app.get(key) for key in update}
    ts = beijing_timestamp()
    with transaction(conn):
        apps_repo.update_profile(conn, app_id, update)
        changes = field_diff(
            before,
            update,
            {
                **APP_META_LABELS,
                "doc": "文档",
                "community": "社区信息",
                "sanity": "Sanity",
                "test_docs": "测试说明",
            },
        )
        if changes:
            log_audit(
                conn,
                "修改 App 资料",
                ts=ts,
                user=user,
                role=role,
                app_id=app_id,
                event="update_app_profile",
                detail=changes,
            )
    return get_app_or_raise(conn, app_id)


def create_app(
    conn: sqlite3.Connection,
    *,
    app_id: str,
    official_name: str,
    git_url: str,
    git_branch: str,
    owners: list[str],
    doc_target: str,
    app_type: str,
    created_by: str,
    ts: str,
) -> None:
    apps_repo.insert_app(
        conn,
        {
            "id": app_id,
            "git_url": git_url,
            "git_branch": git_branch,
            "aliases": [],
            "created_by": created_by,
            "created_at": ts,
            "cicd_status": CICD_RUNNING,
            "official_name": official_name,
            "owners": owners,
            "doc_target": normalize_doc_target(doc_target),
            "type": app_type,
        },
    )


def set_cicd_status(
    conn: sqlite3.Connection,
    app_id: str,
    status: str,
    *,
    user: str,
    role: str,
    ts: str,
    request_id: int,
) -> None:
    if status not in (CICD_RUNNING, CICD_STOPPED):
        raise ValueError(f"无效的 CICD 状态：{status}")
    app = get_app_or_raise(conn, app_id)
    if app["cicd_status"] == status:
        return
    apps_repo.set_cicd_status(conn, app_id, status)
    log_audit(
        conn,
        f"CICD 状态 {app['cicd_status']} -> {status}（申请 #{request_id} 生效）",
        ts=ts,
        user=user,
        role=role,
        app_id=app_id,
        event="cicd_status",
    )


def app_info_fetch_target(app: dict[str, Any]) -> tuple[str, str, str]:
    """Return (git_url, branch, source label) holding the App's app_info.json."""
    original_url = str(app.get("git_url") or "").strip()
    original_branch = str(app.get("git_branch") or "").strip()
    if not original_url or not original_branch:
        raise DomainValidationError("Gerrit URL 和 branch 不能为空")
    source = f"{original_url} {original_branch}:app_info.json"
    repo_type = str(app.get("cicd_repo_type") or "").strip()
    if repo_type == "repo" or original_url.endswith(".xml"):
        if not original_url.endswith(".xml"):
            raise DomainValidationError(
                f"repo 类型缺少 manifest XML 路径，不能拉取 app_info.json："
                f"{original_url} @ {original_branch}"
            )
        url, branch = repo_to_git_identity(
            "repo", original_url, original_branch, refresh_manifest=True
        )
        if not url or not branch:
            raise DomainValidationError(
                "无法解析 repo manifest，不能拉取 app_info.json："
                f"{original_url} @ {original_branch}"
            )
        return url, branch, f"{source} -> {url} {branch}:app_info.json"
    return original_url, original_branch, source


def store_app_info(
    conn: sqlite3.Connection,
    app_id: str,
    raw: str | dict[str, Any],
    *,
    commit_id: str,
    source: str,
    user: str,
    role: str = "system",
    on_version_stored: Callable[[sqlite3.Connection, str, int], None] | None = None,
) -> int | None:
    """Store app_info when its commit differs from the latest saved snapshot."""
    latest = app_info_repo.latest_version(conn, app_id)
    if latest and latest["commit_id"] == commit_id:
        return None
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        raise ValueError("app_info.json 必须是 JSON 对象")
    app_info_domain.parse_app_info(data)
    digest = app_info_domain.content_hash(data)
    ts = beijing_timestamp()
    version_id = app_info_repo.insert_version(
        conn,
        app_id=app_id,
        commit_id=commit_id,
        content_hash=digest,
        raw_json=app_info_domain.canonical_json(data),
        source=source,
        fetched_at=ts,
        fetched_by=user,
    )
    app_info_repo.replace_dependencies(
        conn, app_id, app_info_domain.declared_dependencies(data) or []
    )
    log_audit(
        conn,
        f"app_info 更新（commit {commit_id[:12] or '-'}）",
        ts=ts,
        user=user,
        role=role,
        app_id=app_id,
        event="app_info_version",
        detail={"version_id": version_id, "source": source},
    )
    if on_version_stored is not None:
        on_version_stored(conn, app_id, version_id)
    return version_id


def require_bulk_sync_release(conn: sqlite3.Connection, release_id: str) -> dict[str, Any]:
    if not release_id:
        raise ApiError(400, "请先选择发布周期，再全量同步 app_info")
    release = releases_repo.get_release_row(conn, release_id)
    if not release:
        raise NotFoundError("发布周期不存在，请刷新后重试")
    if not phases.can(release, "sync_all_app_info"):
        raise ApiError(409, f"{release['name']} 已过报名截止时间或已发布，不允许全量同步 app_info")
    return release


def dependency_overview(conn: sqlite3.Connection, source: str = "official") -> dict[str, Any]:
    """Group dependencies from one explicit snapshot source."""
    if source not in {"official", "development"}:
        raise ApiError(400, "未知依赖数据来源")
    officials = official_repo.current_by_app(conn)
    latest_ids = app_info_repo.latest_version_ids(conn)
    signed_up = entries_repo.ever_signed_up_app_ids(conn)
    snapshot_errors: list[str] = []
    all_rows: list[dict[str, Any]] = []
    components: dict[str, list[dict[str, Any]]] = {}
    undeclared: list[dict[str, Any]] = []
    for app in apps_repo.list_apps(conn):
        if app["cicd_status"] != CICD_RUNNING or app["id"] not in signed_up:
            continue
        official = officials.get(app["id"]) if source == "official" else None
        if source == "official" and not official:
            continue
        manifest, manifest_source = (
            publication_service.read_manifest(conn, official, app=app, app_name=app_name(app))
            if official
            else (None, "development")
        )
        if manifest:
            latest = app_info_repo.get_version(conn, latest_ids.get(app["id"]))
            manifest = publication_manifest.compatibility_view(
                manifest, latest["raw"] if latest else {}
            )
        snapshot = (
            manifest["app_info"]
            if manifest
            else app_info_repo.get_version(conn, latest_ids.get(app["id"]))
            if source == "development"
            else None
        )
        if source == "development" and snapshot and snapshot["app_id"] != app["id"]:
            snapshot = None
        if official and not snapshot:
            snapshot_errors.append(
                f"{app_name(app)}：正式版缺少有效 app_info 快照，无法确定兼容依赖"
            )
        images = (
            manifest["images"]
            if manifest
            else delivery_images.recorded(official["images"], official["image"], official["digest"])
            if official
            else []
        )
        declared = (
            manifest["declared_dependencies"]
            if manifest
            else app_info_domain.declared_dependencies(snapshot["raw"])
            if snapshot
            else None
        )
        combined_dependencies = (
            manifest["dependencies"]
            if manifest
            else list(
                dict.fromkeys(
                    [
                        *(declared or []),
                        *(
                            app_info_domain.python_pytorch_dependencies(snapshot["raw"])
                            if snapshot
                            else []
                        ),
                    ]
                )
            )
        )
        row = {
            "app_id": app["id"],
            "name": app_name(app),
            "owners": app.get("owners") or [],
            "dependencies": combined_dependencies,
            "app_info_version_id": snapshot["id"] if snapshot else None,
            "commit_id": snapshot["commit_id"] if snapshot else "",
            "app_version": snapshot["raw"].get("app_version", "") if snapshot else "",
            "official": (
                {
                    "release_name": (
                        manifest["release"]["name"] if manifest else official["release_name"]
                    ),
                    "app_info_version_id": (
                        snapshot["id"] if snapshot else official["app_info_version_id"]
                    ),
                    "version": official["version"],
                    "image": official["image"],
                    "digest": official["digest"],
                    "images": images,
                }
                if official
                else None
            ),
            "tests": manifest["commands"] if manifest else [],
            "manifest_source": manifest_source,
        }
        all_rows.append(row)
        if declared is None or not combined_dependencies:
            undeclared.append(row)
        for component in combined_dependencies:
            components.setdefault(component, []).append(row)
    return {
        "source": source,
        "snapshot_errors": snapshot_errors,
        "apps": sorted(all_rows, key=lambda r: r["name"].lower()),
        "components": [
            {"component": name, "apps": sorted(rows, key=lambda r: r["name"].lower())}
            for name, rows in sorted(components.items())
        ],
        "undeclared": sorted(undeclared, key=lambda r: r["name"].lower()),
    }


def compat_list(conn: sqlite3.Connection, component: str = "") -> list[dict[str, Any]]:
    """Running Apps with a current official version, optionally by component."""
    overview = dependency_overview(conn)
    if overview["snapshot_errors"]:
        raise ApiError(409, "；".join(overview["snapshot_errors"]))
    if component:
        group = next((g for g in overview["components"] if g["component"] == component), None)
        rows = group["apps"] if group else []
    else:
        rows = overview["apps"]
    return [row for row in rows if row["official"]]


def compat_list_csv(conn: sqlite3.Connection, component: str = "") -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "App",
            "依赖组件",
            "Owner",
            "最新hpc release版本",
            "OS",
            "CPU 架构",
            "镜像类型",
            "Python label",
            "PyTorch label",
            "支持芯片",
            "镜像",
            "Digest",
            "镜像来源",
            "测试项",
            "测试命令",
            "清单来源",
        ]
    )
    for row in compat_list(conn, component):
        official = row["official"]
        tests = list(row["tests"])
        used = {test["delivery_build_key"] for test in tests}
        for image in official["images"]:
            if image["build_key"] not in used:
                tests.append(
                    {
                        **image,
                        "image": image.get("reference") or image.get("image", ""),
                        "delivery_reference": image.get("reference", ""),
                        "delivery_build_key": image["build_key"],
                    }
                )
        tests = tests or [{}]
        for test in tests:
            source = (
                "交付镜像（未指定构建）"
                if test.get("delivery_build_key") == "legacy"
                else "交付镜像"
                if test.get("delivery_reference")
                else "镜像模板（未填写交付镜像）"
                if test.get("command")
                else ""
            )
            writer.writerow(
                [
                    row["name"],
                    ",".join(row["dependencies"]),
                    ",".join(row["owners"]),
                    official["release_name"],
                    test.get("os", ""),
                    {"amd64": "x86", "arm64": "ARM"}.get(test.get("arch"), test.get("arch", "")),
                    test.get("image_target", ""),
                    test.get("python_label", ""),
                    test.get("pytorch_label", ""),
                    ",".join(test.get("chips") or []),
                    test.get("image", ""),
                    test.get("digest", ""),
                    source,
                    test.get("path", ""),
                    test.get("command", ""),
                    publication_manifest.source_label(row["manifest_source"]),
                ]
            )
    return buffer.getvalue()
