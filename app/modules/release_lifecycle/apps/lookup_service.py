"""Look up cycle, environment, test scope, and test commands for a delivered image or App."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.modules.release_lifecycle.apps import (
    catalog_service,
    image_resolution_service,
    publication_service,
)
from app.modules.release_lifecycle.apps.domain import app_info, publication_manifest
from app.modules.release_lifecycle.apps.domain.container_image import delivered_image_reference
from app.modules.release_lifecycle.apps.repo import (
    app_info_repo,
    apps_repo,
    official_repo,
)
from app.modules.release_lifecycle.cycles import crud_service
from app.modules.release_lifecycle.cycles import repo as releases_repo
from app.modules.release_lifecycle.cycles.domain import cycles
from app.modules.release_lifecycle.entries import repo as entries_repo
from app.modules.release_lifecycle.entries import service as entries_service
from app.modules.release_lifecycle.qa import (
    compatibility_service,
    result_identity_service,
    verdict_service,
)
from app.modules.release_lifecycle.qa.domain import delivery_images, qa_results, test_commands
from app.modules.release_lifecycle.qa.domain.compatibility_table import export_csv
from app.modules.release_lifecycle.qa.domain.test_platforms import is_enabled_value

LOOKUP_WORKERS = image_resolution_service.LOOKUP_WORKERS
MAX_BATCH_IMAGES = image_resolution_service.MAX_BATCH_IMAGES
_lookup_image = image_resolution_service.lookup_image
app_info_source = image_resolution_service.app_info_source
resolve_images = image_resolution_service.resolve_images
by_image = image_resolution_service.by_image


def batch_images(conn: sqlite3.Connection, references: Any) -> dict[str, Any]:
    result = resolve_images(conn, references)
    rows = []
    for image in result["images"]:
        if not image["app_id"] or not image["git_branch"]:
            result["errors"].append(
                {
                    "image": image["image"],
                    "error": "无法唯一确定 app_id / git_branch，不能匹配历史结果",
                }
            )
            continue
        rows.extend(qa_results.flat_commands(image))
    history: dict[Any, dict[str, Any]] = {}
    keys = {qa_results.result_key(row) for row in rows}
    for record in result_identity_service.list_records(conn):
        data = record["data"]
        key = qa_results.result_key(data)
        if data["app_id"] and key in keys:
            history.setdefault(key, data)
    for row in rows:
        previous = history.get(qa_results.result_key(row), {})
        row.update(
            {
                column: previous.get(
                    qa_results.WORKSHEET_ALIASES.get(column, column),
                    previous.get(column, ""),
                )
                for column in qa_results.RESULT_COLUMNS
            }
        )
    sources = [
        {
            key: image[key]
            for key in (
                "image",
                "digest",
                "tags",
                "commit_id",
                "hpc_version",
                "hpc_versions",
                "git_url",
                "git_branch",
                "app_name",
                "app_id",
                "app_version",
                "commit_source",
                "manifest_urls",
            )
        }
        for image in result["images"]
    ]
    return {**result, "images": sources, "columns": qa_results.COLUMNS, "rows": rows}


def _entry_record(conn: sqlite3.Connection, entry: dict[str, Any]) -> dict[str, Any]:
    release = crud_service.get_release(conn, entry["release_id"])
    app = apps_repo.get_app(conn, entry["app_id"]) or {"id": entry["app_id"]}
    official = (
        official_repo.current_for_release(conn, release["id"]).get(entry["app_id"])
        if release["released_locked"]
        else None
    )
    manifest, source = (
        publication_service.read_manifest(
            conn, official, app=app, app_name=catalog_service.app_name(app)
        )
        if official
        else (None, "unpublished")
    )
    if manifest:
        entry = manifest["entry"]
        release = {**release, **manifest["release"]}
        info = manifest["app_info"]
        info = {**info, "app_version": info["raw"].get("app_version", "")}
        scope_tests = manifest["scope"]["tests"]
        commands = manifest["commands"]
        image = next(
            (
                image
                for image in release["base_images"]
                if image["id"] == entry.get("base_image_id")
            ),
            None,
        )
        environment = release["environment"]
    elif official:
        info, scope_tests, commands, image = None, [], [], None
        environment = releases_repo.list_environment(conn, release["id"])
    else:
        view = entries_service.entry_view(conn, entry)
        info = view["locked_app_info"]
        scope_tests = [test for test in view["scope_tests"] if not test["excluded"]]
        commands = verdict_service.entry_test_commands(conn, entry)
        image = (
            releases_repo.get_base_image(conn, entry["base_image_id"])
            if entry.get("base_image_id")
            else None
        )
        environment = releases_repo.list_environment(conn, release["id"])
    return {
        "app_id": entry["app_id"],
        "app_name": catalog_service.app_name(app),
        "release": {key: release[key] for key in ("id", "name", "phase", "release_date")},
        "environment": environment,
        "base_image": image,
        "entry": {
            **{
                key: entry[key]
                for key in (
                    "id",
                    "status",
                    "target_version",
                    "actual_delivery",
                    "known_issues",
                    "qa_status",
                    "qa_note",
                    "result",
                    "deliverable_image",
                    "deliverable_digest",
                    "deliverable_commit",
                )
            },
            "deliverable_images": (
                manifest["images"]
                if manifest
                else delivery_images.recorded(
                    entry.get("deliverable_images") or [],
                    entry["deliverable_image"],
                    entry["deliverable_digest"],
                    entry["deliverable_commit"],
                )
            ),
        },
        "app_info": (
            {key: info[key] for key in ("id", "commit_id", "app_version", "x86_chips", "arm_chips")}
            if info
            else None
        ),
        "scope_tests": scope_tests,
        "test_commands": commands,
        "manifest_source": source,
        "official_version_id": official["id"] if official else None,
    }


def by_digest(conn: sqlite3.Connection, digest: str) -> dict[str, Any]:
    digest = (digest or "").strip()
    if not digest:
        raise ValueError("请输入镜像 digest")
    entries = entries_repo.by_digest(conn, digest)
    if not entries and not digest.startswith("sha256:"):
        entries = entries_repo.by_digest(conn, f"sha256:{digest}")
    return {
        "digest": digest,
        "entries": [_entry_record(conn, entry) for entry in entries],
        "base_images": [
            {
                **image,
                "release_name": (
                    releases_repo.get_release_row(conn, image["release_id"]) or {}
                ).get("name", ""),
            }
            for image in releases_repo.base_images_by_digest(conn, digest)
        ],
    }


def by_app(conn: sqlite3.Connection, app_id: str) -> dict[str, Any]:
    app = catalog_service.get_app_or_raise(conn, app_id)
    return {
        "app_id": app_id,
        "app_name": catalog_service.app_name(app),
        "cicd_status": app["cicd_status"],
        "entries": [
            _entry_record(conn, entry)
            for entry in reversed(entries_repo.list_for_app(conn, app_id))
        ],
    }


def published_releases(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Published and locked cycles, newest first; no live catalog is needed."""
    return [
        {key: release[key] for key in ("id", "name", "release_date")}
        for release in reversed(releases_repo.list_release_rows(conn))
        if release["released_locked"]
    ]


def published_apps(conn: sqlite3.Connection, release_id: str) -> dict[str, Any]:
    release = releases_repo.get_release_row(conn, release_id)
    if not release:
        raise ValueError("版本不存在，请重新选择已冻结版本")
    if not release["released_locked"]:
        raise ValueError("该版本尚未发布冻结或已解锁，请重新选择已冻结版本")
    apps = {app["id"]: app for app in apps_repo.list_apps(conn)}
    officials = official_repo.current_for_release(conn, release_id)
    rows = []
    for entry in entries_repo.list_for_release(conn, release_id):
        if entry["result"] != cycles.RESULT_RELEASED:
            continue
        app = apps.get(entry["app_id"]) or {"id": entry["app_id"]}
        official = officials.get(entry["app_id"])
        manifest, source = (
            publication_service.read_manifest(
                conn, official, app=app, app_name=catalog_service.app_name(app)
            )
            if official
            else (None, "reconstructed")
        )
        if manifest:
            entry = manifest["entry"]
        rows.append(
            {
                "app_id": entry["app_id"],
                "app_name": catalog_service.app_name(app),
                "app_version": entry["target_version"],
                "image_reference": delivered_image_reference(
                    entry["deliverable_image"], entry["deliverable_digest"]
                ),
                "images": delivery_images.recorded(
                    entry.get("deliverable_images") or [],
                    entry["deliverable_image"],
                    entry["deliverable_digest"],
                    entry["deliverable_commit"],
                ),
                "deliverable_image": entry["deliverable_image"],
                "deliverable_digest": entry["deliverable_digest"],
                "manifest_source": source,
                "official_version_id": official["id"] if official else None,
                "qa_status": entry["qa_status"],
                "qa_note": entry["qa_note"],
            }
        )
    rows.sort(key=lambda row: (row["app_name"].casefold(), row["app_id"]))
    return {
        "release": {key: release[key] for key in ("id", "name", "release_date")},
        "apps": rows,
    }


def export_latest_running_csv(conn: sqlite3.Connection, **filters: Any) -> str:
    return str(export_csv(latest_running_releases(conn)["rows"], **filters))


def latest_running_releases(conn: sqlite3.Connection) -> dict[str, Any]:
    """Latest valid successful publication for running Apps."""
    officials = official_repo.current_by_app(conn)
    latest_ids = app_info_repo.latest_version_ids(conn)
    rows = []
    apps = sorted(
        (
            app
            for app in apps_repo.list_apps(conn)
            if app["cicd_status"] == cycles.CICD_RUNNING and app["id"] in officials
        ),
        key=lambda app: (catalog_service.app_name(app).casefold(), app["id"]),
    )
    for app in apps:
        official = officials[app["id"]]
        latest = app_info_repo.get_version(conn, latest_ids.get(app["id"]))
        manifest, source = publication_service.read_manifest(
            conn, official, app=app, app_name=catalog_service.app_name(app)
        )
        if manifest:
            manifest = publication_manifest.compatibility_view(
                manifest, latest["raw"] if latest else {}
            )
        disabled_builds = [
            alias
            for alias, cfg in ((latest["raw"].get("app_build") or {}).items() if latest else [])
            if isinstance(cfg, dict) and not is_enabled_value(cfg.get("enabled"))
        ]
        common = {
            "app_id": app["id"],
            "app_name": catalog_service.app_name(app),
            "git_branch": manifest["app"]["git_branch"] if manifest else app["git_branch"],
            "release_id": official["release_id"] if official else "",
            "owners": app.get("owners") or [],
            "dependencies": manifest["dependencies"] if manifest else [],
            "scope_pending": manifest["scope_pending"] if manifest else True,
            "hpc_version": (
                manifest["release"]["name"]
                if manifest
                else official["release_name"]
                if official
                else ""
            ),
            "app_version": (
                manifest["entry"]["target_version"]
                if manifest
                else official["version"]
                if official
                else ""
            ),
            "app_info_commit_id": "",
            "publication_app_info_commit_id": (
                manifest["app_info"]["commit_id"] if manifest else ""
            ),
            "app_info_version_id": (
                manifest["app_info"]["id"]
                if manifest
                else official.get("app_info_version_id")
                if official
                else None
            ),
            "official_version_id": official["id"] if official else None,
            "manifest_source": source,
            "qa_status": manifest["qa"]["status"] if manifest else "",
            "qa_note": manifest["qa"]["note"] if manifest else "",
            "_excluded_tests": manifest["scope"]["excluded_tests"] if manifest else [],
            "_disabled_builds": disabled_builds,
        }
        images = (
            manifest["images"]
            if manifest
            else delivery_images.recorded(official["images"], official["image"], official["digest"])
        )
        commands = []
        if manifest:
            test_configs = dict(test_commands.release_tests(manifest["app_info"]["raw"]))
            commands = [
                {
                    **test_commands.performance_fields(test_configs.get(command.get("path"), {})),
                    **command,
                }
                for command in manifest["commands"]
            ]
        builds = {build["build_key"]: build for build in manifest["builds"]} if manifest else {}
        used = {command["delivery_build_key"] for command in commands}
        inventory = list(commands)
        inventory.extend(
            {
                **image,
                "delivery_reference": image.get("reference")
                or delivered_image_reference(image.get("image", ""), image.get("digest", "")),
                "delivery_build_key": image["build_key"],
            }
            for image in images
            if image["build_key"] not in used
        )
        for item in inventory or [{}]:
            dependencies = (
                list(
                    dict.fromkeys(
                        [
                            *(manifest["declared_dependencies"] or []),
                            *app_info.python_pytorch_dependencies({}, platforms=[item]),
                        ]
                    )
                )
                if manifest and item
                else common["dependencies"]
            )
            notes = []
            if source == "reconstructed":
                notes.append("根据历史配置生成（未在发布时封存）")
            if not manifest:
                notes.append("正式版 app_info 快照缺失或归属不符，无法还原测试命令")
            if item.get("delivery_build_key") == "legacy":
                notes.append("历史镜像未指定构建，无法确定 OS/架构")
            if item.get("command") and not item.get("delivery_reference"):
                notes.append("缺少对应交付镜像，命令为模板")
            if not item.get("command"):
                notes.append("无对应启用测试命令")
            build_key = item.get("delivery_build_key")
            rows.append(
                {
                    **item,
                    **common,
                    "dependencies": dependencies,
                    "image_pattern": builds.get(build_key, {}).get(
                        "image_pattern", item.get("image_pattern", "")
                    ),
                    "note": "；".join(notes),
                }
            )
    return {
        "app_count": len(apps),
        "rows": compatibility_service.expand_rows(
            conn, rows, resolve_images, batch_size=MAX_BATCH_IMAGES
        ),
    }
