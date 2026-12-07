"""One scoring policy for unchanged case criteria; calculations stay deterministic."""

from __future__ import annotations

import copy
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from app.modules.jira_agent.testing.domain import testing

POLICY: dict[str, Any] = {"version": 1, "levels": [0, 25, 50, 75, 100], "aggregation": "equal_mean"}


def snapshot(criteria: str, reference: str) -> dict:
    return {**testing.acceptance(criteria, reference), "scoring": copy.deepcopy(POLICY)}


def schema() -> dict:
    refs = {"type": "array", "items": {"type": "string"}}
    item_props = {
        "id": {"type": "string"},
        "level": {"type": ["integer", "null"], "enum": [*POLICY["levels"], None]},
        "reason": {"type": "string"},
        "evidence_ids": refs,
        "blocker": {"type": "string", "enum": ["none", "environment", "service", "material"]},
        "retry_condition": {"type": "string"},
    }
    props = {
        "summary": {"type": "string"},
        "critical_error": {"type": "string"},
        "critical_evidence_ids": refs,
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": item_props,
                "required": list(item_props),
                "additionalProperties": False,
            },
        },
    }
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


def assess(raw: dict, snap: dict, material: dict) -> dict:
    from app.modules.jira_agent.testing.domain.evaluation import EvidenceReferenceError

    value = copy.deepcopy(raw)
    try:
        Draft202012Validator(schema()).validate(value)
    except ValidationError as error:
        raise ValueError(
            "评分输出格式错误（分值只允许 0/25/50/75/100 或待判定）："
            + ".".join(map(str, error.absolute_path))
        ) from error
    if snap.get("scoring") != POLICY:
        raise ValueError("评分规则版本不支持，请重新初评")
    expected = {item["id"] for item in snap["criteria"]}
    if not expected or not value["summary"].strip():
        raise ValueError("评分缺少通过标准或总结")
    if len(value["criteria"]) != len(expected) or {i["id"] for i in value["criteria"]} != expected:
        raise ValueError("评分必须逐项覆盖原通过标准，不能重复或遗漏")
    sources = {s["id"]: s for s in material["sources"]}
    missing: list[dict] = []

    def evidence(refs: list[str], key: str, required: bool = True) -> None:
        if not refs and required:
            raise ValueError("评分必须引用已读取的证据：" + key)
        for ref in refs:
            if ref not in sources:
                missing.append({"criterion_id": key, "invalid_id": ref})
            elif not sources[ref].get("text", "").strip():
                raise ValueError("评分引用的证据尚未读取：" + ref)

    evidence(
        value["critical_evidence_ids"],
        "__critical__",
        bool(value["critical_error"].strip()),
    )
    earned = 0
    recommendations = []
    for item in value["criteria"]:
        if not item["reason"].strip():
            raise ValueError("每项需要说明已完成内容、缺项或无法判定的原因")
        evidence(
            item["evidence_ids"],
            item["id"],
            item["level"] is not None or item["blocker"] != "none",
        )
        if item["blocker"] != "none":
            if item["level"] == 100 or not item["retry_condition"].strip():
                raise ValueError("已完全满足的项目不能标受阻，受阻项应说明恢复条件")
            recommendations.append(
                {
                    "criterion_id": item["id"],
                    "kind": item["blocker"],
                    "reason": item["reason"],
                    "condition": item["retry_condition"],
                    "evidence_ids": item["evidence_ids"],
                }
            )
        elif item["retry_condition"].strip():
            raise ValueError("没有阻塞时不填写重测条件")
        earned += item["level"] or 0
    pending = any(item["level"] is None for item in value["criteria"])
    full = all(item["level"] == 100 for item in value["criteria"])
    if value["critical_error"].strip() and full:
        raise ValueError("关键结论错误与所有标准满足冲突，请核对相关项目")
    if missing:
        raise EvidenceReferenceError(value, missing)
    complete = material["status"] == "completed" and material["delivery_status"] == "complete"
    decision = (
        "fail"
        if value["critical_error"].strip()
        else "pass"
        if full and complete
        else "partial"
        if earned > 0 and not full
        else "unknown"
        if pending or recommendations or full
        else "fail"
    )
    for item in value["criteria"]:
        item["status"] = (
            "unknown"
            if item["level"] is None
            else "met"
            if item["level"] == 100
            else "unmet"
            if item["level"] == 0
            else "partial"
        )
    action = (
        "retest"
        if any(r["kind"] in ("environment", "service") for r in recommendations)
        else "reevaluate"
        if recommendations
        else "none"
    )
    count = len(expected)
    return {
        **value,
        "decision": decision,
        "score": {
            "earned": round(earned / count, 1),
            "total": 100,
            "final": not pending and not recommendations and complete,
        },
        "retest": {"action": action, "reasons": recommendations},
    }


def statistics(runs: list[dict], total: int | None = None) -> dict:
    total = len(runs) if total is None else total
    values = [r["current"].get("score") for r in runs]
    scores = [s["earned"] for s in values if s]
    return {
        "average": round(sum(scores) / len(scores), 1) if scores else None,
        "scored": len(scores),
        "total": total,
    }
