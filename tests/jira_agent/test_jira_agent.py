"""JIRA agent: hand-over, Codex app-server protocol flow, isolation and queue.

A fake Codex app-server (real websockets, token auth) plays scripted turns;
JIRA calls are replaced by an in-memory fake.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import threading
import time
import urllib.error
import uuid
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from app.core.config import settings
from app.core.db.sqlite import transaction
from app.db_registries import connect_jira_agent, reset_jira_agent_init_state
from app.integrations import jira
from app.main import create_app
from app.modules.jira_agent.conversations.domain import (
    schema as _conv_schema,
)
from app.modules.jira_agent.conversations.domain import (
    wiki_markup as _conv_wiki,
)
from app.modules.jira_agent.conversations.repo import (
    comment_repo as _comment_repo,
)
from app.modules.jira_agent.conversations.repo import (
    conversation_repo as _conversation_repo,
)
from app.modules.jira_agent.conversations.repo import (
    machine_repo as _machine_repo,
)
from app.modules.jira_agent.conversations.repo import (
    turn_repo as _turn_repo,
)
from app.modules.jira_agent.conversations.runner import (
    models as runner_models,
)
from app.modules.jira_agent.conversations.runner import (
    scheduler as runner_scheduler,
)
from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner
from app.modules.jira_agent.shared.domain import config as _shared_config
from app.modules.platform.public import jira_username_for_user, require_login

domain = SimpleNamespace(
    AgentGroup=_shared_config.AgentGroup,
    RESULT_SCHEMA=_conv_schema.RESULT_SCHEMA,
    default_issue_jql=_shared_config.default_issue_jql,
    group_for_issue=_shared_config.group_for_issue,
    groups_from_sections=_shared_config.groups_from_sections,
    owner_issue_jql=_shared_config.owner_issue_jql,
    parse_issue_query=_shared_config.parse_issue_query,
    parse_result=_conv_schema.parse_result,
    parse_ssh_target=_shared_config.parse_ssh_target,
    parse_stored_result=_conv_schema.parse_stored_result,
    render_jira_comment=_conv_wiki.render_jira_comment,
    resolve_workspace_path=_shared_config.resolve_workspace_path,
    result_state=_conv_schema.result_state,
    safe_filename=_shared_config.safe_filename,
    ssh_public_key_info=_shared_config.ssh_public_key_info,
    workspace_for_deletion=_shared_config.workspace_for_deletion,
)
repo = SimpleNamespace(
    claim_turn=_turn_repo.claim_turn,
    close_conversation=_conversation_repo.close_conversation,
    create_conversation=_conversation_repo.create_conversation,
    create_machine=_machine_repo.create_machine,
    create_turn=_turn_repo.create_turn,
    get_conversation=_conversation_repo.get_conversation,
    get_turn=_turn_repo.get_turn,
    handled_issues=_conversation_repo.handled_issues,
    latest_turn=_turn_repo.latest_turn,
    prepare_comment=_comment_repo.prepare_comment,
    set_thread_id=_conversation_repo.set_thread_id,
    update_turn=_turn_repo.update_turn,
)

TOKEN = "secret-token"
KEY_PATH = "/home/agent/.ssh/id_ed25519"
# ssh-keygen -l prints: 256 SHA256:lrNsVsx6+k+Hy/d+CeYkXjLtXLZxRxAKqM9wH/H/KuI hpc-jira-agent@B
# (ED25519)
PUBKEY = (
    b"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDbFODJI3urCdOwD3QXJpRYlnRjEo08FkDvSkoHHZI9U hpc-"
    b"jira-agent@B\n"
)
FINGERPRINT = "SHA256:lrNsVsx6+k+Hy/d+CeYkXjLtXLZxRxAKqM9wH/H/KuI"
SYSTEM_MACHINE = "hpc@10.2.118.75"

RESULT = {
    "conclusion": "fixed_pending_review",
    "action_required": "needs_review",
    "assistance": {"current_issue": "", "owner": "", "request": ""},
    "issue_category": "结果错误",
    "ownership": {
        "belongs_to_us": "yes",
        "target_group": "",
        "reasoning": "saxpy.cu 的线程块数量向下取整",
    },
    "summary": "修复尾部元素未计算",
    "root_cause": "blocks = n / 256 向下取整",
    "machine": SYSTEM_MACHINE,
    "machines_used": [SYSTEM_MACHINE],
    "reproduction": {
        "reproduced": True,
        "environment": "A100",
        "steps": ["make", "./saxpy 16777217"],
    },
    "evidence": [
        {"description": "修复后验证", "command": "./saxpy 16777217", "result": "PASS exit=0"}
    ],
    "fix": {"description": "改为向上取整"},
    "artifacts": ["artifacts/fix.patch"],
    "next_steps": [],
    "skills_used": ["hpc-bug-repro"],
}
PATCH = (
    b"--- original/saxpy.cu\n+++ work/saxpy.cu\n-blocks = n / 256;\n+blocks = (n + 255) / 256;\n"
)


# ─────────────────────────────────────────────────────────────
# Fakes
# ─────────────────────────────────────────────────────────────


class FakeCodex:
    """Minimal codex app-server: threads, turns, steer/interrupt, fs.

    Like the real one, a turn keeps running when its connection closes, the
    connection that last started/resumed a thread receives its notifications,
    and turn/start on a thread with a running turn joins that turn.
    """

    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.requests: list[tuple[str, dict]] = []
        self.files: dict[str, bytes] = {}
        self.config: dict = {}
        self.thread_cwd: dict[str, str] = {}
        self.thread_providers: dict[str, str] = {}
        self.plans: list[str] = []
        self.result_overrides: list[dict] = []
        self.turn_start_delay = 0.0
        self.resume_delay = 0.0
        self.read_delay = 0.0
        self.remove_delay = 0.0
        self.remove_failure = False
        self.threads = 0
        self.turns = 0
        self.usage_updates = False
        self.usage_by_turn = {}
        self.turn_state: dict[str, dict] = {}  # turn id -> Turn as thread/turns/list returns it
        self.thread_turns: dict[str, list[str]] = {}
        # command/exec: tty processes ask for a password (ssh-copy-id); other
        # commands (the BatchMode check) exit with verify_exit.
        self.ssh_password = "s3cret"
        self.verify_exit = 0
        self.probe_results = {}
        self.execution_targets = [SYSTEM_MACHINE]
        self.pack_root: Path | None = None
        self.processes: dict[str, dict] = {}
        self.comment_override: dict | None = None
        self._subscriber: dict[
            str, object
        ] = {}  # thread id -> connection receiving its notifications
        self._interrupts: dict[str, asyncio.Event] = {}
        self._ready = threading.Event()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}"

    def start(self) -> FakeCodex:
        self._thread.start()
        assert self._ready.wait(5)
        return self

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(5)

    def methods(self) -> list[str]:
        return [method for method, _ in self.requests]

    def params(self, method: str) -> list[dict]:
        return [params for name, params in self.requests if name == method]

    def release(self) -> None:
        """Let "gate" turns finish."""
        self._loop.call_soon_threadsafe(self._release.set)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve())

    async def _serve(self) -> None:
        self._stop = asyncio.Event()
        self._release = asyncio.Event()
        async with serve(self._handler, "127.0.0.1", 0, process_request=self._auth) as server:
            self.port = next(iter(server.sockets)).getsockname()[1]
            self._ready.set()
            await self._stop.wait()

    def _auth(self, connection, request):
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return connection.respond(HTTPStatus.UNAUTHORIZED, "unauthorized\n")
        return None

    async def _handler(self, ws) -> None:
        async for raw in ws:
            message = json.loads(raw)
            if "id" not in message:
                continue
            if "method" not in message:
                future = getattr(self, "tool_responses", {}).pop(message["id"], None)
                if future is not None:
                    future.set_result(message.get("result"))
                continue
            method, params = message["method"], message.get("params") or {}
            self.requests.append((method, params))
            if method == "turn/start" and self.turn_start_delay:
                await asyncio.sleep(self.turn_start_delay)
            if method == "thread/resume" and self.resume_delay:
                await asyncio.sleep(self.resume_delay)
            if method == "command/exec" and params.get("tty"):
                # answered when the process exits, like the real app-server,
                # which kills it with exit 124 once timeoutMs has passed
                process_id = params["processId"]
                process = self.processes[process_id] = {"ws": ws, "id": message["id"], "input": b""}
                await self._process_output(process_id, b"tester@host's password: ")
                asyncio.get_running_loop().call_later(
                    params["timeoutMs"] / 1000,
                    lambda pid=process_id, proc=process: asyncio.ensure_future(
                        self._process_timeout(pid, proc)
                    ),
                )
                continue
            if method == "fs/remove" and self.remove_delay:
                await asyncio.sleep(self.remove_delay)
            if method == "fs/readFile" and self.read_delay:
                await asyncio.sleep(self.read_delay)
            result, error = self._result(ws, method, params)
            if method == "turn/start" and getattr(self, "lose_start_reply", False):
                self.lose_start_reply = False
                await ws.close()
                return
            reply = {"id": message["id"], **({"error": error} if error else {"result": result})}
            try:
                await ws.send(json.dumps(reply))
            except ConnectionClosed:  # the client went away; the work carries on
                return

    def _running_turn(self, thread_id: str) -> str:
        return next(
            (
                t
                for t in self.thread_turns.get(thread_id, [])
                if self.turn_state[t]["status"] == "inProgress"
            ),
            "",
        )

    def _result(self, ws, method: str, params: dict):
        if method == "config/read":
            return {"config": self.config}, None
        if method == "model/list":
            return {
                "data": [
                    {
                        "model": name,
                        "displayName": name,
                        "isDefault": name == "default-model",
                        "defaultReasoningEffort": "medium",
                        "supportedReasoningEfforts": [
                            {"reasoningEffort": e, "description": e}
                            for e in ["medium", "high", "xhigh"]
                        ],
                    }
                    for name in [
                        "default-model",
                        "other-model",
                        "test-model",
                        "test-default",
                        "tested-model",
                    ]
                ]
            }, None
        if method == "thread/start":
            self.threads += 1
            thread_id = f"thr_{self.threads}"
            self.thread_cwd[thread_id] = params["cwd"]
            self.thread_providers[thread_id] = (
                params.get("modelProvider") or self.config.get("model_provider") or "openai"
            )
            self.thread_turns[thread_id] = []
            self._subscriber[thread_id] = ws
            provider = self.thread_providers[thread_id]
            return {
                "modelProvider": provider,
                "thread": {"id": thread_id, "cwd": params["cwd"], "modelProvider": provider},
            }, None
        if method == "thread/resume":
            thread_id = params["threadId"]
            self._subscriber[thread_id] = ws
            status = "active" if self._running_turn(thread_id) else "idle"
            # A loaded thread ignores provider overrides (Codex 0.153.4).
            provider = self.thread_providers.setdefault(
                thread_id, params.get("modelProvider") or "openai"
            )
            return {
                "modelProvider": provider,
                "thread": {
                    "id": thread_id,
                    "modelProvider": provider,
                    "status": {
                        "type": status,
                        **({"activeFlags": []} if status == "active" else {}),
                    },
                },
            }, None
        if method == "thread/loaded/list":
            return {"data": list(self.thread_turns), "nextCursor": None}, None
        if method == "thread/read":
            return {
                "thread": {
                    "id": params["threadId"],
                    "status": {
                        "type": "active" if self._running_turn(params["threadId"]) else "idle"
                    },
                    "modelProvider": self.thread_providers.get(params["threadId"], "openai"),
                }
            }, None
        if method == "thread/turns/list":
            if not self.thread_turns.get(params["threadId"]):
                return None, {
                    "code": -32600,
                    "message": (
                        f"thread {params['threadId']} is not materialized yet; "
                        "thread/turns/list is unavailable before first user message"
                    ),
                }
            ids = list(reversed(self.thread_turns.get(params["threadId"], [])))[
                : params.get("limit") or 25
            ]
            data = [dict(self.turn_state[t], items=list(self.turn_state[t]["items"])) for t in ids]
            if params.get("itemsView") == "notLoaded":
                data = [dict(turn, items=[]) for turn in data]
            return {"data": data}, None
        if method == "fs/remove":
            if self.remove_failure:
                return None, {"code": -32000, "message": "removal failed"}
            path = params["path"]
            self.files = {
                name: data
                for name, data in self.files.items()
                if name != path and not name.startswith(path + "/")
            }
            return {}, None
        if method == "fs/writeFile":
            self.files[params["path"]] = base64.b64decode(params["dataBase64"])
            if self.pack_root and Path(params["path"]).is_relative_to(self.pack_root):
                target = Path(params["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self.files[params["path"]])
            return {}, None
        if method == "fs/readFile":
            if params["path"] not in self.files:
                return None, {"code": -32000, "message": "No such file"}
            return {"dataBase64": base64.b64encode(self.files[params["path"]]).decode()}, None
        if method == "turn/start":
            running = self._running_turn(params["threadId"])
            if running:
                return {"turn": {"id": running, "status": "inProgress", "items": []}}, None
            self.turns += 1
            turn_id = f"turn_{self.turns}"
            self._interrupts[turn_id] = asyncio.Event()
            self.turn_state[turn_id] = {
                "id": turn_id,
                "status": "inProgress",
                "items": [],
                "error": None,
                "startedAt": int(time.time()),
            }
            self.thread_turns.setdefault(params["threadId"], []).append(turn_id)
            plan = self.plans.pop(0) if self.plans else "complete"
            asyncio.get_running_loop().call_later(
                0.05, lambda: asyncio.ensure_future(self._play(params, turn_id, plan))
            )
            return {"turn": {"id": turn_id, "status": "inProgress", "items": []}}, None
        if method == "turn/interrupt":
            self._interrupts.setdefault(params["turnId"], asyncio.Event()).set()
            return {}, None
        if method == "turn/steer":
            return {"turnId": params["expectedTurnId"]}, None
        if method == "skills/list":
            cwd = params["cwds"][0]
            paths = [cwd + "/.agents/skills/hpc-jira-agent/SKILL.md"]
            if self.pack_root and Path(cwd).is_relative_to(self.pack_root):
                paths = [str(path) for path in (Path(cwd) / ".agents/skills").glob("*/SKILL.md")]
            skills = [
                {"name": Path(path).parent.name, "path": path}
                for path in paths
                if (path in self.files or Path(path).is_file())
                and Path(path).parent.name != getattr(self, "omit_skill", "")
            ]
            return {"data": [{"cwd": cwd, "skills": skills}]}, None
        if method == "command/exec":  # one-shot: the BatchMode key-login check
            if self.pack_root is not None and params.get("command", [])[:2] == ["python3", "-c"]:
                # Run the real read-only collector against a temporary deployed pack.
                import subprocess
                import sys

                command = params["command"]
                if Path(command[3]).is_relative_to(self.pack_root):
                    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
                    return {
                        "exitCode": result.returncode,
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                    }, None
                if "/tests/jtr_" in command[3] or "-skill-tests/jtr_" in command[3]:
                    import tempfile

                    with tempfile.TemporaryDirectory() as folder:
                        root = Path(folder)
                        (root / ".git").mkdir()
                        for path, content in self.files.items():
                            if path.startswith(command[3] + "/"):
                                target = root / path.removeprefix(command[3] + "/")
                                target.parent.mkdir(parents=True, exist_ok=True)
                                target.write_bytes(content)
                        result = subprocess.run(
                            [sys.executable, "-c", command[2], folder, *command[4:]],
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                    return {
                        "exitCode": result.returncode,
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                    }, None
                result = subprocess.run(
                    [sys.executable, "-c", command[2], str(self.pack_root), command[4]],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                return {
                    "exitCode": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }, None
            command = params.get("command", [])
            if command and command[0] == "ssh":
                override = self.probe_results.get(command[-2], {})
                if command[-1] == "true" and override.get("ssh_exit"):
                    return {
                        "exitCode": override["ssh_exit"],
                        "stdout": "",
                        "stderr": "Connection refused",
                    }, None
                if command[-1] != "true":
                    result = override.get(
                        "dataset",
                        {
                            "status": "pass",
                            "code": "readable",
                            "message": "挂载来源匹配，探测文件可读",
                        },
                    )
                    return {"exitCode": 0, "stdout": json.dumps(result), "stderr": ""}, None
            stderr = "" if self.verify_exit == 0 else "Permission denied (publickey)."
            return {"exitCode": self.verify_exit, "stdout": "", "stderr": stderr}, None
        if method in ("command/exec/write", "command/exec/terminate"):
            process_id = params["processId"]
            process = self.processes.get(process_id)
            if process is None:
                return None, {"code": -32000, "message": "no such process"}
            if method == "command/exec/terminate":
                asyncio.ensure_future(self._process_exit(process_id, 1))
            else:
                process["input"] += base64.b64decode(params.get("deltaBase64") or "")
                if b"\n" in process["input"]:
                    typed = process["input"].split(b"\n")[0].decode()
                    asyncio.ensure_future(self._process_finish(process_id, typed))
            return {}, None
        return {}, None  # initialize, fs/createDirectory, thread/archive

    async def _ws_send(self, ws, payload: dict) -> None:
        try:
            await ws.send(json.dumps(payload))
        except ConnectionClosed:
            pass

    async def _process_output(self, process_id: str, data: bytes) -> None:
        process = self.processes[process_id]
        await self._ws_send(
            process["ws"],
            {
                "method": "command/exec/outputDelta",
                "params": {
                    "processId": process_id,
                    "stream": "stdout",
                    "deltaBase64": base64.b64encode(data).decode(),
                    "capReached": False,
                },
            },
        )

    async def _process_finish(self, process_id: str, typed: str) -> None:
        if typed == self.ssh_password:
            await self._process_output(process_id, b"\r\nNumber of key(s) added: 1\r\n")
            await self._process_exit(process_id, 0)
        else:
            await self._process_output(process_id, b"\r\nPermission denied, please try again.\r\n")
            await self._process_exit(process_id, 1)

    async def _process_timeout(self, process_id: str, process: dict) -> None:
        if self.processes.get(process_id) is process:  # still this (unfinished) process
            await self._process_exit(process_id, 124)

    async def _process_exit(self, process_id: str, code: int) -> None:
        process = self.processes.pop(process_id, None)
        if process is not None:
            await self._ws_send(
                process["ws"],
                {"id": process["id"], "result": {"exitCode": code, "stdout": "", "stderr": ""}},
            )

    async def _send(self, thread_id: str, payload: dict) -> None:
        ws = self._subscriber.get(thread_id)
        if ws is None:
            return
        try:
            await ws.send(json.dumps(payload))
        except ConnectionClosed:
            pass

    async def _released(self, turn_id: str) -> bool:
        """Wait for release() or turn/interrupt; True when released."""
        interrupt = asyncio.ensure_future(self._interrupts[turn_id].wait())
        release = asyncio.ensure_future(self._release.wait())
        done, pending = await asyncio.wait(
            {interrupt, release}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        return interrupt not in done

    async def _play(self, params: dict, turn_id: str, plan: str) -> None:
        thread_id = params["threadId"]
        state = self.turn_state[turn_id]

        async def notify(method: str, extra: dict) -> None:
            item = extra.get("item")
            if item is not None:
                state["items"] = [i for i in state["items"] if i["id"] != item["id"]] + [item]
            await self._send(
                thread_id,
                {"method": method, "params": {"threadId": thread_id, "turnId": turn_id, **extra}},
            )

        async def capacity_failure() -> None:
            state.update(status="failed", error={"message": "The model is at capacity"})
            await self._send(
                thread_id,
                {
                    "method": "turn/completed",
                    "params": {"threadId": thread_id, "turn": dict(state)},
                },
            )

        async def usage(multiplier):
            if not self.usage_updates:
                return
            self.usage_by_turn[turn_id] = {
                key: value * multiplier
                for key, value in {
                    "inputTokens": 50,
                    "outputTokens": 20,
                    "totalTokens": 70,
                    "cachedInputTokens": 15,
                    "cacheWriteInputTokens": 5,
                    "reasoningOutputTokens": 10,
                }.items()
            }
            total = {
                key: sum(
                    self.usage_by_turn.get(t, {}).get(key, 0) for t in self.thread_turns[thread_id]
                )
                for key in self.usage_by_turn[turn_id]
            }
            # The protocol sends cumulative snapshots, including duplicate updates.
            for _ in range(2):
                await notify(
                    "thread/tokenUsage/updated",
                    {"tokenUsage": {"total": total, "last": self.usage_by_turn[turn_id]}},
                )

        await usage(1)
        if plan in ("cyber_warning", "cyber_error", "cyber_failed"):
            message = "Your request was flagged for potential cybersecurity risk."
            if plan == "cyber_failed":
                state.update(status="failed", error={"message": message})
                await self._send(
                    thread_id,
                    {
                        "method": "turn/completed",
                        "params": {"threadId": thread_id, "turn": dict(state)},
                    },
                )
                return
            if plan == "cyber_warning":
                await notify("warning", {"message": message})
            else:
                await notify("error", {"willRetry": True, "error": {"message": message}})

        if plan == "capacity":
            await capacity_failure()
            return
        if plan == "capacity_will_retry":
            await notify(
                "error", {"willRetry": True, "error": {"message": "The model is at capacity"}}
            )

        command = {
            "type": "commandExecution",
            "id": f"cmd_{turn_id}",
            "command": " && ".join(
                f"ssh {target} 'make && ./saxpy 16777217'" for target in self.execution_targets
            ),
            "cwd": "/b",
            "status": "inProgress",
            "commandActions": [],
            "exitCode": None,
            "aggregatedOutput": None,
            "durationMs": None,
        }
        await notify("item/started", {"item": command, "startedAtMs": 1})
        if plan == "capacity_after_tool":
            await capacity_failure()
            return
        if plan in ("stream_error", "auth_error"):
            state.update(
                status="failed",
                error={
                    "message": "stream disconnected before completion"
                    if plan == "stream_error"
                    else "Incorrect API key provided"
                },
            )
            await self._send(
                thread_id,
                {
                    "method": "turn/completed",
                    "params": {"threadId": thread_id, "turn": dict(state)},
                },
            )
            return
        if plan == "disconnect":
            await self._subscriber[thread_id].close()
            plan = "gate"
        if plan == "hold":
            await self._interrupts[turn_id].wait()
            status = "interrupted"
        elif plan == "gate" and not await self._released(turn_id):
            status = "interrupted"
        else:
            await notify(
                "item/completed",
                {
                    "item": {
                        **command,
                        "status": "completed",
                        "exitCode": 0,
                        "aggregatedOutput": "PASS\n",
                        "durationMs": 12,
                    },
                    "completedAtMs": 2,
                },
            )
            await notify(
                "item/completed",
                {
                    "item": {
                        "type": "agentMessage",
                        "id": f"note_{turn_id}",
                        "text": "开始复现",
                        "phase": "commentary",
                    },
                    "completedAtMs": 3,
                },
            )
            self.files[f"{self.thread_cwd.get(thread_id, '/b')}/artifacts/fix.patch"] = PATCH
            result = {
                **RESULT,
                "machines_used": self.execution_targets,
                "machine": self.execution_targets[0] if len(self.execution_targets) == 1 else "",
                "comment": self.comment_override
                or {
                    "kind": "fix",
                    "outcome": "修复尾部元素未计算，向上取整后原案例验证通过。",
                    "body": "16777217 个元素验证 PASS，退出码 0。\n\n请 owner "
                    "审核候选修改和验证记录。",
                    "evidence_indices": [0],
                    "commands": [],
                    "link_text": "候选修改与验证记录",
                },
            }
            if self.result_overrides:
                result.update(self.result_overrides.pop(0))
            await notify(
                "item/completed",
                {
                    "item": {
                        "type": "agentMessage",
                        "id": f"final_{turn_id}",
                        "text": "invalid JSON"
                        if plan == "invalid_result"
                        else json.dumps(result, ensure_ascii=False),
                        "phase": "final_answer",
                    },
                    "completedAtMs": 4,
                },
            )
            status = "completed"
        await usage(2)
        state["status"] = status
        await self._send(
            thread_id,
            {
                "method": "turn/completed",
                "params": {
                    "threadId": thread_id,
                    "turn": {"id": turn_id, "status": status, "items": [], "error": None},
                },
            },
        )


class FakeJira:
    def __init__(self) -> None:
        self.assignee = "alice"
        self.comments: list[tuple[str, str]] = []
        self.searches: list[str] = []
        self.validate_flags: list[bool] = []
        self.gone: set[str] = set()
        self.fail_comment = False
        self.issue_overrides: dict[str, dict] = {}
        self.qa_reporters = {"qa"}
        self.hpc_members = {"alice", "bob", "carol"}
        self.past_assignees: set[str] = set()

    def get_issue(self, key: str) -> dict:
        if key == "NOPE-1":
            raise urllib.error.HTTPError("http://jira", 404, "Not Found", {}, None)
        return {
            "key": key,
            "url": f"http://jira/browse/{key}",
            "summary": "saxpy 尾部元素错误",
            "issue_type": "Bug",
            "status": "Open",
            "priority": "High",
            "project": "MACA 3.0",
            "assignee": {"name": self.assignee, "display_name": self.assignee}
            if self.assignee
            else None,
            "reporter": {"name": "qa", "display_name": "qa"},
            "components": ["PDE_HPC"],
            "labels": [],
            "description": "./saxpy 16777217 应输出 PASS",
            "created": "",
            "updated": "",
            "comments": [
                {"id": "1", "author": "qa", "created": "", "body": "可以使用 10.2.118.75"}
            ],
            "attachments": [
                {
                    "id": "10",
                    "filename": "saxpy.cu",
                    "size": 12,
                    "mime_type": "text/plain",
                    "content_url": "http://jira/secure/attachment/10/saxpy.cu",
                }
            ],
            **self.issue_overrides.get(key, {}),
        }

    def get_issue_snapshot(self, key: str, *, timeout_seconds: float = 120) -> dict:
        issue = self.get_issue(key)
        issue.update(
            raw_fields={},
            custom_fields={
                "customfield_1": {"name": "SDK", "value": "3.0", "raw": "3.0", "schema": None}
            },
            field_definitions=[],
        )
        issue["acquisition"] = {
            "status": "complete",
            "source": "website_jira_api",
            "conflicts": [],
            "parts": {
                "issue": {"status": "complete"},
                "description": {"status": "complete"},
                "custom_fields": {"status": "complete", "collected": 1},
                "field_definitions": {"status": "complete"},
                "attachment_metadata": {"status": "complete"},
                "comments": {
                    "status": "complete",
                    "collected": len(issue["comments"]),
                    "reported_total": len(issue["comments"]),
                },
            },
        }
        return issue

    def search_issues(self, jql: str, *, max_results: int = 50, validate: bool = True) -> dict:
        self.searches.append(jql)
        self.validate_flags.append(validate)
        if validate and "assignee was in membersOf(" in jql:
            raise jira.JiraQueryError(
                "A value provided by the function 'membersOf' is invalid for the field 'assignee'."
            )
        if "bad" in jql:
            raise jira.JiraQueryError("Error in JQL Query: bad")
        fields = (
            "key",
            "url",
            "summary",
            "issue_type",
            "status",
            "priority",
            "assignee",
            "reporter",
            "components",
            "created",
            "updated",
        )
        if jql.startswith("key in ("):
            keys = [
                key.strip()
                for key in jql[len("key in (") : -1].split(",")
                if key.strip() not in self.gone
            ]
            issues = [
                {**{k: self.get_issue(key)[k] for k in fields}, "status": "Closed"} for key in keys
            ]
            return {"total": len(issues), "issues": issues}
        key_match = re.search(r"key = ([A-Z][A-Z0-9_]*-\d+)", jql)
        issue = self.get_issue(key_match.group(1) if key_match else "MC3-7672")
        if "reporter in membersOf" in jql:
            assignee_match = re.search(r'assignee = "([^"]+)"', jql)
            reporter = (issue["reporter"] or {}).get("name", "")
            assignee = (issue["assignee"] or {}).get("name", "")
            if "assignee was in membersOf" in jql:
                matches_assignee = assignee in self.hpc_members or bool(
                    self.past_assignees & self.hpc_members
                )
            else:
                matches_assignee = bool(assignee_match and assignee == assignee_match.group(1))
            if (
                reporter not in self.qa_reporters
                or issue["issue_type"] != "Bug"
                or issue["status"] in ("Resolved", "Closed")
                or not matches_assignee
            ):
                return {"total": 0, "issues": []}
        return {"total": 1, "issues": [{k: issue[k] for k in fields}]}

    def download_attachment(self, url: str) -> bytes:
        return b"int main(){}"

    def add_comment(self, key: str, body: str) -> str:
        if self.fail_comment:
            raise urllib.error.HTTPError("http://jira", 400, "issue is closed", {}, None)
        self.comments.append((key, body))
        return str(len(self.comments))

    def find_agent_comment(self, key: str, body: str, turn_id: str) -> str:
        return next((str(i + 1) for i, item in enumerate(self.comments) if item == (key, body)), "")


USERS = {
    "alice": {"username": "alice", "display_name": "Alice", "role": "Owner"},
    "bob": {"username": "bob", "display_name": "Bob", "role": "Owner"},
    "carol": {"username": "carol", "display_name": "Carol", "role": "RM"},
    "dave": {"username": "dave", "display_name": "Dave", "role": "QA"},
    "erin": {"username": "erin", "display_name": "Erin", "role": "Guest"},
}


def _write_conf(
    path: Path, url: str, *, token: str = TOKEN, max_concurrent: int = 1, timeout: int = 600
) -> None:
    path.write_text(
        f"[site]\nPUBLIC_BASE_URL = http://site\n"
        f"[jira_agent:HPC]\nDISPLAY_NAME = HPC 数字员工\nCODEX_WS_URL = {url}"
        f"\nCODEX_WS_TOKEN = {token}\n"
        f"WORKSPACE_ROOT = /b/workspaces\nCOMPONENTS = PDE_HPC\nJIRA_MEMBERS_GROUP = pde_hpc\n"
        f"SSH_KEY_PATH = {KEY_PATH}\n"
        'DATASET_PATH = /pde_hpc/dataset\nDATASET_EXPECTED_SOURCES = ["nas:/dataset"]\n'
        "DATASET_PROBE_RELATIVE_PATH = .dataset-id\nDATASET_PROBE_EXPECTED_VALUE = test-data\n"
        f"MAX_CONCURRENT = {max_concurrent}\n"
        f"TURN_TIMEOUT_SECONDS = {timeout}\n",
        encoding="utf-8",
    )


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake = FakeCodex().start()
    conf = tmp_path / "release_system.conf"
    _write_conf(conf, fake.url)
    reset_jira_agent_init_state()
    monkeypatch.setattr(settings, "db_path", tmp_path / "main.db")
    monkeypatch.setattr(settings, "admin_password_file", tmp_path / "admin.local")
    monkeypatch.setattr(settings, "runtime_conf_path", conf)
    monkeypatch.setattr(
        settings, "jira_agent_database_url", f"sqlite:///{(tmp_path / 'jira_agent.db').as_posix()}"
    )
    monkeypatch.setattr(settings, "jira_agent_data_dir", tmp_path / "data")
    monkeypatch.setattr(runner_models, "SCAN_SECONDS", 0.1)
    monkeypatch.setattr(runner_models, "RECOVERY_BACKOFF_SECONDS", 0.05)
    fake_jira = FakeJira()
    monkeypatch.setattr(jira, "get_issue", fake_jira.get_issue)
    monkeypatch.setattr(jira, "get_issue_snapshot", fake_jira.get_issue_snapshot)
    monkeypatch.setattr(jira, "download_attachment", fake_jira.download_attachment)
    monkeypatch.setattr(jira, "search_issues", fake_jira.search_issues)
    monkeypatch.setattr(jira, "add_comment", fake_jira.add_comment)
    monkeypatch.setattr(jira, "find_agent_comment", fake_jira.find_agent_comment)

    fake.files[f"{KEY_PATH}.pub"] = PUBKEY
    conn = connect_jira_agent(settings.jira_agent_database_url)
    try:
        with transaction(conn):
            repo.create_machine(
                conn,
                agent_group="HPC",
                ssh_target=SYSTEM_MACHINE,
                description="1×A100 40GB | CUDA 12",
                created_by="carol",
            )
    finally:
        conn.close()

    current = {"user": USERS["alice"]}
    app = create_app()
    app.dependency_overrides[require_login] = lambda: current["user"]

    def as_user(name: str) -> None:
        current["user"] = USERS[name]

    ns = SimpleNamespace(
        client=None, fake=fake, jira=fake_jira, conf=conf, tmp=tmp_path, as_user=as_user
    )

    def start_site() -> None:
        ns.client = TestClient(app, raise_server_exceptions=False)
        ns.client.__enter__()

    def stop_site() -> None:
        """Stop the website like a service stop: the lifespan shutdown runs."""
        client, ns.client = ns.client, None
        if client is not None:
            client.__exit__(None, None, None)

    ns.start_site, ns.stop_site = start_site, stop_site
    start_site()
    try:
        yield ns
    finally:
        stop_site()
        fake.stop()
        reset_jira_agent_init_state()


def _detail(env, conversation_id: str) -> dict:
    response = env.client.get(f"/api/jira-agent/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _wait(env, conversation_id: str, predicate, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        detail = _detail(env, conversation_id)
        if predicate(detail):
            return detail
        if time.monotonic() > deadline:
            raise AssertionError(
                f"condition not reached: {json.dumps(detail, ensure_ascii=False)[:3000]}"
            )
        time.sleep(0.05)


def _latest(detail: dict) -> dict:
    return detail["conversation"]["latest_turn"]


def _done(detail: dict) -> bool:
    turn = _latest(detail)
    return (
        turn["status"] not in ("queued", "running")
        and turn["delivery_status"] != "collecting"
        and turn["comment_status"] != "pending"
        and not detail["conversation"]["phase"]
    )


def _preflight(
    env,
    key="MC3-7672",
    *,
    context=None,
    execution=None,
    machine="",
    ssh_key_session_id="",
    key_sessions=None,
):
    from app.modules.jira_agent.shared.domain.execution import normalize

    config = execution or normalize(machine=machine)
    if config["mode"] == "auto":
        return {"preflight_id": "", "request_id": str(uuid.uuid4()), "acknowledged_issue_ids": []}
    response = env.client.post(
        "/api/jira-agent/execution-preflights",
        json={
            "agent_group": "HPC",
            "context": context or {"kind": "jira", "issue_key": key},
            "execution": config,
            "key_sessions": key_sessions or ({machine: ssh_key_session_id} if machine else {}),
        },
    )
    assert response.status_code == 200, response.text
    value = response.json()
    return {
        "preflight_id": value["id"],
        "request_id": str(uuid.uuid4()),
        "acknowledged_issue_ids": value["snapshot"]["warning_ids"],
    }


def _handover(env, key: str = "MC3-7672", **extra) -> dict:
    if not extra.get("request_id"):
        extra.update(
            _preflight(
                env,
                key,
                machine=extra.get("machine", ""),
                ssh_key_session_id=extra.get("ssh_key_session_id", ""),
            )
        )
    response = env.client.post("/api/jira-agent/conversations", json={"issue_key": key, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def _draft_body(env, turn):
    current = env.client.get(f"/api/jira-agent/turns/{turn['id']}/comment").json()
    if current["body"]:
        return current["body"]
    raise AssertionError(current)


def _send_comment(env, turn, body=None, file_ids=()):
    if body is None:
        body = _draft_body(env, turn)
    revision = env.client.get(f"/api/jira-agent/turns/{turn['id']}/comment").json()["revision"]
    response = env.client.post(
        f"/api/jira-agent/turns/{turn['id']}/comment/send",
        json={"body": body, "file_ids": list(file_ids), "revision": revision},
    )
    assert response.status_code == 200, response.text
    return response.json()["turn"]


# ─────────────────────────────────────────────────────────────
# Full flow
# ─────────────────────────────────────────────────────────────


def test_handover_renders_comment_without_publishing_until_reviewed_send(env) -> None:
    upload = {"filename": "notes.txt", "content_base64": base64.b64encode(b"use A100").decode()}
    created = _handover(env, "mc3-7672", note="请修复", files=[upload])
    assert created["created"] is True
    conversation = created["conversation"]
    assert conversation["owner"] == "alice"
    assert conversation["workspace"] == f"/b/workspaces/MC3-7672-{conversation['id']}"

    detail = _wait(env, conversation["id"], _done)
    turn = _latest(detail)
    assert turn["status"] == "completed"
    assert turn["conclusion"] == "fixed_pending_review"
    assert turn["comment_status"] == ""
    assert turn["comment_body"] and not env.jira.comments
    assert detail["conversation"]["state"] == "waiting_review"

    fake = env.fake
    assert fake.methods()[0] == "initialize"
    workspace = conversation["workspace"]
    assert fake.params("thread/start")[0]["cwd"] == workspace
    assert "sandbox" not in fake.params("thread/start")[0]  # policy belongs to server B
    turn_start = fake.params("turn/start")[0]
    assert turn_start["outputSchema"] == domain.RESULT_SCHEMA
    assert "请修复" in turn_start["input"][0]["text"]
    assert "uploads/notes.txt" in turn_start["input"][0]["text"]
    assert fake.files[f"{workspace}/attachments/saxpy.cu"] == b"int main(){}"
    assert fake.files[f"{workspace}/uploads/notes.txt"] == b"use A100"
    assert "attachments/saxpy.cu" in fake.files[f"{workspace}/issue.md"].decode()
    snapshot = json.loads(fake.files[f"{workspace}/issue.json"])
    assert snapshot["schema_version"] == 1
    assert snapshot["issue"]["custom_fields"]["customfield_1"]["value"] == "3.0"
    assert snapshot["issue"]["acquisition"]["parts"]["comments"]["status"] == "complete"
    assert snapshot["issue"]["attachments"][0]["local_path"] == "attachments/saxpy.cu"
    assert detail["conversation"]["thread_id"] == "thr_1"

    kinds = [event["kind"] for event in detail["events"]]
    for kind in ("user_message", "command", "agent_message", "result"):
        assert kind in kinds
    command = next(event for event in detail["events"] if event["kind"] == "command")
    assert command["payload"]["status"] == "completed"
    assert command["payload"]["exit_code"] == 0
    assert "PASS" in command["payload"]["output"]
    assert turn["delivery_status"] == "complete"
    assert turn["delivery_errors"] == []

    turn = _send_comment(env, turn)
    [(key, body)] = env.jira.comments
    assert key == "MC3-7672"
    assert "向上取整后原案例验证通过" in body
    assert "PASS" in body and len(body) < 600
    assert "blocks = (n + 255) / 256;" not in body
    assert turn["result"]["root_cause"] == RESULT["root_cause"]
    assert body.count("不会修改 assignee、状态或代码；后续操作由 assignee 审核决定。") == 1
    assert f"http://site/jira-agent?conversation={conversation['id']}" in body

    patch = next(f for f in detail["files"] if f["source"] == "artifact")
    assert patch["preview"] == PATCH.decode()
    assert patch["preview_truncated"] is False
    download = env.client.get(
        f"/api/jira-agent/conversations/{conversation['id']}/files/{patch['id']}"
    )
    assert download.status_code == 200
    assert download.content == PATCH


def test_only_current_assignee_or_rm_can_hand_over(env) -> None:
    env.as_user("bob")  # any Owner can open the issue, only the assignee can hand it over
    response = env.client.post("/api/jira-agent/conversations", json={"issue_key": "MC3-1"})
    assert response.status_code == 403
    preview = env.client.get("/api/jira-agent/issues/MC3-1")
    assert preview.status_code == 200 and preview.json()["can_handover"] is False

    env.as_user("carol")  # RM acts on behalf; owner stays the assignee
    conversation = _handover(env, "MC3-1")["conversation"]
    assert (conversation["owner"], conversation["created_by"]) == ("alice", "carol")

    env.as_user("bob")
    assert env.client.get(f"/api/jira-agent/conversations/{conversation['id']}").status_code == 404
    assert env.client.get("/api/jira-agent/conversations").json()["conversations"] == []

    env.as_user("alice")
    assert env.client.get("/api/jira-agent/issues/NOPE-1").status_code == 404
    preview = env.client.get("/api/jira-agent/issues/MC3-1").json()
    assert preview["can_handover"] is True
    assert preview["open_conversation"]["id"] == conversation["id"]


def test_issue_search_default_list_keys_and_jql(env) -> None:
    mine = env.client.get("/api/jira-agent/issues").json()
    assert mine["mode"] == "mine"
    assert (
        mine["jql"]
        == domain.owner_issue_jql("alice")
        == ('assignee = "alice" AND status not in (Resolved, Closed) ORDER BY updated DESC')
    )
    assert mine["issues"][0]["can_handover"] is True
    assert env.jira.validate_flags[-1] is True

    owner_key = env.client.get("/api/jira-agent/issues", params={"q": "MC3-1"}).json()
    assert (owner_key["mode"], owner_key["issues"][0]["key"]) == ("key", "MC3-1")
    owner_jql = env.client.get("/api/jira-agent/issues", params={"q": "project = MC3"}).json()
    assert owner_jql["mode"] == "jql" and env.jira.searches[-1] == "project = MC3"
    assert env.client.get("/api/jira-agent/issues", params={"q": "MC3-1, MC3-2"}).status_code == 400

    env.as_user("carol")
    rm = env.client.get("/api/jira-agent/issues").json()
    assert rm["jql"] == (
        'type = Bug AND reporter in membersOf("dl.sw_qa") '
        'AND (assignee in membersOf("pde_hpc") OR assignee was in membersOf("pde_hpc")) '
        "AND status not in (Resolved, Closed) ORDER BY created DESC"
    )
    assert rm["issues"][0]["can_handover"] is True
    assert env.jira.validate_flags[-1] is False
    several = env.client.get("/api/jira-agent/issues", params={"q": "MC3-1, MC3-2"})
    assert several.status_code == 400
    missing = env.client.get("/api/jira-agent/issues", params={"q": "NOPE-1"}).json()
    assert (missing["mode"], missing["issues"], missing["missing"]) == ("key", [], ["NOPE-1"])
    keys = env.client.get("/api/jira-agent/issues", params={"q": " mc3-2 "}).json()
    assert (keys["mode"], keys["issues"][0]["key"]) == ("key", "MC3-2")
    jql = env.client.get("/api/jira-agent/issues", params={"q": "project = MC3"}).json()
    assert jql["mode"] == "jql"
    assert env.jira.searches[-1] == "project = MC3"
    assert env.jira.validate_flags[-1] is True
    manual = env.client.get("/api/jira-agent/issues", params={"q": rm["jql"]})
    assert manual.status_code == 400
    assert "membersOf" in manual.json()["error"]
    bad = env.client.get("/api/jira-agent/issues", params={"q": "bad jql"})
    assert bad.status_code == 400
    assert "Error in JQL Query" in bad.json()["error"]


def test_owner_default_scope_and_handled_history(env) -> None:
    env.jira.issue_overrides["MC3-10"] = {
        "reporter": {"name": "outsider"},
        "assignee": {"name": "alice"},
    }
    assert env.client.get("/api/jira-agent/issues/MC3-10").json()["can_handover"] is True

    env.jira.issue_overrides["MC3-11"] = {
        "reporter": {"name": "alice"},
        "assignee": {"name": "bob"},
    }
    assert env.client.get("/api/jira-agent/issues/MC3-11").json()["can_handover"] is False
    env.as_user("carol")
    conversation = _handover(env, "MC3-11")["conversation"]

    env.as_user("alice")
    handled = env.client.get("/api/jira-agent/issues", params={"scope": "handled"}).json()
    assert [item["key"] for item in handled["issues"]] == ["MC3-11"]
    assert handled["issues"][0]["agent"]["latest_conversation"]["id"] == conversation["id"]
    preview = env.client.get("/api/jira-agent/issues/MC3-11").json()
    assert preview["can_handover"] is False
    assert preview["conversations"][0]["read_only"] is True
    detail = env.client.get(f"/api/jira-agent/conversations/{conversation['id']}")
    assert detail.status_code == 200
    assert detail.json()["conversation"]["read_only"] is True
    assert detail.json()["conversation"]["can_write"] is False
    assert detail.json()["issue_conversations"][0]["id"] == conversation["id"]
    assert (
        env.client.post(
            f"/api/jira-agent/conversations/{conversation['id']}/messages", json={"text": "test"}
        ).status_code
        == 403
    )

    env.as_user("bob")
    assert env.client.get("/api/jira-agent/issues/MC3-10").json()["can_handover"] is False


def test_other_roles_cannot_access_jira_agent(env) -> None:
    for username in ("dave", "erin"):
        env.as_user(username)
        assert env.client.get("/api/jira-agent/issues").status_code == 403
        assert (
            env.client.get("/api/jira-agent/issues", params={"scope": "handled"}).status_code == 403
        )
        assert env.client.get("/api/jira-agent/issues/MC3-1").status_code == 403


@pytest.mark.parametrize(
    "overrides, included",
    [
        ({}, True),
        ({"status": "Resolved"}, False),
        ({"status": "Closed"}, False),
        ({"issue_type": "Task"}, False),
        ({"reporter": {"name": "outsider"}}, False),
    ],
)
def test_rm_default_search_includes_former_hpc_qa_bugs(env, overrides, included) -> None:
    env.as_user("carol")
    env.jira.assignee = "outsider"
    env.jira.past_assignees = {"alice"}
    env.jira.issue_overrides["MC3-7672"] = overrides
    response = env.client.get("/api/jira-agent/issues").json()
    assert bool(response["issues"]) is included
    env.jira.past_assignees.clear()
    assert env.client.get("/api/jira-agent/issues").json()["issues"] == []


def test_owner_jira_mapping_shares_visibility_without_rm_access(env):
    original = env.conf.read_text()
    env.conf.write_text(
        original + "\n[jira_agent_users]\nbob = alice\ndave = alice\ncarol = alice\n"
    )
    assert jira_username_for_user(USERS["carol"]) == "carol"
    assert jira_username_for_user(USERS["dave"]) == "dave"
    env.as_user("carol")
    conversation = _handover(env, "MC3-1", post_comment=False)["conversation"]
    _wait(env, conversation["id"], _done)
    env.as_user("bob")
    mine = env.client.get("/api/jira-agent/issues").json()
    assert mine["jql"] == domain.owner_issue_jql("alice")
    assert mine["issues"][0]["can_handover"]
    handled = env.client.get("/api/jira-agent/issues", params={"scope": "handled"}).json()
    assert [item["key"] for item in handled["issues"]] == ["MC3-1"]
    detail = env.client.get(f"/api/jira-agent/conversations/{conversation['id']}")
    assert detail.status_code == 200 and detail.json()["conversation"]["can_write"]
    assert env.client.get("/api/jira-agent/issues", params={"q": "MC3-1"}).status_code == 200
    assert env.client.get("/api/jira-agent/testing/cases").status_code == 403
    env.jira.issue_overrides["MC3-2"] = {"assignee": {"name": "someone_else"}}
    assert env.client.get("/api/jira-agent/issues/MC3-2").json()["can_handover"] is False
    assert (
        env.client.post("/api/jira-agent/conversations", json={"issue_key": "MC3-2"}).status_code
        == 403
    )
    env.as_user("dave")
    assert env.client.get("/api/jira-agent/issues").status_code == 403
    env.as_user("bob")
    env.conf.write_text(original)
    assert env.client.get(f"/api/jira-agent/conversations/{conversation['id']}").status_code == 404


def test_mapped_owner_actions_keep_the_site_login_as_author(env):
    env.conf.write_text(env.conf.read_text() + "\n[jira_agent_users]\nbob = alice\n")
    env.as_user("bob")
    conversation = _handover(env, "MC3-1", post_comment=False)["conversation"]
    assert (conversation["owner"], conversation["created_by"]) == ("alice", "bob")
    _wait(env, conversation["id"], _done)
    env.fake.plans.append("hold")
    path = f"/api/jira-agent/conversations/{conversation['id']}"
    response = env.client.post(path + "/messages", json={"text": "补充材料", "post_comment": False})
    assert response.status_code == 200
    detail = _wait(env, conversation["id"], lambda data: _latest(data)["status"] == "running")
    assert any(
        event["kind"] == "user_message" and event["payload"]["author"] == "bob"
        for event in detail["events"]
    )
    assert env.client.post(path + "/cancel").status_code == 200
    _wait(env, conversation["id"], _done)


def test_owner_can_open_any_issue_but_only_assignee_can_hand_over(env) -> None:
    for key, change, can_handover in (
        ("MC3-20", {"reporter": {"name": "outsider"}}, True),
        ("MC3-21", {"issue_type": "Task"}, True),
        ("MC3-22", {"status": "Resolved"}, True),
        ("MC3-23", {"assignee": {"name": "bob"}}, False),
    ):
        env.jira.issue_overrides[key] = change
        preview = env.client.get(f"/api/jira-agent/issues/{key}")
        assert preview.status_code == 200 and preview.json()["can_handover"] is can_handover
    assert (
        env.client.post("/api/jira-agent/conversations", json={"issue_key": "MC3-23"}).status_code
        == 403
    )


def test_handled_issue_repository_returns_more_than_200_issues(tmp_path: Path) -> None:
    reset_jira_agent_init_state()
    conn = connect_jira_agent(f"sqlite:///{(tmp_path / 'handled.db').as_posix()}")
    try:
        with transaction(conn):
            for index in range(205):
                repo.create_conversation(
                    conn,
                    conversation_id=f"jac_{index}",
                    issue_key=f"MC3-{index}",
                    issue_summary=f"Issue {index}",
                    agent_group="HPC",
                    owner="alice",
                    created_by="alice",
                    workspace=f"/b/workspaces/MC3-{index}",
                )
        total, rows = repo.handled_issues(conn)
        assert total == 205
        assert len(rows) == 205
        assert {row["issue_key"] for row in rows} == {f"MC3-{index}" for index in range(205)}
    finally:
        conn.close()
        reset_jira_agent_init_state()


def test_rm_lists_every_handled_issue_including_closed(env) -> None:
    first = _handover(env, "MC3-1")["conversation"]
    _wait(env, first["id"], _done)
    second = _handover(env, "MC3-1", new_conversation=True)["conversation"]
    _handover(env, "MC3-2")

    own = env.client.get("/api/jira-agent/issues", params={"scope": "handled"}).json()
    assert own["total"] == 2
    assert {item["key"] for item in own["issues"]} == {"MC3-1", "MC3-2"}

    env.as_user("carol")
    env.jira.gone.add("MC3-2")
    handled = env.client.get("/api/jira-agent/issues", params={"scope": "handled"}).json()
    assert (handled["mode"], handled["total"], handled["missing"]) == ("handled", 2, ["MC3-2"])
    assert env.jira.searches[-1] in {"key in (MC3-1, MC3-2)", "key in (MC3-2, MC3-1)"}
    assert env.jira.validate_flags[-1] is False
    [item] = handled["issues"]
    assert (item["key"], item["status"]) == ("MC3-1", "Closed")
    assert item["open_conversation"]["id"] == second["id"]
    assert item["agent"]["conversation_count"] == 2
    latest = item["agent"]["latest_conversation"]
    assert (latest["id"], latest["owner"]) == (second["id"], "alice")


def test_parse_issue_query() -> None:
    assert domain.parse_issue_query("  ") == ("mine", "")
    assert domain.parse_issue_query("mc3-7672") == ("key", "MC3-7672")
    assert domain.parse_issue_query("PDE_HPC-12，") == ("key", "PDE_HPC-12")
    assert domain.parse_issue_query("MC3-1 mc3-1") == ("key", "MC3-1")
    with pytest.raises(ValueError, match="一次只能查询一个 JIRA 编号"):
        domain.parse_issue_query("PDE_HPC-12，MC3-1")
    # browse URLs are JQL input (business JIRA runs at other addresses)
    assert domain.parse_issue_query("http://jira:8080/browse/SPD-9") == (
        "jql",
        "http://jira:8080/browse/SPD-9",
    )
    assert domain.parse_issue_query("MC3") == ("jql", "MC3")
    assert domain.parse_issue_query("key = MC3-1") == ("jql", "key = MC3-1")
    assert domain.parse_issue_query("MC3-1 OR MC3-2") == ("jql", "MC3-1 OR MC3-2")
    assert domain.default_issue_jql(username='a"b', is_rm=False, groups={}) == (
        'assignee = "a\\"b" AND status != Closed ORDER BY updated DESC'
    )


def test_followup_resumes_the_same_thread_without_automatic_comments(env) -> None:
    conversation = _handover(env)["conversation"]
    _wait(env, conversation["id"], _done)

    response = env.client.post(
        f"/api/jira-agent/conversations/{conversation['id']}/messages",
        json={"text": "补充 N=257 验证"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "queued"

    detail = _wait(env, conversation["id"], lambda d: _latest(d)["seq"] == 2 and _done(d))
    assert _latest(detail)["status"] == "completed"
    assert env.fake.threads == 1
    assert env.fake.params("thread/resume")[0]["threadId"] == "thr_1"
    assert "补充 N=257 验证" in env.fake.params("turn/start")[1]["input"][0]["text"]
    assert len(env.jira.comments) == 0


# ─────────────────────────────────────────────────────────────
# Conversation isolation
# ─────────────────────────────────────────────────────────────


def test_rm_deletes_history_with_local_files_and_cascaded_rows(env) -> None:
    first = _handover(
        env,
        files=[{"filename": "notes.txt", "content_base64": base64.b64encode(b"notes").decode()}],
    )["conversation"]
    first_detail = _wait(env, first["id"], _done)
    second = _handover(env, new_conversation=True)["conversation"]
    _wait(env, second["id"], _done)
    path = f"/api/jira-agent/conversations/{first['id']}"
    local_folder = Path(settings.jira_agent_data_dir) / first["id"]
    assert local_folder.exists()
    assert env.client.delete(path).status_code == 403
    env.as_user("carol")
    comments = list(env.jira.comments)
    response = env.client.delete(path)
    assert response.status_code == 200
    assert response.json()["deleted"] is True
    assert not local_folder.exists()
    assert env.fake.params("fs/remove")[-1] == {
        "path": first["workspace"],
        "recursive": True,
        "force": True,
    }
    assert not any(name.startswith(first["workspace"] + "/") for name in env.fake.files)
    assert any(name.startswith(second["workspace"] + "/") for name in env.fake.files)
    assert env.jira.comments == comments
    assert env.client.get(path).status_code == 404
    assert env.client.get(path + "/events").status_code == 404
    assert env.client.delete(path).status_code == 404
    assert [
        c["id"] for c in env.client.get("/api/jira-agent/issues/MC3-7672").json()["conversations"]
    ] == [second["id"]]
    assert _detail(env, second["id"])["turns"]
    conn = connect_jira_agent(settings.jira_agent_database_url)
    try:
        for table in ("jira_agent_turns", "jira_agent_events", "jira_agent_files"):
            assert (
                conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE conversation_id=?", (first["id"],)
                ).fetchone()[0]
                == 0
            )
    finally:
        conn.close()
    file = first_detail["files"][0]
    assert env.client.get(path + f"/files/{file['id']}").status_code == 404


@pytest.mark.parametrize("with_history", [False, True])
def test_rm_deletes_latest_conversation_and_can_handover_again(env, with_history):
    old = _handover(env)["conversation"]
    _wait(env, old["id"], _done)
    current = _handover(env, new_conversation=True)["conversation"] if with_history else old
    _wait(env, current["id"], _done)
    path = f"/api/jira-agent/conversations/{current['id']}"
    assert env.client.delete(path).status_code == 403
    env.as_user("carol")
    response = env.client.delete(path)
    assert response.status_code == 200, response.text
    assert response.json()["warning"] == ""
    assert env.client.get(path).status_code == 404
    assert not (Path(settings.jira_agent_data_dir) / current["id"]).exists()
    assert not any(name.startswith(current["workspace"] + "/") for name in env.fake.files)
    preview = env.client.get("/api/jira-agent/issues/MC3-7672").json()
    assert preview["open_conversation"] is None
    assert [c["id"] for c in preview["conversations"]] == ([old["id"]] if with_history else [])
    fresh = _handover(env)["conversation"]
    assert fresh["id"] != current["id"]
    _wait(env, fresh["id"], _done)


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "queued"),
        ("status", "running"),
        ("delivery_status", "collecting"),
        ("comment_status", "pending"),
    ],
)
def test_history_deletion_rejects_unfinished_work(env, monkeypatch, field, value, closed) -> None:
    first = _handover(env)["conversation"]
    finished = _wait(env, first["id"], _done)
    if closed:
        second = _handover(env, new_conversation=True)["conversation"]
        _wait(env, second["id"], _done)
    # Keep the artificial unfinished row stable while checking the delete endpoint.
    monkeypatch.setattr(runner_scheduler, "schedule_once", lambda _runner=None: None)
    conn = connect_jira_agent(settings.jira_agent_database_url)
    try:
        with transaction(conn):
            repo.update_turn(conn, finished["turns"][0]["id"], **{field: value})
        env.as_user("carol")
        response = env.client.delete(f"/api/jira-agent/conversations/{first['id']}")
        assert response.status_code == 409
        assert repo.get_conversation(conn, first["id"]) is not None
        with transaction(conn):
            repo.update_turn(
                conn, finished["turns"][0]["id"], **{field: finished["turns"][0][field]}
            )
    finally:
        conn.close()


def test_new_conversation_for_same_assignee_and_assignee_changes(env) -> None:
    first = _handover(env)["conversation"]
    _wait(env, first["id"], _done)

    again = _handover(env)
    assert again["created"] is False
    assert again["conversation"]["id"] == first["id"]

    second = _handover(env, new_conversation=True)["conversation"]
    assert second["id"] != first["id"]
    assert second["workspace"] != first["workspace"]
    old = _detail(env, first["id"])["conversation"]
    assert (old["status"], old["close_reason"], old["read_only"]) == (
        "closed",
        "new_conversation",
        True,
    )
    _wait(env, second["id"], _done)
    assert env.fake.threads == 2
    deadline = time.monotonic() + 5
    while {"threadId": "thr_1"} not in env.fake.params("thread/archive"):
        assert time.monotonic() < deadline, "old thread was not archived"
        time.sleep(0.05)

    closed = env.client.post(
        f"/api/jira-agent/conversations/{first['id']}/messages", json={"text": "继续"}
    )
    assert closed.status_code == 409

    # alice hands the issue to bob: alice's conversation ends read-only.
    env.jira.assignee = "bob"
    stale = env.client.post(
        f"/api/jira-agent/conversations/{second['id']}/messages", json={"text": "继续"}
    )
    assert stale.status_code == 409
    assert "assignee 已变更" in stale.json()["error"]
    assert _detail(env, second["id"])["conversation"]["close_reason"] == "superseded"

    env.as_user("bob")
    third = _handover(env)["conversation"]
    assert third["owner"] == "bob"
    _wait(env, third["id"], _done)

    # back to alice: still a brand-new conversation, nothing revived.
    env.jira.assignee = "alice"
    env.as_user("alice")
    fourth = _handover(env)["conversation"]
    assert fourth["id"] not in {first["id"], second["id"], third["id"]}
    assert fourth["owner"] == "alice"
    assert (
        env.client.get(f"/api/jira-agent/conversations/{third['id']}").status_code == 404
    )  # bob's
    env.as_user("carol")
    assert _detail(env, third["id"])["conversation"]["close_reason"] == "superseded"

    conn = connect_jira_agent(settings.jira_agent_database_url)
    try:
        open_rows = conn.execute(
            "SELECT COUNT(*) FROM jira_agent_conversations WHERE issue_key = 'MC3-7672' "
            "AND status = 'open'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert open_rows == 1


# ─────────────────────────────────────────────────────────────
# Queue and control
# ─────────────────────────────────────────────────────────────


def test_queue_limit_merge_steer_and_cancel(env) -> None:
    env.fake.plans = ["hold", "complete"]
    running = _handover(env, "MC3-1")["conversation"]
    _wait(env, running["id"], lambda d: d["conversation"]["phase"] == "running")

    queued = _handover(env, "MC3-2", note="第一条")["conversation"]
    third = _handover(env, "MC3-3")["conversation"]
    detail = _detail(env, queued["id"])
    assert _latest(detail)["status"] == "queued"
    assert _latest(detail)["queue_position"] == 1
    assert _latest(_detail(env, third["id"]))["queue_position"] == 2

    merged = env.client.post(
        f"/api/jira-agent/conversations/{queued['id']}/messages", json={"text": "第二条"}
    )
    assert merged.json()["mode"] == "merged"
    assert len(_detail(env, queued["id"])["turns"]) == 1

    steer = env.client.post(
        f"/api/jira-agent/conversations/{running['id']}/messages", json={"text": "换 GPU0"}
    )
    assert steer.status_code == 200, steer.text
    assert steer.json()["mode"] == "steer"
    assert env.fake.params("turn/steer")[0]["input"][0]["text"] == "换 GPU0"

    assert env.client.post(f"/api/jira-agent/conversations/{third['id']}/cancel").status_code == 200
    assert _latest(_detail(env, third["id"]))["status"] == "cancelled"

    assert (
        env.client.post(f"/api/jira-agent/conversations/{running['id']}/cancel").status_code == 200
    )
    stopped = _wait(env, running["id"], _done)
    assert _latest(stopped)["status"] == "cancelled"
    assert env.fake.params("turn/interrupt")[0]["turnId"] == "turn_1"

    finished = _wait(env, queued["id"], _done)
    assert _latest(finished)["status"] == "completed"
    prompt = env.fake.params("turn/start")[1]["input"][0]["text"]
    assert "第一条" in prompt and "第二条" in prompt
    assert env.fake.turns == 2  # the cancelled queued turn never started


def test_cancel_while_turn_start_is_in_flight_interrupts_the_turn(env) -> None:
    # turn/start has reached the app-server but its response (the turn id)
    # has not come back yet: the turn must still be interrupted on server B.
    env.fake.plans = ["hold"]
    env.fake.turn_start_delay = 1.5
    conversation = _handover(env)["conversation"]
    _wait(env, conversation["id"], lambda d: d["conversation"]["phase"] == "starting")
    assert "turn/start" in env.fake.methods()

    assert (
        env.client.post(f"/api/jira-agent/conversations/{conversation['id']}/cancel").status_code
        == 200
    )
    detail = _wait(env, conversation["id"], _done)
    assert _latest(detail)["status"] == "cancelled"
    assert env.fake.params("turn/interrupt") == [{"threadId": "thr_1", "turnId": "turn_1"}]


def test_turn_timeout_is_counted_from_dequeue(env) -> None:
    _write_conf(env.conf, env.fake.url, timeout=1)
    env.fake.plans = ["hold"]
    conversation = _handover(env)["conversation"]
    detail = _wait(env, conversation["id"], _done)
    assert _latest(detail)["status"] == "failed"
    assert "限时" in _latest(detail)["error"]
    assert env.fake.params("turn/interrupt")


def test_comment_failure_can_be_retried_without_rerunning(env) -> None:
    env.jira.fail_comment = True
    conversation = _handover(env)["conversation"]
    turn = _latest(_wait(env, conversation["id"], _done))
    turn = _send_comment(env, turn)
    assert (turn["status"], turn["comment_status"]) == ("completed", "failed")

    env.jira.fail_comment = False
    retried = env.client.post(f"/api/jira-agent/turns/{turn['id']}/comment/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["turn"]["comment_status"] == "posted"
    assert env.fake.turns == 1
    assert len(env.jira.comments) == 1


def test_turn_can_keep_its_result_on_the_website_only(env) -> None:
    conversation = _handover(env, post_comment=False)["conversation"]
    detail = _wait(env, conversation["id"], _done)
    turn = _latest(detail)
    assert (turn["status"], turn["post_comment"], turn["comment_status"]) == (
        "completed",
        False,
        "",
    )
    assert turn["comment_body"]  # Rendered locally without publishing.
    assert env.jira.comments == []
    kinds = [(event["kind"], event["payload"].get("status")) for event in detail["events"]]
    assert ("jira_comment", "skipped") in kinds
    assert detail["events"][0]["payload"]["post_comment"] is False
    assert env.client.post(f"/api/jira-agent/turns/{turn['id']}/comment/retry").status_code == 409

    # Legacy automatic-publication flags no longer authorize any external write.
    response = env.client.post(
        f"/api/jira-agent/conversations/{conversation['id']}/messages",
        json={"text": "继续"},
    )
    assert response.status_code == 200, response.text
    turn = _latest(_wait(env, conversation["id"], lambda d: _latest(d)["seq"] == 2 and _done(d)))
    assert (turn["post_comment"], turn["comment_status"]) == (False, "")
    assert not env.jira.comments
    response = env.client.post(
        f"/api/jira-agent/conversations/{conversation['id']}/messages",
        json={"text": "发布下一轮结论", "post_comment": True},
    )
    assert response.status_code == 200
    turn = _latest(_wait(env, conversation["id"], lambda d: _latest(d)["seq"] == 3 and _done(d)))
    assert (turn["post_comment"], turn["comment_status"]) == (False, "")
    assert len(env.jira.comments) == 0


def test_latest_message_of_a_turn_decides_whether_it_comments(env) -> None:
    env.fake.plans = ["gate"]
    conversation = _handover(env)["conversation"]
    _wait(env, conversation["id"], _phase("running"))

    steer = env.client.post(
        f"/api/jira-agent/conversations/{conversation['id']}/messages",
        json={"text": "只在网页上回答", "post_comment": False},
    )
    assert steer.json()["mode"] == "steer"
    env.fake.release()

    turn = _latest(_wait(env, conversation["id"], _done))
    assert (turn["status"], turn["post_comment"], turn["comment_status"]) == (
        "completed",
        False,
        "",
    )
    assert env.jira.comments == []


def test_health_reports_bad_token(env) -> None:
    [group] = env.client.get("/api/jira-agent/health").json()["groups"]
    assert group["ok"] is True
    _write_conf(env.conf, env.fake.url, token="wrong")
    [group] = env.client.get("/api/jira-agent/health").json()["groups"]
    assert group["ok"] is False
    assert "401" in group["error"]


def test_startup_marks_leftover_running_turns_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_jira_agent_init_state()
    url = f"sqlite:///{(tmp_path / 'jira_agent.db').as_posix()}"
    monkeypatch.setattr(settings, "jira_agent_database_url", url)
    monkeypatch.setattr(settings, "runtime_conf_path", tmp_path / "missing.conf")
    conn = connect_jira_agent(url)
    with transaction(conn):
        repo.create_conversation(
            conn,
            conversation_id="jac_1",
            issue_key="MC3-1",
            issue_summary="",
            agent_group="HPC",
            owner="alice",
            created_by="alice",
            workspace="/b/w",
        )
        turn = repo.create_turn(
            conn, conversation_id="jac_1", trigger="handover", created_by="alice", input_text=""
        )
        queued_conv = repo.create_conversation(
            conn,
            conversation_id="jac_2",
            issue_key="MC3-2",
            issue_summary="",
            agent_group="NOPE",
            owner="alice",
            created_by="alice",
            workspace="/b/w2",
        )
        repo.create_turn(
            conn,
            conversation_id=queued_conv["id"],
            trigger="handover",
            created_by="alice",
            input_text="",
        )
        assert repo.claim_turn(conn, turn["id"])

    runner = JiraAgentRunner()

    async def cycle() -> None:
        await runner.start()
        await asyncio.sleep(0.2)
        await runner.stop()

    asyncio.run(cycle())
    assert repo.get_turn(conn, turn["id"])["status"] == "interrupted"
    other = repo.latest_turn(conn, "jac_2")
    assert other["status"] == "failed"  # queued turn of an unconfigured group
    conn.close()
    reset_jira_agent_init_state()


# ─────────────────────────────────────────────────────────────
# Website restart recovery
# ─────────────────────────────────────────────────────────────


def _db_turn(turn_id: str) -> dict:
    conn = connect_jira_agent(settings.jira_agent_database_url)
    try:
        return repo.get_turn(conn, turn_id)
    finally:
        conn.close()


def _until(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.05)


def _status_texts(detail: dict) -> list[str]:
    return [
        event["payload"].get("text", "") for event in detail["events"] if event["kind"] == "status"
    ]


def _phase(name: str):
    return lambda detail: detail["conversation"]["phase"] == name


def test_site_restart_reattaches_turn_still_running_on_codex(env) -> None:
    env.fake.plans = ["gate"]
    conversation = _handover(env)["conversation"]
    turn_id = _latest(_wait(env, conversation["id"], _phase("running")))["id"]

    env.stop_site()
    assert _db_turn(turn_id)["status"] == "running"  # left for the next start, not interrupted
    env.start_site()
    _wait(env, conversation["id"], _phase("running"))
    env.fake.release()

    detail = _wait(env, conversation["id"], _done)
    turn = _latest(detail)
    assert (turn["status"], turn["comment_status"]) == ("completed", "")
    assert env.fake.turns == 1
    assert len(env.jira.comments) == 0
    assert [params["threadId"] for params in env.fake.params("thread/resume")] == ["thr_1"]
    assert "已重新接管执行服务上仍在运行的本轮" in _status_texts(detail)
    assert [e["payload"]["status"] for e in detail["events"] if e["kind"] == "command"] == [
        "completed"
    ]


def test_site_restart_collects_turn_finished_while_site_was_down(env) -> None:
    env.fake.plans = ["gate"]
    conversation = _handover(env)["conversation"]
    _wait(env, conversation["id"], _phase("running"))

    env.stop_site()
    env.fake.release()
    _until(lambda: env.fake.turn_state["turn_1"]["status"] == "completed")
    env.start_site()

    detail = _wait(env, conversation["id"], _done)
    turn = _latest(detail)
    assert (turn["status"], turn["conclusion"], turn["comment_status"]) == (
        "completed",
        "fixed_pending_review",
        "",
    )
    assert "本轮已在网站重启期间结束，正在收尾" in _status_texts(detail)
    # the command finished while the site was down: backfilled from thread/turns/list
    assert [e["payload"]["status"] for e in detail["events"] if e["kind"] == "command"] == [
        "completed"
    ]
    assert [f["name"] for f in detail["files"] if f["source"] == "artifact"] == ["fix.patch"]
    assert env.fake.turns == 1
    assert len(env.jira.comments) == 0


def test_site_stopped_while_turn_start_in_flight_adopts_the_started_turn(env) -> None:
    env.fake.plans = ["gate"]
    env.fake.turn_start_delay = 1.0
    conversation = _handover(env)["conversation"]
    turn_id = _latest(_wait(env, conversation["id"], _phase("starting")))["id"]

    env.stop_site()
    _until(lambda: env.fake.turns == 1)  # turn/start still reached the app-server
    assert _db_turn(turn_id)["codex_turn_id"] == ""
    env.fake.turn_start_delay = 0
    env.start_site()

    _wait(env, conversation["id"], _phase("running"))
    assert _db_turn(turn_id)["codex_turn_id"] == "turn_1"
    env.fake.release()
    assert _latest(_wait(env, conversation["id"], _done))["status"] == "completed"
    assert env.fake.turns == 1


def test_unreachable_codex_at_restart_then_followup_stops_leftover_turn(env) -> None:
    env.fake.plans = ["gate", "complete"]
    conversation = _handover(env)["conversation"]
    _wait(env, conversation["id"], _phase("running"))

    env.stop_site()
    _write_conf(env.conf, env.fake.url, token="wrong")
    env.start_site()
    turn = _latest(_wait(env, conversation["id"], _done))
    assert turn["status"] == "interrupted"
    assert "未能重新接管" in turn["error"]

    # turn_1 is still running on the app-server; a new turn/start would join it
    _write_conf(env.conf, env.fake.url)
    sent = env.client.post(
        f"/api/jira-agent/conversations/{conversation['id']}/messages", json={"text": "继续"}
    )
    assert sent.json()["mode"] == "queued"
    detail = _wait(env, conversation["id"], lambda d: _latest(d)["seq"] == 2 and _done(d))
    assert _latest(detail)["status"] == "completed"
    assert env.fake.params("turn/interrupt") == [{"threadId": "thr_1", "turnId": "turn_1"}]
    assert env.fake.turns == 2
    assert "执行服务上本对话还有未结束的上一轮，先中断它" in _status_texts(detail)


def test_startup_requeues_analysis_but_does_not_publish_pending_comment(env) -> None:
    env.stop_site()
    conn = connect_jira_agent(settings.jira_agent_database_url)
    try:
        with transaction(conn):
            for cid, key in (("jac_new", "MC3-1"), ("jac_done", "MC3-2")):
                repo.create_conversation(
                    conn,
                    conversation_id=cid,
                    issue_key=key,
                    issue_summary="",
                    agent_group="HPC",
                    owner="alice",
                    created_by="alice",
                    workspace=f"/b/workspaces/{cid}",
                )
            unstarted = repo.create_turn(
                conn,
                conversation_id="jac_new",
                trigger="handover",
                created_by="alice",
                input_text="",
            )
            assert repo.claim_turn(conn, unstarted["id"])  # stopped before a thread existed
            finished = repo.create_turn(
                conn,
                conversation_id="jac_done",
                trigger="handover",
                created_by="alice",
                input_text="",
            )
            repo.update_turn(
                conn,
                finished["id"],
                status="completed",
                comment_status="pending",
                comment_body="结论",
            )
            repo.prepare_comment(conn, finished["id"], "结论")
    finally:
        conn.close()
    env.start_site()

    assert _latest(_wait(env, "jac_new", _done))["status"] == "completed"
    assert env.fake.turns == 1
    assert _db_turn(finished["id"])["comment_status"] == "failed"
    assert len([item for item in env.jira.comments if item[0] == "MC3-2"]) == 0
    assert finished["id"] in _db_turn(finished["id"])["comment_body"]


def test_actions_are_refused_while_restarted_site_reattaches(env) -> None:
    env.fake.plans = ["gate"]
    cid = _handover(env)["conversation"]["id"]
    _wait(env, cid, _phase("running"))

    env.stop_site()
    env.fake.resume_delay = 1.5  # keep the re-attach in progress
    env.start_site()
    _wait(env, cid, _phase("recovering"))
    refused = [
        env.client.post(f"/api/jira-agent/conversations/{cid}/cancel"),
        env.client.post(f"/api/jira-agent/conversations/{cid}/messages", json={"text": "补充"}),
        env.client.post(
            "/api/jira-agent/conversations",
            json={"issue_key": "MC3-7672", "new_conversation": True},
        ),
    ]
    for response in refused:
        assert response.status_code == 409, response.text
        assert "正在重新接管" in response.text
    assert _detail(env, cid)["conversation"]["status"] == "open"

    _wait(env, cid, _phase("running"))  # once re-attached the actions work again
    assert env.client.post(f"/api/jira-agent/conversations/{cid}/cancel").status_code == 200
    turn = _latest(_wait(env, cid, _done))
    assert turn["status"] == "cancelled"
    assert env.fake.params("turn/interrupt") == [{"threadId": "thr_1", "turnId": "turn_1"}]
    assert env.jira.comments == []


def test_restart_does_not_run_turns_of_closed_conversations(env) -> None:
    env.stop_site()
    conn = connect_jira_agent(settings.jira_agent_database_url)
    turns = {}
    try:
        with transaction(conn):
            for cid, key in (("jac_a", "MC3-1"), ("jac_b", "MC3-2"), ("jac_c", "MC3-3")):
                repo.create_conversation(
                    conn,
                    conversation_id=cid,
                    issue_key=key,
                    issue_summary="",
                    agent_group="HPC",
                    owner="alice",
                    created_by="alice",
                    workspace=f"/b/workspaces/{cid}",
                )
                turns[cid] = repo.create_turn(
                    conn, conversation_id=cid, trigger="handover", created_by="alice", input_text=""
                )["id"]
            # a: closed, then the site crashed while turn/start had not reached the app-server
            repo.set_thread_id(conn, "jac_a", "thr_gone")
            assert repo.claim_turn(conn, turns["jac_a"])
            # b: closed and crashed before a thread existed; c: closed with a turn still queued
            assert repo.claim_turn(conn, turns["jac_b"])
            for cid in turns:
                repo.close_conversation(conn, cid, "superseded")
    finally:
        conn.close()
    env.start_site()

    for turn_id in turns.values():
        _until(lambda turn_id=turn_id: _db_turn(turn_id)["status"] == "cancelled")
    assert env.fake.params("turn/start") == []
    assert env.jira.comments == []


# ─────────────────────────────────────────────────────────────
# Pure helpers
# ─────────────────────────────────────────────────────────────


def test_workspace_paths_cannot_escape() -> None:
    root = "/b/workspaces/MC3-1-jac_1"
    assert (
        domain.resolve_workspace_path(root, "artifacts/fix.patch") == f"{root}/artifacts/fix.patch"
    )
    assert (
        domain.resolve_workspace_path(root, f"{root}/artifacts/a.log") == f"{root}/artifacts/a.log"
    )
    assert domain.resolve_workspace_path(root, "../MC3-1-jac_2/x") is None
    assert domain.resolve_workspace_path(root, "/etc/passwd") is None
    assert domain.safe_filename("../../etc/passwd") == "passwd"


def test_group_selection_and_comment_rendering() -> None:
    required = {"CODEX_WS_TOKEN": "t", "TURN_TIMEOUT_SECONDS": "600", "MAX_CONCURRENT": "1"}
    groups = domain.groups_from_sections(
        {
            "HPC": {
                **required,
                "DISPLAY_NAME": "HPC",
                "CODEX_WS_URL": "ws://b:1",
                "WORKSPACE_ROOT": "/w",
                "COMPONENTS": "PDE_HPC",
            },
            "PYTORCH": {
                **required,
                "DISPLAY_NAME": "PyTorch",
                "CODEX_WS_URL": "ws://p:1",
                "WORKSPACE_ROOT": "/p",
                "COMPONENTS": "PDE_PYTORCH",
            },
        }
    )
    assert domain.group_for_issue(groups, ["pde_pytorch"]).name == "PYTORCH"
    assert domain.group_for_issue(groups, ["OTHER"]).name == "HPC"

    body = domain.render_jira_comment(
        group=groups["HPC"],
        result={
            **RESULT,
            "conclusion": "not_our_group",
            "action_required": "needs_handoff",
            "ownership": {
                "belongs_to_us": "no",
                "target_group": "PyTorch 组",
                "reasoning": "算子报错",
            },
            "next_steps": ["由 PyTorch 组按复现命令核对算子实现"],
        },
        turn_seq=1,
        owner="alice",
        conversation_url="",
        patches=[],
    )
    assert "*建议接手*：PyTorch 组" in body
    assert "算子报错" in body
    assert body.count("由 PyTorch 组按复现命令核对算子实现") == 1
    assert "*根因*" not in body
    assert "不会修改 assignee、状态或代码；后续操作由 assignee 审核决定。" in body

    body = domain.render_jira_comment(
        group=groups["HPC"],
        result={
            **RESULT,
            "conclusion": "scope_narrowed",
            "action_required": "needs_info",
            "assistance": {
                "current_issue": "只有异常版本耗时，无法计算回退幅度",
                "owner": "工单 assignee",
                "request": "提供正常版本的版本号、命令、输入和总耗时",
            },
            "fix": {"description": ""},
        },
        turn_seq=2,
        owner="alice",
        conversation_url="",
        patches=[],
    )
    assert "*需要补充*：工单 assignee：提供正常版本的版本号、命令、输入和总耗时" in body
    assert "只有异常版本耗时，无法计算回退幅度" in body
    assert "*下一步建议*" not in body
    assert "*根因*" not in body

    body = domain.render_jira_comment(
        group=groups["HPC"],
        result=RESULT,
        turn_seq=3,
        owner="alice",
        conversation_url="",
        patches=[],
    )
    assert "修复尾部元素未计算" in body
    assert "改为向上取整" in body
    assert "*修复补丁*" not in body


def test_result_status_validation_and_legacy_mapping() -> None:
    valid = {
        **RESULT,
        "conclusion": "scope_narrowed",
        "action_required": "needs_info",
        "assistance": {
            "current_issue": "只拿到异常版本耗时，无法判断回退幅度",
            "owner": "工单 assignee",
            "request": "提供一次正常版本记录，包含版本、输入、命令和总耗时",
        },
        "fix": {"description": ""},
    }
    assert domain.parse_result(json.dumps(valid, ensure_ascii=False)) == valid
    legacy = {
        key: value for key, value in RESULT.items() if key not in {"action_required", "assistance"}
    }
    legacy["conclusion"] = "needs_help"
    assert domain.parse_stored_result(json.dumps(legacy)) == legacy
    assert domain.result_state(legacy) == ("insufficient_evidence", "needs_help")
    with pytest.raises(ValueError, match="conclusion"):
        domain.parse_result(json.dumps(legacy))
    invalid = {**valid, "conclusion": "cannot_reproduce"}
    with pytest.raises(ValueError, match="不匹配"):
        domain.parse_result(json.dumps(invalid))
    invalid = {
        **valid,
        "assistance": {"current_issue": "", "owner": "", "request": ""},
    }
    with pytest.raises(ValueError, match="assistance"):
        domain.parse_result(json.dumps(invalid))

    handoff = {
        **RESULT,
        "conclusion": "not_our_group",
        "action_required": "needs_handoff",
        "assistance": {
            "current_issue": "已定位到 SDK 组件",
            "owner": "SDK 维护团队",
            "request": "继续定位具体调用点",
        },
        "ownership": {
            "belongs_to_us": "no",
            "target_group": "SDK 维护团队",
            "reasoning": "交叉验证表明问题跟随 SDK",
        },
        "fix": {"description": ""},
        "next_steps": ["SDK 维护团队继续定位具体调用点"],
    }
    normalized = domain.parse_result(json.dumps(handoff, ensure_ascii=False))
    assert normalized["assistance"] == {"current_issue": "", "owner": "", "request": ""}
    assert normalized["ownership"] == handoff["ownership"]
    assert normalized["next_steps"] == handoff["next_steps"]


@pytest.mark.parametrize("conclusion", ["scope_narrowed", "not_our_group"])
def test_handoff_preserves_technical_depth_and_reproduction(conclusion) -> None:
    result = {
        **RESULT,
        "conclusion": conclusion,
        "action_required": "needs_handoff",
        "ownership": {
            "belongs_to_us": "no",
            "target_group": "SDK 维护团队",
            "reasoning": "已确认外部调用路径，内部机制尚未确认",
        },
        "summary": "独立案例已复现同一异常，详见 artifacts/repro.cpp",
        "root_cause": "",
        "fix": {"description": ""},
        "reproduction": {
            "reproduced": True,
            "environment": "正常与异常 SDK",
            "steps": ["./repro --check"],
        },
        "artifacts": ["artifacts/repro.cpp"],
    }
    parsed = domain.parse_result(json.dumps(result, ensure_ascii=False))
    assert parsed["conclusion"] == conclusion
    assert domain.result_state(parsed) == (conclusion, "needs_handoff")
    group = domain.AgentGroup("HPC", "HPC", "ws://b:1", "t", "/w", (), "", 600, 1)
    body = domain.render_jira_comment(
        group=group,
        result=parsed,
        turn_seq=1,
        owner="alice",
        conversation_url="",
        patches=[],
    )
    assert "独立案例已复现同一异常" in body
    assert "*建议接手*：SDK 维护团队" in body
    assert "内部机制尚未确认" in body
    assert parsed["reproduction"]["steps"] == ["./repro --check"]
    assert "./repro --check" not in body
    assert "*根因*" not in body
    assert "*修复补丁*" not in body

    empty = {**parsed, "reproduction": {"reproduced": False, "environment": "", "steps": []}}
    body = domain.render_jira_comment(
        group=group,
        result=empty,
        turn_seq=1,
        owner="alice",
        conversation_url="",
        patches=[],
    )
    assert "*复现结果*" not in body
    for ownership in [
        {**parsed["ownership"], "belongs_to_us": "yes"},
        {**parsed["ownership"], "target_group": ""},
    ]:
        with pytest.raises(ValueError, match="needs_handoff"):
            domain.parse_result(json.dumps({**parsed, "ownership": ownership}))


@pytest.mark.parametrize("conclusion", ["scope_narrowed", "root_cause_confirmed"])
def test_investigative_handoff_preserves_uncertain_ownership(conclusion) -> None:
    result = {
        **RESULT,
        "conclusion": conclusion,
        "action_required": "needs_handoff",
        "ownership": {
            "belongs_to_us": "unclear",
            "target_group": "运行时维护团队",
            "reasoning": (
                "错误发生在设备缓冲区传输阶段，需要组件日志继续区分调用方与运行时；缺陷责任未定"
            ),
        },
        "fix": {"description": ""},
    }
    parsed = domain.parse_result(json.dumps(result, ensure_ascii=False))
    assert parsed["ownership"] == result["ownership"]
    assert domain.result_state(parsed) == (conclusion, "needs_handoff")
    for field in ("target_group", "reasoning"):
        with pytest.raises(ValueError, match="needs_handoff"):
            domain.parse_result(
                json.dumps(
                    {
                        **result,
                        "ownership": {**result["ownership"], field: "  "},
                    }
                )
            )
    with pytest.raises(ValueError, match="not_our_group"):
        domain.parse_result(json.dumps({**result, "conclusion": "not_our_group"}))


def test_new_result_schema_requests_depth_and_keeps_legacy_readable() -> None:
    conclusions = domain.RESULT_SCHEMA["properties"]["conclusion"]["enum"]
    assert "scope_narrowed" in conclusions
    assert "not_our_group" not in conclusions
    historical = {**RESULT, "conclusion": "not_our_group"}
    historical.pop("action_required")
    stored = domain.parse_stored_result(json.dumps(historical))
    assert domain.result_state(stored) == ("not_our_group", "needs_handoff")


def test_ssh_target_and_public_key_fingerprint() -> None:
    assert domain.parse_ssh_target(" hpc@10.2.118.75 ") == "hpc@10.2.118.75"
    for bad in (
        "-oProxyCommand=x@h",
        "hpc@-oProxyCommand=x",
        "hpc@10.0.0.1:22",
        "a b@h",
        "hpc",
        "",
        "hpc@h;rm",
    ):
        with pytest.raises(ValueError):
            domain.parse_ssh_target(bad)
    assert domain.ssh_public_key_info(PUBKEY.decode()) == {
        "type": "ssh-ed25519",
        "fingerprint": FINGERPRINT,
        "comment": "hpc-jira-agent@B",
    }
    with pytest.raises(ValueError):
        domain.ssh_public_key_info("ssh-ed25519 not-base64!")


# ─────────────────────────────────────────────────────────────
# Execution machines
# ─────────────────────────────────────────────────────────────


def test_auto_machine_prompt_lists_system_machines_and_result_records_used_machine(env) -> None:
    conversation = _handover(env)["conversation"]
    assert conversation["machine"] == ""
    _wait(env, conversation["id"], _done)
    turn_start = env.fake.params("turn/start")[0]
    prompt = turn_start["input"][0]["text"]
    assert "按工单需要从下列系统机器中选择一台" in prompt
    assert f"| `{SYSTEM_MACHINE}` | 1×A100 40GB \\| CUDA 12 |" in prompt
    assert "machine" in turn_start["outputSchema"]["required"]
    assert not env.jira.comments
    assert _latest(_detail(env, conversation["id"]))["result"]["machine"] == SYSTEM_MACHINE
    assert _detail(env, conversation["id"])["conversation"]["machine_used"] == SYSTEM_MACHINE

    sent = env.client.post(
        f"/api/jira-agent/conversations/{conversation['id']}/messages", json={"text": "继续"}
    )
    assert sent.status_code == 200, sent.text
    _wait(env, conversation["id"], lambda d: _latest(d)["seq"] == 2 and _done(d))
    assert SYSTEM_MACHINE in env.fake.params("turn/start")[1]["input"][0]["text"]


def test_machine_shows_up_while_the_turn_is_still_running(env) -> None:
    env.fake.plans = ["hold"]
    conversation = _handover(env)["conversation"]
    # the first command logs in to a system machine: no need to wait for the result
    detail = _wait(
        env, conversation["id"], lambda d: d["conversation"]["machine_used"] == SYSTEM_MACHINE
    )
    assert _latest(detail)["status"] == "running"
    assert (
        env.client.post(f"/api/jira-agent/conversations/{conversation['id']}/cancel").status_code
        == 200
    )
    assert _latest(_wait(env, conversation["id"], _done))["status"] == "cancelled"


def test_rm_maintains_system_machines(env) -> None:
    machines = env.client.get("/api/jira-agent/machines").json()
    assert machines["can_manage"] is False
    assert [m["ssh_target"] for m in machines["machines"]] == [SYSTEM_MACHINE]
    assert machines["groups"] == [{"name": "HPC", "display_name": "HPC 数字员工"}]
    body = {"agent_group": "HPC", "ssh_target": "hpc2@10.2.118.76", "description": "2×A100"}
    assert env.client.post("/api/jira-agent/machines", json=body).status_code == 403

    env.as_user("carol")
    created = env.client.post("/api/jira-agent/machines", json=body)
    assert created.status_code == 200, created.text
    machine_id = created.json()["machine"]["id"]
    assert env.client.post("/api/jira-agent/machines", json=body).status_code == 409
    for bad in ("-oProxyCommand=x@h", "hpc@10.0.0.1:22", "hpc@h ost", "nohost"):
        assert (
            env.client.post(
                "/api/jira-agent/machines", json={**body, "ssh_target": bad}
            ).status_code
            == 400
        ), bad
    assert (
        env.client.post(
            "/api/jira-agent/machines", json={**body, "agent_group": "NOPE"}
        ).status_code
        == 400
    )
    updated = env.client.put(
        f"/api/jira-agent/machines/{machine_id}",
        json={"ssh_target": "hpc3@10.2.118.77", "description": "改"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["machine"]["ssh_target"] == "hpc3@10.2.118.77"

    for machine in env.client.get("/api/jira-agent/machines").json()["machines"]:
        assert env.client.delete(f"/api/jira-agent/machines/{machine['id']}").status_code == 200
    assert env.client.delete(f"/api/jira-agent/machines/{machine_id}").status_code == 404

    env.as_user("alice")  # the automatic choice needs a system machine
    empty = env.client.post(
        "/api/jira-agent/conversations", json={"issue_key": "MC3-1", **_preflight(env)}
    )
    assert empty.status_code == 409
    assert "系统机器列表为空" in empty.json()["error"]


def _key_session(env, session_id: str, predicate, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        response = env.client.get(f"/api/jira-agent/ssh-key-sessions/{session_id}")
        assert response.status_code == 200, response.text
        session = response.json()
        if predicate(session):
            return session
        if time.monotonic() > deadline:
            raise AssertionError(f"key session condition not reached: {session}")
        time.sleep(0.05)


def _finished(session: dict) -> bool:
    return session["status"] not in ("running", "verifying")


def _start_key_session(env, target: str) -> str:
    response = env.client.post(
        "/api/jira-agent/ssh-key-sessions", json={"agent_group": "HPC", "target": target}
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _upload_key(env, target: str) -> str:
    """Run one key upload that succeeds; returns the session id."""
    session_id = _start_key_session(env, target)
    _key_session(env, session_id, lambda s: "password:" in s["output"])
    env.client.post(
        f"/api/jira-agent/ssh-key-sessions/{session_id}/input", json={"data": "s3cret\n"}
    )
    assert _key_session(env, session_id, _finished)["status"] == "succeeded"
    return session_id


def test_user_given_machine_needs_a_fresh_key_upload_for_each_handover(env) -> None:
    target = "tester@10.0.0.9"

    def prepare(target, session="", issue="MC3-1"):
        return env.client.post(
            "/api/jira-agent/execution-preflights",
            json={
                "agent_group": "HPC",
                "context": {"kind": "jira", "issue_key": issue},
                "execution": {"mode": "custom", "targets": [{"target": target}]},
                "key_sessions": {target: session},
            },
        )

    refused = prepare(target)
    assert refused.status_code == 409
    assert "上传 SSH 公钥到 tester@10.0.0.9" in refused.json()["error"]
    bad = prepare("-oProxyCommand=sh@x")
    assert bad.status_code == 400

    info = env.client.get("/api/jira-agent/ssh-key-info", params={"group": "HPC"}).json()
    assert (info["fingerprint"], info["comment"]) == (FINGERPRINT, "hpc-jira-agent@B")

    session_id = _start_key_session(env, target)
    _key_session(env, session_id, lambda s: "password:" in s["output"])
    [pty] = [params for params in env.fake.params("command/exec") if params.get("tty")]
    assert pty["command"] == [
        "ssh-copy-id",
        "-i",
        f"{KEY_PATH}.pub",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=10",
        target,
    ]
    # the app-server enforces the limit; its default (10 s) is too short to type a password
    assert pty["timeoutMs"] == 60_000
    assert "disableTimeout" not in pty

    env.as_user("bob")  # only the user who started it
    assert env.client.get(f"/api/jira-agent/ssh-key-sessions/{session_id}").status_code == 404
    assert (
        env.client.post(
            f"/api/jira-agent/ssh-key-sessions/{session_id}/input",
            json={"data": "x\n"},
        ).status_code
        == 404
    )
    env.as_user("alice")
    again = env.client.post(
        "/api/jira-agent/ssh-key-sessions", json={"agent_group": "HPC", "target": target}
    )
    assert again.status_code == 409  # one live session per user

    sent = env.client.post(
        f"/api/jira-agent/ssh-key-sessions/{session_id}/input", json={"data": "s3cret\n"}
    )
    assert sent.status_code == 200, sent.text
    done = _key_session(env, session_id, _finished)
    assert (done["status"], done["exit_code"]) == ("succeeded", 0), done
    assert "Number of key(s) added" in done["output"]
    [check] = [params for params in env.fake.params("command/exec") if not params.get("tty")]
    assert check["command"][:3] == ["ssh", "-o", "BatchMode=yes"]
    assert check["command"][-2:] == [target, "true"]

    env.as_user("carol")  # the upload belongs to the user who did it
    other = prepare(target, session_id)
    assert other.status_code == 409
    env.as_user("alice")
    elsewhere = prepare("tester@10.0.0.8", session_id)
    assert elsewhere.status_code == 409

    conversation = _handover(env, "MC3-1", machine=target, ssh_key_session_id=session_id)[
        "conversation"
    ]
    assert conversation["machine"] == target
    _wait(env, conversation["id"], _done)
    prompt = env.fake.params("turn/start")[0]["input"][0]["text"]
    assert f"用户指定的机器 `ssh {target}`" in prompt
    assert SYSTEM_MACHINE not in prompt

    # what was typed is only forwarded: not in any file the website wrote
    stored = b"".join(path.read_bytes() for path in env.tmp.rglob("*") if path.is_file())
    assert b"s3cret" not in stored

    # the upload admits one hand-over; the next one needs its own upload
    reused = prepare(target, session_id, "MC3-2")
    assert reused.status_code == 409
    second = _handover(env, "MC3-2", machine=target, ssh_key_session_id=_upload_key(env, target))
    assert second["conversation"]["machine"] == target


def test_failed_or_timed_out_key_uploads_admit_no_handover(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.jira_agent.shared import ssh_key_service as jira_agent_ssh_key

    target = "tester@10.0.0.9"
    env.fake.verify_exit = 255  # key copied, but server B still cannot log in with it
    session_id = _start_key_session(env, target)
    _key_session(env, session_id, lambda s: "password:" in s["output"])
    env.client.post(
        f"/api/jira-agent/ssh-key-sessions/{session_id}/input", json={"data": "s3cret\n"}
    )
    failed = _key_session(env, session_id, _finished)
    assert failed["status"] == "failed"
    assert "免密登录" in failed["message"] and "Permission denied" in failed["message"]
    refused = env.client.post(
        "/api/jira-agent/conversations",
        json={
            "issue_key": "MC3-1",
            "machine": target,
            "ssh_key_session_id": session_id,
            "request_id": "failed-key-handover",
        },
    )
    assert refused.status_code == 409, refused.text

    env.fake.verify_exit = 0
    session_id = _start_key_session(env, target)
    _key_session(env, session_id, lambda s: "password:" in s["output"])
    env.client.post(
        f"/api/jira-agent/ssh-key-sessions/{session_id}/input", json={"data": "wrong\n"}
    )
    wrong = _key_session(env, session_id, _finished)
    assert (wrong["status"], wrong["exit_code"]) == ("failed", 1)
    assert "退出码 1" in wrong["message"]

    monkeypatch.setattr(jira_agent_ssh_key, "PROCESS_TIMEOUT_MS", 300)  # nobody types in time
    session_id = _start_key_session(env, target)
    timed_out = _key_session(env, session_id, _finished)
    assert (timed_out["status"], timed_out["exit_code"]) == ("failed", 124)
    assert "秒未完成" in timed_out["message"]
    assert not env.fake.params(
        "command/exec/terminate"
    )  # killed by the app-server, not the website

    assert len([params for params in env.fake.params("command/exec") if not params.get("tty")]) == 1


def test_old_database_loses_the_ssh_key_records_table(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    import sqlite3

    old = sqlite3.connect(path)
    old.execute("CREATE TABLE jira_agent_ssh_keys (id TEXT PRIMARY KEY, username TEXT)")
    old.execute("INSERT INTO jira_agent_ssh_keys VALUES ('jak_1', 'alice')")
    old.commit()
    old.close()
    reset_jira_agent_init_state()

    conn = connect_jira_agent(f"sqlite:///{path.as_posix()}")
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    reset_jira_agent_init_state()
    assert "jira_agent_ssh_keys" not in tables
    assert "jira_agent_conversations" in tables


@pytest.mark.parametrize("post", [True, False])
def test_missing_artifact_can_be_retried_without_running_model(env, monkeypatch, post):
    monkeypatch.setitem(
        RESULT, "artifacts", ["artifacts/fix.patch", "artifacts/REPORT.md", "artifacts/fix.patch"]
    )
    conversation = _handover(env, post_comment=post)["conversation"]
    cid, workspace = conversation["id"], conversation["workspace"]
    detail = _wait(env, cid, _done)
    turn = _latest(detail)
    assert turn["status"] == "completed"
    assert turn["conclusion"] == "fixed_pending_review"
    assert turn["result"]["summary"] == RESULT["summary"]
    assert turn["delivery_status"] == "incomplete"
    assert detail["conversation"]["state"] == "delivery_incomplete"
    assert turn["delivery_errors"][0]["path"] == "artifacts/REPORT.md"
    assert turn["comment_status"] == "" and env.jira.comments == []
    assert len([f for f in detail["files"] if f["source"] == "artifact"]) == 1
    before = len(env.fake.params("turn/start"))
    patch_reads = len(
        [p for p in env.fake.params("fs/readFile") if p["path"].endswith("fix.patch")]
    )
    # Already collected files remain frozen, while the missing file is added.
    env.fake.files[f"{workspace}/artifacts/REPORT.md"] = b"Verified report"
    env.fake.files[f"{workspace}/artifacts/fix.patch"] = b"different later content"
    response = env.client.post(f"/api/jira-agent/turns/{turn['id']}/delivery/retry")
    assert response.status_code == 200, response.text
    assert response.json()["turn"]["delivery_status"] == "complete"
    detail = _detail(env, cid)
    assert detail["conversation"]["state"] == "waiting_review"
    assert _latest(detail)["delivery_errors"] == []
    assert len(env.fake.params("turn/start")) == before
    assert (
        len([p for p in env.fake.params("fs/readFile") if p["path"].endswith("fix.patch")])
        == patch_reads
    )
    assert len([f for f in detail["files"] if f["source"] == "artifact"]) == 2
    assert len([e for e in detail["events"] if e["kind"] == "result"]) == 1
    assert len([e for e in detail["events"] if e["kind"] == "delivery"]) == 1
    assert len(env.jira.comments) == 0
    patch_record = next(
        f for f in detail["files"] if f["source"] == "artifact" and f["name"] == "fix.patch"
    )
    assert patch_record["preview"] == PATCH.decode()
    if post:
        _send_comment(env, _latest(detail))
        assert "向上取整后原案例验证通过" in env.jira.comments[0][1]
        assert "different later content" not in env.jira.comments[0][1]
    assert env.client.post(f"/api/jira-agent/turns/{turn['id']}/delivery/retry").status_code == 409
    assert len(env.jira.comments) == int(post)


@pytest.mark.parametrize("kind", ["outside", "oversize"])
def test_invalid_artifact_blocks_delivery_and_comment(env, monkeypatch, kind):
    path = "../../etc/passwd" if kind == "outside" else "artifacts/fix.patch"
    monkeypatch.setitem(RESULT, "artifacts", [path])
    if kind == "oversize":
        monkeypatch.setattr(runner_models, "ARTIFACT_MAX_BYTES", 1)
    conversation = _handover(env)["conversation"]
    detail = _wait(env, conversation["id"], _done)
    turn = _latest(detail)
    assert turn["delivery_status"] == "incomplete"
    assert turn["delivery_errors"][0]["path"] == path
    assert ("不在工作目录内" if kind == "outside" else "超过 10 MiB") in turn["delivery_errors"][0][
        "error"
    ]
    assert not [f for f in detail["files"] if f["source"] == "artifact"]
    assert env.jira.comments == []
    assert env.client.post(f"/api/jira-agent/turns/{turn['id']}/comment/retry").status_code == 409
    if kind == "outside":
        assert not any("passwd" in params["path"] for params in env.fake.params("fs/readFile"))


def test_delivery_retry_permissions_and_unavailable_server(env, monkeypatch):
    monkeypatch.setitem(RESULT, "artifacts", ["artifacts/REPORT.md"])
    conversation = _handover(env)["conversation"]
    turn = _latest(_wait(env, conversation["id"], _done))
    url = f"/api/jira-agent/turns/{turn['id']}/delivery/retry"
    env.as_user("bob")
    assert env.client.post(url).status_code == 404
    env.as_user("carol")
    env.jira.assignee = "bob"
    assert env.client.post(url).status_code == 409
    env.jira.assignee = "alice"
    _write_conf(env.conf, env.fake.url, token="wrong-test-token")
    response = env.client.post(url)
    assert response.status_code == 200
    assert response.json()["turn"]["delivery_status"] == "incomplete"
    assert response.json()["turn"]["result"]["summary"] == RESULT["summary"]
    assert len(env.fake.params("turn/start")) == 1
    assert env.jira.comments == []


def test_delivery_retry_excludes_parallel_retry_and_followup(env, monkeypatch):
    monkeypatch.setitem(RESULT, "artifacts", ["artifacts/REPORT.md"])
    conversation = _handover(env)["conversation"]
    cid = conversation["id"]
    turn = _latest(_wait(env, cid, _done))
    env.fake.files[f"{conversation['workspace']}/artifacts/REPORT.md"] = b"Report"
    env.fake.read_delay = 0.6
    url = f"/api/jira-agent/turns/{turn['id']}/delivery/retry"
    responses = []
    worker = threading.Thread(target=lambda: responses.append(env.client.post(url)))
    worker.start()
    try:
        _wait(env, cid, lambda d: d["conversation"]["state"] == "delivering")
        assert env.client.post(url).status_code == 409
        assert (
            env.client.post(
                f"/api/jira-agent/conversations/{cid}/messages", json={"text": "continue"}
            ).status_code
            == 409
        )
        assert (
            env.client.post(
                "/api/jira-agent/conversations",
                json={"issue_key": conversation["issue_key"], "new_conversation": True},
            ).status_code
            == 409
        )
    finally:
        worker.join(5)
    assert not worker.is_alive()
    assert responses[0].status_code == 200
    assert responses[0].json()["turn"]["delivery_status"] == "complete"
    assert len(env.jira.comments) == 0
    assert len(env.fake.params("turn/start")) == 1


def test_restart_retains_analysis_and_allows_delivery_retry(env, monkeypatch):
    monkeypatch.setitem(RESULT, "artifacts", ["artifacts/REPORT.md"])
    conversation = _handover(env)["conversation"]
    turn = _latest(_wait(env, conversation["id"], _done))
    env.stop_site()
    conn = connect_jira_agent(settings.jira_agent_database_url)
    try:
        with transaction(conn):
            repo.update_turn(conn, turn["id"], delivery_status="collecting")
    finally:
        conn.close()
    env.start_site()
    detail = _detail(env, conversation["id"])
    assert _latest(detail)["delivery_status"] == "incomplete"
    assert _latest(detail)["result"]["summary"] == RESULT["summary"]
    assert len(env.fake.params("turn/start")) == 1
    env.fake.files[f"{conversation['workspace']}/artifacts/REPORT.md"] = b"Report"
    response = env.client.post(f"/api/jira-agent/turns/{turn['id']}/delivery/retry")
    assert response.status_code == 200 and response.json()["turn"]["delivery_status"] == "complete"
    assert len(env.jira.comments) == 0
    assert len(env.fake.params("turn/start")) == 1


def test_delivery_retry_refuses_old_round_after_followup(env, monkeypatch):
    monkeypatch.setitem(RESULT, "artifacts", ["artifacts/REPORT.md"])
    conversation = _handover(env)["conversation"]
    turn = _latest(_wait(env, conversation["id"], _done))
    monkeypatch.setitem(RESULT, "artifacts", [])
    response = env.client.post(
        f"/api/jira-agent/conversations/{conversation['id']}/messages",
        json={"text": "new round", "post_comment": False},
    )
    assert response.status_code == 200
    _wait(env, conversation["id"], lambda d: _latest(d)["seq"] == 2 and _done(d))
    assert env.client.post(f"/api/jira-agent/turns/{turn['id']}/delivery/retry").status_code == 409
    assert env.jira.comments == []


def test_rm_model_choice_persists_in_conversation_and_is_validated(env):
    assert env.client.get("/api/jira-agent/models?group=HPC").status_code == 403
    denied = env.client.post(
        "/api/jira-agent/conversations",
        json={
            "issue_key": "MC3-7672",
            "model": "other-model",
            "effort": "high",
        },
    )
    assert denied.status_code == 403
    env.as_user("carol")
    models = env.client.get("/api/jira-agent/models?group=HPC")
    assert models.status_code == 200
    assert models.json()["default_model"] == "default-model"
    for choice in [{"model": "unknown"}, {"model": "other-model", "effort": "invalid"}]:
        response = env.client.post(
            "/api/jira-agent/conversations", json={"issue_key": "MC3-7672", **choice}
        )
        assert response.status_code == 400, response.text
    cid = _handover(env, model="other-model", effort="high", post_comment=False)["conversation"][
        "id"
    ]
    detail = _wait(env, cid, _done)
    assert _latest(detail)["model"] == "other-model"
    assert _latest(detail)["effort"] == "high"
    params = env.fake.params("turn/start")[-1]
    assert (params["model"], params["effort"]) == ("other-model", "high")
    env.as_user("alice")
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages",
        json={"text": "继续", "post_comment": False},
    )
    assert response.status_code == 200, response.text
    _wait(env, cid, _done)
    params = env.fake.params("turn/start")[-1]
    assert (params["model"], params["effort"]) == ("other-model", "high")
    env.stop_site()
    env.start_site()
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages", json={"text": "重启后继续"}
    )
    assert response.status_code == 200
    detail = _wait(env, cid, _done)
    assert (_latest(detail)["model"], _latest(detail)["effort"]) == ("other-model", "high")
    assert _latest(detail)["post_comment"] is False
    assert not env.jira.comments
    new_cid = _handover(env, new_conversation=True)["conversation"]["id"]
    detail = _wait(env, new_cid, _done)
    assert (_latest(detail)["model"], _latest(detail)["effort"]) == ("default-model", "medium")
    assert _latest(detail)["post_comment"] is False


def test_model_choice_rejected_when_turn_is_active(env):
    env.as_user("carol")
    env.fake.plans = ["hold"]
    cid = _handover(env)["conversation"]["id"]
    _wait(env, cid, lambda d: d["conversation"]["phase"] == "running")
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages",
        json={
            "text": "更换模型",
            "model": "other-model",
            "effort": "high",
        },
    )
    assert response.status_code == 409, response.text
    assert not env.fake.params("turn/steer")
    env.client.post(f"/api/jira-agent/conversations/{cid}/cancel")
    _wait(env, cid, _done)


def _enable_deepseek(env):
    path = "/b/deepseek-models.json"
    env.conf.write_text(
        env.conf.read_text().replace(
            "[jira_agent:HPC]\n",
            f'[jira_agent:HPC]\nMODEL_CATALOGS = {{"deepseek": "{path}"}}\n',
            1,
        )
    )
    env.fake.config = {
        "model_providers": {
            "deepseek": {"name": "DeepSeek", "experimental_bearer_token": "private-test-key"},
        }
    }
    env.fake.files[path] = json.dumps(
        {
            "models": [
                {
                    "slug": name,
                    "display_name": name,
                    "default_reasoning_level": "high",
                    "supported_reasoning_levels": [
                        {"effort": e, "description": e} for e in ["low", "high", "max"]
                    ],
                    "base_instructions": "private model instructions must not reach the browser",
                }
                for name in ["deepseek-flash", "deepseek-v4-pro"]
            ]
        }
    ).encode()
    return path


def test_provider_catalog_and_conversation_boundary(env):
    path = _enable_deepseek(env)
    env.as_user("carol")
    response = env.client.get("/api/jira-agent/models?group=HPC")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["default_provider"] == "openai"
    assert {p["id"] for p in data["providers"]} == {"openai", "deepseek"}
    assert {m["provider"] for m in data["models"]} == {"openai", "deepseek"}
    assert "private" not in response.text and "experimental_bearer_token" not in response.text
    assert path not in response.text
    cid = _handover(
        env, model_provider="deepseek", model="deepseek-flash", effort="high", post_comment=False
    )["conversation"]["id"]
    detail = _wait(env, cid, _done)
    assert detail["conversation"]["model_provider"] == "deepseek"
    thread_id = detail["conversation"]["thread_id"]
    start = env.fake.params("thread/start")[-1]
    assert start["modelProvider"] == "deepseek" and start["model"] == "deepseek-flash"
    assert start["config"] == {"web_search": "disabled"}
    assert "private-test-key" not in json.dumps(start)

    for choice, status in [
        ({"model_provider": "openai", "model": "default-model"}, 409),
        ({"model": "default-model"}, 400),
        ({"model": "deepseek-flash", "effort": "medium"}, 400),
    ]:
        response = env.client.post(
            f"/api/jira-agent/conversations/{cid}/messages", json={"text": "继续", **choice}
        )
        assert response.status_code == status, response.text
    assert len(env.fake.params("turn/start")) == 1
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages",
        json={
            "text": "同服务商换模型",
            "model_provider": "deepseek",
            "model": "deepseek-v4-pro",
            "effort": "max",
        },
    )
    assert response.status_code == 200, response.text
    _wait(env, cid, _done)
    assert env.fake.params("turn/start")[-1]["model"] == "deepseek-v4-pro"
    assert env.fake.params("turn/start")[-1]["effort"] == "max"
    assert env.fake.params("thread/resume")[-1]["modelProvider"] == "deepseek"
    assert _detail(env, cid)["conversation"]["thread_id"] == thread_id

    env.stop_site()
    env.start_site()
    env.as_user("alice")
    denied = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages",
        json={"text": "修改", "model_provider": "openai"},
    )
    assert denied.status_code == 403
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages", json={"text": "沿用设置"}
    )
    assert response.status_code == 200, response.text
    _wait(env, cid, _done)
    assert env.fake.params("thread/resume")[-1]["modelProvider"] == "deepseek"
    assert env.fake.params("turn/start")[-1]["model"] == "deepseek-v4-pro"
    assert not env.jira.comments
    new = _handover(env, new_conversation=True, post_comment=False)["conversation"]
    assert new["model_provider"] == "openai"
    _wait(env, new["id"], _done)
    assert env.fake.params("thread/start")[-1]["modelProvider"] == "openai"
    assert _detail(env, new["id"])["conversation"]["thread_id"] != thread_id


def test_broken_custom_catalog_reports_error_without_hiding_default_models(env):
    path = _enable_deepseek(env)
    env.fake.files[path] = b'{"models": "invalid"}'
    env.as_user("carol")
    response = env.client.get("/api/jira-agent/models?group=HPC")
    assert response.status_code == 200
    data = response.json()
    assert [p["id"] for p in data["providers"]] == ["openai"]
    assert data["errors"][0]["provider"] == "deepseek"
    rejected = env.client.post(
        "/api/jira-agent/conversations",
        json={"issue_key": "MC3-7672", "model_provider": "deepseek"},
    )
    assert rejected.status_code == 400
    cid = _handover(env, post_comment=False)["conversation"]["id"]
    _wait(env, cid, _done)


@pytest.mark.parametrize(
    "provider,model,expected",
    [
        ("", "other-model", ("openai", "other-model", "xhigh")),
        ("openai", "other-model", ("openai", "other-model", "xhigh")),
        ("deepseek", "", ("deepseek", "deepseek-flash", "high")),
        ("deepseek", "deepseek-v4-pro", ("deepseek", "deepseek-v4-pro", "high")),
    ],
)
def test_site_default_model_is_used_without_user_override(env, provider, model, expected):
    _enable_deepseek(env)
    env.fake.config.update(model="default-model", model_reasoning_effort="xhigh")
    env.conf.write_text(
        env.conf.read_text().replace(
            "[jira_agent:HPC]\n",
            f"[jira_agent:HPC]\nMODEL_PROVIDER = {provider}\nMODEL = {model}\n",
        )
    )
    env.as_user("carol")
    response = env.client.get("/api/jira-agent/models?group=HPC")
    assert response.status_code == 200, response.text
    catalog = response.json()
    assert (
        tuple(catalog[k] for k in ("default_provider", "default_model", "default_effort"))
        == expected
    )
    assert {p["id"] for p in catalog["providers"]} == {"openai", "deepseek"}
    env.as_user("alice")
    cid = _handover(env, post_comment=False)["conversation"]["id"]
    detail = _wait(env, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert (
        detail["conversation"]["model_provider"],
        _latest(detail)["model"],
        _latest(detail)["effort"],
    ) == expected
    assert env.fake.params("thread/start")[-1]["modelProvider"] == expected[0]
    assert not env.jira.comments


@pytest.mark.parametrize(
    "initial_provider,legacy_binding", [("openai", False), ("openai", True), ("deepseek", False)]
)
def test_site_default_switch_preserves_existing_conversation(env, initial_provider, legacy_binding):
    _enable_deepseek(env)
    initial_model = "other-model" if initial_provider == "openai" else "deepseek-v4-pro"
    new_provider, new_model, new_effort = (
        ("deepseek", "deepseek-v4-pro", "high")
        if initial_provider == "openai"
        else ("openai", "other-model", "medium")
    )
    old_config = f"MODEL_PROVIDER = {initial_provider}\nMODEL = {initial_model}"
    env.conf.write_text(
        env.conf.read_text().replace("[jira_agent:HPC]\n", f"[jira_agent:HPC]\n{old_config}\n")
    )
    cid = _handover(env, post_comment=False)["conversation"]["id"]
    initial = _wait(env, cid, _done)
    thread_id = initial["conversation"]["thread_id"]
    assert _latest(initial)["status"] == "completed"
    if legacy_binding:
        conn = connect_jira_agent(settings.jira_agent_database_url)
        try:
            with transaction(conn):
                saved = json.loads(
                    conn.execute(
                        "SELECT executor_binding_json FROM jira_agent_conversations WHERE id = ?",
                        (cid,),
                    ).fetchone()[0]
                )
                saved.pop("model_provider", None)
                conn.execute(
                    "UPDATE jira_agent_conversations SET executor_binding_json = ? WHERE id = ?",
                    (json.dumps(saved), cid),
                )
        finally:
            conn.close()
    env.conf.write_text(
        env.conf.read_text().replace(
            old_config, f"MODEL_PROVIDER = {new_provider}\nMODEL = {new_model}"
        )
    )
    env.stop_site()
    env.start_site()
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages",
        json={"text": "继续核对", "post_comment": False},
    )
    assert response.status_code == 200, response.text
    detail = _wait(env, cid, _done)
    assert _latest(detail)["status"] == "completed"
    assert detail["conversation"]["thread_id"] == thread_id
    assert (
        detail["conversation"]["model_provider"],
        _latest(detail)["model"],
        _latest(detail)["effort"],
    ) == (initial_provider, initial_model, _latest(initial)["effort"])
    new_cid = _handover(env, new_conversation=True, post_comment=False)["conversation"]["id"]
    new_detail = _wait(env, new_cid, _done)
    assert _latest(new_detail)["status"] == "completed"
    assert (
        new_detail["conversation"]["model_provider"],
        _latest(new_detail)["model"],
        _latest(new_detail)["effort"],
    ) == (new_provider, new_model, new_effort)
    assert not env.jira.comments


@pytest.mark.parametrize(
    "failure", ["unknown_provider", "wrong_model", "unconfigured_provider", "broken_catalog"]
)
def test_invalid_site_default_rejects_new_tasks_without_fallback(env, failure):
    path = _enable_deepseek(env)
    provider = "missing" if failure == "unknown_provider" else "deepseek"
    model = "default-model" if failure == "wrong_model" else "deepseek-flash"
    env.conf.write_text(
        env.conf.read_text().replace(
            "[jira_agent:HPC]\n",
            f"[jira_agent:HPC]\nMODEL_PROVIDER = {provider}\nMODEL = {model}\n",
        )
    )
    if failure == "unconfigured_provider":
        env.fake.config["model_providers"].clear()
    if failure == "broken_catalog":
        env.fake.files[path] = b"{}"
    env.as_user("carol")
    for response in [
        env.client.get("/api/jira-agent/models?group=HPC"),
        env.client.post("/api/jira-agent/conversations", json={"issue_key": "MC3-7672"}),
    ]:
        assert response.status_code == 400, response.text
        assert "模型" in response.text or "服务商" in response.text
    assert not env.fake.params("thread/start")


def test_existing_thread_provider_mismatch_never_sends_a_turn(env):
    cid = _handover(env, post_comment=False)["conversation"]["id"]
    detail = _wait(env, cid, _done)
    env.fake.thread_providers[detail["conversation"]["thread_id"]] = "unexpected-provider"
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages", json={"text": "继续"}
    )
    assert response.status_code == 200
    detail = _wait(env, cid, _done)
    assert _latest(detail)["status"] == "failed"
    assert "服务商" in _latest(detail)["error"]
    assert len(env.fake.params("turn/start")) == 1


@pytest.mark.parametrize("failure", ["remote", "missing_group", "unsafe_path"])
def test_remote_deletion_failure_still_deletes_history_and_local_files(env, failure):
    first = _handover(env)["conversation"]
    detail = _wait(env, first["id"], _done)
    _send_comment(env, _latest(detail))
    second = _handover(env, new_conversation=True)["conversation"]
    _wait(env, second["id"], _done)
    env.as_user("carol")
    env.fake.remove_failure = True
    if failure == "missing_group":
        env.conf.write_text("")
    elif failure == "unsafe_path":
        conn = connect_jira_agent(settings.jira_agent_database_url)
        with transaction(conn):
            conn.execute(
                "UPDATE jira_agent_conversations SET workspace = ? WHERE id = ?",
                ("/unrelated", first["id"]),
            )
        conn.close()
        first["workspace"] = "/unrelated"
    path = f"/api/jira-agent/conversations/{first['id']}"
    response = env.client.delete(path)
    assert response.status_code == 200, response.text
    assert response.json()["deleted"] is True
    warning = response.json()["warning"]
    assert "对话已删除" in warning and "B 上目录未清理" in warning
    host = "未知机器（组 HPC）" if failure == "missing_group" else "127.0.0.1"
    assert f"{host}:{first['workspace']}" in warning
    assert env.client.get(path).status_code == 404
    assert not (Path(settings.jira_agent_data_dir) / first["id"]).exists()
    assert _detail(env, second["id"])["turns"]
    assert env.jira.comments
    assert env.fake.files
    if failure != "remote":
        assert not env.fake.params("fs/remove")


@pytest.mark.parametrize("closed", [False, True])
def test_history_deletion_excludes_concurrent_operations(env, closed):
    from concurrent.futures import ThreadPoolExecutor

    first = _handover(env)["conversation"]
    turn = _latest(_wait(env, first["id"], _done))
    if closed:
        second = _handover(env, new_conversation=True)["conversation"]
        _wait(env, second["id"], _done)
    conn = connect_jira_agent(settings.jira_agent_database_url)
    with transaction(conn):
        repo.update_turn(conn, turn["id"], comment_status="failed")
    conn.close()
    env.as_user("carol")
    env.fake.remove_delay = 1
    path = f"/api/jira-agent/conversations/{first['id']}"
    comments = len(env.jira.comments)
    with ThreadPoolExecutor() as pool:
        deletion = pool.submit(env.client.delete, path)
        _until(lambda: bool(env.fake.params("fs/remove")))
        assert env.client.delete(path).status_code == 409
        assert (
            env.client.post(f"/api/jira-agent/turns/{turn['id']}/comment/retry").status_code == 409
        )
        if not closed:
            assert env.client.post(path + "/messages", json={"text": "继续"}).status_code == 409
            assert (
                env.client.post(f"/api/jira-agent/turns/{turn['id']}/delivery/retry").status_code
                == 409
            )
            assert (
                env.client.post(
                    "/api/jira-agent/conversations",
                    json={"issue_key": "MC3-7672", "new_conversation": True},
                ).status_code
                == 409
            )
        assert deletion.result().status_code == 200
    assert len(env.jira.comments) == comments


@pytest.mark.parametrize(
    "workspace",
    [
        "/",
        "/b/workspaces",
        "/b/workspaces/../other",
        "/other/MC3-7672-jac_test",
        "/b/workspaces/other-conversation",
    ],
)
def test_workspace_deletion_rejects_non_owned_paths(workspace):
    group = domain.AgentGroup("HPC", "HPC", "ws://b:1", "t", "/b/workspaces", (), "", 600, 1)
    with pytest.raises(ValueError):
        domain.workspace_for_deletion(
            group, {"id": "jac_test", "issue_key": "MC3-7672", "workspace": workspace}
        )


@pytest.mark.parametrize("plan", ["cyber_warning", "cyber_error", "cyber_failed"])
def test_cybersecurity_warning_locks_issue_for_owner_but_not_rm(env, plan):
    env.fake.plans = [plan]
    cid = _handover(env)["conversation"]["id"]
    detail = _wait(env, cid, _done)
    assert detail["conversation"]["risk_locked"] is True
    assert detail["conversation"]["can_write"] is False
    preview = env.client.get("/api/jira-agent/issues/MC3-7672").json()
    assert preview["risk_locked"] is True
    assert preview["can_handover"] is False
    for path, body in [
        ("/api/jira-agent/conversations", {"issue_key": "MC3-7672", "new_conversation": True}),
        (f"/api/jira-agent/conversations/{cid}/messages", {"text": "continue"}),
        (f"/api/jira-agent/conversations/{cid}/cancel", {}),
        (f"/api/jira-agent/turns/{_latest(detail)['id']}/comment/retry", {}),
        (f"/api/jira-agent/turns/{_latest(detail)['id']}/delivery/retry", {}),
        (
            "/api/jira-agent/execution-preflights",
            {
                "agent_group": "HPC",
                "context": {"kind": "jira", "issue_key": "MC3-7672"},
                "execution": {"mode": "auto", "targets": []},
            },
        ),
    ]:
        response = env.client.post(path, json=body)
        assert response.status_code == 403, response.text
        assert "cybersecurity risk" in response.json()["error"]
    env.as_user("carol")
    assert _detail(env, cid)["conversation"]["can_write"] is True
    response = env.client.post(
        f"/api/jira-agent/conversations/{cid}/messages", json={"text": "RM review"}
    )
    assert response.status_code == 200, response.text
    _wait(env, cid, _done)
    newer = _handover(env, new_conversation=True)["conversation"]["id"]
    _wait(env, newer, _done)
    env.as_user("alice")
    assert _detail(env, newer)["conversation"]["can_write"] is False
    env.stop_site()
    reset_jira_agent_init_state()
    env.start_site()
    assert _detail(env, newer)["conversation"]["risk_locked"] is True
    env.jira.assignee = "bob"
    env.as_user("bob")
    response = env.client.post("/api/jira-agent/conversations", json={"issue_key": "MC3-7672"})
    assert response.status_code == 403, response.text
    assert "cybersecurity risk" in response.json()["error"]


def test_risk_lock_survives_history_deletion_and_backfills_old_errors(env):
    cid = _handover(env)["conversation"]["id"]
    detail = _wait(env, cid, _done)
    conn = connect_jira_agent(settings.jira_agent_database_url)
    with transaction(conn):
        conn.execute(
            "UPDATE jira_agent_turns SET error = ? WHERE id = ?",
            ("Warning: cybersecurity risk", _latest(detail)["id"]),
        )
    conn.close()
    env.stop_site()
    reset_jira_agent_init_state()
    env.start_site()
    assert _detail(env, cid)["conversation"]["risk_locked"] is True
    env.as_user("carol")
    response = env.client.delete(f"/api/jira-agent/conversations/{cid}")
    assert response.status_code == 200, response.text
    assert env.client.get("/api/jira-agent/issues/MC3-7672").json()["risk_locked"] is True
