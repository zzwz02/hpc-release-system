"""Read an explicitly configured knowledge checkout without modifying it."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.config import settings

PREFIX = ".agents/skills/hpc-jira-agent/"
MAX_FILE_BYTES = 512 * 1024
MAX_PACK_BYTES = 8 * 1024 * 1024


def prefix(source: dict[str, Any] | None = None) -> str:
    directory = str((source or {}).get("directory", ""))
    return directory + "/" if directory else ""


def allowed(
    path: str,
    *,
    writable: bool = False,
    complete: bool = False,
    source: dict[str, Any] | None = None,
) -> bool:
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or str(pure) != path or "\\" in path:
        return False
    if writable:
        scope = str((source or {}).get("scope", PREFIX)).rstrip("/")
        return path.startswith(prefix(source) + scope + "/") and path.endswith(".md")
    if not path.startswith(prefix(source)):
        return False
    path = path.removeprefix(prefix(source))
    pure = PurePosixPath(path)
    return path == "AGENTS.md" or (
        path.startswith(".agents/skills/") and (complete or pure.suffix in (".md", ".py", ".sh"))
    )


def location(source: dict[str, Any] | None = None) -> Path:
    if not source:
        return settings.jira_learning_repo_root
    key = hashlib.sha256(str(source["url"]).encode()).hexdigest()
    return settings.jira_agent_data_dir / "skill-repositories" / key


def git(
    *args: str,
    root: Path | None = None,
    source: dict[str, Any] | None = None,
) -> str:
    root = (root or location(source)).resolve()
    if not root.is_dir():
        raise ValueError("skill 仓库不存在，请检查配置的仓库路径")
    try:
        result = subprocess.run(
            ["git", "-c", f"safe.directory={root}", *args],
            cwd=root,
            capture_output=True,
            timeout=60,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("读取 Git 仓库超时，请检查网站到仓库的网络和访问授权") from exc
    if result.returncode:
        raise ValueError("无法读取知识仓库版本；请更新本地仓库缓存并核对正式分支配置")
    return result.stdout.decode("utf-8")


def resolve(
    ref: str,
    *,
    root: Path | None = None,
    source: dict[str, Any] | None = None,
) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/\-]*", ref):
        raise ValueError("知识仓库版本格式无效")
    return git("rev-parse", "--verify", f"{ref}^{{commit}}", root=root, source=source).strip()


def snapshot(
    ref: str,
    *,
    root: Path | None = None,
    complete: bool = False,
    source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if source and source.get("kind") == "upload":
        from . import pack

        result = pack.snapshot(source)
        if ref not in (result["commit"], source.get("commit"), "uploaded"):
            raise ValueError("所选版本与上传基线不一致")
        return result
    commit = resolve(ref, root=root, source=source)
    entries = git("ls-tree", "-rz", commit, root=root, source=source).split("\0")
    files: dict[str, str] = {}
    executable: list[str] = []
    total = 0
    for entry in entries:
        if not entry:
            continue
        header, path = entry.split("\t", 1)
        mode, kind, oid = header.split()
        included = allowed(path, source=source)
        if complete:
            pure = PurePosixPath(path)
            relative = path.removeprefix(prefix(source))
            included = path.startswith(prefix(source)) and (
                relative == "AGENTS.md" or relative.startswith(".agents/skills/")
            )
            if included and (
                pure.is_absolute()
                or ".." in pure.parts
                or "\\" in path
                or str(pure) != path
                or mode not in ("100644", "100755")
            ):
                raise ValueError("测试 skill 包含不支持的路径、软链接或子模块")
        if kind != "blob" or mode not in ("100644", "100755") or not included:
            continue
        size = int(git("cat-file", "-s", oid, root=root, source=source).strip())
        total += size
        if size > MAX_FILE_BYTES or total > MAX_PACK_BYTES:
            raise ValueError("知识文件超过大小限制")
        try:
            files[path] = git("cat-file", "blob", oid, root=root, source=source)
        except UnicodeDecodeError as exc:
            raise ValueError("skill 包含非 UTF-8 资源，当前测试快照不支持该文件") from exc
        if mode == "100755":
            executable.append(path)
    if (
        prefix(source) + "AGENTS.md" not in files
        or prefix(source) + PREFIX + "SKILL.md" not in files
    ):
        raise ValueError("独立知识仓库缺少 AGENTS.md 或 HPC SKILL.md")
    return {
        "commit": commit,
        "ref": ref,
        "files": files,
        "hashes": hashes(files),
        "executable": executable,
        **({"source": source} if source else {}),
    }


def package(snapshot: dict[str, Any]) -> dict[str, Any]:
    start = prefix(snapshot.get("source"))
    files = {path.removeprefix(start): text for path, text in snapshot["files"].items()}
    return {
        **snapshot,
        "files": files,
        "hashes": {
            **{
                p.removeprefix(start): h
                for p, h in snapshot.get("hashes", {}).items()
                if p in snapshot.get("binary", {})
            },
            **hashes(files),
        },
        "executable": [path.removeprefix(start) for path in snapshot.get("executable", [])],
    }


def hashes(files: dict[str, str]) -> dict[str, str]:
    return {path: hashlib.sha256(text.encode()).hexdigest() for path, text in files.items()}


def verify_commit(
    commit: str,
    ref: str,
    files: list[dict[str, Any]],
    base_commit: str,
    *,
    source: dict[str, Any] | None = None,
) -> str:
    resolved = resolve(commit, source=source)
    head = resolve(ref, source=source)
    if resolved not in set(git("rev-list", head, source=source).splitlines()):
        raise ValueError("该提交不在配置的正式分支上")
    if base_commit not in set(git("rev-list", resolved, source=source).splitlines()):
        raise ValueError("该提交不包含提案基线，请重新核对实际修改")
    current = snapshot(resolved, source=source)["files"]
    changed = set(git("diff", "--name-only", base_commit, resolved, source=source).splitlines())
    for item in files:
        if item["path"] not in changed or current.get(item["path"]) != item["updated_text"]:
            raise ValueError("实际提交与已审核内容不一致；请按实际提交生成新版本并重新审核")
    return resolved
