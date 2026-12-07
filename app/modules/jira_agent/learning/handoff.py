"""Human-controlled proposal bundles and links to independent test results."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from typing import Any

from app.core.api.errors import ApiError
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.integrations.agent_runtime import (
    knowledge_pack,
)
from app.integrations.agent_runtime import (
    knowledge_repository as knowledge,
)
from app.modules.jira_agent.learning import domain as learning_domain
from app.modules.jira_agent.learning import repo as learning_repo
from app.modules.jira_agent.skills import candidates_service, sources_service
from app.modules.jira_agent.testing import batches as testing_batches
from app.modules.jira_agent.testing import repo as testing_repo

_COMMIT = re.compile(r"^[0-9a-fA-F]{7,40}$")


def merged_files(proposals: list[dict]) -> list[dict]:
    return learning_domain.merged_files(proposals)


def combined_patch(files: list[dict]) -> str:
    return learning_domain.combined_patch(files)


def selected(
    conn: Any,
    job_id: str,
    ids: list[str],
    statuses: tuple[str, ...] = ("approved",),
) -> tuple[dict, list[dict], list[dict], learning_domain.LearningGroup]:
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
    files = merged_files(valid)
    config = learning_domain.load_groups().get(job["agent_group"])
    if not config:
        raise ApiError(409, "未配置学习服务正式分支")
    return job, valid, files, config


def export(job_id: str, ids: list[str]) -> bytes:
    with open_jira_agent_db() as conn:
        job, proposals, files, config = selected(conn, job_id, ids, ("approved", "published"))
    current = sources_service.current(job, config.repository_ref)
    for proposal in proposals:
        learning_domain.check_proposal_baseline(proposal, current)
    if any(current["hashes"].get(f["path"]) != f["base_hash"] for f in files):
        raise ApiError(409, "目标文件已更新，请核对实际提交后登记入库或重新整理")
    base = proposals[0]["base_commit"]
    manifest = {
        "job_id": job_id,
        "title": job["title"],
        "issue_keys": job["issue_keys"],
        "base_commit": base,
        "repository_ref": current["ref"],
        "repository": current.get("source"),
        "proposals": [
            {
                k: p[k]
                for k in (
                    "id",
                    "version",
                    "title",
                    "evidence_ids",
                    "evidence_notes",
                    "applicability",
                    "validation",
                )
            }
            for p in proposals
        ],
        "files": {f["path"]: f["base_hash"] for f in files},
    }
    instructions = (
        f"# {job['title']}\n\n"
        f"仓库：{(current.get('source') or {}).get('url', 'jira_agent_skill')}，"
        f"基线：`{base}`。\n\n"
        "在干净的工作分支核对基线后执行：\n\n"
        "```sh\ngit apply --check changes.patch\ngit apply changes.patch\n```\n\n"
        "结合 manifest.json 中的适用范围和验证要求检查改动。"
        "用原案例及其他场景验证，候选 skill 在独立验证环境使用，勿替换正在运行的分析服务。"
        "网站不会应用或部署这些改动。\n\n"
        "人工提交后可统一登记提交 SHA；登记会核对正式分支和文件内容。"
        "若实际修改与提案不同，先按实际内容重新审核。\n"
    )
    if (current.get("source") or {}).get("kind") == "upload":
        instructions = (
            f"""# {job["title"]}

基线：上传包 {current["source"]["name"]}（SHA256：{current["source"]["pack_id"]}）。

在工程师维护的仓库中核对上传基线，执行 `git apply --check changes.patch` 后再应用。
结合 manifest.json 审核并测试，人工完成提交。网站的提交登记仅作记录，不会访问 Git 验证。
"""
            + "\n"
        )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("changes.patch", combined_patch(files))
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.writestr("README.md", instructions)
    return buffer.getvalue()


def publish(user: dict, job_id: str, ids: list[str], commit: str, note: str) -> dict:
    if not _COMMIT.fullmatch(commit.strip()) or len(note) > 4000:
        raise ValueError("请输入有效提交哈希和简短备注")
    with open_jira_agent_db() as conn:
        job, proposals, files, config = selected(conn, job_id, ids)
        source = sources_service.frozen(job)
        if source and source.get("kind") == "upload":
            resolved = commit.strip()
            note = "人工登记，未访问 Git 核验。" + note
        else:
            ref = "refs/heads/" + source["branch"] if source else config.repository_ref
            resolved = knowledge.verify_commit(
                commit.strip(),
                ref,
                files,
                proposals[0]["base_commit"],
                source=source,
            )
        with transaction(conn, immediate=True):
            selected(conn, job_id, ids)
            for proposal in proposals:
                if not learning_repo.record_publication(
                    conn, proposal["id"], user["username"], resolved, note.strip()
                ):
                    raise ApiError(409, "提案已变化，请刷新后重试")
    return {"commit_sha": resolved, "proposal_ids": ids}


def link_validation(
    user: dict, job_id: str, ids: list[str], suite_id: str, purpose: str, note: str
) -> dict:
    if purpose not in ("original", "other") or len(note) > 4000:
        raise ValueError("请选择验证用途并填写简短备注")
    testing_batches.detail(suite_id)
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        selected(conn, job_id, ids, ("approved", "published"))
        learning_repo.add_validation(
            conn, job_id, suite_id, ids, purpose, note.strip(), user["username"]
        )
    return {"validations": validations(job_id)}


def deploy(user: dict, job_id: str, target: str, commit: str, result: str, note: str) -> dict:
    if (
        not target.strip()
        or len(target) > 200
        or result not in ("succeeded", "failed")
        or len(note) > 4000
    ):
        raise ValueError("请填写目标服务、部署结果和简短备注")
    with open_jira_agent_db() as conn, transaction(conn, immediate=True):
        job = learning_repo.get_job(conn, job_id)
        if not job:
            raise ApiError(404, "学习任务不存在")
        published = [
            p
            for p in learning_repo.list_proposals(conn, job_id)
            if p["status"] == "published" and p["published_commit"] == commit
        ]
        if not published:
            raise ApiError(409, "请先登记该提交的入库版本")
        learning_repo.add_deployment(
            conn,
            job["agent_group"],
            target.strip(),
            commit,
            result,
            note.strip(),
            user["username"],
        )
        return {"deployments": learning_repo.list_deployments(conn, published[0]["id"])}


def validations(job_id: str) -> list[dict]:
    with open_jira_agent_db() as conn:
        if not learning_repo.get_job(conn, job_id):
            raise ApiError(404, "学习任务不存在")
        rows = learning_repo.list_validations(conn, job_id)
        for row in rows:
            row["proposal_ids"] = json.loads(row.pop("proposal_ids_json"))
            proposals = [learning_repo.get_proposal(conn, pid) for pid in row["proposal_ids"]]
            valid_proposals = [p for p in proposals if p is not None]
            row["superseded"] = {p["id"] for p in candidates_service.current(conn, job_id)} != set(
                row["proposal_ids"]
            ) or any(p["superseded_by"] for p in valid_proposals)
            source = sources_service.for_job(job_id)
            snapshot = knowledge.snapshot(
                valid_proposals[0]["base_commit"], complete=True, source=source
            )
            snapshot["files"].update(
                {f["path"]: f["updated_text"] for f in merged_files(valid_proposals)}
            )
            packaged = knowledge.package(snapshot)
            expected = packaged["hashes"]
            suite = testing_batches.detail(row["suite_id"])
            fingerprints = []
            for entry in suite["entries"]:
                if not entry["batch_id"]:
                    continue
                batch = testing_repo.get_batch_pack_and_config(conn, entry["batch_id"])
                if not batch:
                    continue
                pack, config = (
                    json.loads(batch["pack_json"]),
                    json.loads(batch["config_json"]),
                )
                hashes = {
                    p: hashlib.sha256(v).hexdigest()
                    for p, v in knowledge_pack.content(pack).items()
                }
                fingerprints.append(
                    {
                        "case_id": entry["case_id"],
                        "skill_sha256": config.get("skill_sha256", ""),
                        "server": pack.get("server", ""),
                        "matches": bool(hashes)
                        and hashes == expected
                        and sorted(pack.get("executable", []))
                        == sorted(packaged.get("executable", [])),
                    }
                )
            row.update(
                candidate_id=suite.get("candidate_id", ""),
                tests=fingerprints,
                counts=suite["counts"],
                total=suite["total"],
                active=suite["active"],
                matches=bool(fingerprints)
                and len(fingerprints) == len(suite["entries"])
                and all(p["matches"] for p in fingerprints),
            )
    return rows
