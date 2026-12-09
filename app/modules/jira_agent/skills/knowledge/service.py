"""Read a consistent project skill snapshot from the analysis app-server."""

from __future__ import annotations

import asyncio
import base64
import json
import posixpath
from typing import Any, cast

from app.core.timeutil import beijing_timestamp
from app.integrations.agent_runtime import jira_executor

from . import repository

# A fixed read-only command. No user input is interpolated into executable text.
_READ_PACK = r"""
import base64, json, pathlib, sys
root = pathlib.Path(sys.argv[1]).resolve()
archive = sys.argv[2] == 'archive'
complete = sys.argv[2] != 'reference'
if (root / 'AGENTS.md').is_symlink() and (root / '.agents').is_symlink():
    identity = (root / 'AGENTS.md').resolve()
    shared = identity.parent
    if (
        identity.name == 'AGENTS.md'
        and (shared / '.agents').resolve() == (root / '.agents').resolve()
    ):
        root = shared
def read():
    files = {}
    executable = []
    modes = {}
    size = 0
    paths = [root / 'AGENTS.md'] + sorted((root / '.agents/skills').rglob('*'))
    for path in paths:
        if '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        if archive and ('.git' in path.parts or path.name in ('.env', 'auth.json')):
            continue
        if path.is_symlink():
            if complete:
                raise RuntimeError('skill symlinks are not supported')
            continue
        if not path.is_file() or (not complete and path.suffix not in ('.md', '.py', '.sh')):
            continue
        if not path.resolve().is_relative_to(root):
            continue
        data = path.read_bytes()
        size += len(data)
        if len(data) > 524288 or size > 8388608:
            raise RuntimeError('knowledge pack too large')
        name = path.relative_to(root).as_posix()
        files[name] = base64.b64encode(data).decode('ascii') if archive else data.decode('utf-8')
        if archive:
            modes[name] = path.stat().st_mode & 0o777
        if path.stat().st_mode & 0o111:
            executable.append(path.relative_to(root).as_posix())
    return files, executable, modes
for attempt in range(3):
    first = read()
    second = read()
    if first == second:
        version = root / '.skill-version.json'
        metadata = (
            json.loads(version.read_text())
            if version.is_file() and not version.is_symlink()
            else {}
        )
        print(
            json.dumps(
                {
                    'files': first[0],
                    'executable': first[1],
                    'modes': first[2],
                    'deployed_commit': metadata.get('commit', ''),
                    'root': str(root),
                },
                ensure_ascii=False,
            )
        )
        break
else:
    raise RuntimeError('knowledge pack changed during collection')
"""


async def _read(config: Any, mode: str) -> dict[str, Any]:
    root = posixpath.dirname(config.workspace_root.rstrip("/"))
    async with jira_executor.create_client(config, client_name="knowledge_snapshot") as client:
        result = await client.request(
            "command/exec",
            {
                "command": ["python3", "-c", _READ_PACK, root, mode],
                "timeoutMs": 30000,
                "disableOutputCap": True,
            },
            timeout=60,
        )
    if result.get("exitCode") != 0:
        if mode != "reference":
            raise ValueError("分析服务 skill 采集失败，请重试")
        raise ValueError("分析服务 skill 采集失败；可重试或明确选择仅参考仓库版本")
    try:
        raw = json.loads(result.get("stdout") or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("分析服务 skill 快照不完整，无法使用；请重试采集") from exc
    data = cast(dict[str, Any], raw)
    files = data.get("files") or {}
    if "AGENTS.md" not in files or repository.PREFIX + "SKILL.md" not in files:
        raise ValueError("分析服务返回的知识包不完整")
    if any(not repository.allowed(path, complete=mode != "reference") for path in files):
        raise ValueError("分析服务返回了知识目录以外的文件")
    executable = data.get("executable", [])
    if any(path not in files for path in executable):
        raise ValueError("分析服务返回的脚本路径无效")
    return data


async def capture(config: Any, *, complete: bool = False) -> dict[str, Any]:
    if complete:
        from . import pack as knowledge_pack

        data = await _read(config, "archive")
        pack = knowledge_pack.from_bytes(
            {p: base64.b64decode(v, validate=True) for p, v in data["files"].items()}, data["modes"]
        )
        return {
            **pack,
            "server": config.endpoint,
            "captured_at": beijing_timestamp(),
            "deployed_commit": data.get("deployed_commit", ""),
        }
    data = await _read(config, "reference")
    files = data["files"]
    return {
        "executable": data.get("executable", []),
        "files": files,
        "hashes": repository.hashes(files),
        "server": config.endpoint,
        "captured_at": beijing_timestamp(),
        "deployed_commit": data.get("deployed_commit") or "",
    }


async def download(config: Any) -> bytes:
    from . import pack as knowledge_pack

    return await asyncio.to_thread(knowledge_pack.download, await capture(config, complete=True))
