"""Jira HTTP client and runtime configuration helpers."""

from __future__ import annotations

import json
import sys
import urllib.request

from app.core import runtime_config

DISPATCH_PROJECT = "SPD"
DISPATCH_COMPONENT = "SPD_CICD"
DISPATCH_ISSUE_TYPE = "Task"
DISPATCH_SUBTASK_TYPE = "Sub-task"
EXPECTED_ETA_FIELD = "customfield_10115"
ESTIMATED_ETA_FIELD = "customfield_10116"


def _pkg_attr(name: str, fallback):
    pkg = sys.modules.get(__package__ or "")
    return getattr(pkg, name, fallback) if pkg is not None else fallback


def _read_config() -> dict:
    """Read non-secret and secret Jira settings without validating use cases."""
    cfg = runtime_config.section("jira")
    if cfg.get("BASE_URL"):
        cfg["BASE_URL"] = cfg["BASE_URL"].rstrip("/")
    return cfg


def load_config() -> dict | None:
    """Load the [jira] section.  Returns None if required keys are absent."""
    cfg = _pkg_attr("_read_config", _read_config)()
    if not cfg.get("BASE_URL") or not cfg.get("TOKEN"):
        return None
    return cfg


def _require_config() -> dict:
    cfg = _pkg_attr("load_config", load_config)()
    if cfg is None:
        raise RuntimeError("未配置 JIRA：release_system.conf 的 [jira] 需要 BASE_URL 和 TOKEN")
    return cfg


def owner_qa_reporter_group() -> str:
    return str(_read_config().get("AGENT_OWNER_QA_REPORTER_GROUP") or "").strip() or "dl.sw_qa"


def agent_username(user: dict) -> str:
    """Map an Owner's site login to Jira without changing the audit identity."""
    username = user.get("username", "")
    if user.get("role") != "Owner":
        return username
    return runtime_config.section("jira_agent_users").get(username, "") or username


def browse_url() -> str:
    """Return the safe, browser-facing Jira issue prefix (never a token)."""
    base_url = str(_read_config().get("BASE_URL") or "").strip()
    return f"{base_url}/browse/" if base_url else ""


def _person(value: dict | None) -> dict | None:
    if not value:
        return None
    name = value.get("name") or value.get("key") or ""
    return {"name": name, "display_name": value.get("displayName") or name}


def _request(
    base_url: str,
    token: str,
    method: str,
    path: str,
    body: dict | None = None,
    *,
    timeout: float = 20,
    max_bytes: int | None = None,
) -> dict:
    url = base_url + path
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    req.add_header("Accept", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes + 1) if max_bytes is not None else resp.read()
        if max_bytes is not None and len(raw) > max_bytes:
            raise ValueError("Jira response exceeds snapshot size budget")
        return json.loads(raw) if raw else {}
