"""Native HTTP/WS contract fake; PTY commands really run in temporary folders."""

import asyncio
import base64
import json
import os
import pty
import signal
import socket
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import Response

from app.core.db.registries import open_jira_agent_db
from app.core.runtime_config import ConfigError
from app.integrations import jira_executor
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError
from app.integrations.agent_runtime.opencode import OpenCodeClient
from app.modules.jira_agent.shared import group_config as jira_agent_runner
from app.modules.jira_agent.shared.domain import config as domain
from tests.jira_agent.test_jira_agent import (
    RESULT,
    _done,
    _handover,
    _latest,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)
from tests.jira_agent.test_jira_testing import (
    forbid_jira,
    start,
)
from tests.jira_agent.test_jira_testing import (
    setup as setup,
)


class NativeServer:
    def __init__(self, root):
        self.root = root
        self.sessions = {}
        self.messages = {}
        self.busy = {}
        self.ptys = {}
        self.pty_count = 0
        self.prompts = []
        self.failures = {}
        self.requests = []
        self.hold = False
        self.complete_after_message_snapshot = False
        self.redirect = False
        self.result = {"answer": "file result"}
        self.result_mode = "valid"
        self.report_tokens = True
        self.config = {"model": "litellm/deepseek"}
        self.providers = {
            "connected": ["litellm"],
            "all": [{"id": "litellm", "models": {"deepseek": {"name": "DeepSeek"}}}],
            "default": {"litellm": "deepseek"},
        }
        self.bin = root / "bin"
        self.bin.mkdir()
        ssh = self.bin / "ssh"
        ssh.write_text("#!/bin/sh\nexit 0\n")
        ssh.chmod(0o755)
        app = self.app = FastAPI()

        @app.middleware("http")
        async def auth(request, call_next):
            key = (request.method, request.url.path)
            self.requests.append((key, time.monotonic()))
            if self.redirect:
                return Response(
                    status_code=302, headers={"Location": "https://sso.invalid/login?secret=hidden"}
                )
            if request.headers.get("authorization") != "Bearer test-token":
                return Response(status_code=401)
            if failures := self.failures.get(key):
                return Response("private server error", status_code=failures.pop(0))
            return await call_next(request)

        @app.get("/global/health")
        async def health():
            return {"healthy": True, "version": "1.18.30"}

        @app.get("/provider")
        async def providers():
            return self.providers

        @app.get("/config")
        async def config():
            return self.config

        @app.get("/path")
        async def paths(request: Request):
            return {"directory": request.query_params.get("directory") or str(self.root)}

        @app.get("/agent")
        async def agents():
            return [{"name": "hpc-jira", "mode": "primary"}, {"name": "helper", "mode": "subagent"}]

        @app.post("/session")
        async def create(request: Request):
            body = await request.json()
            sid = "ses_" + str(len(self.sessions) + 1)
            self.sessions[sid] = {**body, "id": sid, "directory": request.query_params["directory"]}
            self.messages[sid] = []
            return self.sessions[sid]

        @app.get("/session/status")
        async def status():
            return self.busy

        @app.get("/session/{sid}")
        async def session(sid: str):
            return self.sessions[sid]

        @app.patch("/session/{sid}")
        async def update(sid: str, request: Request):
            self.sessions[sid].update(await request.json())
            return self.sessions[sid]

        @app.get("/session/{sid}/message")
        async def messages(sid: str):
            if self.complete_after_message_snapshot:
                self.complete_after_message_snapshot = False
                snapshot = json.loads(json.dumps(self.messages[sid]))
                self.complete(sid)
                return snapshot
            return self.messages[sid]

        @app.post("/session/{sid}/prompt_async")
        async def prompt(sid: str, request: Request):
            body = await request.json()
            assert "format" not in body
            self.prompts.append(body)
            self.messages[sid].append(
                {
                    "info": {
                        "id": body["messageID"],
                        "role": "user",
                        "time": {"created": time.time() * 1000},
                    },
                    "parts": body["parts"],
                }
            )
            self.busy[sid] = {"type": "busy"}
            if getattr(self, "review_handler", None):
                asyncio.create_task(self.review_handler(sid, body))
            elif not self.hold:
                self.complete(sid)
            return Response(status_code=204)

        @app.post("/session/{sid}/abort")
        async def abort(sid: str):
            self.complete(sid, aborted=True)
            return True

        @app.post("/pty")
        async def create_pty(request: Request):
            self.pty_count += 1
            body = await request.json()
            cwd = Path(body["cwd"])
            assert cwd.is_relative_to(self.root)
            master, slave = pty.openpty()
            proc = subprocess.Popen(
                [body["command"], *body["args"]],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=cwd,
                start_new_session=True,
                env={**os.environ, "PATH": str(self.bin) + ":" + os.environ["PATH"]},
            )
            os.close(slave)
            pid = "pty_" + str(proc.pid)
            self.ptys[pid] = (master, proc)
            return {"id": pid}

        @app.post("/pty/{pid}/connect-token")
        async def ticket(pid: str, request: Request):
            assert request.headers["x-opencode-ticket"] == "1"
            return {"ticket": "test-ticket", "expires_in": 30}

        @app.put("/pty/{pid}")
        async def resize(pid: str):
            return {"id": pid}

        @app.delete("/pty/{pid}")
        async def remove(pid: str):
            self.remove(pid)
            return True

        @app.websocket("/pty/{pid}/connect")
        async def ws(websocket: WebSocket, pid: str):
            assert websocket.query_params["ticket"] == "test-ticket"
            assert websocket.headers["authorization"] == "Bearer test-token"
            await websocket.accept()
            fd, _ = self.ptys[pid]
            await websocket.send_bytes(b'\0{"cursor":0}')

            async def outgoing():
                try:
                    while True:
                        data = await asyncio.to_thread(os.read, fd, 65536)
                        if not data:
                            return
                        await websocket.send_text(data.decode("utf-8", "replace"))
                except (OSError, RuntimeError):
                    pass

            task = asyncio.create_task(outgoing())
            try:
                while True:
                    data = await websocket.receive_text()
                    await asyncio.to_thread(os.write, fd, data.encode())
            except Exception:
                pass
            finally:
                self.remove(pid)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="critical"))
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.02)
        assert self.server.started

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def client(self):
        return OpenCodeClient(
            self.url,
            directory=str(self.root),
            agent="hpc-jira",
            provider="litellm",
            model="deepseek",
            auth_type="bearer",
            token="test-token",
        )

    def remove(self, pid):
        item = self.ptys.pop(pid, None)
        if item:
            fd, proc = item
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
            os.close(fd)

    def complete(self, sid, aborted=False):
        user = [m for m in self.messages[sid] if m["info"]["role"] == "user"][-1]
        mid = user["info"]["id"]
        meta = self.sessions[sid]["metadata"]["jira_website"]["turns"][mid]
        if not aborted and self.result_mode != "missing":
            path = Path(self.sessions[sid]["directory"], meta["result_path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                "not JSON" if self.result_mode == "invalid_json" else json.dumps(self.result)
            )
            Path(self.sessions[sid]["directory"], "artifacts/fix.patch").write_bytes(b"patch\x00\n")
        self.messages[sid].append(
            {
                "info": {
                    "id": "assistant_" + mid,
                    "role": "assistant",
                    "parentID": mid,
                    **(
                        {
                            "tokens": {
                                "input": 100,
                                "output": 20,
                                "reasoning": 30,
                                "cache": {"read": 40, "write": 10},
                            }
                        }
                        if self.report_tokens
                        else {}
                    ),
                    "time": {"created": time.time() * 1000, "completed": time.time() * 1000},
                    "finish": "stop",
                    **(
                        {"error": {"name": "MessageAbortedError", "data": {"message": "aborted"}}}
                        if aborted
                        else {}
                    ),
                },
                "parts": [
                    {
                        "id": "part_" + mid,
                        "type": "text",
                        "text": "This final prose is deliberately not JSON.",
                    }
                ],
            }
        )
        self.busy.pop(sid, None)

    def close(self):
        for pid in list(self.ptys):
            self.remove(pid)
        self.server.should_exit = True
        self.thread.join(5)


@pytest.fixture
def native(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    server = NativeServer(tmp_path)
    yield server
    server.close()


def test_auth_redirect_is_not_success_and_does_not_leak(native):
    native.redirect = True

    async def run():
        async with native.client():
            pass

    with pytest.raises(CodexAppServerError, match="302") as error:
        asyncio.run(run())
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_get_retries_transient_server_errors(native, status):
    key = ("GET", "/session/ses_existing")
    native.sessions["ses_existing"] = {"id": "ses_existing"}
    native.failures[key] = [status]

    async def run():
        async with native.client() as client:
            assert await client._api(*key) == native.sessions["ses_existing"]
            event = await client.next_event(timeout=1)
            assert event["method"] == "client/requestRetry"
            assert f"HTTP {status}" in event["params"]["message"]
            assert "1/2" in event["params"]["message"]
            assert "private" not in json.dumps(event)

    asyncio.run(run())
    requests = [t for k, t in native.requests if k == key]
    assert len(requests) == 2
    assert requests[1] - requests[0] >= 2
    assert not native.prompts and len(native.sessions) == 1


@pytest.mark.parametrize("recover", [False, True])
def test_get_limits_retries_and_preserves_final_error(native, recover):
    key = ("GET", "/session/status")
    native.failures[key] = [500, 502] if recover else [500, 502, 504, 503]

    async def run():
        async with native.client() as client:
            if recover:
                assert await client._api(*key) == {}
            else:
                with pytest.raises(CodexAppServerError, match="HTTP 504") as error:
                    await client._api(*key)
                assert "private" not in str(error.value)
            events = [await client.next_event(timeout=1) for _ in range(2)]
            assert "1/2" in events[0]["params"]["message"]
            assert "2/2" in events[1]["params"]["message"]

    asyncio.run(run())
    requests = [t for k, t in native.requests if k == key]
    assert len(requests) == 3
    assert requests[1] - requests[0] >= 2
    assert requests[2] - requests[1] >= 5


@pytest.mark.parametrize(
    "method,status",
    [("GET", status) for status in (400, 401, 403, 404, 429, 501)]
    + [(method, 500) for method in ("POST", "PATCH", "PUT", "DELETE")],
)
def test_permanent_errors_and_writes_are_not_retried(native, method, status):
    key = (method, "/session/ses_existing/prompt_async")
    native.failures[key] = [status, status]

    async def run():
        async with native.client() as client:
            with pytest.raises(CodexAppServerError, match=str(status)):
                await client._api(*key)
            assert client._events.empty()

    asyncio.run(run())
    assert len([k for k, _ in native.requests if k == key]) == 1


def test_get_retry_wait_can_be_cancelled(native):
    key = ("GET", "/session/status")
    native.failures[key] = [500, 500]

    async def run():
        async with native.client() as client:
            task = asyncio.create_task(client._api(*key))
            event = await client.next_event(timeout=2)
            assert event["method"] == "client/requestRetry"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    assert len([k for k, _ in native.requests if k == key]) == 1


def test_binary_files_and_host_command_timeout(native):
    async def run():
        async with native.client() as client:
            path = str(native.root / "uploads" / "中文.bin")
            data = bytes(range(256)) * 6000 + b"\n\n"
            await client.write_file(path, data)
            assert await client.read_file(path) == data
            result = await client.exec_command(
                ["python3", "-c", "import time;time.sleep(10)"], timeout_ms=100
            )
            assert result["exitCode"] == 124
            failed = await client.exec_command(
                ["python3", "-c", 'import sys;print("e",file=sys.stderr);sys.exit(7)'],
                timeout_ms=1000,
            )
            assert failed == {"exitCode": 7, "stdout": "", "stderr": "e\n"}

    asyncio.run(run())


def test_snapshot_cache_batches_transfers_and_isolates_mutable_workspaces(native):
    files = {f".agents/skills/test/reference/{i}.md": "中文内容\n" * 100 for i in range(175)}
    files.update({"AGENTS.md": "# frozen\n", ".agents/skills/test/run.sh": "#!/bin/sh\necho ok\n"})
    script = ".agents/skills/test/run.sh"

    async def run():
        async with native.client() as client:
            first, second = native.root / "first", native.root / "second"
            uploads = []
            cold = await client.restore_snapshot(
                str(first), files, [script], on_upload=lambda: uploads.append(True)
            )
            assert not cold["cache_hit"] and cold["files"] == 177
            assert native.pty_count <= 2  # Connection count must not grow with file count.
            assert uploads == [True]
            for name, text in files.items():
                assert (first / name).read_bytes() == text.encode()
            assert (first / script).stat().st_mode & 0o100
            (first / "AGENTS.md").write_text("modified by first test")
            before = native.pty_count
            warm = await client.restore_snapshot(
                str(second), files, [script], on_upload=lambda: uploads.append(True)
            )
            assert warm["cache_hit"] and warm["cache_key"] == cold["cache_key"]
            assert native.pty_count - before == 1 and uploads == [True]
            cache = native.root / ".jira-test-pack-cache-v1" / cold["cache_key"]
            assert (
                (cache / "AGENTS.md").read_text()
                == (second / "AGENTS.md").read_text()
                == files["AGENTS.md"]
            )
            assert (
                len(
                    {
                        p.stat().st_ino
                        for p in (first / "AGENTS.md", second / "AGENTS.md", cache / "AGENTS.md")
                    }
                )
                == 3
            )
            (second / "artifacts/keep").write_text("existing experiment")
            await client.restore_snapshot(str(second), files, [script])
            assert (second / "artifacts/keep").read_text() == "existing experiment"
            changed = await client.restore_snapshot(
                str(native.root / "third"), {**files, "AGENTS.md": "version two"}, []
            )
            assert changed["cache_key"] != warm["cache_key"] and not changed["cache_hit"]
            assert not (native.root / "third" / script).stat().st_mode & 0o100
        assert not native.ptys and not native.prompts

    asyncio.run(run())


def test_snapshot_cache_repairs_corruption_and_serializes_concurrent_publication(native):
    files = {"AGENTS.md": "known version", ".agents/skills/test/run.sh": "echo ok"}
    script = ".agents/skills/test/run.sh"

    async def run():
        async with native.client() as client:
            cold = await client.restore_snapshot(str(native.root / "seed"), files, [script])
            cache = native.root / ".jira-test-pack-cache-v1" / cold["cache_key"]
            (cache / "AGENTS.md").write_text("damaged")
            async with native.client() as other:
                a, b = await asyncio.gather(
                    client.restore_snapshot(str(native.root / "one"), files, [script]),
                    other.restore_snapshot(str(native.root / "two"), files, [script]),
                )
            assert a["ready"] and b["ready"]
            assert a["cache_key"] == b["cache_key"] == cold["cache_key"]
            assert (cache / "AGENTS.md").read_text() == files["AGENTS.md"]
            for folder in ("one", "two"):
                assert (native.root / folder / "AGENTS.md").read_text() == files["AGENTS.md"]
            (cache / script).chmod(0o644)
            repaired = await client.restore_snapshot(str(native.root / "three"), files, [script])
            assert (
                not repaired["cache_hit"]
                and (native.root / "three" / script).stat().st_mode & 0o100
            )
        assert not native.ptys

    asyncio.run(run())


@pytest.mark.parametrize("name", ["../escaped", "/tmp/escaped", ".agents/../../escaped"])
def test_snapshot_rejects_escaping_paths_before_publication(native, name):
    async def run():
        async with native.client() as client:
            with pytest.raises(CodexAppServerError, match="知识包恢复失败"):
                await client.restore_snapshot(str(native.root / "task"), {name: "bad"}, [])
        assert not (native.root / "escaped").exists() and not native.prompts

    asyncio.run(run())


def test_snapshot_does_not_follow_workspace_symlinks(native):
    outside = native.root / "outside"
    outside.mkdir()
    (outside / "AGENTS.md").write_text("preserve")
    workspace = native.root / "task"
    workspace.mkdir()
    (workspace / "AGENTS.md").symlink_to(outside / "AGENTS.md")

    async def run():
        async with native.client() as client:
            with pytest.raises(CodexAppServerError, match="知识包恢复失败"):
                await client.restore_snapshot(str(workspace), {"AGENTS.md": "changed"}, [])
        assert (outside / "AGENTS.md").read_text() == "preserve" and not native.prompts

    asyncio.run(run())


def test_sessions_results_followup_reconnect_and_abort(native):
    async def run():
        async with native.client() as client:
            first = await client.start_thread(cwd=str(native.root), developer_instructions="system")
            turn = await client.start_turn(first["id"], "analyze", output_schema={"type": "object"})
            events = []
            for _ in range(40):
                event = await client.next_event(timeout=1)
                if event:
                    events.append(event)
                    if event["method"] == "turn/completed":
                        break
            assert events[-1]["params"]["turn"]["status"] == "completed"
            assert json.loads(events[-2]["params"]["item"]["text"]) == native.result
            assert native.prompts[0]["system"] == "system"
        async with native.client() as restored:
            thread = await restored.resume_thread(first["id"])
            assert thread["effective_model_provider"] == "litellm"
            recovered = (await restored.list_turns(first["id"]))[0]
            assert recovered["id"] == turn["id"] and recovered["status"] == "completed"
            native.hold = True
            followup = await restored.start_turn(first["id"], "follow up")
            assert followup["id"] != turn["id"]
        async with native.client() as restored:
            await restored.resume_thread(first["id"])
            assert (await restored.list_turns(first["id"]))[0]["status"] == "inProgress"
            await restored.interrupt_turn(first["id"], followup["id"])
            assert (await restored.list_turns(first["id"]))[0]["status"] == "interrupted"
            other = await restored.start_thread(cwd=str(native.root))
            assert other["id"] != first["id"]

    asyncio.run(run())


def test_native_variants_are_filtered_and_default_does_not_send_variant(native):
    native.providers["all"][0]["models"]["deepseek"]["options"] = {"reasoningEffort": "max"}
    native.providers["all"][0]["models"]["deepseek"]["variants"] = {
        "low": {"effort": "low", "internal": "must-not-be-exposed"},
        "max": {"effort": "max"},
        "hidden": {"disabled": True},
        "default": {},
        "invalid": None,
    }

    async def run():
        async with native.client() as client:
            models = await client.list_models()
            assert models[0]["defaultReasoningEffort"] == "max"
            assert [v["reasoningEffort"] for v in models[0]["supportedReasoningEfforts"]] == [
                "default",
                "low",
                "max",
            ]
            assert "must-not-be-exposed" not in json.dumps(models)
            thread = await client.start_thread(cwd=str(native.root))
            for effort in ["low", "max", "default", ""]:
                await client.start_turn(thread["id"], "synthetic task", effort=effort)
                if effort in ("", "default"):
                    assert "variant" not in native.prompts[-1]
                else:
                    assert native.prompts[-1]["variant"] == effort

    asyncio.run(run())


@pytest.mark.parametrize("effort", ["hidden", "unknown"])
def test_unknown_or_disabled_variant_is_rejected_before_writing(native, effort):
    native.providers["all"][0]["models"]["deepseek"]["variants"] = {"hidden": {"disabled": True}}

    async def run():
        async with native.client() as client:
            thread = await client.start_thread(cwd=str(native.root))
            with pytest.raises(CodexAppServerError, match="不支持该推理档位"):
                await client.start_turn(thread["id"], "must not submit", effort=effort)
            assert not native.prompts
            assert not (native.root / "HANDOFF.md").exists()
            assert not native.sessions[thread["id"]]["metadata"]["jira_website"]["turns"]

    asyncio.run(run())


def test_completion_between_message_snapshot_and_status_is_not_interrupted(native):
    native.hold = True

    async def run():
        async with native.client() as client:
            thread = await client.start_thread(cwd=str(native.root))
            turn = await client.start_turn(thread["id"], "analyze")
            client._poller.cancel()
            await asyncio.gather(client._poller, return_exceptions=True)
            # A tool step has finished, but the final assistant message is not
            # yet present in this snapshot. The server finishes just after it.
            native.messages[thread["id"]].append(
                {
                    "info": {
                        "id": "tool_step",
                        "role": "assistant",
                        "parentID": turn["id"],
                        "time": {"completed": time.time() * 1000},
                        "finish": "tool-calls",
                    },
                    "parts": [],
                }
            )
            native.complete_after_message_snapshot = True
            first = (await client.list_turns(thread["id"]))[0]
            assert first["status"] == "inProgress"
            final = (await client.list_turns(thread["id"]))[0]
            assert final["id"] == turn["id"] and final["status"] == "completed"
            assert json.loads(final["items"][-1]["text"]) == native.result

    asyncio.run(run())


def test_pty_keyboard_and_process_exit(native):
    async def run():
        async with native.client() as client:
            future = await client.start_process(
                "ssh",
                ["python3", "-c", 'print("Enter:",flush=True);print(input())'],
                timeout_ms=5000,
            )
            await client.write_process("ssh", b"hello\n")
            assert await asyncio.wait_for(future, 10) == 0
            output = b""
            while event := await client.next_event(0.05):
                output += base64.b64decode(event["params"]["deltaBase64"])
            assert b"Enter:" in output and b"hello" in output

    asyncio.run(run())


def test_group_binding_survives_default_switch_and_rejects_other_host():
    values = {
        "DISPLAY_NAME": "HPC",
        "CODEX_WS_URL": "ws://old:4510",
        "CODEX_WS_TOKEN": "secret",
        "WORKSPACE_ROOT": "/old",
        "MAX_CONCURRENT": "1",
        "TURN_TIMEOUT_SECONDS": "60",
    }
    old = replace(domain.groups_from_sections({"HPC": values})["HPC"], ssh_key_path="/old/key")
    conversation = {"executor_binding_json": json.dumps(jira_executor.binding(old))}
    new = replace(
        old,
        executor_backend="opencode",
        opencode_url="https://new",
        workspace_root="/new",
        model="deepseek",
        ssh_key_path="/new/key",
    )
    restored = jira_executor.for_conversation(new, conversation)
    assert restored.executor_backend == "codex" and restored.workspace_root == "/old"
    assert restored.ssh_key_path == "/old/key"
    assert "secret" not in conversation["executor_binding_json"]
    with pytest.raises(CodexAppServerError, match="旧对话"):
        jira_executor.for_conversation(new, {})
    with pytest.raises(CodexAppServerError, match="已改变"):
        jira_executor.for_conversation(replace(new, ws_url="ws://another"), conversation)


def test_native_session_link_uses_saved_instance_and_utf8_workspace():
    conversation = {
        "executor_binding_json": json.dumps(
            {"backend": "opencode", "endpoint": "https://original.example/native/"}
        ),
        "workspace": "/work/测试 task",
        "thread_id": "ses_saved",
    }
    url = jira_executor.opencode_session_url(conversation)
    assert url.startswith("https://original.example/native/") and url.endswith("/session/ses_saved")
    encoded = url.split("/")[-3]
    assert (
        base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
        == conversation["workspace"]
    )
    for changes in (
        {"thread_id": ""},
        {"executor_binding_json": "{}"},
        {"executor_binding_json": json.dumps({"backend": "codex", "endpoint": "ws://old"})},
    ):
        assert jira_executor.opencode_session_url({**conversation, **changes}) == ""


@pytest.mark.parametrize(
    "endpoint",
    [
        "javascript:alert(1)",
        "https://user:secret@example.test",
        "https://example.test?token=secret",
        "https://example.test#secret",
    ],
)
def test_native_session_link_never_exposes_credential_urls(endpoint):
    assert (
        jira_executor.opencode_session_url(
            {
                "executor_binding_json": json.dumps({"backend": "opencode", "endpoint": endpoint}),
                "workspace": "/work",
                "thread_id": "ses_saved",
            }
        )
        == ""
    )


def test_opencode_configuration_requires_auth_and_https():
    values = {
        "DISPLAY_NAME": "HPC",
        "WORKSPACE_ROOT": "/work",
        "MAX_CONCURRENT": "1",
        "TURN_TIMEOUT_SECONDS": "60",
        "EXECUTOR_BACKEND": "opencode",
        "OPENCODE_URL": "https://native",
        "OPENCODE_AUTH_TYPE": "bearer",
        "OPENCODE_AGENT": "hpc-jira",
        "OPENCODE_PROVIDER": "litellm",
        "MODEL": "deepseek",
    }
    with pytest.raises(ConfigError, match="OPENCODE_TOKEN"):
        domain.groups_from_sections({"HPC": values})
    values["OPENCODE_TOKEN"] = "test"
    group = domain.groups_from_sections({"HPC": values})["HPC"]
    assert group.endpoint == "https://native" and not group.ws_url
    with pytest.raises(ConfigError, match="HTTPS"):
        domain.groups_from_sections({"HPC": {**values, "OPENCODE_URL": "http://native"}})


def test_website_runner_upload_result_delivery_followup_and_cancel(env, native, monkeypatch):
    native.failures[("GET", "/session/status")] = [500]
    original = jira_agent_runner.load_groups()["HPC"]
    group = replace(
        original,
        executor_backend="opencode",
        opencode_url=native.url,
        workspace_root=str(native.root),
        opencode_auth_type="bearer",
        opencode_token="test-token",
        opencode_agent="hpc-jira",
        opencode_provider="litellm",
        model="deepseek",
    )
    monkeypatch.setattr(jira_agent_runner, "load_groups", lambda: {"HPC": group})
    native.result = {
        **RESULT,
        "comment": {
            "kind": "fix",
            "outcome": "合成接口测试",
            "body": "只测试网站链路",
            "evidence_indices": [0],
            "commands": [],
            "link_text": "测试文件",
        },
    }
    payload = b"upload\0\xff\n"
    created = _handover(
        env,
        post_comment=False,
        files=[{"filename": "input.bin", "content_base64": base64.b64encode(payload).decode()}],
    )
    cid = created["conversation"]["id"]
    detail = _wait(env, cid, _done, timeout=30)
    assert _latest(detail)["status"] == "completed", _latest(detail)
    assert _latest(detail)["delivery_status"] == "complete"
    assert len(native.prompts) == 1
    assert any(
        event["kind"] == "status" and "正在重试（1/2）" in event["payload"].get("text", "")
        for event in detail["events"]
    )
    workspace = Path(created["conversation"]["workspace"])
    assert (workspace / "uploads/input.bin").read_bytes() == payload
    assert not env.jira.comments
    sid = detail["conversation"]["thread_id"]
    encoded = base64.urlsafe_b64encode(str(workspace).encode()).decode().rstrip("=")
    assert detail["conversation"]["opencode_session_url"] == f"{native.url}/{encoded}/session/{sid}"
    assert "test-token" not in json.dumps(detail)
    follow = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages",
        json={"text": "继续", "post_comment": False},
    )
    assert follow.status_code == 200, follow.text
    detail = _wait(env, cid, lambda d: _done(d) and _latest(d)["seq"] == 2, timeout=30)
    assert _latest(detail)["status"] == "completed", _latest(detail)
    assert detail["conversation"]["thread_id"] == sid
    native.hold = True
    follow = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages",
        json={"text": "保持运行", "post_comment": False},
    )
    assert follow.status_code == 200
    detail = _wait(env, cid, lambda d: d["conversation"]["phase"] == "running", timeout=20)
    expected_turn = _latest(detail)["id"]
    prompt_count = len(native.prompts)
    env.stop_site()
    assert sid in native.busy  # Closing A must not abort work on B.
    env.start_site()
    detail = _wait(env, cid, lambda d: d["conversation"]["phase"] == "running", timeout=20)
    assert _latest(detail)["id"] == expected_turn
    assert detail["conversation"]["thread_id"] == sid and len(native.prompts) == prompt_count
    rejected = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages", json={"text": "运行中追加"}
    )
    assert rejected.status_code == 409 and "等本轮结束" in rejected.text
    stopped = env.client.post(f"/api/jira-agent/conversations/{cid}/cancel")
    assert stopped.status_code == 200, stopped.text
    detail = _wait(env, cid, _done, timeout=20)
    assert _latest(detail)["status"] == "cancelled"
    assert not env.jira.comments


def test_test_runner_restores_cached_pack_and_reports_preparation(setup, native, monkeypatch):
    from app.modules.jira_agent.skills.knowledge import service as knowledge_service

    env, _, _, case = setup
    group = replace(
        jira_agent_runner.load_groups()["HPC"],
        executor_backend="opencode",
        opencode_url=native.url,
        workspace_root=str(native.root),
        opencode_auth_type="bearer",
        opencode_token="test-token",
        opencode_agent="hpc-jira",
        opencode_provider="litellm",
        model="deepseek",
    )
    monkeypatch.setattr(jira_agent_runner, "load_groups", lambda: {"HPC": group})
    files = {"AGENTS.md": "# frozen", ".agents/skills/test/run.sh": "#!/bin/sh\necho ok\n"}

    async def capture(*args, **kwargs):
        return {"files": files, "executable": [".agents/skills/test/run.sh"], "deployed_commit": ""}

    monkeypatch.setattr(knowledge_service, "capture", capture)
    native.result = {
        **RESULT,
        "comment": {
            "kind": "fix",
            "outcome": "接口测试",
            "body": "保留证据",
            "evidence_indices": [0],
            "commands": [],
            "link_text": "测试文件",
        },
    }
    jira_calls = forbid_jira(monkeypatch)
    for expected_hit in (False, True):
        batch = start(env, case, model="deepseek", model_provider="litellm", effort="default")
        detail = _wait(env, batch["runs"][0]["conversation_id"], _done, timeout=30)
        assert _latest(detail)["status"] == "completed", _latest(detail)
        assert _latest(detail)["delivery_status"] == "complete"
        progress = [e for e in detail["events"] if e["payload"].get("phase") == "preparing"]
        assert len(progress) == 1 and progress[0]["payload"]["cache_hit"] is expected_hit
        assert progress[0]["payload"]["text"] == "测试输入与知识包准备完成，正在启动模型"
        workspace = Path(detail["conversation"]["workspace"])
        assert detail["conversation"]["opencode_session_url"].endswith(
            "/session/" + detail["conversation"]["thread_id"]
        )
        assert (workspace / "uploads/input.txt").read_bytes() == b"original input"
        assert (workspace / "AGENTS.md").read_text() == files["AGENTS.md"]
        assert (workspace / ".agents/skills/test/run.sh").stat().st_mode & 0o100
        assert (workspace / "issue.json").is_file()
        (workspace / "AGENTS.md").write_text("changed in this test")
    assert not jira_calls


def test_missing_current_result_never_reuses_previous_result(native):
    async def run():
        async with native.client() as client:
            thread = await client.start_thread(cwd=str(native.root))
            turn = await client.start_turn(thread["id"], "task")
            # Stop the observer so only the explicit recovery read is under test.
            client._poller.cancel()
            await asyncio.gather(client._poller, return_exceptions=True)
            path = native.sessions[thread["id"]]["metadata"]["jira_website"]["turns"][turn["id"]][
                "result_path"
            ]
            (native.root / path).unlink()
            (native.root / "artifacts/result.json").write_text(json.dumps(native.result))
            recovered = (await client.list_turns(thread["id"]))[0]
            assert recovered["id"] == turn["id"] and recovered["status"] == "failed"
            assert recovered["failure_kind"] == "response"
            assert "未生成本轮结论文件" in recovered["error"]["message"]
            assert path in recovered["error"]["message"]
            assert recovered["items"][-1]["text"] == "This final prose is deliberately not JSON."
            assert not any(i["id"].endswith(":result") for i in recovered["items"])
            assert len(native.prompts) == 1

    asyncio.run(run())


def test_result_schema_and_symlink_escape_are_rejected(native, tmp_path):
    async def run():
        async with native.client() as client:
            thread = await client.start_thread(cwd=str(native.root))
            await client.start_turn(
                thread["id"],
                "task",
                output_schema={
                    "type": "object",
                    "properties": {"required_value": {"type": "string"}},
                    "required": ["required_value"],
                    "additionalProperties": False,
                },
            )
            client._poller.cancel()
            await asyncio.gather(client._poller, return_exceptions=True)
            recovered = (await client.list_turns(thread["id"]))[0]
            assert recovered["status"] == "failed" and recovered["failure_kind"] == "response"
            assert "结论文件不符合约定" in recovered["error"]["message"]
            link = native.root / "escape"
            link.symlink_to("/etc/hostname")
            with pytest.raises(CodexAppServerError, match="超出允许读取范围"):
                await client.read_file(str(link))

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["missing", "invalid_json", "invalid_assistance"])
def test_missing_or_invalid_result_preserves_events_and_can_resume(
    setup, native, monkeypatch, mode
):
    from app.modules.jira_agent.skills.knowledge import service as knowledge_service
    from tests.jira_agent.test_jira_testing_resume import resume

    env, _, _, case = setup
    group = replace(
        jira_agent_runner.load_groups()["HPC"],
        executor_backend="opencode",
        opencode_url=native.url,
        workspace_root=str(native.root),
        opencode_auth_type="bearer",
        opencode_token="test-token",
        opencode_agent="hpc-jira",
        opencode_provider="litellm",
        model="deepseek",
    )
    monkeypatch.setattr(jira_agent_runner, "load_groups", lambda: {"HPC": group})

    async def capture(*args, **kwargs):
        return {"files": {"AGENTS.md": "# frozen"}, "executable": [], "deployed_commit": ""}

    monkeypatch.setattr(knowledge_service, "capture", capture)
    calls = forbid_jira(monkeypatch)
    native.result_mode = mode
    if mode == "invalid_assistance":
        native.result = {
            **RESULT,
            "conclusion": "cannot_reproduce",
            "action_required": "none",
            "reproduction": {"reproduced": False, "environment": "测试环境", "steps": []},
            "assistance": {
                "current_issue": "采样噪声覆盖差异",
                "owner": "RM",
                "request": "请在受控环境复核",
            },
            "comment": {
                "kind": "analysis",
                "outcome": "尚未复现",
                "body": "请 RM 协助复核",
                "evidence_indices": [0],
                "commands": [],
                "link_text": "测试文件",
            },
        }
    batch = start(env, case, model="deepseek", model_provider="litellm", effort="default")
    cid = batch["runs"][0]["conversation_id"]
    initial = _wait(env, cid, _done, timeout=30)
    failed = _latest(initial)
    assert failed["status"] == "failed" and failed["failure_kind"] == "response", failed
    original_error = failed["error"]
    expected_attempts = 2 if mode == "invalid_assistance" else 1
    if mode == "invalid_assistance":
        assert (
            original_error
            == "结论校验失败：只有需要补充或协助时才填写 assistance；已有记录和产物保留"
        )
    stats = env.client.get(f"/api/jira-agent/testing/cases/{case['id']}/batches").json()["batches"][
        0
    ]["runs"][0]["metrics"]
    assert stats["tokens"]["total_tokens"] == 200 * expected_attempts
    assert any(
        e["kind"] == "agent_message" and "deliberately" in e["payload"].get("text", "")
        for e in initial["events"]
    )
    workspace = Path(initial["conversation"]["workspace"])
    original_files = {
        p: (workspace / p).read_bytes() for p in ("AGENTS.md", "uploads/input.txt", "issue.json")
    }

    # Reproduce the two historical resumes that failed before creating a native turn.
    async def old_broken_read(*args, **kwargs):
        raise CodexAppServerError("模拟旧版读取失败")

    with monkeypatch.context() as patch:
        patch.setattr(OpenCodeClient, "list_turns", old_broken_read)
        for _ in range(2):
            assert resume(env, cid, failed).status_code == 200
            detail = _wait(env, cid, _done, timeout=30)
            failed = _latest(detail)
            assert failed["status"] == "failed" and not failed["codex_turn_id"]
    assert len(native.prompts) == expected_attempts
    previous_attempts = detail["turns"]
    native.result_mode = "valid"
    native.result = {
        **RESULT,
        "comment": {
            "kind": "fix",
            "outcome": "接口测试",
            "body": "保留证据",
            "evidence_indices": [0],
            "commands": [],
            "link_text": "测试文件",
        },
    }
    assert resume(env, cid, failed).status_code == 200
    done = _wait(env, cid, _done, timeout=30)
    assert _latest(done)["status"] == "completed", _latest(done)
    assert _latest(done)["delivery_status"] == "complete"
    assert done["turns"][:-1] == previous_attempts
    assert done["conversation"]["thread_id"] == initial["conversation"]["thread_id"]
    assert len(native.sessions) == 1 and len(native.prompts) == expected_attempts + 1
    recovery_prompt = native.prompts[-1]["parts"][0]["text"]
    assert original_error in recovery_prompt, recovery_prompt[:1500]
    assert "不重复已完成的实验" in recovery_prompt
    assert "删去真实的协助请求" in recovery_prompt
    assert "模拟旧版读取失败" not in recovery_prompt
    stats = env.client.get(f"/api/jira-agent/testing/cases/{case['id']}/batches").json()["batches"][
        0
    ]["runs"][0]["metrics"]
    assert (
        stats["tokens"]["total_tokens"] == 200 * (expected_attempts + 1)
        and stats["tokens"]["status"] == "reported"
    )
    assert stats["tokens"]["input_tokens"] == 150 * (expected_attempts + 1) and stats["tokens"][
        "output_tokens"
    ] == 50 * (expected_attempts + 1)
    assert stats["duration_seconds"] is not None
    # Historical backfill is accounting-only: no prompt or filesystem command.
    from app.core.db.sqlite import transaction

    with open_jira_agent_db() as conn, transaction(conn):
        conn.execute("DELETE FROM jira_agent_usage WHERE conversation_id=?", (cid,))
    ptys, prompts = native.pty_count, len(native.prompts)
    url = f"/api/jira-agent/testing/runs/{cid}/usage/refresh"
    for _ in range(2):
        response = env.client.post(url)
        assert response.status_code == 200, response.text
        assert response.json()["tokens"]["total_tokens"] == 200 * (expected_attempts + 1)
    assert native.pty_count == ptys and len(native.prompts) == prompts
    native.busy[done["conversation"]["thread_id"]] = {"type": "busy"}
    assert env.client.post(url).status_code == 409
    native.busy.clear()
    for message in native.messages[done["conversation"]["thread_id"]]:
        message["info"].pop("tokens", None)
    assert (
        env.client.post(url).status_code == 409
    )  # missing data must not erase the previous snapshot
    assert env.client.get(f"/api/jira-agent/testing/cases/{case['id']}/batches").json()["batches"][
        0
    ]["runs"][0]["metrics"]["tokens"]["total_tokens"] == 200 * (expected_attempts + 1)
    env.as_user("alice")
    assert env.client.post(url).status_code == 403
    assert {p: (workspace / p).read_bytes() for p in original_files} == original_files
    assert not calls and not env.jira.comments


def test_read_file_distinguishes_missing_directory_and_size_limit(native):
    async def run():
        async with native.client() as client:
            with pytest.raises(CodexAppServerError, match="文件不存在"):
                await client.read_file(str(native.root / "missing"))
            with pytest.raises(CodexAppServerError, match="不是普通文件"):
                await client.read_file(str(native.root))
            large = native.root / "large"
            with large.open("wb") as file:
                file.truncate(33554433)
            with pytest.raises(CodexAppServerError, match="超过 32 MiB"):
                await client.read_file(str(large))

    asyncio.run(run())


def test_legacy_binding_migration_backs_up_and_preserves_session(tmp_path):
    import importlib.util
    import sqlite3

    spec = importlib.util.spec_from_file_location(
        "bind_legacy",
        Path(__file__).resolve().parents[2] / "deploy/jira-agent/bind_legacy_executors.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    db, config, backup = tmp_path / "old.db", tmp_path / "old.conf", tmp_path / "backup.db"
    config.write_text(
        "[jira_agent:HPC]\nDISPLAY_NAME=HPC\nCODEX_WS_URL=ws://old:4510\n"
        "CODEX_WS_TOKEN=secret\nWORKSPACE_ROOT=/old\nMAX_CONCURRENT=1\nTURN_TIMEOUT_SECONDS=60\n"
    )
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE jira_agent_conversations(
            id TEXT, agent_group TEXT, workspace TEXT, thread_id TEXT
        );
        INSERT INTO jira_agent_conversations VALUES('conv','HPC','/old/task','original-session');
        CREATE TABLE jira_agent_turns(status TEXT,comment_status TEXT,delivery_status TEXT);
        INSERT INTO jira_agent_turns VALUES('cancelled','','');
        """)
    assert module.migrate(db, config)["conversations_to_bind"] == 1
    assert not backup.exists()
    assert module.migrate(db, config, backup=backup)["apply"]
    with sqlite3.connect(db) as conn, sqlite3.connect(backup) as prior:
        row = conn.execute(
            "SELECT thread_id,executor_binding_json FROM jira_agent_conversations"
        ).fetchone()
        assert row[0] == "original-session"
        assert json.loads(row[1])["backend"] == "codex" and "secret" not in row[1]
        assert "executor_binding_json" not in [
            r[1] for r in prior.execute("PRAGMA table_info(jira_agent_conversations)")
        ]
        conn.execute("UPDATE jira_agent_turns SET status='running'")
    with pytest.raises(ValueError, match="active execution"):
        module.migrate(db, config)


def test_retry_start_creates_one_native_session_after_connection_failure(
    setup, native, monkeypatch
):
    from app.modules.jira_agent.skills.knowledge import service as knowledge_service
    from tests.jira_agent.test_jira_testing_resume import resume, startup_failure

    env, _, _, case = setup
    group = replace(
        jira_agent_runner.load_groups()["HPC"],
        executor_backend="opencode",
        opencode_url=native.url,
        workspace_root=str(native.root),
        opencode_auth_type="bearer",
        opencode_token="test-token",
        opencode_agent="hpc-jira",
        opencode_provider="litellm",
        model="deepseek",
    )
    monkeypatch.setattr(jira_agent_runner, "load_groups", lambda: {"HPC": group})

    async def capture(*args, **kwargs):
        return {
            "files": {"AGENTS.md": "# frozen before failure"},
            "executable": [],
            "deployed_commit": "",
        }

    monkeypatch.setattr(knowledge_service, "capture", capture)
    native.result = {
        **RESULT,
        "comment": {
            "kind": "fix",
            "outcome": "接口测试",
            "body": "保留证据",
            "evidence_indices": [0],
            "commands": [],
            "link_text": "测试文件",
        },
    }
    calls = forbid_jira(monkeypatch)
    env, cid, fault = startup_failure(
        setup, monkeypatch, model="deepseek", model_provider="litellm", effort="default"
    )
    failed = _wait(env, cid, _done)["turns"][-1]
    assert not native.sessions and not native.prompts
    fault["enabled"] = False
    response = resume(env, cid, failed)
    assert response.status_code == 200, response.text
    assert resume(env, cid, failed).json() == response.json()
    done = _wait(env, cid, _done, timeout=30)
    assert done["turns"][-1]["status"] == "completed", done["turns"][-1]
    assert done["turns"][0] == failed
    assert len(native.sessions) == len(native.prompts) == 1
    workspace = Path(done["conversation"]["workspace"])
    assert (workspace / "uploads/input.txt").read_bytes() == b"original input"
    assert (workspace / "AGENTS.md").read_text() == "# frozen before failure"
    assert not calls and not env.jira.comments
