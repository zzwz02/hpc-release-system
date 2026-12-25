"""Pure image/commit/Harbor/manifest resolution used across lookup and QA services."""

from __future__ import annotations

import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.core.api.errors import ApiError, GerritNetworkError
from app.core.config import settings
from app.core.identity import prefetch_manifests, repo_storage_path
from app.integrations import gerrit, harbor, manifest_archive
from app.integrations.read_session import read_session
from app.modules.release_lifecycle.apps import catalog_service, publication_service
from app.modules.release_lifecycle.apps.domain import image_lookup
from app.modules.release_lifecycle.apps.repo import (
    app_info_repo,
    apps_repo,
    official_repo,
)
from app.modules.release_lifecycle.qa.domain import delivery_images, test_commands

LOOKUP_WORKERS = 16
MAX_BATCH_IMAGES = 500


def lookup_image(reference: str) -> dict[str, str]:
    image = image_lookup.parse_lookup_image(reference)
    if not harbor.is_allowed_host(image["host"]):
        raise ValueError(f"仅支持 {harbor.allowed_hosts_label()} 的镜像")
    return image


def _repository_index(conn: sqlite3.Connection, names: set[str]) -> dict[str, list[dict[str, Any]]]:
    apps = {app["id"]: app for app in apps_repo.list_apps(conn)}
    index: dict[str, list[dict[str, Any]]] = {}
    urls: dict[str, str] = {}
    candidates = []
    for version in app_info_repo.image_lookup_sources(conn):
        app = apps.get(version["app_id"])
        if not app:
            continue
        repositories = image_lookup.image_repositories(version["raw"]) & names
        if not repositories:
            continue
        candidates.append((version, app, repositories))
    prefetch_manifests({app["git_url"] for _, app, _ in candidates})
    for version, app, repositories in candidates:
        if app["id"] not in urls:
            urls[app["id"]] = gerrit.gerrit_remote_url(
                catalog_service.app_info_fetch_target(app)[0]
            )
        url = urls[app["id"]]
        source = {
            "app_id": app["id"],
            "url": url,
            "branch": app["git_branch"],
            "commit": version["commit_id"],
            "version": str(version["raw"].get("app_version") or ""),
            "app_name": catalog_service.app_name(app),
            "manifest_path": (
                repo_storage_path("repo", app["git_url"]) if app["git_url"].endswith(".xml") else ""
            ),
        }
        for repository in repositories:
            index.setdefault(repository, []).append(source)
    return index


def _image_repository(conn: sqlite3.Connection, image: dict[str, str]) -> str:
    name = image["repository"].rsplit("/", 1)[-1]
    sources = _repository_index(conn, {name}).get(name, [])
    urls = {source["url"] for source in sources}
    if not urls:
        raise ValueError("未找到该镜像对应的 App 仓库，请先在 App 工作台登记并同步该 App")
    if len(urls) != 1:
        raise ValueError("多个 Gerrit 仓库声明了相同镜像名，无法唯一定位历史 app_info")
    return str(urls.pop())


def _app_info_at(url: str, commit: str) -> dict[str, Any]:
    try:
        raw = gerrit.fetch_app_info_at(url, commit, project_root=settings.db_path.parent)
    except RuntimeError as exc:
        raise GerritNetworkError(f"无法读取 Gerrit {url} @ {commit} 的 app_info.json") from exc
    try:
        document = json.loads(raw)
        if not isinstance(document, dict):
            raise ValueError("app_info 不是 JSON 对象")
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("该 commit 的 app_info.json 格式无效，无法生成测试命令") from exc
    return document


def _publication_key(official: dict) -> str:
    return (
        f"official:{official['id']}"
        if official["id"] is not None
        else f"entry:{official['entry_id']}"
    )


def _publication_images(official: dict) -> list[dict]:
    return delivery_images.recorded(official["images"], official["image"], official["digest"])


def app_info_source(
    conn: sqlite3.Connection,
    reference: str,
    commit: str,
    *,
    release_id: str = "",
    app_id: str = "",
    publication_key: str = "",
) -> dict[str, Any]:
    """Read the selected publication snapshot or a historical file at its pinned commit."""
    if release_id or app_id or publication_key:
        if not (release_id and app_id and publication_key):
            raise ValueError("发布来源需要完整的周期、App 和发布记录标识")
        image = image_lookup.parse_lookup_image(reference)
        official = official_repo.current_for_release(conn, release_id).get(app_id)
        if (
            not official
            or _publication_key(official) != publication_key
            or not any(
                image_lookup.matches_delivery(image, delivery)
                for delivery in _publication_images(official)
            )
        ):
            raise ApiError(409, "发布记录已变化或不包含该镜像，请重新查询")
        app = catalog_service.get_app_or_raise(conn, app_id)
        manifest, _ = publication_service.read_manifest(
            conn, official, app=app, app_name=catalog_service.app_name(app)
        )
        if not manifest or manifest["app_info"]["commit_id"] != commit:
            raise ApiError(409, "发布 app_info 快照缺失或 commit 不符，请重新查询")
        raw_doc: dict[str, Any] = manifest["app_info"]["raw"]
        return raw_doc
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", commit):
        raise ValueError("app_info 来源需要有效的 commit id")
    image = lookup_image(reference)
    with read_session():
        return _app_info_at(_image_repository(conn, image), commit)


def _repo_artifact_source(
    tags: list[str], sources: list[dict[str, Any]], url: str
) -> dict[str, Any]:
    builds = image_lookup.repo_build_tags(tags)
    paths = {
        f"hpc_manifest_{source['branch']}/{directory}/release/"
        f"{build['version']}_{build['build']}_{filename}": build["tags"]
        for source in sources
        if source["manifest_path"]
        for directory, _, filename in [source["manifest_path"].rpartition("/")]
        for build in builds
    }
    if not paths:
        raise ValueError(
            "该镜像没有有效 commit tag，也没有可定位固定 manifest 的 repo/版本/构建号 tags"
        )
    resolved, missing = [], []
    for path, selected_tags in sorted(paths.items()):
        try:
            resolved.append({**manifest_archive.app_info_commit(path, url), "tags": selected_tags})
        except manifest_archive.ArchiveNotFound as exc:
            missing.append(str(exc))
    if not resolved:
        raise ValueError("；".join(missing))
    commits = {source["commit_id"] for source in resolved}
    if len(commits) != 1:
        raise ValueError("该镜像的固定 manifest 包含多个 app_info commit，无法唯一确定")
    return {
        "commit_id": commits.pop(),
        "commit_tags": sorted({tag for source in resolved for tag in source["tags"]}),
        "commit_source": "manifest_archive",
        "manifest_urls": sorted({source["manifest_url"] for source in resolved}),
    }


def _resolve_artifact(reference: str, index: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    image = lookup_image(reference)
    artifact = harbor.get_artifact(image["project"], image["repository"], image["digest"])
    tags = sorted(
        {
            tag["name"]
            for tag in artifact.get("tags") or []
            if isinstance(tag, dict) and isinstance(tag.get("name"), str)
        }
    )
    sources = index.get(image["repository"].rsplit("/", 1)[-1], [])
    urls = {source["url"] for source in sources}
    if not urls:
        raise ValueError("未找到该镜像对应的 App 仓库，请先在 App 工作台登记并同步该 App")
    if len(urls) != 1:
        raise ValueError("多个 Gerrit 仓库声明了相同镜像名，无法唯一定位历史 app_info")
    url = urls.pop()
    try:
        commit, selected_tags = image_lookup.commit_tags(tags)
        provenance = {
            "commit_id": commit,
            "commit_tags": selected_tags,
            "commit_source": "harbor_tag",
            "manifest_urls": [],
        }
    except image_lookup.CommitTagMissing:
        if not any(source["manifest_path"] for source in sources):
            raise
        provenance = _repo_artifact_source(tags, sources, url)
    return {
        **image,
        "tags": tags,
        **provenance,
        "git_url": url,
        "sources": sources,
    }


def _source_identity(artifact: dict[str, Any], document: dict[str, Any]) -> tuple[str, str, str]:
    sources = artifact["sources"]
    commit = artifact["commit_id"]
    exact = [
        source
        for source in sources
        if source["commit"]
        and (source["commit"].startswith(commit) or commit.startswith(source["commit"]))
    ]
    version = [
        source for source in sources if source["version"] == str(document.get("app_version") or "")
    ]
    selected_sources = exact or version or sources
    branches = {source["branch"] for source in selected_sources}
    branch = branches.pop() if len(branches) == 1 else ""
    names = {
        source["app_name"]
        for source in selected_sources
        if not branch or source["branch"] == branch
    }
    report_name = names.pop() if len(names) == 1 else ""
    app_ids = {source["app_id"] for source in selected_sources}
    return branch, report_name, app_ids.pop() if len(app_ids) == 1 else ""


def _branch_heads(url: str) -> dict[str, str]:
    return gerrit.branch_heads(url, project_root=settings.db_path.parent)


def _commands_for_artifact(
    artifact: dict[str, Any],
    document: dict[str, Any],
    rows: list[dict[str, Any]] | None = None,
    heads: Any = None,
) -> dict[str, Any]:
    rows = test_commands.command_rows(document) if rows is None else rows
    result = image_lookup.historical_image_commands(
        document,
        image=artifact["image"],
        repository=artifact["repository"],
        tags=artifact["commit_tags"],
        architecture="",
        rows=rows,
        tag_version=artifact["commit_id"] if artifact["commit_source"] == "harbor_tag" else "repo",
    )
    branch, report_name, app_id = _source_identity(artifact, document)
    if not branch and heads is not None:
        if isinstance(heads, Exception):
            raise heads
        matching = [
            name for name, commit in heads.items() if commit.startswith(artifact["commit_id"])
        ]
        if len(matching) == 1:
            branch = matching[0]
            selected = [source for source in artifact["sources"] if source["branch"] == branch]
            if selected:
                _, report_name, app_id = _source_identity(
                    {**artifact, "sources": selected}, document
                )
    versions = image_lookup.hpc_versions(
        document, artifact["repository"], artifact["tags"], selected_tags=artifact["commit_tags"]
    )
    return {
        **result,
        "source": "historical_config",
        "git_branch": branch,
        "app_id": app_id,
        "app_name": report_name,
        "image_app_name": result["app_name"],
        "hpc_version": ", ".join(versions),
        "hpc_versions": versions,
        **{
            key: artifact[key]
            for key in (
                "image",
                "digest",
                "tags",
                "commit_id",
                "commit_tags",
                "git_url",
                "commit_source",
                "manifest_urls",
            )
        },
    }


def _attempt(function: Any, *args: Any) -> Any:
    try:
        return function(*args)
    except (ValueError, RuntimeError, ApiError, TypeError, AttributeError, KeyError) as exc:
        return exc


def resolve_images(conn: sqlite3.Connection, references: Any) -> dict[str, Any]:
    """No cross-request cache: DB routes repositories, live sources generate commands."""
    if not isinstance(references, list) or not references or len(references) > MAX_BATCH_IMAGES:
        raise ValueError(f"请提供 1 到 {MAX_BATCH_IMAGES} 个镜像")
    canonical, errors = [], []
    for reference in references:
        try:
            canonical.append(lookup_image(reference)["image"])
        except (ValueError, TypeError) as exc:
            errors.append({"image": str(reference), "error": str(exc)})
    unique = list(dict.fromkeys(canonical))
    names = {lookup_image(ref)["repository"].rsplit("/", 1)[-1] for ref in unique}
    with read_session() as batch:
        index = _repository_index(conn, names)
        with ThreadPoolExecutor(max_workers=LOOKUP_WORKERS) as pool:
            artifacts = list(
                pool.map(lambda ref: batch.run(_attempt, _resolve_artifact, ref, index), unique)
            )
            commits = list(
                dict.fromkeys(
                    (a["git_url"], a["commit_id"]) for a in artifacts if isinstance(a, dict)
                )
            )
            documents = dict(
                zip(
                    commits,
                    pool.map(lambda pair: batch.run(_attempt, _app_info_at, *pair), commits),
                    strict=True,
                )
            )
            unresolved_urls = sorted(
                {
                    a["git_url"]
                    for a in artifacts
                    if isinstance(a, dict)
                    and not isinstance(
                        document := documents[(a["git_url"], a["commit_id"])], Exception
                    )
                    and not _source_identity(a, document)[0]
                }
            )
            heads = dict(
                zip(
                    unresolved_urls,
                    pool.map(lambda url: batch.run(_attempt, _branch_heads, url), unresolved_urls),
                    strict=True,
                )
            )
    prepared = {
        key: _attempt(test_commands.command_rows, document)
        for key, document in documents.items()
        if not isinstance(document, Exception)
    }
    images = []
    for reference, artifact in zip(unique, artifacts, strict=True):
        if isinstance(artifact, Exception):
            errors.append({"image": reference, "error": str(artifact)})
            continue
        document = documents[(artifact["git_url"], artifact["commit_id"])]
        rows = prepared.get((artifact["git_url"], artifact["commit_id"]))
        result = (
            document
            if isinstance(document, Exception)
            else rows
            if isinstance(rows, Exception)
            else _attempt(
                _commands_for_artifact,
                artifact,
                document,
                rows,
                heads.get(artifact["git_url"]),
            )
        )
        if isinstance(result, Exception):
            errors.append({"image": reference, "error": str(result)})
        else:
            images.append(result)
    return {"images": images, "errors": errors, "duplicate_count": len(canonical) - len(unique)}


def by_image(conn: sqlite3.Connection, reference: str) -> dict[str, Any]:
    image = lookup_image(reference)
    name = image["repository"].rsplit("/", 1)[-1]
    with read_session():
        artifact = _resolve_artifact(reference, _repository_index(conn, {name}))
        document = _app_info_at(artifact["git_url"], artifact["commit_id"])
        heads = (
            _branch_heads(artifact["git_url"])
            if not _source_identity(artifact, document)[0]
            else None
        )
    return _commands_for_artifact(artifact, document, heads=heads)
