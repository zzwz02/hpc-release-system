"""OpenCode HTTP transport, TLS/auth configuration, and session/model discovery."""

from __future__ import annotations

import asyncio
import base64
import posixpath
import ssl
import time
from typing import Any

import httpx

from ..codex_app_server import CodexAppServerError, CodexTransportError
from .files import OpenCodeFilesMixin
from .pty import OpenCodePtyMixin
from .turns import OpenCodeTurnsMixin, _default_effort, _variant_names

_GET_RETRY_DELAYS = (2, 5)


class OpenCodeClient(OpenCodePtyMixin, OpenCodeFilesMixin, OpenCodeTurnsMixin):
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
        **kwargs: Any,
    ) -> None:
        self.url, self.directory = url.rstrip("/"), directory
        self._snapshot_cache = posixpath.join(directory, ".jira-test-pack-cache-v1")
        self.file_root = file_root or directory
        self.agent, self.provider, self.model = agent, provider, model
        self.public_key_path = public_key_path
        self.request_timeout, self.open_timeout = request_timeout, open_timeout
        self._headers: dict[str, str] = {}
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
        self._session: dict[str, Any] | None = None
        self._events: asyncio.Queue[dict[str, Any] | Exception] = asyncio.Queue()
        self._poller: asyncio.Task[None] | None = None
        self._processes: dict[str, Any] = {}
        self._seen: dict[str, Any] = {}
        self._closed = False
        self._requests: dict[str, Any] = {}

    async def __aenter__(self) -> OpenCodeClient:
        try:
            await self.connect()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    async def _api(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        directory: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        try:
            for attempt in range(len(_GET_RETRY_DELAYS) + 1):
                response = await self._http.request(
                    method,
                    self.url + path,
                    params={"directory": directory or self.directory},
                    json=body,
                    headers=headers,
                )
                # Only reads are safe to repeat after an ambiguous server failure.
                if (
                    method != "GET"
                    or response.status_code not in (500, 502, 503, 504)
                    or attempt == len(_GET_RETRY_DELAYS)
                ):
                    break
                self._events.put_nowait(
                    {
                        "method": "client/requestRetry",
                        "params": {
                            "message": (
                                f"OpenCode 读取暂时失败（HTTP {response.status_code}），"
                                f"正在重试（{attempt + 1}/{len(_GET_RETRY_DELAYS)}）"
                            ),
                        },
                    }
                )
                await asyncio.sleep(_GET_RETRY_DELAYS[attempt])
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

    async def connect(self) -> dict[str, Any]:
        result = await self._api("GET", "/global/health")
        if not isinstance(result, dict) or result.get("healthy") is not True:
            raise CodexAppServerError("OpenCode 健康检查未通过")
        return result

    async def close(self) -> None:
        self._closed = True
        if self._poller:
            self._poller.cancel()
            await asyncio.gather(self._poller, return_exceptions=True)
        for pid in list(self._processes):
            await self.terminate_process(pid)
        await self._http.aclose()

    async def next_event(self, timeout: float | None = None) -> dict[str, Any] | None:
        try:
            event = await asyncio.wait_for(self._events.get(), timeout)
        except TimeoutError:
            return None
        if isinstance(event, Exception):
            raise event
        return event

    async def connection_info(self) -> dict[str, Any]:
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

    async def model_settings(self, cwd: str) -> dict[str, Any]:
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

    async def list_models(self) -> list[dict[str, Any]]:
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

    async def reload_skills(self, directory: str) -> None:
        await self._api("POST", "/instance/dispose", directory=directory)

    async def list_skills(self, directory: str) -> list[dict[str, Any]]:
        skills: list[dict[str, Any]] = await self._api("GET", "/skill", directory=directory)
        return skills

    async def start_thread(
        self,
        *,
        cwd: str,
        developer_instructions: str = "",
        model: str = "",
        model_provider: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        readonly = bool(kwargs.get("read_only"))
        if kwargs.get("tools") and not readonly:
            raise CodexAppServerError("网站材料工具仅用于只读审阅任务")
        self.directory = cwd
        self.file_root = cwd
        meta: dict[str, Any] = {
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

    def _thread_view(self, statuses: dict[str, Any]) -> dict[str, Any]:
        assert self._session is not None
        session = self._session
        meta = session.get("metadata", {}).get("jira_website", {})
        return {
            "id": session["id"],
            "effective_model_provider": meta.get("provider", ""),
            "status": {"type": "active" if session["id"] in statuses else "idle"},
        }

    async def resume_thread(
        self,
        thread_id: str,
        *,
        model: str = "",
        model_provider: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        self._session = await self._api("GET", f"/session/{thread_id}")
        assert self._session is not None
        self.directory = self._session["directory"]
        self.file_root = self.directory
        meta = self._session.get("metadata", {}).get("jira_website")
        if not isinstance(meta, dict):
            raise CodexAppServerError("OpenCode 会话缺少网站绑定信息，不能接管其他会话")
        if model_provider and model_provider != meta["provider"]:
            raise CodexAppServerError("OpenCode 会话模型服务商不一致")
        return self._thread_view(await self._api("GET", "/session/status"))

    async def archive_thread(self, thread_id: str) -> None:
        await self._api(
            "PATCH", f"/session/{thread_id}", {"time": {"archived": int(time.time() * 1000)}}
        )

    async def request(self, method: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        # Two existing read-only consumers still use this low-level interface.
        if method == "command/exec":
            return await self.exec_command(
                params["command"], timeout_ms=params.get("timeoutMs", 30000)
            )
        if method == "thread/read":
            thread = await self.resume_thread(params["threadId"])
            return {"thread": {"modelProvider": thread["effective_model_provider"]}}
        raise CodexAppServerError("OpenCode 不支持此执行操作：" + method)
