"""Native OpenCode PTY WebSocket command execution and streaming processes."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import secrets
import shlex
import ssl
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import websockets

from ..codex_app_server import CodexAppServerError, CodexTransportError

_MAX_BYTES = 64 * 1024 * 1024

# Raw mode avoids the terminal's canonical line limit and echoing uploaded data.
# The host timeout also bounds this helper if the website disappears.
_COMMAND_HELPER = r"""
import base64,json,subprocess,sys,tty
if sys.stdin.isatty(): tty.setraw(sys.stdin.fileno())
print('READY',flush=True)
p=json.loads(base64.b64decode(sys.stdin.buffer.readline()))
try:
 r=subprocess.run(p['argv'],input=base64.b64decode(p.get('stdin64','')),capture_output=True,timeout=p['timeout'])
 out={'exitCode':r.returncode,'stdout64':base64.b64encode(r.stdout).decode(),'stderr64':base64.b64encode(r.stderr).decode()}
except subprocess.TimeoutExpired as e:
 out={
  'exitCode':124,
  'stdout64':base64.b64encode(e.stdout or b'').decode(),
  'stderr64':base64.b64encode(e.stderr or b'').decode(),
 }
except Exception as e:
 out={'exitCode':127,'stdout64':'','stderr64':base64.b64encode(str(e).encode()).decode()}
print('\nRESULT:'+json.dumps(out),flush=True)
# Keep output available until the client has collected and deleted this PTY.
sys.stdin.buffer.readline()
"""


class OpenCodePtyMixin:
    """Native PTY WebSocket helpers composed into :class:`OpenCodeClient`."""

    if TYPE_CHECKING:
        url: str
        directory: str
        open_timeout: float
        _headers: dict[str, str]
        _tls: ssl.SSLContext
        _events: asyncio.Queue[dict[str, Any] | Exception]
        _processes: dict[str, Any]

        async def _api(
            self,
            method: str,
            path: str,
            body: Any = None,
            *,
            directory: str | None = None,
            headers: dict[str, str] | None = None,
        ) -> Any: ...

    async def _pty(self, command: str, args: list[str]) -> tuple[str, Any]:
        pty = await self._api(
            "POST",
            "/pty",
            {
                "command": command,
                "args": args,
                "cwd": self.directory,
                "title": "jira-website-transfer",
            },
        )
        pid = pty["id"]
        try:
            ticket = await self._api(
                "POST", f"/pty/{pid}/connect-token", headers={"x-opencode-ticket": "1"}
            )
            url = self.url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
            url += f"/pty/{pid}/connect?" + urlencode(
                {"directory": self.directory, "cursor": 0, "ticket": ticket["ticket"]}
            )
            ssl_kwargs: dict[str, Any] = {"ssl": self._tls} if url.startswith("wss:") else {}
            ws = await websockets.connect(
                url,
                additional_headers=self._headers,
                max_size=_MAX_BYTES,
                open_timeout=self.open_timeout,
                **ssl_kwargs,
            )
            return pid, ws
        except BaseException as exc:
            with contextlib.suppress(Exception):
                await self._api("DELETE", f"/pty/{pid}")
            if isinstance(exc, (asyncio.CancelledError, CodexAppServerError)):
                raise
            raise CodexTransportError("OpenCode PTY 连接失败：" + type(exc).__name__) from exc

    @staticmethod
    def _frame(raw: bytes | str) -> str:
        # Native PTY control frames start with NUL. They are cursor metadata.
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        return "" if text.startswith("\0") else text

    async def exec_command(
        self,
        argv: list[str],
        *,
        timeout_ms: int | float,
        input_data: bytes = b"",
    ) -> dict[str, Any]:
        pid, ws = await self._pty(
            "/bin/sh",
            [
                "-c",
                shlex.join(
                    [
                        "timeout",
                        "--foreground",
                        str(timeout_ms / 1000 + 20),
                        "python3",
                        "-c",
                        _COMMAND_HELPER,
                    ]
                ),
            ],
        )
        try:
            async with asyncio.timeout(timeout_ms / 1000 + 25):
                output = ""
                while "READY" not in output:
                    output += self._frame(await ws.recv())
                payload = (
                    base64.b64encode(
                        json.dumps(
                            {
                                "argv": argv,
                                "timeout": timeout_ms / 1000,
                                "stdin64": base64.b64encode(input_data).decode(),
                            }
                        ).encode()
                    ).decode()
                    + "\n"
                )
                for offset in range(0, len(payload), 16384):
                    await ws.send(payload[offset : offset + 16384])
                output = ""
                while True:
                    output += self._frame(await ws.recv())
                    if len(output) > _MAX_BYTES:
                        raise CodexAppServerError("OpenCode 命令输出超过上限")
                    if "RESULT:" not in output:
                        continue
                    tail = output.split("RESULT:", 1)[1]
                    if "\n" not in tail:
                        continue
                    result = json.loads(tail.split("\n", 1)[0])
                    return {
                        "exitCode": result["exitCode"],
                        "stdout": base64.b64decode(result["stdout64"]).decode("utf-8", "replace"),
                        "stderr": base64.b64decode(result["stderr64"]).decode("utf-8", "replace"),
                    }
        except (OSError, TimeoutError, websockets.ConnectionClosed) as exc:
            raise CodexTransportError("OpenCode PTY 命令未完成，执行状态需复核") from exc
        finally:
            await ws.close()
            with contextlib.suppress(Exception):
                await self._api("DELETE", f"/pty/{pid}")

    async def start_process(
        self,
        process_id: str,
        argv: list[str],
        *,
        timeout_ms: int | float,
        rows: int = 24,
        cols: int = 120,
    ) -> asyncio.Future[int]:
        marker = "JIRA_EXIT_" + secrets.token_hex(12) + ":"
        ready = "JIRA_READY_" + secrets.token_hex(12)
        script = (
            'stty -echo; printf "'
            + ready
            + '\\n"; read ready; '
            + shlex.join(["timeout", "--foreground", str(timeout_ms / 1000), *argv])
        )
        script += '; result=$?; printf "\\n' + marker + '%s\\n" "$result"; sleep 5'
        pid, ws = await self._pty(
            "/bin/sh",
            [
                "-c",
                shlex.join(
                    [
                        "timeout",
                        "--foreground",
                        str(timeout_ms / 1000 + 20),
                        "/bin/sh",
                        "-c",
                        script,
                    ]
                ),
            ],
        )
        try:
            await self._api("PUT", f"/pty/{pid}", {"size": {"rows": rows, "cols": cols}})
            async with asyncio.timeout(self.open_timeout):
                banner = ""
                while ready not in banner:
                    banner += self._frame(await ws.recv())
                await ws.send("start\n")
        except BaseException:
            await ws.close()
            with contextlib.suppress(Exception):
                await self._api("DELETE", f"/pty/{pid}")
            raise
        future: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self._processes[process_id] = (pid, ws, future, None)

        async def read() -> None:
            pending = ""
            try:
                async with asyncio.timeout(timeout_ms / 1000 + 20):
                    async for raw in ws:
                        pending += self._frame(raw)
                        if marker in pending:
                            before, after = pending.split(marker, 1)
                            if "\n" not in after:
                                continue
                            self._process_output(process_id, before)
                            if not future.done():
                                future.set_result(int(after.split("\n", 1)[0].strip()))
                            return
                        # Retain a possible partial end marker across frames.
                        if len(pending) > len(marker):
                            self._process_output(process_id, pending[: -len(marker)])
                            pending = pending[-len(marker) :]
                if not future.done():
                    future.set_exception(CodexTransportError("OpenCode PTY 提前关闭"))
            except Exception as exc:
                if not future.done():
                    future.set_exception(
                        CodexTransportError("OpenCode PTY 中断：" + type(exc).__name__)
                    )
            finally:
                await ws.close()
                with contextlib.suppress(Exception):
                    await self._api("DELETE", f"/pty/{pid}")

        task = asyncio.create_task(read())
        self._processes[process_id] = (pid, ws, future, task)
        return future

    def _process_output(self, pid: str, text: str) -> None:
        if text:
            self._events.put_nowait(
                {
                    "method": "command/exec/outputDelta",
                    "params": {
                        "processId": pid,
                        "stream": "stdout",
                        "deltaBase64": base64.b64encode(text.encode()).decode(),
                    },
                }
            )

    async def write_process(self, process_id: str, data: bytes) -> None:
        await self._processes[process_id][1].send(data.decode("utf-8"))

    async def terminate_process(self, process_id: str) -> None:
        entry = self._processes.pop(process_id, None)
        if entry:
            pid, ws, future, task = entry
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await ws.close()
            with contextlib.suppress(Exception):
                await self._api("DELETE", f"/pty/{pid}")
            if not future.done():
                future.set_result(1)
