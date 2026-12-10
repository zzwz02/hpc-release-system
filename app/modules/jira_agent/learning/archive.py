"""Per-job material index. Listing never reads source bodies or reparses archives."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from app.modules.jira_agent.learning import archive_repo


def category(item: dict) -> str:
    return archive_repo.material_category(item)


def public_material(item: dict) -> dict:
    return {
        k: v
        for k, v in item.items()
        if k
        not in (
            "origin",
            "cache",
            "error",
            "failures",
            "decoded",
            "expanded",
            "members",
            "thumbnail",
            "pdf_pages",
        )
    }


class LearningArchive:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.path = directory / "materials" / "sources.db"

    def initialize(self, issues: list[dict]) -> None:
        archive_repo.initialize_archive(self.path, issues)

    def put_case(self, key: str, source: dict, *, local: bool = False, error: str = "") -> None:
        archive_repo.put_case_data(self.path, key, source, local=local, error=error)

    def import_legacy(self, source: dict) -> None:
        """Atomically import a legacy manifest/index, preserving IDs and pinned blobs."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.path.parent / "migration.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if self.path.exists():
                return
            cases = source.get("cases") or [
                {
                    "issue": source["issue"],
                    "acquisition": source.get("acquisition", {}),
                }
            ]
            membership = {
                sid: case["issue"]["key"] for case in cases for sid in case.get("source_ids", [])
            }
            index_path = self.path.parent / "index.json"
            index = json.loads(index_path.read_text()) if index_path.exists() else {}
            with tempfile.TemporaryDirectory(prefix=".migration-", dir=self.path.parent) as folder:
                target = LearningArchive(Path(folder))
                archive_repo.populate_legacy_archive(target.path, cases, membership, source, index)
                if source.get("knowledge_snapshot"):
                    target.set_knowledge(source["knowledge_snapshot"])
                os.replace(target.path, self.path)

    def cases(self) -> list[dict]:
        return archive_repo.list_cases(self.path)

    def progress(self, cases: list[dict] | None = None) -> dict:
        cases = self.cases() if cases is None else cases
        return {
            "total": len(cases),
            "ready": sum(
                c["local_status"] == "ready" and c["jira_status"] == "ready" for c in cases
            ),
            "pending": sum("pending" in (c["local_status"], c["jira_status"]) for c in cases),
            "limited": sum(
                bool({"failed", "cancelled"} & {c["local_status"], c["jira_status"]})
                or c["acquisition"].get("status") in ("partial", "missing")
                for c in cases
            ),
        }

    def get(self, sid: str, *, body: bool = False) -> dict | None:
        return archive_repo.get_entry(self.path, sid, body=body)

    def listing(
        self,
        *,
        issue: str = "",
        kind: str = "",
        query: str = "",
        offset: int = 0,
        limit: int = 20,
        include_cases: bool = False,
    ) -> dict:
        return archive_repo.query_listing(
            self.path,
            issue=issue,
            kind=kind,
            query=query,
            offset=offset,
            limit=limit,
            include_cases=include_cases,
        )

    def overview(self, key: str) -> dict:
        case = next((case for case in self.cases() if case["issue"]["key"] == key), None)
        if case is None:
            raise ValueError("Jira 不属于本任务")
        messages, counts = archive_repo.overview_data(self.path, key)
        return {
            **case,
            "kind": "case_overview",
            "id": "case:" + key,
            "independent": False,
            "message_count": len(messages),
            "recent_results_and_feedback": messages[-20:],
            "counts": counts,
            "note": (
                "概览是检索入口；结果和补充的片段不是已核实证据。"
                "使用 list 按 Jira 查询全部轮次和消息，必要时 read 原文。"
            ),
        }

    def evidence(self, item: dict) -> None:
        archive_repo.insert_evidence(self.path, item)

    def put_all(self, items: list[dict], *, evidence: bool = False) -> None:
        archive_repo.put_entries(self.path, items, evidence=evidence)

    def record(self, call_id: str, entry: dict) -> None:
        archive_repo.record_read(self.path, call_id, entry)

    def validation(self) -> dict:
        sources, reads = archive_repo.read_validation_rows(self.path)
        failures = {entry["source_id"] for entry in reads if not entry["success"]}
        materials = [item for sid in failures if (item := self.cached(sid) or self.get(sid))]
        return {
            "sources": sources,
            "material_reads": reads,
            "materials": materials,
            "cases": self.cases(),
            "format": 2,
            "progress": self.progress(),
        }

    def set_knowledge(self, knowledge: dict) -> None:
        archive_repo.set_knowledge_snapshot(self.path, knowledge)

    def knowledge(self) -> dict:
        return archive_repo.get_knowledge_snapshot(self.path)

    def bundle(self) -> dict:
        cases = self.cases()
        progress = self.progress(cases)
        return {
            "format": 2,
            "issue": cases[0]["issue"],
            "cases": cases,
            "sources": [],
            "material_access": True,
            "progress": progress,
            "acquisition": {
                "status": (
                    "pending"
                    if progress["pending"]
                    else "partial"
                    if progress["limited"]
                    else "complete"
                )
            },
            "collection_gaps": [
                {
                    "source": "case:" + c["issue"]["key"],
                    "issue_key": c["issue"]["key"],
                    "category": "blocking",
                    "reason": c["error"],
                }
                for c in cases
                if c["error"]
            ],
        }

    def cancel_pending(self) -> None:
        archive_repo.cancel_pending_cases(self.path)

    def references(self, ids: list[str], *, bodies: bool = False) -> list[dict]:
        return archive_repo.get_references(self.path, ids, bodies=bodies)

    def cached(self, sid: str) -> dict | None:
        return archive_repo.get_cached(self.path, sid)

    def cache_items(self, items: dict) -> None:
        archive_repo.upsert_cache_items(self.path, items)

    def cache_listing(self, parent: str, query: str, offset: int, limit: int) -> dict:
        return archive_repo.query_cache_listing(
            self.path, parent, query, offset, limit, public_fn=public_material
        )

    def inherit(
        self,
        directory: Path,
        prefix: str = "",
        manifest: str = "",
        digest: str = "",
    ) -> dict:
        """Import fixed snapshots through the same store, including legacy evidence."""
        from app.modules.jira_agent.learning import snapshots

        original = LearningArchive(directory)
        if not original.path.exists():
            original.import_legacy(
                snapshots.read(
                    {
                        "id": directory.name,
                        "source_path": manifest,
                        "source_sha256": digest,
                    }
                )
            )
        aliases = archive_repo.inherit_archive_rows(self.path, original.path, prefix=prefix)
        folder = directory / "materials"
        if folder.is_dir():
            for blob in folder.iterdir():
                if re.fullmatch("[0-9a-f]{64}", blob.name) and blob.is_file():
                    target = self.path.parent / blob.name
                    if not target.exists():
                        try:
                            os.link(blob, target)
                        except FileExistsError:
                            pass
                        except OSError:
                            shutil.copyfile(blob, target)
                        target.chmod(0o600)
        return aliases
