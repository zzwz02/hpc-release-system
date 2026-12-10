"""Immutable uploaded skill packages; only knowledge files enter this store."""

from __future__ import annotations

import base64
import difflib
import hashlib
import io
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import PurePosixPath
from typing import Any, cast

from app.core.config import settings

from . import repository


def content(pack: dict[str, Any]) -> dict[str, bytes]:
    return {
        **{p: t.encode("utf-8") for p, t in pack["files"].items()},
        **{p: base64.b64decode(v, validate=True) for p, v in pack.get("binary", {}).items()},
    }


def from_bytes(files: dict[str, bytes], modes: dict[str, int]) -> dict[str, Any]:
    text: dict[str, str] = {}
    binary: dict[str, str] = {}
    for path, data in files.items():
        try:
            text[path] = data.decode("utf-8")
        except UnicodeDecodeError:
            binary[path] = base64.b64encode(data).decode("ascii")
    for path in ("AGENTS.md", repository.PREFIX + "SKILL.md"):
        if not text.get(path, "").strip():
            raise ValueError(
                "Skill 包必须包含 UTF-8 的 AGENTS.md 和 .agents/skills/hpc-jira-agent/SKILL.md"
            )
    return {
        "files": text,
        "binary": binary,
        "modes": modes,
        "executable": sorted(p for p, mode in modes.items() if mode & 0o111),
        "hashes": {p: hashlib.sha256(data).hexdigest() for p, data in files.items()},
    }


def read_zip(data: bytes) -> dict[str, Any]:
    if len(data) > repository.MAX_PACK_BYTES:
        raise ValueError("Skill ZIP 不能超过 8 MiB")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("请上传有效的 ZIP 文件") from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > 4000 or sum(e.file_size for e in entries) > repository.MAX_PACK_BYTES:
            raise ValueError("Skill 包解压后不能超过 8 MiB 或 4000 个条目")
        names = [e.filename for e in entries if not e.is_dir()]
        roots = [
            n.removesuffix("AGENTS.md")
            for n in names
            if n == "AGENTS.md" or n.endswith("/AGENTS.md")
        ]
        roots = [p for p in roots if p + repository.PREFIX + "SKILL.md" in names]
        if len(roots) != 1:
            raise ValueError("ZIP 中应有一份 AGENTS.md 和 .agents/skills；允许外层有一个包目录")
        start = roots[0]
        if start and len(PurePosixPath(start).parts) != 1:
            raise ValueError("ZIP 包目录层级过深，请直接打包 AGENTS.md 和 .agents/skills")
        files: dict[str, bytes] = {}
        modes: dict[str, int] = {}
        for entry in entries:
            path = PurePosixPath(entry.filename.rstrip("/"))
            mode = entry.external_attr >> 16
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in entry.filename
                or str(path) != entry.filename.rstrip("/")
                or entry.flag_bits & 1
            ):
                raise ValueError("ZIP 包含不安全的路径或加密文件")
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("Skill 包不支持软链接或特殊文件")
            if entry.is_dir():
                continue
            name = entry.filename.removeprefix(start)
            if not entry.filename.startswith(start) or not repository.allowed(name, complete=True):
                raise ValueError("ZIP 仅允许 AGENTS.md 和 .agents/skills 下的知识文件")
            if (
                name in files
                or any(p in (".git", "__pycache__") for p in path.parts)
                or path.name in (".env", "auth.json")
                or path.suffix == ".pyc"
            ):
                raise ValueError("ZIP 包含重复文件、缓存或授权配置，请移除后上传")
            if entry.file_size > repository.MAX_FILE_BYTES:
                raise ValueError("单个 Skill 文件不能超过 512 KiB")
            files[name] = archive.read(entry)
            modes[name] = (mode & 0o777) or 0o644
        if any(str(parent) in files for name in files for parent in PurePosixPath(name).parents):
            raise ValueError("ZIP 中有文件与目录重名，请检查目录结构")
        return from_bytes(files, modes)


def digest(pack: dict[str, Any]) -> str:
    files = content(pack)
    modes = pack.get("modes") or {
        p: 0o755 if p in pack.get("executable", []) else 0o644 for p in files
    }
    return hashlib.sha256(
        json.dumps(
            [
                [p, hashlib.sha256(v).hexdigest(), modes.get(p, 0o644)]
                for p, v in sorted(files.items())
            ],
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def save(pack: dict[str, Any]) -> str:
    files = content(pack)
    pack = from_bytes(
        files,
        {
            p: pack.get("modes", {}).get(p, 0o755 if p in pack.get("executable", []) else 0o644)
            for p in files
        },
    )
    key = digest(pack)
    root = settings.jira_agent_data_dir / "skill-packages"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        path = stream.name
        stream.write(json.dumps(pack, ensure_ascii=False).encode())
    os.replace(path, root / (key + ".json"))
    return key


def load(key: str) -> dict[str, Any]:
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("Skill 包标识无效")
    pack = cast(
        dict[str, Any],
        json.loads((settings.jira_agent_data_dir / "skill-packages" / (key + ".json")).read_text()),
    )
    if digest(pack) != key:
        raise ValueError("Skill 包校验失败，请重新上传")
    return pack


def snapshot(source: dict[str, Any]) -> dict[str, Any]:
    pack = load(source["pack_id"])
    return {**pack, "commit": "upload:" + source["pack_id"], "ref": "uploaded", "source": source}


def download(pack: dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, data in sorted(content(pack).items()):
            entry = zipfile.ZipInfo(path)
            entry.create_system = 3
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = (
                stat.S_IFREG
                | pack.get("modes", {}).get(
                    path, 0o755 if path in pack.get("executable", []) else 0o644
                )
            ) << 16
            archive.writestr(entry, data)
    return buffer.getvalue()


def compare(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    old, new = content(before), content(after)
    changes: list[dict[str, Any]] = []
    for path in sorted(old.keys() | new.keys()):
        mode = before.get("modes", {}).get(path, 0o644)
        changed_mode = mode != after.get("modes", {}).get(path, 0o644)
        if old.get(path) == new.get(path) and not changed_mode:
            continue
        text = path not in before.get("binary", {}) and path not in after.get("binary", {})
        diff = (
            "".join(
                difflib.unified_diff(
                    before["files"].get(path, "").splitlines(True),
                    after["files"].get(path, "").splitlines(True),
                    fromfile="当前部署/" + path,
                    tofile="上传或候选/" + path,
                )
            )
            if text
            else ""
        )
        changes.append(
            {
                "path": path,
                "status": "added"
                if path not in old
                else "deleted"
                if path not in new
                else "modified",
                "diff": diff,
                "binary": not text,
                "mode_changed": changed_mode,
            }
        )
    return changes
