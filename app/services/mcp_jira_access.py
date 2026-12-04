"""Resolve Jira visibility for one MCP request using the session's identity."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from app.api.errors import ApiError
from app.domain.mcp_access import project_key
from app.integrations import jira

# Bound the number of permission requests to Jira during a cross-project search.
PROJECT_CHECK_WORKERS = 8


class JiraReadAccess:
    def __init__(self, user: dict):
        self.user = user
        self._project_allowed: dict[str, bool] = {}
        self._issue_allowed: set[str] = set()

    def _require_domain_account(self) -> None:
        if self.user.get("auth_source") != "ldap":
            raise ApiError(403, "请使用域账号配置个人 token，以核验 JIRA 浏览权限")

    def _browse(self, *, project: str = "", issue: str = "") -> bool:
        try:
            return jira.account_can_browse(self.user["username"], project_key=project, issue_key=issue)
        except (RuntimeError, ValueError, OSError) as exc:
            raise ApiError(
                502,
                "暂时无法核验域账号的 JIRA 浏览权限，请联系管理员检查 JIRA 接入",
            ) from exc

    def projects(self) -> tuple[str, ...]:
        self._require_domain_account()
        try:
            candidates = jira.visible_project_keys()
        except (RuntimeError, ValueError, OSError) as exc:
            raise ApiError(502, "暂时无法读取 JIRA 项目列表") from exc
        if candidates:
            with ThreadPoolExecutor(max_workers=PROJECT_CHECK_WORKERS) as workers:
                allowed = workers.map(self._can_browse_project, candidates)
                self._project_allowed.update(zip(candidates, allowed, strict=True))
        return tuple(key for key in candidates if self._project_allowed[key])

    def _can_browse_project(self, key: str) -> bool:
        return self._browse(project=key)

    def require_issue(self, key: str) -> None:
        self._require_domain_account()
        project = project_key(key)
        if project not in self._project_allowed:
            self._project_allowed[project] = self._can_browse_project(project)
        if not self._project_allowed[project]:
            raise ApiError(403, f"当前域账号无权浏览 JIRA 项目 {project}")
        if key not in self._issue_allowed:
            if not self._browse(issue=key):
                raise ApiError(403, f"JIRA 工单 {key} 不存在或当前域账号无权浏览")
            self._issue_allowed.add(key)
