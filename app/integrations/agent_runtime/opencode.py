"""OpenCode native HTTP/PTY client, adapted to the website's execution events.

No model or filesystem proxy is installed on the execution host. Authentication
must be provisioned for this backend; browser cookies are never imported. The
native HTTP contract is pinned to the AI Factory 1.18.30 pilot. In particular,
result files, not assistant prose or /file/content, carry deliverable bytes.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gzip
import hashlib
import json
import posixpath
import re
import secrets
import shlex
import ssl
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import websockets

from .codex_app_server import CodexAppServerError, CodexTransportError
from .result_schema import check as check_result_schema
from .usage_parser import opencode_usage

_MAX_BYTES = 64 * 1024 * 1024
_POLL_SECONDS = 1.0
_SNAPSHOT_HELPER = (
    Path(__file__).parents[2] / "resources/jira_agent/restore_snapshot.py"
).read_text()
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
    def __init__(self, path, code):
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


def _variant_names(model):
    variants = model.get("variants")
    if not isinstance(variants, dict):
        return []
    return [
        name
        for name, options in variants.items()
        if isinstance(name, str)
        and name
        and name != "default"
        and isinstance(options, dict)
        and not options.get("disabled")
    ]


def _default_effort(model):
    options = model.get("options") or {}
    for key in ("reasoningEffort", "effort"):
        if options.get(key) in _variant_names(model):
            return options[key]
    return "default"


class OpenCodeClient:
    supports_steer = False  # prompt_async has no atomic expected-turn guard.

    def __init__(
        self,
        url: str,
        *,
        directory: str,
        agent: str,
        provider: str,
        model: str,
        auth_type: str,
        token: str = "",
        username: str = "",
        public_key_path: str = "",
        password: str = "",
        ca_file: str = "",
        file_root: str = "",
        request_timeout: float = 60,
        open_timeout: float = 15,
        client_name: str = "",
        ca_pem: str = "",
        **kwargs,
    ):
        self.url, self.directory = url.rstrip("/"), directory
        self._snapshot_cache = posixpath.join(directory, ".jira-test-pack-cache-v1")
        self.file_root = file_root or directory
        self.agent, self.provider, self.model = agent, provider, model
        self.public_key_path = public_key_path
        self.request_timeout, self.open_timeout = request_timeout, open_timeout
        self._headers = {}
        if auth_type == "bearer":
            self._headers["Authorization"] = "Bearer " + token
        elif auth_type == "basic":
            self._headers["Authorization"] = (
                "Basic " + base64.b64encode((username + ":" + password).encode()).decode()
            )
        else:
            raise CodexAppServerError("OpenCode 需要已获平台支持的后台认证配置")
        try:
            self._tls = ssl.create_default_context(cafile=ca_file or None)
            if ca_pem:
                self._tls.load_verify_locations(cadata=ca_pem)
        except (OSError, ssl.SSLError) as exc:
            raise CodexAppServerError("OpenCode CA 文件不可用") from exc
        self._http = httpx.AsyncClient(
            verify=self._tls, headers=self._headers, follow_redirects=False, timeout=request_timeout
        )
        self._session = None
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._poller = None
        self._processes: dict[str, Any] = {}
        self._seen: dict[str, Any] = {}
        self._closed = False
        self._requests: dict[str, Any] = {}

    async def __aenter__(self):
        try:
            await self.connect()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *args):
        await self.close()

    async def _api(self, method, path, body=None, *, directory=None, headers=None):
        try:
            response = await self._http.request(
                method,
                self.url + path,
                params={"directory": directory or self.directory},
                json=body,
                headers=headers,
            )
        except httpx.TransportError as exc:
            # Do not include response bodies, cookies, headers or credential URLs.
            raise CodexTransportError("OpenCode 网络请求失败：" + type(exc).__name__) from exc
        if response.is_redirect or response.status_code in (401, 403):
            raise CodexAppServerError(
                "OpenCode 后台认证未通过（HTTP "
                + str(response.status_code)
                + "）；公司 CA 仅解决证书信任，SSO 登录会话不能自动供网站后台使用"
            )
        if not response.is_success:
            raise CodexAppServerError(f"OpenCode {method} {path} 失败：HTTP {response.status_code}")
        if response.status_code == 204:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise CodexAppServerError(
                "OpenCode 未返回 JSON；请检查后台入口是否跳到登录页面"
            ) from exc

    async def connect(self):
        result = await self._api("GET", "/global/health")
        if not isinstance(result, dict) or result.get("healthy") is not True:
            raise CodexAppServerError("OpenCode 健康检查未通过")
        return result

    async def close(self):
        self._closed = True
        if self._poller:
            self._poller.cancel()
            await asyncio.gather(self._poller, return_exceptions=True)
        for pid in list(self._processes):
            await self.terminate_process(pid)
        await self._http.aclose()

    async def next_event(self, timeout=None):
        try:
            event = await asyncio.wait_for(self._events.get(), timeout)
        except TimeoutError:
            return None
        if isinstance(event, Exception):
            raise event
        return event

    async def _pty(self, command, args):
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
            ws = await websockets.connect(
                url,
                additional_headers=self._headers,
                max_size=_MAX_BYTES,
                open_timeout=self.open_timeout,
                **({"ssl": self._tls} if url.startswith("wss:") else {}),
            )
            return pid, ws
        except BaseException as exc:
            with contextlib.suppress(Exception):
                await self._api("DELETE", f"/pty/{pid}")
            if isinstance(exc, (asyncio.CancelledError, CodexAppServerError)):
                raise
            raise CodexTransportError("OpenCode PTY 连接失败：" + type(exc).__name__) from exc

    @staticmethod
    def _frame(raw):
        # Native PTY control frames start with NUL. They are cursor metadata.
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        return "" if text.startswith("\0") else text

    async def exec_command(self, argv, *, timeout_ms, input_data=b""):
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

    async def _python(self, script, *args):
        result = await self.exec_command(["python3", "-c", script, *args], timeout_ms=120000)
        if result["exitCode"]:
            raise CodexAppServerError(
                "OpenCode 文件操作失败（退出码 " + str(result["exitCode"]) + "）"
            )
        return result["stdout"]

    async def create_directory(self, path):
        await self._python(
            "import pathlib,sys;pathlib.Path(sys.argv[1]).mkdir(parents=True,exist_ok=True)", path
        )

    async def remove_directory(self, path):
        await self._python(
            "import pathlib,shutil,sys;p=pathlib.Path(sys.argv[1]);"
            "p.unlink() if p.is_symlink() else shutil.rmtree(p) if p.exists() else None",
            path,
        )

    async def write_file(self, path, data):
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

    async def restore_snapshot(self, workspace, files, executable, *, on_upload=None):
        """Restore frozen text files with one cache probe and at most one upload."""
        if set(executable) - files.keys():
            raise CodexAppServerError("知识包可执行文件不在快照中")
        manifest = {
            name: {
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "mode": 0o744 if name in executable else 0o644,
            }
            for name, text in files.items()
        }
        key = hashlib.sha256(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        payload = {
            "workspace": workspace,
            "cache_root": self._snapshot_cache,
            "manifest": manifest,
            "key": key,
        }

        async def restore():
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

    async def read_file(self, path):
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

    async def start_process(self, process_id, argv, *, timeout_ms, rows=24, cols=120):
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
        future = asyncio.get_running_loop().create_future()
        self._processes[process_id] = (pid, ws, future, None)

        async def read():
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

    def _process_output(self, pid, text):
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

    async def write_process(self, process_id, data):
        await self._processes[process_id][1].send(data.decode("utf-8"))

    async def terminate_process(self, process_id):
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

    async def connection_info(self):
        paths, agents, config, providers = await asyncio.gather(
            *[self._api("GET", path) for path in ("/path", "/agent", "/config", "/provider")]
        )
        available = {
            p["id"]: p
            for p in providers.get("all", [])
            if p.get("id") in providers.get("connected", []) and p.get("models")
        }
        provider, _, model = (config.get("model") or "").partition("/")
        if not available:
            raise CodexAppServerError("OpenCode 尚未配置可用模型，请先在该服务配置模型授权")
        provider = provider if provider in available else next(iter(available))
        models = available[provider]["models"]
        model = model if model in models else providers.get("default", {}).get(provider)
        model = model if model in models else next(iter(models))
        names = [
            a["name"]
            for a in agents
            if isinstance(a, dict)
            and a.get("name")
            and not a.get("hidden")
            and a.get("mode") != "subagent"
        ]
        if not names:
            raise CodexAppServerError("OpenCode 未返回可用于任务的 Agent")
        return {
            "directory": paths.get("directory") or "",
            "agents": names,
            "provider": provider,
            "model": model,
        }

    async def model_settings(self, cwd):
        response = await self._api("GET", "/provider", directory=cwd)
        config = await self._api("GET", "/config", directory=cwd)
        configured_provider, _, configured_model = (config.get("model") or "").partition("/")
        return {
            "provider": self.provider,
            "model": self.model,
            "effort": "default",
            "providers": {
                p["id"]: {
                    "name": "MetaX LLM" if p["id"] == "litellm" else p.get("name") or p["id"],
                    "default_model": configured_model if p["id"] == configured_provider else "",
                }
                for p in response["all"]
                if p["id"] in response["connected"]
            },
        }

    async def list_models(self):
        response = await self._api("GET", "/provider")
        provider = next((p for p in response["all"] if p["id"] == self.provider), None)
        if not provider or self.provider not in response["connected"]:
            raise CodexAppServerError("OpenCode 配置的模型服务商未连接")
        return [
            {
                "model": key,
                "provider": p["id"],
                "displayName": value.get("name") or key,
                "isDefault": response.get("default", {}).get(p["id"]) == key,
                "defaultReasoningEffort": _default_effort(value),
                "supportedReasoningEfforts": [
                    {"reasoningEffort": "default", "description": "由 OpenCode 模型配置决定"},
                    *[
                        {"reasoningEffort": variant, "description": "OpenCode 模型档位：" + variant}
                        for variant in _variant_names(value)
                    ],
                ],
            }
            for p in response["all"]
            if p["id"] in response["connected"]
            for key, value in p["models"].items()
        ]

    async def reload_skills(self, directory):
        await self._api("POST", "/instance/dispose", directory=directory)

    async def list_skills(self, directory):
        return await self._api("GET", "/skill", directory=directory)

    async def start_thread(
        self, *, cwd, developer_instructions="", model="", model_provider="", **kwargs
    ):
        readonly = bool(kwargs.get("read_only"))
        if kwargs.get("tools") and not readonly:
            raise CodexAppServerError("网站材料工具仅用于只读审阅任务")
        self.directory = cwd
        self.file_root = cwd
        meta = {
            "instructions": developer_instructions,
            "provider": model_provider or self.provider,
            "model": model or self.model,
            "turns": {},
            **({"read_only": True, "tools": kwargs.get("tools") or []} if readonly else {}),
        }
        self._session = await self._api(
            "POST",
            "/session",
            {
                "title": posixpath.basename(cwd),
                "agent": self.agent,
                "metadata": {"jira_website": meta},
                "permission": (
                    [
                        {"permission": "*", "pattern": "*", "action": "deny"},
                        *[
                            {"permission": name, "pattern": cwd + "/*", "action": "allow"}
                            for name in ("read", "glob", "grep", "list")
                        ],
                        *[
                            {"permission": name, "pattern": "*", "action": "allow"}
                            for name in [
                                *[tool["name"] for tool in kwargs.get("tools", [])],
                                "submit_review",
                            ]
                        ],
                    ]
                    if readonly
                    else [
                        {"permission": name, "pattern": "*", "action": action}
                        for action, names in [
                            ("allow", ["bash", "edit", "read", "glob", "grep", "list", "skill"]),
                            (
                                "deny",
                                ["external_directory", "webfetch", "websearch", "question", "task"],
                            ),
                        ]
                        for name in names
                    ]
                ),
            },
        )
        return self._thread_view({})

    def _thread_view(self, statuses):
        session = self._session
        meta = session.get("metadata", {}).get("jira_website", {})
        return {
            "id": session["id"],
            "effective_model_provider": meta.get("provider", ""),
            "status": {"type": "active" if session["id"] in statuses else "idle"},
        }

    async def resume_thread(self, thread_id, *, model="", model_provider="", **kwargs):
        self._session = await self._api("GET", f"/session/{thread_id}")
        self.directory = self._session["directory"]
        self.file_root = self.directory
        meta = self._session.get("metadata", {}).get("jira_website")
        if not isinstance(meta, dict):
            raise CodexAppServerError("OpenCode 会话缺少网站绑定信息，不能接管其他会话")
        if model_provider and model_provider != meta["provider"]:
            raise CodexAppServerError("OpenCode 会话模型服务商不一致")
        return self._thread_view(await self._api("GET", "/session/status"))

    async def archive_thread(self, thread_id):
        await self._api(
            "PATCH", f"/session/{thread_id}", {"time": {"archived": int(time.time() * 1000)}}
        )

    async def start_turn(
        self, thread_id, text, *, output_schema=None, model="", effort="", **kwargs
    ):
        await self.resume_thread(thread_id)
        if thread_id in await self._api("GET", "/session/status"):
            raise CodexAppServerError("OpenCode 会话仍在运行，不能重复提交")
        meta = self._session["metadata"]["jira_website"]
        selected_model = model or meta["model"]
        if effort not in ("", "default"):
            catalog = await self._api("GET", "/provider")
            provider = next(
                (
                    p
                    for p in catalog["all"]
                    if p["id"] == meta["provider"] and p["id"] in catalog["connected"]
                ),
                None,
            )
            selected = (provider or {}).get("models", {}).get(selected_model, {})
            if effort not in _variant_names(selected):
                raise CodexAppServerError("OpenCode 所选模型不支持该推理档位，请刷新模型列表")
        mid = "msg_" + f"{int(time.time() * 1000):012x}" + secrets.token_hex(8)
        result_path = f"artifacts/results/{mid}.json"
        await self.write_file(
            self.directory + "/HANDOFF.md", (meta["instructions"] + "\n\n" + text).encode()
        )
        meta["turns"][mid] = {
            "result_path": result_path,
            "started": time.time(),
            "schema": output_schema or {},
        }
        await self._api("PATCH", f"/session/{thread_id}", {"metadata": self._session["metadata"]})
        instruction = (
            "\n\n本轮交付：将最终 JSON 结论写入 "
            + result_path
            + "，同时更新 artifacts/result.json 供知识包校验器检查。必须是本轮新结果，"
            "不能只在聊天中回复。"
        )
        if output_schema:
            instruction += "\n结果必须满足以下 schema：\n" + json.dumps(
                output_schema, ensure_ascii=False
            )
        if meta.get("read_only"):
            from . import opencode_review

            tools = [
                *meta.get("tools", []),
                {
                    "name": "submit_review",
                    "description": "完成审阅后提交本轮 JSON 结论。",
                    "inputSchema": output_schema,
                },
            ]
            for tool in tools:
                await self.write_file(
                    self.directory + "/.opencode/tools/" + tool["name"] + ".ts",
                    opencode_review.source(
                        tool, self.directory, result_path if tool["name"] == "submit_review" else ""
                    ),
                )
            await self.create_directory(self.directory + "/.jira-tools/replies")
            await self.create_directory(self.directory + "/artifacts/results")
            await self.reload_skills(self.directory)
            available = await self._api("GET", "/experimental/tool/ids")
            if not all(tool["name"] in available for tool in tools):
                raise CodexAppServerError("OpenCode 未加载本任务的材料读取或结论提交工具")
            instruction = "\n\n通过材料工具按需读取证据，完成后调用 submit_review 提交结论。"
        await self._api(
            "POST",
            f"/session/{thread_id}/prompt_async",
            {
                "messageID": mid,
                "agent": self.agent,
                "model": {"providerID": meta["provider"], "modelID": selected_model},
                **({"variant": effort} if effort not in ("", "default") else {}),
                "system": meta["instructions"],
                "parts": [{"type": "text", "text": text + instruction}],
            },
        )
        self._watch(thread_id, mid)
        return {"id": mid, "status": "inProgress"}

    async def respond_tool(self, request_id, response):
        if request_id not in self._requests:
            raise CodexAppServerError("材料请求不属于当前会话")
        directory = self._requests[request_id]
        content = []
        for index, item in enumerate(response.get("contentItems", [])):
            if item.get("type") == "inputText":
                content.append(item.get("text", ""))
            elif item.get("type") == "inputImage":
                url = item.get("imageUrl") or item.get("image_url", "")
                if not url.startswith("data:image/") or ";base64," not in url:
                    raise CodexAppServerError("材料图片格式不受支持")
                name = "/.jira-materials/" + request_id + "-" + str(index) + ".png"
                await self.write_file(
                    directory + name, base64.b64decode(url.split(";base64,", 1)[1], validate=True)
                )
                content.append("图片材料：请用 read 工具读取 " + directory + name)
        await self.write_file(
            directory + "/.jira-tools/replies/" + request_id + ".json",
            json.dumps(
                {"success": response.get("success", False), "content": content}, ensure_ascii=False
            ).encode(),
        )

    async def steer_turn(self, *args):
        raise CodexAppServerError("OpenCode 当前不支持运行中追加，请等本轮结束后发送下一轮")

    async def interrupt_turn(self, thread_id, turn_id):
        await self._api("POST", f"/session/{thread_id}/abort")
        self._watch(thread_id, turn_id)

    async def read_session_usage(self, thread_id):
        """Read retained accounting only; never start/resume a model generation."""
        await self.resume_thread(thread_id)
        messages = await self._api("GET", f"/session/{thread_id}/message")
        bound = self._session["metadata"]["jira_website"]["turns"]
        users = [
            m["info"]["id"]
            for m in messages
            if m["info"]["role"] == "user" and m["info"]["id"] in bound
        ]
        usage = opencode_usage(messages, bound)
        busy = thread_id in await self._api("GET", "/session/status")
        return {"usage": usage, "remote_turn_id": users[-1] if users else "", "busy": busy}

    async def list_turns(self, thread_id, *, limit=1, items_view="full"):
        await self.resume_thread(thread_id)
        # Read activity first: an older message snapshot followed by a newer
        # idle status can misclassify a just-completed turn as interrupted.
        # A stale busy status only defers completion to the next poll.
        busy = thread_id in await self._api("GET", "/session/status")
        messages = await self._api("GET", f"/session/{thread_id}/message")
        meta = self._session["metadata"]["jira_website"]
        users = [
            m for m in messages if m["info"]["role"] == "user" and m["info"]["id"] in meta["turns"]
        ]
        usage = opencode_usage(messages, meta["turns"])
        turns = []
        for user in reversed(users[-limit:]):
            uid = user["info"]["id"]
            assistants = [
                m
                for m in messages
                if m["info"].get("parentID") == uid and m["info"]["role"] == "assistant"
            ]
            info = assistants[-1]["info"] if assistants else {}
            error = info.get("error")
            complete = bool(info.get("time", {}).get("completed")) and info.get("finish") not in (
                "tool-calls",
                "unknown",
                None,
            )
            status = (
                ("interrupted" if (error or {}).get("name") == "MessageAbortedError" else "failed")
                if error
                else (
                    "completed"
                    if complete
                    else "inProgress"
                    if busy or not assistants
                    else "interrupted"
                )
            )
            items = [
                item
                for message in assistants
                for part in message.get("parts", [])
                if (item := self._item(part)) is not None
            ]
            failure_kind = ""
            if status == "completed":
                # A busy snapshot can precede the final message/file becoming visible.
                if busy and uid == users[-1]["info"]["id"]:
                    status = "inProgress"
                else:
                    # Missing/invalid output is a terminal response failure, not a
                    # failure to list the session. Preserve items and allow resume.
                    result_path = meta["turns"][uid]["result_path"]
                    try:
                        result = await self.read_file(self.directory + "/" + result_path)
                        text = result.decode("utf-8")
                        check_result_schema(json.loads(text), meta["turns"][uid].get("schema", {}))
                    except OpenCodeFileError as exc:
                        if exc.code != "missing":
                            raise
                        error = {
                            "data": {
                                "message": "OpenCode 已结束，但未生成本轮结论文件："
                                + result_path
                                + "；可继续原会话补充结论"
                            }
                        }
                        status, failure_kind = "failed", "response"
                    except ValueError:
                        error = {
                            "data": {
                                "message": "OpenCode 本轮结论文件不符合约定的 JSON 格式或字段："
                                + result_path
                                + "；可继续原会话修正结论"
                            }
                        }
                        status, failure_kind = "failed", "response"
                    else:
                        items.append({"id": uid + ":result", "type": "agentMessage", "text": text})
            turns.append(
                {
                    "id": uid,
                    "status": status,
                    "startedAt": user["info"]["time"]["created"] / 1000,
                    "items": items,
                    "failure_kind": failure_kind,
                    "sessionUsage": usage,
                    "error": {"message": (error or {}).get("data", {}).get("message", "")},
                }
            )
            if status == "inProgress":
                self._watch(thread_id, uid)
        return turns

    def _item(self, part):
        common = {"id": part.get("id", "")}
        kind = part.get("type")
        if kind == "text":
            return {**common, "type": "agentMessage", "text": part.get("text", "")}
        if kind == "reasoning":
            return None
        if kind == "tool":
            state = part.get("state") or {}
            if part.get("tool") == "bash":
                times = state.get("time") or {}
                return {
                    **common,
                    "type": "commandExecution",
                    "command": (state.get("input") or {}).get("command", ""),
                    "cwd": self.directory,
                    "status": "inProgress"
                    if state.get("status") in ("pending", "running")
                    else "completed",
                    "aggregatedOutput": state.get("output") or state.get("error") or "",
                    "exitCode": (state.get("metadata") or {}).get("exit"),
                    "durationMs": times.get("end", 0) - times.get("start", 0)
                    if "end" in times
                    else None,
                }
            return {**common, "type": part.get("tool", "tool"), "state": state}
        return None

    def _watch(self, thread_id, turn_id):
        if self._poller and not self._poller.done():
            return

        async def poll():
            try:
                while not self._closed:
                    turns = await self.list_turns(thread_id)
                    target = next((t for t in turns if t["id"] == turn_id), None)
                    if target:
                        if target.get("sessionUsage") is not None:
                            self._events.put_nowait(
                                {
                                    "method": "session/usage",
                                    "params": {
                                        "threadId": thread_id,
                                        "turnId": turn_id,
                                        "usage": target["sessionUsage"],
                                    },
                                }
                            )
                        for item in target["items"]:
                            digest = json.dumps(item, sort_keys=True)
                            if self._seen.get(item["id"]) == digest:
                                continue
                            self._seen[item["id"]] = digest
                            state = item.get("state") or {}
                            request = (state.get("metadata") or {}).get("jira_request", "")
                            tools = self._session["metadata"]["jira_website"].get("tools", [])
                            if (
                                item["type"] in {tool["name"] for tool in tools}
                                and state.get("status") == "running"
                                and re.fullmatch(r"[a-f0-9-]{36}", request)
                                and request not in self._requests
                            ):
                                self._requests[request] = self.directory
                                self._events.put_nowait(
                                    {
                                        "id": request,
                                        "method": "item/tool/call",
                                        "params": {
                                            "threadId": thread_id,
                                            "turnId": turn_id,
                                            "callId": request,
                                            "tool": item["type"],
                                            "arguments": state.get("input"),
                                        },
                                    }
                                )
                            method = (
                                "item/started"
                                if item.get("status") == "inProgress"
                                else "item/completed"
                            )
                            self._events.put_nowait(
                                {
                                    "method": method,
                                    "params": {
                                        "threadId": thread_id,
                                        "turnId": turn_id,
                                        "item": item,
                                    },
                                }
                            )
                        if target["status"] != "inProgress":
                            self._events.put_nowait(
                                {
                                    "method": "turn/completed",
                                    "params": {"threadId": thread_id, "turn": target},
                                }
                            )
                            return
                    await asyncio.sleep(_POLL_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._events.put_nowait(
                    exc
                    if isinstance(exc, CodexAppServerError)
                    else CodexAppServerError("OpenCode 结果回读失败：" + type(exc).__name__)
                )

        self._poller = asyncio.create_task(poll())

    async def request(self, method, params, **kwargs):
        # Two existing read-only consumers still use this low-level interface.
        if method == "command/exec":
            return await self.exec_command(
                params["command"], timeout_ms=params.get("timeoutMs", 30000)
            )
        if method == "thread/read":
            thread = await self.resume_thread(params["threadId"])
            return {"thread": {"modelProvider": thread["effective_model_provider"]}}
        raise CodexAppServerError("OpenCode 不支持此执行操作：" + method)
