"""Dependency-free result rules shared by the website and exported executors."""

from __future__ import annotations

from typing import Any


def validate_assistance(data: dict[str, Any]) -> None:
    """Validate assistance against the action, preserving handoff normalization."""
    action = data.get("action_required")
    assistance = data.get("assistance")
    if not isinstance(assistance, dict):
        raise ValueError("agent 结构化结论缺少 assistance")
    # Handoff details have dedicated fields. Clearing redundant assistance is
    # deterministic and avoids failing completed analysis over presentation.
    if action == "needs_handoff":
        assistance = {"current_issue": "", "owner": "", "request": ""}
        data["assistance"] = assistance
    details = [
        str(assistance.get(key) or "").strip() for key in ("current_issue", "owner", "request")
    ]
    if action in {"needs_info", "needs_help"} and not all(details):
        raise ValueError("需要补充或协助时，assistance 必须写清当前问题、提供方和具体请求")
    if action not in {"needs_info", "needs_help"} and any(details):
        raise ValueError("只有需要补充或协助时才填写 assistance")
