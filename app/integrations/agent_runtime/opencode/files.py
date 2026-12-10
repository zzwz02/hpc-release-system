"""OpenCode workspace file transfer, directory management, and snapshot restoration."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from app.core.config import PROJECT_ROOT

from ..codex_app_server import CodexAppServerError

_SNAPSHOT_HELPER = (PROJECT_ROOT / "app/resources/jira_agent/restore_snapshot.py").read_text()

# Return a fixed error code, never raw stderr or file contents in error messages.
_READ_FILE_HELPER = r"""
import base64,json,pathlib,stat,sys
def fail(code):
 print(json.dumps({'error':code}));sys.exit(1)
try:
 p=pathlib.Path(sys.argv[1]);root=pathlib.Path(sys.argv[2]).resolve()
 if not (p.resolve().is_relative_to(root) or str(p)==sys.argv[3]):fail('outside')
 info=p.stat()
 if not stat.S_ISREG(info.st_mode):fail('not_file')
 if info.st_size>33554432:fail('too_large')
 with p.open('rb') as f:data=f.read(33554433)
 if len(data)>33554432:fail('too_large')
 print(base64.b64encode(data).decode())
except FileNotFoundError:fail('missing')
except PermissionError:fail('permission')
except OSError:fail('io')
"""


class OpenCodeFileError(CodexAppServerError):
    def __init__(self, path: str, code: str) -> None:
        self.code = code
        reason = {
            "missing": "文件不存在",
            "permission": "没有读取权限",
            "outside": "超出允许读取范围",
            "not_file": "不是普通文件",
            "too_large": "文件超过 32 MiB",
            "io": "文件系统读取异常",
        }.get(code, "读取命令执行失败")
        super().__init__(f"OpenCode 读取文件失败：{reason}（{path}）")


class OpenCodeFilesMixin:
    """Workspace file operations composed into :class:`OpenCodeClient`."""

    if TYPE_CHECKING:
        _snapshot_cache: str
        file_root: str
        public_key_path: str

        async def exec_command(
            self,
            argv: list[str],
            *,
            timeout_ms: int | float,
            input_data: bytes = b"",
        ) -> dict[str, Any]: ...

    async def _python(self, script: str, *args: str) -> str:
        result = await self.exec_command(["python3", "-c", script, *args], timeout_ms=120000)
        if result["exitCode"]:
            raise CodexAppServerError(
                "OpenCode 文件操作失败（退出码 " + str(result["exitCode"]) + "）"
            )
        return str(result["stdout"])

    async def create_directory(self, path: str) -> None:
        await self._python(
            "import pathlib,sys;pathlib.Path(sys.argv[1]).mkdir(parents=True,exist_ok=True)", path
        )

    async def remove_directory(self, path: str) -> None:
        await self._python(
            "import pathlib,shutil,sys;p=pathlib.Path(sys.argv[1]);"
            "p.unlink() if p.is_symlink() else shutil.rmtree(p) if p.exists() else None",
            path,
        )

    async def write_file(self, path: str, data: bytes) -> None:
        # File bytes use stdin, avoiding both canonical PTY and OS argv limits.
        result = await self.exec_command(
            [
                "python3",
                "-c",
                "import pathlib,sys;p=pathlib.Path(sys.argv[1]);"
                "p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(sys.stdin.buffer.read())",
                path,
            ],
            timeout_ms=120000,
            input_data=data,
        )
        if result["exitCode"]:
            raise CodexAppServerError("OpenCode 写入文件失败")

    async def restore_snapshot(
        self,
        workspace: str,
        files: dict[str, str],
        executable: Iterable[str],
        *,
        on_upload: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        """Restore frozen text files with one cache probe and at most one upload."""
        executable_set = set(executable)
        if executable_set - files.keys():
            raise CodexAppServerError("知识包可执行文件不在快照中")
        manifest = {
            name: {
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "mode": 0o744 if name in executable_set else 0o644,
            }
            for name, text in files.items()
        }
        key = hashlib.sha256(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        payload: dict[str, Any] = {
            "workspace": workspace,
            "cache_root": self._snapshot_cache,
            "manifest": manifest,
            "key": key,
        }

        async def restore() -> dict[str, Any]:
            result = await self.exec_command(
                ["python3", "-c", _SNAPSHOT_HELPER],
                timeout_ms=120000,
                input_data=json.dumps(payload).encode(),
            )
            if result["exitCode"]:
                raise CodexAppServerError("OpenCode 测试知识包恢复失败，未启动模型")
            try:
                value = json.loads(result["stdout"])
                assert isinstance(value, dict) and value["cache_key"] == key
                assert isinstance(value["ready"], bool)
                if value["ready"]:
                    assert value["files"] == len(files) and isinstance(value["cache_hit"], bool)
                return value
            except (ValueError, KeyError, AssertionError) as exc:
                raise CodexAppServerError("OpenCode 测试知识包恢复返回无效结果") from exc

        result = await restore()
        if not result["ready"]:
            if on_upload:
                on_upload()
            payload["archive"] = base64.b64encode(
                gzip.compress(json.dumps(files, ensure_ascii=False).encode(), mtime=0)
            ).decode()
            result = await restore()
        if not result["ready"]:
            raise CodexAppServerError("OpenCode 测试知识包尚未准备完成")
        return result

    async def read_file(self, path: str) -> bytes:
        result = await self.exec_command(
            ["python3", "-c", _READ_FILE_HELPER, path, self.file_root, self.public_key_path],
            timeout_ms=120000,
        )
        if result["exitCode"]:
            try:
                code = json.loads(result["stdout"])["error"]
            except (ValueError, KeyError, TypeError):
                code = "command"
            raise OpenCodeFileError(path, code if isinstance(code, str) else "command")
        return base64.b64decode(result["stdout"].strip(), validate=True)
