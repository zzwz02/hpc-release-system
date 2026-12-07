"""Compare current proposals and prepare a separate, reviewable consolidation."""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
from typing import Any

from app.core.api.errors import ApiError
from app.core.config import settings
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.modules.jira_agent.learning import (
    domain as learning_domain,
)
from app.modules.jira_agent.learning import (
    repo as learning_repo,
)
from app.modules.jira_agent.learning import (
    snapshots,
)
from app.modules.jira_agent.learning.archive import LearningArchive
from app.modules.jira_agent.learning.runner import JiraLearningRunner
from app.modules.jira_agent.skills import sources_service


def candidates(conn: Any, group: str) -> list[dict]:
    return learning_repo.relation_candidates(conn, group)


def relation(proposal: dict, other: dict) -> dict | None:
    if proposal["id"] == other["id"]:
        return None
    files = {f["path"]: f for f in proposal["files"]}
    shared = [f for f in other["files"] if f["path"] in files]
    if not shared:
        return None
    same_base = all(f["base_hash"] == files[f["path"]]["base_hash"] for f in shared)
    identical = same_base and all(
        f["updated_text"] == files[f["path"]]["updated_text"] for f in shared
    )
    overlap = False
    if same_base and not identical:
        for f in shared:
            ranges = []
            for version in (f, files[f["path"]]):
                ranges.append(
                    [
                        (a, b)
                        for op, a, b, _, _ in difflib.SequenceMatcher(
                            None,
                            (version.get("previous_text") or "").splitlines(),
                            version["updated_text"].splitlines(),
                            autojunk=False,
                        ).get_opcodes()
                        if op != "equal"
                    ]
                )
            overlap |= any(
                max(a, c) < min(b, d) or a == b and c <= a <= d or c == d and a <= c <= b
                for a, b in ranges[0]
                for c, d in ranges[1]
            )
    reason = (
        "共同文件的修改内容相同"
        if identical
        else "文件基线不同"
        if not same_base
        else "修改位置重叠"
        if overlap
        else "修改同一文件的不同位置"
    )
    return {
        "job_id": other["job_id"],
        "proposal_id": other["id"],
        "title": other["title"],
        "status": other["status"],
        "reason": reason,
        "paths": [f["path"] for f in shared],
    }


def compare(proposal_id: str, other_id: str) -> dict:
    with open_jira_agent_db() as conn:
        first = learning_repo.get_proposal(conn, proposal_id)
        second = learning_repo.get_proposal(conn, other_id)
        if not first or not second:
            raise ApiError(404, "提案不存在")
        first_job = learning_repo.get_job(conn, first["job_id"])
        second_job = learning_repo.get_job(conn, second["job_id"])
        if not first_job or not second_job or first_job["agent_group"] != second_job["agent_group"]:
            raise ApiError(409, "只能比较同一分析组的提案")
        link = relation(first, second)
        if not link:
            raise ApiError(409, "两份提案没有共同修改的文件")

        def view(proposal: dict) -> dict:
            return {
                k: proposal[k]
                for k in (
                    "id",
                    "job_id",
                    "title",
                    "summary",
                    "status",
                    "base_commit",
                    "superseded_by",
                )
            } | {
                "files": [
                    {
                        "path": f["path"],
                        "patch": "".join(
                            difflib.unified_diff(
                                (f.get("previous_text") or "").splitlines(keepends=True),
                                f["updated_text"].splitlines(keepends=True),
                                fromfile="修改前/" + f["path"],
                                tofile="修改后/" + f["path"],
                            )
                        ),
                    }
                    for f in proposal["files"]
                    if f["path"] in link["paths"]
                ]
            }

        return {"relation": link, "current": view(first), "other": view(second)}


def close_duplicate(user: dict, proposal_id: str, replacement_id: str) -> dict:
    from app.modules.jira_agent.learning import service as learning_service

    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        original = learning_repo.get_proposal(conn, proposal_id)
        replacement = learning_repo.get_proposal(conn, replacement_id)
        if not original or not replacement:
            raise ApiError(404, "提案不存在")
        if replacement["status"] not in ("approved", "published") or replacement["superseded_by"]:
            raise ApiError(409, "请先审核通过整理后的提案")
        selected = learning_service.get_source(replacement["job_id"]).get("combination", [])
        if proposal_id not in {p["id"] for p in selected} or not {
            f["path"] for f in original["files"]
        }.issubset({f["path"] for f in replacement["files"]}):
            raise ApiError(409, "新提案未覆盖所选原提案的文件，请分别核对")
        note = f"人工确认内容已整理至 {replacement_id}（{replacement['title']}），关闭重复提案。"
        if not learning_repo.reject_duplicate_proposal(conn, proposal_id, user["username"], note):
            raise ApiError(409, "原提案状态已变化，请刷新")
        return {"proposal": learning_repo.get_proposal(conn, proposal_id)}


def combine(
    user: dict,
    ids: list[str],
    note: str = "",
    request_id: str = "",
    *,
    runner: JiraLearningRunner,
) -> dict:
    from app.modules.jira_agent.learning import service as learning_service

    if len(ids) < 2 or len(ids) > 8 or len(ids) != len(set(ids)):
        raise ValueError("请选择 2 至 8 项不重复的提案")
    if len(note) > 4000 or not request_id or len(request_id) > 100:
        raise ValueError("请填写有效请求标识，整理意见不超过 4000 字符")
    if not settings.jira_learning_runner_enabled:
        raise ApiError(503, "知识学习队列尚未启用")
    fingerprint = hashlib.sha256(
        json.dumps(["combine", sorted(ids), note.strip()], ensure_ascii=False).encode()
    ).hexdigest()
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        previous = learning_repo.requested_job(conn, user["username"], request_id)
        if previous:
            if previous["request_hash"] != fingerprint:
                raise ApiError(409, "请求标识已用于其他整理内容")
            return {"job": learning_service.job_view(previous)}
        proposals = [learning_repo.get_proposal(conn, pid) for pid in ids]
        if any(
            not p
            or p["status"] not in ("pending", "approved")
            or p["superseded_by"]
            or p["kind"] not in ("skill_update", "new_skill")
            or not p["files"]
            for p in proposals
        ):
            raise ApiError(409, "只能整理未关闭、未被替代的修改提案，请刷新后重选")
        valid = [p for p in proposals if p is not None]
        jobs: dict[str, dict] = {}
        for p in valid:
            job_row = learning_repo.get_job(conn, p["job_id"])
            assert job_row is not None
            jobs[p["job_id"]] = job_row
        groups = {j["agent_group"] for j in jobs.values()}
        sources = [sources_service.frozen(j) for j in jobs.values()]
        identities = {
            json.dumps(
                {
                    k: (s or {}).get(k)
                    for k in ("kind", "pack_id", "url", "branch", "directory", "scope")
                },
                sort_keys=True,
            )
            for s in sources
        }
        if len(identities) != 1:
            raise ApiError(409, "提案的 Skill 基线不同，请分别整理")
        if len(groups) != 1 or next(iter(groups)) not in learning_domain.load_groups():
            raise ApiError(409, "请选择同一已配置分析组的提案")
        if any(
            j["status"] in ("queued", "collecting", "running")
            or j["cancel_requested"]
            or j["phase"] == "recovering"
            for j in jobs.values()
        ):
            raise ApiError(409, "所选提案仍在整理，请等待任务结束")
        if any(not any(relation(p, other) for other in valid) for p in valid):
            raise ApiError(409, "请选择修改相同文件的相关提案")
        originals = {jid: learning_service.source_summary(jid) for jid in jobs}
        cases = {c["issue"]["key"]: c for saved in originals.values() for c in saved["cases"]}
        selected = copy.deepcopy(valid)
        for proposal in selected:
            proposal["evidence_ids"] = [
                proposal["job_id"] + ":" + sid for sid in proposal["evidence_ids"]
            ]
            for citation in proposal.get("evidence_notes", []):
                citation["source_id"] = proposal["job_id"] + ":" + citation["source_id"]
        job = learning_repo.create_job(
            conn,
            next(iter(cases)),
            next(iter(groups)),
            user["username"],
            issue_keys=list(cases),
            title=f"提案整理 · {valid[0]['title']}"[:160],
            instructions="一起整理所选提案。" + note.strip(),
            repository_only=all(j["repository_only"] for j in jobs.values()),
            request_id=request_id,
            request_hash=fingerprint,
            repository_source=sources[0],
        )
        archive = LearningArchive(settings.jira_agent_data_dir / "learning" / job["id"])
        archive.initialize([c["issue"] for c in cases.values()])
        source = archive.bundle() | {
            "combination": selected,
            "knowledge_pending": True,
            "imports": [
                {
                    "job_id": jid,
                    "prefix": jid + ":",
                    "manifest": original["source_path"],
                    "sha256": original["source_sha256"],
                }
                for jid, original in jobs.items()
            ],
        }
        learning_repo.update_job(conn, job["id"], **snapshots.write(job["id"], source))
        created = learning_repo.get_job(conn, job["id"])
        assert created is not None
        result = learning_service.job_view(created)
    runner.wake()
    return {"job": result}
