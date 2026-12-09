"""OpenCode turn execution, tool replies, session polling, and event synthesis."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import time
from typing import TYPE_CHECKING, Any, NoReturn

from ..codex_app_server import CodexAppServerError
from ..result_schema import check as check_result_schema
from ..usage_parser import opencode_usage
from .files import OpenCodeFileError

_POLL_SECONDS = 1.0


def _variant_names(model: dict[str, Any]) -> list[str]:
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


def _default_effort(model: dict[str, Any]) -> str:
    options = model.get("options") or {}
    for key in ("reasoningEffort", "effort"):
        if options.get(key) in _variant_names(model):
            return str(options[key])
    return "default"


class OpenCodeTurnsMixin:
    """Turn lifecycle and event-synthesis helpers composed into :class:`OpenCodeClient`."""

    if TYPE_CHECKING:
        directory: str
        agent: str
        _session: dict[str, Any] | None
        _events: asyncio.Queue[dict[str, Any] | Exception]
        _poller: asyncio.Task[None] | None
        _seen: dict[str, Any]
        _closed: bool
        _requests: dict[str, Any]

        async def _api(
            self,
            method: str,
            path: str,
            body: Any = None,
            *,
            directory: str | None = None,
            headers: dict[str, str] | None = None,
        ) -> Any: ...

        async def resume_thread(
            self,
            thread_id: str,
            *,
            model: str = "",
            model_provider: str = "",
            **kwargs: Any,
        ) -> dict[str, Any]: ...

        async def create_directory(self, path: str) -> None: ...

        async def write_file(self, path: str, data: bytes) -> None: ...

        async def read_file(self, path: str) -> bytes: ...

        async def reload_skills(self, directory: str) -> None: ...

    async def start_turn(
        self,
        thread_id: str,
        text: str,
        *,
        output_schema: dict[str, Any] | None = None,
        model: str = "",
        effort: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        await self.resume_thread(thread_id)
        if thread_id in await self._api("GET", "/session/status"):
            raise CodexAppServerError("OpenCode 会话仍在运行，不能重复提交")
        assert self._session is not None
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
            from .. import opencode_review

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

    async def respond_tool(self, request_id: str, response: dict[str, Any]) -> None:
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

    async def steer_turn(self, *args: Any) -> NoReturn:
        raise CodexAppServerError("OpenCode 当前不支持运行中追加，请等本轮结束后发送下一轮")

    async def interrupt_turn(self, thread_id: str, turn_id: str) -> None:
        await self._api("POST", f"/session/{thread_id}/abort")
        self._watch(thread_id, turn_id)

    async def read_session_usage(self, thread_id: str) -> dict[str, Any]:
        """Read retained accounting only; never start/resume a model generation."""
        await self.resume_thread(thread_id)
        messages = await self._api("GET", f"/session/{thread_id}/message")
        assert self._session is not None
        bound = self._session["metadata"]["jira_website"]["turns"]
        users = [
            m["info"]["id"]
            for m in messages
            if m["info"]["role"] == "user" and m["info"]["id"] in bound
        ]
        usage = opencode_usage(messages, bound)
        busy = thread_id in await self._api("GET", "/session/status")
        return {"usage": usage, "remote_turn_id": users[-1] if users else "", "busy": busy}

    async def list_turns(
        self,
        thread_id: str,
        *,
        limit: int = 1,
        items_view: str = "full",
    ) -> list[dict[str, Any]]:
        await self.resume_thread(thread_id)
        # Read activity first: an older message snapshot followed by a newer
        # idle status can misclassify a just-completed turn as interrupted.
        # A stale busy status only defers completion to the next poll.
        busy = thread_id in await self._api("GET", "/session/status")
        messages = await self._api("GET", f"/session/{thread_id}/message")
        assert self._session is not None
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

    def _item(self, part: dict[str, Any]) -> dict[str, Any] | None:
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

    def _watch(self, thread_id: str, turn_id: str) -> None:
        if self._poller and not self._poller.done():
            return

        async def poll() -> None:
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
                            assert self._session is not None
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
