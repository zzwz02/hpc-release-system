"""Outcome-based grading, separated from the model under test."""

from __future__ import annotations

import copy
import json

from app.core.config import PROJECT_ROOT
from app.modules.jira_agent.skills import review_settings_service
from app.modules.jira_agent.testing.domain import scoring
from app.modules.jira_agent.testing.domain.testing import digest

RULE = PROJECT_ROOT / "deploy/jira-evaluation/pack/.agents/skills/jira-test-evaluator/SKILL.md"


def config(name: str, saved: dict | None = None) -> dict:
    profile, result = review_settings_service.resolve(name, "evaluation", saved)
    result = {**result, "token": profile.ws_token, "rule": RULE.read_text()}
    result["rule_sha256"] = digest(result["rule"])
    return result


def obj(fields: dict) -> dict:
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


STR = {"type": "string"}
CRITERION_STATUSES = ("met", "partial", "unmet", "unknown")
SCHEMA = obj(
    {
        "decision": {"type": "string", "enum": ["pass", "partial", "fail", "unknown"]},
        "summary": STR,
        "criteria": {
            "type": "array",
            "items": obj(
                {
                    "id": STR,
                    "status": {"type": "string", "enum": list(CRITERION_STATUSES)},
                    "reason": STR,
                    "evidence_ids": {"type": "array", "items": STR},
                }
            ),
        },
    }
)
REFERENCE_SCHEMA = obj(
    {
        "corrections": {
            "type": "array",
            "items": obj({"criterion_id": STR, "invalid_id": STR, "evidence_id": STR}),
        }
    }
)


class EvidenceReferenceError(ValueError):
    def __init__(self, value: dict, references: list[dict]) -> None:
        self.value = value
        self.references = references
        super().__init__(
            "初评引用了不存在的证据："
            + "；".join(item["criterion_id"] + ": " + item["invalid_id"] for item in references)
        )


def reference_prompt(correction: dict, material: dict) -> str:
    return (
        "仅修正上轮初评的错误证据引用，保留原评价、理由和标准。"
        "为每个错误引用返回一个对应的、已读取且支持原理由的 evidence_id；"
        "无法确认对应证据时返回空字符串，不猜测或删去引用。仅返回指定的 corrections JSON。\n"
        + json.dumps(
            {
                "invalid_references": correction["references"],
                "available_evidence": [
                    {"id": item["id"], "name": item.get("name", "")}
                    for item in material["sources"]
                    if item.get("text", "").strip()
                ],
            },
            ensure_ascii=False,
        )
    )


def correct_references(raw: str, correction: dict, snapshot: dict, material: dict) -> dict:
    response = json.loads(raw)
    if (
        not isinstance(response, dict)
        or set(response) != {"corrections"}
        or not isinstance(response["corrections"], list)
    ):
        raise ValueError("证据引用纠错只能返回 corrections，不能改变评价或理由")
    expected = {(item["criterion_id"], item["invalid_id"]) for item in correction["references"]}
    available = {item["id"] for item in material["sources"] if item.get("text", "").strip()}
    replacements: dict[tuple[str, str], str] = {}
    for item in response["corrections"]:
        if (
            not isinstance(item, dict)
            or set(item) != {"criterion_id", "invalid_id", "evidence_id"}
            or any(not isinstance(value, str) for value in item.values())
        ):
            raise ValueError("证据引用纠错格式不正确")
        key = (item["criterion_id"], item["invalid_id"])
        if key not in expected or key in replacements:
            raise ValueError("证据引用纠错包含重复或不属于本次的引用")
        if item["evidence_id"] not in available:
            raise ValueError("证据引用纠错后仍未找到已读取的证据：" + item["invalid_id"])
        replacements[key] = item["evidence_id"]
    if replacements.keys() != expected:
        raise ValueError("证据引用纠错未覆盖全部错误引用")
    value = copy.deepcopy(correction["value"])
    for item in value["criteria"]:
        item["evidence_ids"] = [
            replacements.get((item["id"], ref), ref) for ref in item["evidence_ids"]
        ]
    if "critical_evidence_ids" in value:
        value["critical_evidence_ids"] = [
            replacements.get(("__critical__", ref), ref) for ref in value["critical_evidence_ids"]
        ]
    return validate(json.dumps(value), snapshot, material)


def validate(raw: str, snapshot: dict, material: dict) -> dict:
    value = json.loads(raw)
    if snapshot.get("scoring"):
        return scoring.assess(value, snapshot, material)
    if not isinstance(value, dict) or set(value) != {"decision", "summary", "criteria"}:
        raise ValueError("初评返回格式不正确")
    if (
        value["decision"] not in ("pass", "partial", "fail", "unknown")
        or not isinstance(value["summary"], str)
        or not value["summary"].strip()
        or len(value["summary"]) > 6000
    ):
        raise ValueError("初评缺少有效结论")
    expected = {item["id"] for item in snapshot["criteria"]}
    items = value["criteria"]
    if not isinstance(items, list) or len(items) != len(expected) or not expected:
        raise ValueError("初评必须逐项覆盖所有通过标准")
    seen: set[str] = set()
    sources = {item["id"]: item for item in material["sources"]}
    missing: list[dict] = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {
            "id",
            "status",
            "reason",
            "evidence_ids",
        }:
            raise ValueError("标准核对格式不正确")
        if not isinstance(item["id"], str) or item["id"] not in expected or item["id"] in seen:
            raise ValueError("初评标准重复或不在本次快照中")
        seen.add(item["id"])
        if (
            item["status"] not in CRITERION_STATUSES
            or not isinstance(item["reason"], str)
            or not item["reason"].strip()
            or len(item["reason"]) > 6000
        ):
            raise ValueError("每项标准需要有效状态与依据")
        refs = item["evidence_ids"]
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise ValueError("初评引用了不存在的证据")
        absent = [ref for ref in dict.fromkeys(refs) if ref not in sources]
        missing.extend({"criterion_id": item["id"], "invalid_id": ref} for ref in absent)
        if item["status"] in ("met", "partial", "unmet") and (
            not refs
            or (not absent and not any(sources[ref].get("text", "").strip() for ref in refs))
        ):
            raise ValueError("判定满足、部分满足或未满足标准必须引用已读取的证据")
    statuses = {item["status"] for item in items}
    if value["decision"] == "pass" and (
        statuses != {"met"}
        or material["delivery_status"] != "complete"
        or material["status"] != "completed"
    ):
        raise ValueError("标准未全部满足或交付未完成，不能判定通过")
    if (
        value["decision"] != "pass"
        and statuses == {"met"}
        and material["delivery_status"] == "complete"
        and material["status"] == "completed"
    ):
        raise ValueError("所有标准均已满足时，总体评价不能与逐项结果冲突")
    if value["decision"] == "unknown" and "unmet" in statuses:
        raise ValueError("已有明确未满足项，不能整体判为无法判定")
    if (
        value["decision"] == "partial"
        and "partial" not in statuses
        and ("met" not in statuses or statuses == {"met"})
    ):
        raise ValueError("部分符合应包含满足或部分满足项，并存在缺项")
    if missing:
        raise EvidenceReferenceError(value, missing)
    return value
