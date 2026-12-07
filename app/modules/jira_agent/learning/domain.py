"""Learning-job configuration, evidence packaging and proposal validation."""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
from dataclasses import dataclass
from pathlib import PurePosixPath

from app.core import runtime_config
from app.core.api.errors import ApiError
from app.integrations.agent_runtime import knowledge_repository as repository
from app.modules.jira_agent.shared import connections_service
from app.modules.jira_agent.shared.domain.config import AgentGroup
from app.modules.jira_agent.skills import review_settings_service

KINDS = {"skill_update", "new_skill", "do_not_publish"}


@dataclass(frozen=True)
class LearningGroup:
    name: str
    ws_url: str
    ws_token: str
    workspace_root: str
    model: str
    timeout_seconds: int
    repository_ref: str = ""
    effort: str = ""
    execution: AgentGroup | None = None
    binding: dict | None = None


def load_groups() -> dict[str, LearningGroup]:
    result = {}
    for name in dict.fromkeys(
        [*runtime_config.learning_group_sections(), *connections_service.configured_groups()]
    ):
        section = runtime_config.section("jira_learning:" + name)
        if not section and review_settings_service.get_row(name, "learning") is None:
            continue
        result[name] = execution_group(name)
    return result


def execution_group(name: str, saved: dict | None = None) -> LearningGroup:
    profile, config = review_settings_service.resolve(name, "learning", saved)
    return LearningGroup(
        name,
        profile.ws_url,
        profile.ws_token,
        profile.workspace_root,
        config["model"],
        config["timeout"],
        runtime_config.section("jira_learning:" + name).get("REPOSITORY_REF", ""),
        config["effort"],
        profile,
        config,
    )


def _obj(properties: dict) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


_STR = {"type": "string"}
_STR_LIST = {"type": "array", "items": _STR}
PROPOSAL_SCHEMA = _obj(
    {
        "proposals": {
            "type": "array",
            "items": _obj(
                {
                    "kind": {"type": "string", "enum": sorted(KINDS)},
                    "title": _STR,
                    "summary": _STR,
                    "proposed_text": _STR,
                    "files": {
                        "type": "array",
                        "items": _obj({"path": _STR, "updated_text": _STR}),
                    },
                    "dependencies": _STR_LIST,
                    "previous_id": _STR,
                    "applicability": _STR,
                    "evidence_ids": _STR_LIST,
                    "evidence_notes": {
                        "type": "array",
                        "items": _obj({"source_id": _STR, "reason": _STR}),
                    },
                    "limitations": _STR,
                    "material_gaps": {
                        "type": "array",
                        "items": _obj({"source_id": _STR, "impact": _STR}),
                    },
                    "validation": _STR,
                }
            ),
        }
    }
)


def build_source(
    issue: dict,
    messages: list[dict],
    agent_comment_ids: set[str],
    *,
    additional_sources: list[dict] | None = None,
    collection_gaps: list[dict] | None = None,
) -> dict:
    """Retain source identities and provenance; agent-authored comments are secondary."""
    sources = [
        {
            "id": "jira:description",
            "kind": "description",
            "text": issue.get("description") or "",
            "independent": bool((issue.get("description") or "").strip()),
        }
    ]
    for key, field in sorted((issue.get("custom_fields") or {}).items()):
        value = field.get("value") if isinstance(field, dict) else field
        if value is not None and value != "" and value != []:
            sources.append(
                {
                    "id": f"jira:field:{key}",
                    "kind": "custom_field",
                    "name": field.get("name", key) if isinstance(field, dict) else key,
                    "text": json.dumps(value, ensure_ascii=False, default=str),
                    "independent": True,
                }
            )
    for comment in issue.get("comments") or []:
        cid = str(comment.get("id") or "")
        if not cid:
            continue
        body = comment.get("body_raw") or comment.get("body") or ""
        sources.append(
            {
                "id": f"jira:comment:{cid}",
                "kind": "agent_comment" if cid in agent_comment_ids else "comment",
                "author": comment.get("author_name") or comment.get("author") or "",
                "created_at": comment.get("created") or "",
                "visibility": comment.get("visibility"),
                "text": body,
                "independent": cid not in agent_comment_ids and bool(body.strip()),
            }
        )
    for message in messages:
        sources.append(
            {
                "id": f"chat:{message['id']}",
                "kind": message.get("kind", "owner_message"),
                "author": message["author"],
                "created_at": message["created_at"],
                "conversation_id": message["conversation_id"],
                "turn_id": message["turn_id"],
                "text": message["text"],
                "files": message["files"],
                "independent": (
                    message.get("kind", "owner_message") == "owner_message"
                    or message.get("event_kind") == "command"
                )
                and bool(message["text"].strip()),
                **{
                    k: message[k]
                    for k in ("event_kind", "event_seq", "turn_seq", "turn_status")
                    if k in message
                },
            }
        )
    sources.extend(additional_sources or [])
    ids = [item.get("id") for item in sources]
    if any(not isinstance(item, str) or not item for item in ids) or len(ids) != len(set(ids)):
        raise ValueError("学习来源 ID 缺失或重复")
    return {
        "issue": {
            "key": issue["key"],
            "url": issue.get("url") or "",
            "summary": issue.get("summary") or "",
            "status": issue.get("status") or "",
            "components": issue.get("components") or [],
            "attachments": [
                {
                    "id": item.get("id"),
                    "filename": item.get("filename"),
                    "size": item.get("size"),
                }
                for item in issue.get("attachments") or []
            ],
        },
        "acquisition": issue.get("acquisition") or {},
        "sources": sources,
        "collection_gaps": collection_gaps or [],
    }


MODEL_SOURCE_MAX_CHARS = 600_000
MODEL_SOURCE_MAX_ITEM_CHARS = 120_000


def conversation_index(sources: list[dict]) -> list[dict]:
    conversations: dict[str, dict] = {}
    for item in sources:
        if not item.get("conversation_id") or item.get("kind") not in (
            "owner_message",
            "agent_message",
            "agent_tool",
            "agent_result",
        ):
            continue
        turns = conversations.setdefault(item["conversation_id"], {})
        turn = turns.setdefault(
            item.get("turn_id", ""),
            {
                "id": item.get("turn_id", ""),
                "seq": item.get("turn_seq"),
                "status": item.get("turn_status", ""),
                "source_ids": [],
            },
        )
        turn["source_ids"].append(item["id"])
    return [
        {"id": cid, "turns": sorted(turns.values(), key=lambda t: t["seq"] or 0)}
        for cid, turns in conversations.items()
    ]


def model_source(source: dict) -> tuple[dict, list[dict]]:
    """Make a bounded model input while leaving the review snapshot complete."""
    result = copy.deepcopy(source)
    if result.get("material_access"):
        result["materials_total"] = len(result.get("materials", []))
        result["materials"] = result.get("materials", [])[:100]
        result["collection_gaps"] = [
            g for g in result.get("collection_gaps", []) if g.get("category") == "blocking"
        ]
        result.pop("material_reads", None)
    if result.get("combination"):
        result["combination"] = [
            {"id": p["id"], "title": p["title"], "file": f"related/{p['id']}.json"}
            for p in result["combination"]
        ]
    gaps = []
    items = [item for item in result.get("sources") or [] if isinstance(item.get("text"), str)]
    primary = [
        item
        for item in items
        if item.get("kind")
        in (
            "description",
            "comment",
            "owner_message",
            "agent_result",
            "agent_comment",
            "agent_analysis_path",
            "agent_message",
        )
        or (item.get("name") or "").lower().endswith("report.md")
    ]
    primary_ids = {item["id"] for item in primary}
    secondary = [item for item in items if item["id"] not in primary_ids]

    def cap_for(group_items: list[dict], budget: int) -> int:
        low, high = 0, min(MODEL_SOURCE_MAX_ITEM_CHARS, budget)
        while low < high:
            cap = (low + high + 1) // 2
            if sum(min(len(item["text"]), cap) for item in group_items) <= budget:
                low = cap
            else:
                high = cap - 1
        return low

    main_cap = cap_for(
        primary,
        MODEL_SOURCE_MAX_CHARS * 3 // 4 if secondary else MODEL_SOURCE_MAX_CHARS,
    )
    remaining = MODEL_SOURCE_MAX_CHARS - sum(min(len(item["text"]), main_cap) for item in primary)
    file_cap = cap_for(secondary, remaining)
    marker = "\n\n[学习输入中间内容已省略]\n\n"
    for item in items:
        low = main_cap if item["id"] in primary_ids else file_cap
        text = item["text"]
        if len(text) <= low:
            continue
        item["truncated"] = True
        if result.get("material_access"):
            item["full_text_source_id"] = item["id"]
        else:
            item["full_text_file"] = (
                "sources/" + hashlib.sha256(item["id"].encode()).hexdigest() + ".json"
            )
        if low <= len(marker):
            item["text"] = ""
            item["independent"] = False
            gaps.append(
                {
                    "source": item.get("id") or "",
                    "reason": "模型输入总大小达到限制，正文未发送",
                    "category": "indexed",
                }
            )
            continue
        head = (low - len(marker)) // 2
        tail = low - len(marker) - head
        item["text"] = text[:head] + marker + text[-tail:]
        gaps.append(
            {
                "source": item.get("id") or "",
                "reason": "正文为适配模型输入大小仅保留首尾，完整正文见审核材料",
                "category": "indexed",
            }
        )
    return result, gaps


def skill_context(snapshot: dict[str, str]) -> str:
    """Render an exact, path-delimited knowledge snapshot for the curator."""
    parts = []
    for path in sorted(snapshot):
        parts.append(f"## {path}\n\n{snapshot[path]}")
    return "\n\n".join(parts)


MAX_UPDATED_FILE_BYTES = 512 * 1024
MAX_PROPOSAL_PATCH_BYTES = 512 * 1024
MAX_JOB_PATCH_BYTES = 2 * 1024 * 1024


def proposal_patch(path: str, previous: str | None, updated: str) -> str:
    """Generate a standard review patch from exact text without touching the pack."""
    before = [] if previous is None else previous.splitlines(keepends=True)
    after = updated.splitlines(keepends=True)
    lines = difflib.unified_diff(
        before,
        after,
        fromfile="/dev/null" if previous is None else f"a/{path}",
        tofile=f"b/{path}",
        lineterm="\n",
    )
    body = []
    for line in lines:
        body.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    header = f"diff --git a/{path} b/{path}\n"
    if previous is None:
        header += "new file mode 100644\n"
    return header + "".join(body)


def merged_files(proposals: list[dict]) -> list[dict]:
    files: dict[str, dict] = {}
    for proposal in proposals:
        for item in proposal["files"]:
            if item["path"] in files and item != files[item["path"]]:
                raise ApiError(409, "同一文件存在不同修改，请在本任务中统一整理：" + item["path"])
            files[item["path"]] = item
    return list(files.values())


def combined_patch(files: list[dict]) -> str:
    return "".join(proposal_patch(f["path"], f["previous_text"], f["updated_text"]) for f in files)


def check_proposal_baseline(proposal: dict, current: dict) -> None:
    if not proposal["base_commit"] or not proposal["files"]:
        raise ApiError(409, "旧提案没有文件基线，请重新整理后审核")
    expected = proposal["dependencies"] | {f["path"]: f["base_hash"] for f in proposal["files"]}
    proposed = repository.hashes({f["path"]: f["updated_text"] for f in proposal["files"]})
    changed = [
        path
        for path, digest in expected.items()
        if current["hashes"].get(path) != digest
        and (path not in proposed or current["hashes"].get(path) != proposed[path])
    ]
    if changed:
        raise ApiError(409, "目标或依赖文件已变化，请重新采集并学习：" + "、".join(changed))


def validate_proposals(
    raw: str,
    source: dict,
    snapshot: dict[str, str],
) -> list[dict]:
    try:
        result = json.loads(raw)
    except ValueError as exc:
        raise ValueError("学习服务未返回有效 JSON") from exc
    proposals = result.get("proposals") if isinstance(result, dict) else None
    if not isinstance(proposals, list) or len(proposals) > 8:
        raise ValueError("学习服务提案数量或结构无效")
    baseline = snapshot
    target = source.get("knowledge_snapshot", {}).get("repository", {}).get("source")
    canonical = bool(target) or any(path.startswith(".agents/") for path in baseline)
    sources = {item["id"]: item for item in source["sources"]}
    checked = []
    targets: set[str] = set()
    total = 0
    for item in proposals:
        if not isinstance(item, dict) or item.get("kind") not in KINDS:
            raise ValueError("学习服务返回了未知提案类型")
        for field in (
            "title",
            "summary",
            "proposed_text",
            "applicability",
            "limitations",
            "validation",
        ):
            if not isinstance(item.get(field), str) or len(item[field]) > 12000:
                raise ValueError(f"学习提案字段无效：{field}")
        if not item["title"].strip():
            raise ValueError("学习提案缺少标题")
        evidence = item.get("evidence_ids")
        if not isinstance(evidence, list) or any(
            not isinstance(ref, str) or ref not in sources for ref in evidence
        ):
            raise ValueError("学习提案的证据引用无效")
        notes = item.get("evidence_notes", [])
        if not isinstance(notes, list) or len(notes) > len(evidence):
            raise ValueError("证据引用说明格式无效")
        seen: set[str] = set()
        for note in notes:
            if (
                not isinstance(note, dict)
                or set(note) != {"source_id", "reason"}
                or not isinstance(note["source_id"], str)
                or note["source_id"] not in evidence
                or note["source_id"] in seen
                or not isinstance(note["reason"], str)
                or not note["reason"].strip()
                or len(note["reason"]) > 2000
            ):
                raise ValueError("证据引用说明须对应本提案的来源，并简述支持的判断")
            seen.add(note["source_id"])
        missing = item.get("material_gaps", [])
        if not isinstance(missing, list) or len(missing) > 20:
            raise ValueError("材料缺失说明格式无效")
        reads = {
            entry["source_id"]: entry
            for entry in source.get("material_reads", [])
            if entry.get("source_id")
        }
        materials = {entry["id"]: entry for entry in source.get("materials", [])}
        material_gaps = []
        for gap in missing:
            if (
                not isinstance(gap, dict)
                or not isinstance(gap.get("impact"), str)
                or not gap["impact"].strip()
                or len(gap["impact"]) > 2000
            ):
                raise ValueError("材料缺失应说明对判断的影响")
            record = reads.get(gap.get("source_id"))
            if not record or record["success"]:
                raise ValueError("材料缺失必须对应实际未成功的读取请求")
            sid = record["source_id"]
            material_gaps.append(
                {
                    "source_id": sid,
                    "name": materials.get(sid, {}).get("name", sid),
                    "reason": record["error"],
                    "impact": gap["impact"],
                }
            )
        changes = item.get("files")
        if changes is None:
            changes = (
                []
                if item["kind"] == "do_not_publish"
                else [
                    {
                        "path": item.get("target_path"),
                        "updated_text": item.get("updated_text"),
                    }
                ]
            )
        if not isinstance(changes, list) or len(changes) > 12:
            raise ValueError("关联文件数量或格式无效")
        if item["kind"] == "do_not_publish":
            if changes or item.get("updated_text"):
                raise ValueError("do_not_publish 不应包含目标文件修改")
        elif (
            not changes
            or not evidence
            or not any(sources[ref].get("independent") for ref in evidence)
        ):
            raise ValueError("可发布提案至少需要一条独立证据和有效文件修改")
        files = []
        patches = []
        for change in changes:
            if not isinstance(change, dict):
                raise ValueError("目标文件格式无效")
            path, updated = change.get("path"), change.get("updated_text")
            if not isinstance(path, str) or not repository.allowed(
                path if canonical else repository.PREFIX + path,
                writable=True,
                source=target,
            ):
                raise ValueError("学习提案目标必须是配置修改范围内的 Markdown 文件")
            if path in targets:
                raise ValueError("同一学习轮次不能重复修改同一目标文件；请合为一条关联提案")
            targets.add(path)
            previous = baseline.get(path)
            if (
                not isinstance(updated, str)
                or not updated.strip()
                or len(updated.encode()) > MAX_UPDATED_FILE_BYTES
            ):
                raise ValueError("学习提案的目标文件正文无效或过大")
            if previous == updated:
                raise ValueError("学习提案没有形成有效的目标文件修改")
            patch = proposal_patch(path, previous, updated)
            patches.append(patch)
            files.append(
                {
                    "path": path,
                    "previous_text": previous,
                    "updated_text": updated,
                    "base_hash": (
                        repository.hashes({path: previous})[path] if previous is not None else None
                    ),
                }
            )
        if item["kind"] == "skill_update" and not any(
            f["previous_text"] is not None for f in files
        ):
            raise ValueError("skill_update 必须修改知识快照中已有的文件")
        if item["kind"] == "new_skill" and not any(
            f["previous_text"] is None
            and f["path"] is not None
            and PurePosixPath(f["path"]).name == "SKILL.md"
            for f in files
        ):
            raise ValueError("new_skill 必须新增尚不存在的 SKILL.md")
        dependencies = item.get("dependencies") or []
        if not isinstance(dependencies, list) or any(
            not isinstance(path, str) or path not in baseline for path in dependencies
        ):
            raise ValueError("提案依赖必须来自知识快照")
        patch = "".join(patches)
        size = len(patch.encode())
        total += size
        if size > MAX_PROPOSAL_PATCH_BYTES or total > MAX_JOB_PATCH_BYTES:
            raise ValueError("学习提案 patch 超过大小限制")
        checked.append(
            {
                **{
                    key: value
                    for key, value in item.items()
                    if key not in ("updated_text", "dependencies")
                },
                "target_path": files[0]["path"] if files else "",
                "files": files,
                "dependencies": repository.hashes({path: baseline[path] for path in dependencies}),
                "patch_text": patch,
                "material_gaps": material_gaps,
                "evidence_notes": notes,
            }
        )
    return checked
