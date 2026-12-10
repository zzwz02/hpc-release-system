"""JIRA agent JSON schema validation and structured result parsing."""

from __future__ import annotations

import json
import re

from jsonschema import Draft202012Validator, ValidationError

from app.modules.jira_agent.conversations.domain.contracts import (  # noqa: F401
    ACTIONS_REQUIRED,
    ALLOWED_ACTIONS,
    COMMENT_INSTRUCTIONS,
    CONCLUSIONS,
    OWNERSHIP,
    RESULT_SCHEMA,
    _obj,
)
from app.modules.jira_agent.shared.domain.config import parse_ssh_target
from app.modules.jira_agent.shared.domain.result import validate_assistance

_LEGACY_CONCLUSIONS = {
    "needs_info": "insufficient_evidence",
    "needs_help": "insufficient_evidence",
}

_LEGACY_ACTIONS = {
    "fixed_pending_review": "needs_review",
    "needs_info": "needs_info",
    "needs_help": "needs_help",
    "not_our_group": "needs_handoff",
}


def result_tool_schema(schema: dict) -> dict:
    """Flatten required business objects; retain arrays and their full constraints."""
    properties: dict = {}
    for name, spec in schema["properties"].items():
        fields = (
            {f"{name}_{key}": value for key, value in spec["properties"].items()}
            if spec.get("type") == "object"
            else {name: spec}
        )
        if properties.keys() & fields.keys():
            raise ValueError("Result tool field collision")
        properties.update(fields)
    return _obj(properties)


def parse_submitted_result(
    arguments: object,
    schema: dict,
    *,
    flat: bool = False,
) -> dict:
    """Dynamic tool arguments are untrusted, unlike constrained model output."""
    try:
        if flat:
            Draft202012Validator(result_tool_schema(schema)).validate(arguments)
            assert isinstance(arguments, dict)
            arguments = {
                name: (
                    {key: arguments[f"{name}_{key}"] for key in spec["properties"]}
                    if spec.get("type") == "object"
                    else arguments[name]
                )
                for name, spec in schema["properties"].items()
            }
        Draft202012Validator(schema).validate(arguments)
    except ValidationError as exc:
        path = ".".join(str(part) for part in exc.absolute_path) or "$"
        raise ValueError(f"{path}: {exc.message[:500]}") from exc
    return parse_result(json.dumps(arguments, ensure_ascii=False))


def parse_result(text: str, *, schema: dict | None = None) -> dict:
    """Validate the turn's output schema before applying business rules."""
    raw = (text or "").strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, flags=re.S)
    if fenced:
        raw = fenced.group(1)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError("agent 最终输出不是有效的 JSON 结构化结论") from exc
    if schema is not None:
        try:
            Draft202012Validator(schema).validate(data)
        except ValidationError as exc:
            path = ".".join(str(part) for part in exc.absolute_path) or "$"
            raise ValueError(f"{path}: {exc.message[:500]}") from exc
    if not isinstance(data, dict) or data.get("conclusion") not in CONCLUSIONS:
        raise ValueError("agent 结构化结论缺少有效的 conclusion")
    conclusion = data["conclusion"]
    action = data.get("action_required")
    if action not in ACTIONS_REQUIRED:
        raise ValueError("agent 结构化结论缺少有效的 action_required")
    if action not in ALLOWED_ACTIONS[conclusion]:
        raise ValueError(f"conclusion={conclusion} 与 action_required={action} 不匹配")
    validate_assistance(data)
    if conclusion == "cannot_reproduce" and (data.get("reproduction") or {}).get("reproduced"):
        raise ValueError("cannot_reproduce 与 reproduction.reproduced=true 不匹配")
    if conclusion == "reproduced" and not (data.get("reproduction") or {}).get("reproduced"):
        raise ValueError("reproduced 要求 reproduction.reproduced=true")
    if conclusion == "root_cause_confirmed" and not str(data.get("root_cause") or "").strip():
        raise ValueError("root_cause_confirmed 要求填写 root_cause")
    if conclusion in {"fix_prepared", "fixed_pending_review"}:
        if not str((data.get("fix") or {}).get("description") or "").strip():
            raise ValueError(f"{conclusion} 要求填写 fix.description")
    ownership = data.get("ownership") or {}
    if action == "needs_handoff":
        belongs_to_us = ownership.get("belongs_to_us")
        if belongs_to_us not in {"no", "unclear"}:
            raise ValueError("needs_handoff 要求 ownership.belongs_to_us=no 或 unclear")
        if not str(ownership.get("target_group") or "").strip():
            raise ValueError("needs_handoff 要求填写 ownership.target_group")
        if belongs_to_us == "unclear" and not str(ownership.get("reasoning") or "").strip():
            raise ValueError("归属未定的 needs_handoff 要求说明接手依据及未确认范围")
        if belongs_to_us == "unclear" and conclusion == "not_our_group":
            raise ValueError("not_our_group 与 ownership.belongs_to_us=unclear 不匹配")
    if "machines_used" in data:
        targets = data["machines_used"]
        if not isinstance(targets, list) or any(not isinstance(t, str) for t in targets):
            raise ValueError("machines_used 必须是机器数组")
        for target in targets:
            parse_ssh_target(target)
        if len(targets) != len(set(targets)):
            raise ValueError("machines_used 不能包含重复机器")
    return data


def parse_stored_result(text: str) -> dict:
    """Load a previously persisted result without applying the current output contract."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError("历史 agent 结果不是有效 JSON") from exc
    valid = set(CONCLUSIONS) | set(_LEGACY_CONCLUSIONS)
    if not isinstance(data, dict) or data.get("conclusion") not in valid:
        raise ValueError("历史 agent 结果缺少有效的 conclusion")
    return data


def result_state(result: dict) -> tuple[str, str]:
    """Technical conclusion and requested action, including legacy result JSON."""
    raw = str(result.get("conclusion") or "")
    conclusion = _LEGACY_CONCLUSIONS.get(raw, raw)
    action = str(result.get("action_required") or "")
    if action not in ACTIONS_REQUIRED:
        action = _LEGACY_ACTIONS.get(raw, "none")
    return conclusion, action
