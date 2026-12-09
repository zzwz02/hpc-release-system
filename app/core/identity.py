"""Git identity seam — canonical mapping from repo info to (git_url, git_branch).

This module is the authoritative implementation for runtime and offline tools:

  - Short repo name (e.g. 'hpc_hpl') -> prepend HPC Gerrit prefix
  - Absolute URL (starts with '://' or 'git@') or .xml path -> pass through
  - '.xml' manifest path (Google-repo) -> fetch from the configured manifest branch,
    parse <project> with <linkfile src="app_info.json"/>, return (url, revision)

NOTE: manifest resolution involves network I/O via `git archive --remote`.
Call repo_to_git_identity() OUTSIDE any DB transaction to avoid holding write
locks during slow or failing fetches.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.shared_metadata import mapping_section


def _default_repo_type() -> str:
    cicd_cfg = mapping_section("cicd_config")
    repo_types = cicd_cfg.get("repo_types")
    if isinstance(repo_types, dict):
        defaults = [
            name
            for name, meta in repo_types.items()
            if isinstance(meta, dict) and meta.get("default") is True
        ]
        if len(defaults) == 1:
            return str(defaults[0])
    return "git"


_DEFAULT_REPO_TYPE = _default_repo_type()

RESOLVED_REPO_BASE = settings.gerrit_hpc_base_url
MANIFEST_REPO_URL = settings.manifest_repo_url
MANIFEST_BRANCH = settings.gerrit_manifest_branch
MANIFEST_FETCH_TIMEOUT_SECONDS = 10

_manifest_cache: dict[str, tuple[str | None, str | None]] = {}

_session_provider: Callable[[], Any] | None = None
_files_fetcher: Callable[[str, str, list[str], Path], dict[str, bytes]] | None = None


def register_manifest_transport(
    session_provider: Callable[[], Any] | None,
    files_fetcher: Callable[[str, str, list[str], Path], dict[str, bytes]] | None,
) -> None:
    """Register the active ReadSession provider and Gerrit batch file fetcher.

    Injected by app/integrations or app startup so app/core/ remains free of
    integration imports.
    """
    global _session_provider, _files_fetcher
    _session_provider = session_provider
    _files_fetcher = files_fetcher


def _current_session() -> Any:
    return _session_provider() if _session_provider is not None else None


def is_full_git_remote(value: str | None) -> bool:
    """Return whether *value* is an absolute URL or an scp-style git remote."""
    raw = str(value or "").strip()
    return "://" in raw or raw.startswith("git@")


def _is_absolute_git_url(value: str) -> bool:
    """Return True if *value* is already an absolute URL, git@ remote, or .xml path."""
    return is_full_git_remote(value) or value.endswith(".xml")


def _git_archive_extract(remote: str, branch: str, path: str, dest_dir: str) -> bool:
    """Extract a single path from a remote git repo via `git archive | tar -x`."""
    session = _current_session()
    if session is not None and _files_fetcher is not None:
        fetcher = _files_fetcher
        try:
            content = session.memo(
                ("manifest-file", remote, branch, path),
                lambda: fetcher(remote, branch, [path], settings.db_path.parent)[path],
            )
            destination = os.path.join(dest_dir, path)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            with open(destination, "wb") as target:
                target.write(content)
            return True
        except Exception as exc:
            print(f"  [warn] manifest read failed: {type(exc).__name__}")
            return False
    cmd = (
        f"git archive --remote={shlex.quote(remote)} "
        f"{shlex.quote(branch)} {shlex.quote(path)} | "
        f"tar -x -C {shlex.quote(dest_dir)}"
    )
    result = subprocess.run(
        cmd,
        shell=True,
        capture_output=True,
        text=True,
        timeout=MANIFEST_FETCH_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        print(f"  [warn] git archive failed: {result.stderr.strip()}")
        print(f"    remote={remote!r} branch={branch!r} path={path!r}")
        return False
    return True


def prefetch_manifests(git_urls: Iterable[str]) -> None:
    """Read this batch's manifest XML paths from one current repository snapshot."""
    session = _current_session()
    paths = sorted({url.lstrip("/") for url in git_urls if url and url.endswith(".xml")})
    if session is None or not paths or _files_fetcher is None:
        return

    remote, branch = settings.manifest_repo_url, settings.gerrit_manifest_branch
    try:
        files = _files_fetcher(remote, branch, paths, settings.db_path.parent)
    except Exception:
        return
    for path, content in files.items():
        session.prime(("manifest-file", remote, branch, path), content)


def normalize_git_url(git_url: str) -> str:
    """Expand a short repo name to the full Gerrit SSH URL."""
    value = str(git_url or "").strip()
    if not value:
        return value
    if _is_absolute_git_url(value):
        return value
    return f"{settings.gerrit_hpc_base_url}/{value.lstrip('/')}"


def repo_storage_path(repo_type: str, repo_name: str) -> str:
    """Return the canonical project-relative path persisted in ``apps.git_url``."""
    value = str(repo_name or "").strip().lstrip("/")
    if not value:
        return value

    hpc_project = settings.gerrit_hpc_project.strip("/")
    hpc_marker = f"/{hpc_project}/"
    marker_index = value.find(hpc_marker)
    if marker_index >= 0:
        value = value[marker_index + len(hpc_marker) :]
    elif value.startswith(f"{hpc_project}/"):
        value = value[len(hpc_project) + 1 :]

    if (repo_type or _DEFAULT_REPO_TYPE).strip() == "repo":
        manifest_project = settings.gerrit_manifest_project.strip("/")
        if value.startswith(f"{manifest_project}/"):
            value = value[len(manifest_project) + 1 :]
    return value.lstrip("/")


def validate_repo_path_input(repo_type: str, repo_name: str) -> None:
    """Validate the short Gerrit path accepted by CICD write APIs."""
    raw = str(repo_name or "").strip().lstrip("/")
    if not raw:
        return

    normalized_type = (repo_type or _DEFAULT_REPO_TYPE).strip()
    hpc_project = settings.gerrit_hpc_project.strip("/")
    manifest_project = settings.gerrit_manifest_project.strip("/")
    if normalized_type == "repo":
        if (
            is_full_git_remote(raw)
            or raw.startswith(f"{manifest_project}/")
            or raw.startswith(f"{hpc_project}/{manifest_project}/")
        ):
            raise ValueError(
                f"repo 类型只填写 {manifest_project} 内 XML 路径，"
                "例如 APP/openfoam/hpc_v2206_v0.xml"
            )
        if not raw.endswith(".xml"):
            raise ValueError("repo 类型必须填写 XML 路径，例如 APP/openfoam/hpc_v2206_v0.xml")
        return
    if is_full_git_remote(raw) or raw.startswith(f"{hpc_project}/"):
        raise ValueError(f"git 类型只填写 {hpc_project} 后的短路径，例如 hpc_amber")
    if raw.endswith(".xml"):
        raise ValueError("manifest XML 请使用 repo 类型填写")


def resolve_manifest_url(
    git_url: str,
    git_branch: str,
    *,
    refresh: bool = False,
) -> tuple[str | None, str | None]:
    """Resolve a .xml Google-repo manifest path to (repo_url, branch)."""
    if not git_url or not git_url.endswith(".xml"):
        return git_url, git_branch

    xml_path = git_url.lstrip("/")
    manifest_repo_url = settings.manifest_repo_url
    cache = {} if _current_session() is not None else _manifest_cache
    if refresh:
        cache.pop(xml_path, None)
    if xml_path in cache:
        return cache[xml_path]

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            if not _git_archive_extract(
                manifest_repo_url,
                settings.gerrit_manifest_branch,
                xml_path,
                tmpdir,
            ):
                cache[xml_path] = (None, None)
                return None, None

            xml_full = os.path.join(tmpdir, xml_path)
            if not os.path.exists(xml_full):
                print(
                    f"  [warn] manifest xml missing after extract: {xml_path} "
                    f"(not found in {manifest_repo_url}@{settings.gerrit_manifest_branch})"
                )
                cache[xml_path] = (None, None)
                return None, None

            with open(xml_full, "rb") as source:
                resolved_url, revision = manifest_app_info_identity(source.read())
            print(f"  [debug] resolved {xml_path} -> url={resolved_url!r} branch={revision!r}")
            result: tuple[str | None, str | None] = (resolved_url, revision)
            cache[xml_path] = result
            return result

    except Exception as exc:
        print(f"  [warn] error resolving manifest {git_url}: {exc}")
        cache[xml_path] = (None, None)
        return None, None


def manifest_app_info_identity(xml: bytes | str) -> tuple[str, str]:
    """Resolve the unique app_info link in a current or archived repo manifest."""
    root = ET.fromstring(xml)
    projects = [
        project
        for project in root.findall("project")
        if any(link.get("src") == "app_info.json" for link in project.findall("linkfile"))
    ]
    if len(projects) != 1:
        raise ValueError("manifest 必须包含唯一的 app_info.json linkfile 项目")
    project = projects[0]
    name = (project.get("name") or "").strip()
    if (
        not name
        or any(part in ("", ".", "..") for part in name.split("/"))
        or ":" in name
        or "\\" in name
    ):
        raise ValueError("manifest 的 app_info 项目路径无效")
    default = root.find("default")
    revision = (
        project.get("revision") or (default.get("revision") if default is not None else "") or ""
    ).strip()
    return f"{settings.gerrit_hpc_base_url}/{name}", revision


def repo_to_git_identity(
    repo_type: str,
    repo_name: str,
    branch: str,
    *,
    refresh_manifest: bool = False,
) -> tuple[str | None, str | None]:
    """Map (repo_type, repo_name, branch) -> (git_url, git_branch)."""
    if not (repo_name or "").strip():
        return None, None
    return resolve_manifest_url(
        normalize_git_url(repo_name),
        branch,
        refresh=refresh_manifest,
    )


def same_identity(
    a_url: str,
    a_branch: str,
    b_url: str,
    b_branch: str,
) -> bool:
    """Return True iff (a_url, a_branch) and (b_url, b_branch) refer to the same repo+branch."""
    if not a_url or not b_url:
        return False
    return normalize_git_url(a_url) == normalize_git_url(b_url) and a_branch == b_branch


def clear_manifest_cache() -> None:
    """Clear the in-process manifest resolution cache."""
    _manifest_cache.clear()
