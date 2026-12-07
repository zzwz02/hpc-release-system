"""One immutable Skill version for review, isolated tests, and explicit updates."""

from __future__ import annotations

import json
import sqlite3
from pathlib import PurePosixPath

from app.core.api.errors import ApiError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.integrations.agent_runtime import (
    knowledge_pack as packs,
)
from app.integrations.agent_runtime import (
    knowledge_repository as repository,
)
from app.modules.jira_agent.learning import domain as learning_domain
from app.modules.jira_agent.learning import repo as learning_repo
from app.modules.jira_agent.skills import repo as skills_repo
from app.modules.jira_agent.skills import sources_service
from app.modules.jira_agent.testing.domain import testing as domain_testing


def versions(proposals: list[dict]) -> list[dict]:
    return [
        {
            "id": p["id"],
            "version": p["version"],
            "title": p["title"],
            "sha256": domain_testing.digest(p["files"]),
        }
        for p in proposals
    ]


def current(conn: sqlite3.Connection, job_id: str) -> list[dict]:
    return [
        p
        for p in learning_repo.list_proposals(conn, job_id)
        if not p["superseded_by"]
        and p["status"] != "rejected"
        and p["kind"] in ("skill_update", "new_skill")
    ]


def describe(conn: sqlite3.Connection, job_id: str) -> dict | None:
    proposals = current(conn, job_id)
    if not proposals:
        return None
    revision = domain_testing.digest(versions(proposals))
    cid = "jsc_" + domain_testing.digest([job_id, proposals[0]["base_commit"], revision])[:24]
    saved = learning_repo.skill_candidate(conn, cid)
    result: dict = {
        "id": cid,
        "revision": revision,
        "proposal_ids": [p["id"] for p in proposals],
        "base_commit": proposals[0]["base_commit"],
        "review": json.loads(saved["review_json"]) if saved else {},
        "files": [],
        "patch_text": "",
        "blocker": "",
    }
    try:
        if len({p["base_commit"] for p in proposals}) != 1 or not result["base_commit"]:
            raise ApiError(409, "修改基线不一致，请统一整理")
        result["files"] = learning_domain.merged_files(proposals)
        result["patch_text"] = learning_domain.combined_patch(result["files"])
        if any(p["status"] == "needs_revision" for p in proposals):
            result["blocker"] = "修改意见尚未整理完成"
    except ApiError as exc:
        result["blocker"] = str(exc)
    return result


def idle(conn: sqlite3.Connection, job_id: str) -> None:
    job = learning_repo.get_job(conn, job_id)
    if (
        not job
        or job["status"] in ("queued", "collecting", "running")
        or job["cancel_requested"]
        or job["phase"] == "recovering"
    ):
        raise ApiError(409, "学习仍在整理，请完成后再测试或审核此版本")


def _select_for_candidate(
    conn: sqlite3.Connection,
    job_id: str,
    ids: list[str],
    statuses: tuple[str, ...],
) -> tuple[dict, list[dict], list[dict]]:
    job = learning_repo.get_job(conn, job_id)
    if not job:
        raise ApiError(404, "学习任务不存在")
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("请选择本任务中不重复的修改")
    proposals = [learning_repo.get_proposal(conn, pid) for pid in ids]
    if any(
        not p
        or p["job_id"] != job_id
        or p["superseded_by"]
        or p["status"] not in statuses
        or p["kind"] not in ("skill_update", "new_skill")
        or not p["files"]
        for p in proposals
    ):
        raise ApiError(409, "只能选择本任务未被替代、已通过审核的提案")
    valid = [p for p in proposals if p is not None]
    if len({p["base_commit"] for p in valid}) != 1 or not valid[0]["base_commit"]:
        raise ApiError(409, "所选提案的基线不一致，请统一整理后重新审核")
    files = learning_domain.merged_files(valid)
    if not learning_domain.load_groups().get(job["agent_group"]):
        raise ApiError(409, "未配置学习服务正式分支")
    return job, valid, files


def create(user: dict, job_id: str, ids: list[str], revision: str = "") -> dict:
    with open_jira_agent_db() as conn:
        idle(conn, job_id)
        view = describe(conn, job_id)
        if (
            not view
            or set(ids) != set(view["proposal_ids"])
            or (revision and revision != view["revision"])
        ):
            raise ApiError(409, "本次修改已变化，请刷新后查看完整版本")
        if view["blocker"]:
            raise ApiError(409, view["blocker"])
        job, proposals, files = _select_for_candidate(
            conn, job_id, view["proposal_ids"], ("pending", "approved", "published")
        )
    snapshot = repository.snapshot(
        proposals[0]["base_commit"], complete=True, source=sources_service.frozen(job)
    )
    for proposal in proposals:
        expected = proposal["dependencies"] | {
            item["path"]: item["base_hash"] for item in proposal["files"]
        }
        if any(snapshot["hashes"].get(path) != digest for path, digest in expected.items()):
            raise ApiError(409, "提案文件或依赖与基线不一致，请重新整理")
    snapshot["files"].update({item["path"]: item["updated_text"] for item in files})
    pack = repository.package(snapshot)
    if pack.get("modes"):
        pack["modes"].update({p: pack["modes"].get(p, 0o644) for p in pack["files"]})
    cid = view["id"]
    pack.update(
        candidate_id=cid,
        skill_source="candidate",
        deployed_commit="",
        server="",
        base_commit=snapshot["commit"],
        job_id=job_id,
        skill_sha256=domain_testing.pack_digest(pack),
    )
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        idle(conn, job_id)
        latest = describe(conn, job_id)
        if not latest or latest["revision"] != view["revision"]:
            raise ApiError(409, "提案已变化，请刷新后重试")
        learning_repo.add_skill_candidate(
            conn, cid, job, versions(proposals), pack, user["username"]
        )
    return get(cid)


def get(cid: str, *, include_pack: bool = False) -> dict:
    with open_jira_agent_db() as conn:
        row = learning_repo.skill_candidate(conn, cid)
    if not row:
        raise ApiError(404, "候选 skill 不存在")
    result = dict(row)
    result["proposals"] = json.loads(result.pop("proposals_json"))
    result["review"] = json.loads(result.pop("review_json"))
    pack = json.loads(result.pop("pack_json"))
    if domain_testing.pack_digest(pack) != pack["skill_sha256"]:
        raise ApiError(409, "候选 skill 快照校验失败")
    result.update(
        base_commit=pack["base_commit"],
        skill_sha256=pack["skill_sha256"],
        repository=pack.get("source"),
    )
    if include_pack:
        result["pack"] = pack
    return result


def check(conn: sqlite3.Connection, candidate: dict, group: str, *, approved: bool = False) -> None:
    if candidate["agent_group"] != group:
        raise ValueError("候选 skill 与测试分析组不一致")
    idle(conn, candidate["job_id"])
    proposals = current(conn, candidate["job_id"])
    if (
        any(p["status"] not in ("pending", "approved", "published") for p in proposals)
        or versions(proposals) != candidate["proposals"]
    ):
        raise ApiError(409, "本次修改已变化，请重新生成候选 Skill")
    saved = learning_repo.skill_candidate(conn, candidate["id"])
    if approved and (not saved or not json.loads(saved["review_json"])):
        raise ApiError(409, "请先审核此完整版本，再更新分析服务")


def approve(user: dict, cid: str, note: str = "") -> dict:
    if len(note) > 4000:
        raise ValueError("审核意见不超过 4000 字符")
    candidate = get(cid)
    with open_jira_agent_db() as conn:
        check(conn, candidate, candidate["agent_group"])
        job = learning_repo.get_job(conn, candidate["job_id"])
        assert job is not None
        proposals = current(conn, job["id"])
    config = learning_domain.load_groups()[job["agent_group"]]
    baseline = sources_service.current(job, config.repository_ref)
    for proposal in proposals:
        learning_domain.check_proposal_baseline(proposal, baseline)
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        check(conn, candidate, candidate["agent_group"])
        saved = learning_repo.skill_candidate(conn, cid)
        if saved and not json.loads(saved["review_json"]):
            for proposal in current(conn, job["id"]):
                if proposal["status"] == "pending" and not learning_repo.review(
                    conn, proposal["id"], user["username"], "approved", note.strip()
                ):
                    raise ApiError(409, "修改状态已变化，请刷新后重试")
            review = {
                "reviewer": user["username"],
                "created_at": beijing_timestamp(),
                "note": note.strip(),
            }
            skills_repo.update_candidate_review(conn, cid, json.dumps(review, ensure_ascii=False))
    return get(cid)


def workspace(root: str, cid: str) -> str:
    project = PurePosixPath(root).parent
    if not project.is_absolute() or project == PurePosixPath("/") or ".." in project.parts:
        raise ValueError("执行服务工作目录不适合创建独立验证项目")
    return str(project.parent / (project.name + "-skill-tests") / cid)


def download_candidate(cid: str) -> bytes:
    return bytes(packs.download(get(cid, include_pack=True)["pack"]))
