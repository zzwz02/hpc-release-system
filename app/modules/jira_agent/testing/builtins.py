"""Load packaged inputs without starting runs or replacing local edits."""

from __future__ import annotations

import json
import logging
import sqlite3

from app.core.config import settings
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.modules.jira_agent.testing import repo as testing_repo
from app.modules.jira_agent.testing.domain import catalog
from app.modules.jira_agent.testing.domain import testing as domain

log = logging.getLogger(__name__)


def synchronize(conn: sqlite3.Connection, entries: list[dict]) -> None:
    with transaction(conn, immediate=True):
        testing_repo.clear_builtin_available_hashes(conn)
        for entry in entries:
            body = entry["body"]
            binding = testing_repo.get_builtin_by_key(conn, entry["key"])
            if not binding:
                matches = testing_repo.matching_cases(
                    conn, domain.digest(body["input"]), body["title"]
                )
                case_id = next(
                    (
                        item["id"]
                        for item in matches["duplicates"]
                        if not testing_repo.builtin(conn, item["id"])
                    ),
                    "",
                )
                if not case_id:
                    case_id = testing_repo.save_version(
                        conn,
                        "system",
                        "",
                        body["title"],
                        body["input"],
                        domain.digest(body["input"]),
                        body["criteria"],
                        body["reference"],
                        body["provenance"],
                    )
                current = testing_repo.versions(conn, case_id)[0]
                current["input"] = json.loads(current["input_json"])
                applied = entry["hash"] if catalog.fingerprint(current) == entry["hash"] else ""
                testing_repo.bind_builtin(conn, entry["key"], case_id, applied, entry["hash"])
                continue
            current = testing_repo.versions(conn, binding["case_id"])[0]
            current["input"] = json.loads(current["input_json"])
            digest = catalog.fingerprint(current)
            applied = binding["applied_hash"]
            legacy = domain.digest({"title": current["title"], "input": current["input"]})
            if digest == entry["hash"]:
                applied = entry["hash"]
            elif applied in (digest, legacy):
                updated = dict(body)
                if digest != applied:
                    for field in ("criteria", "reference"):
                        updated[field] = current[field] or body[field]
                if catalog.fingerprint(updated) != digest:
                    testing_repo.save_version(
                        conn,
                        "system",
                        binding["case_id"],
                        updated["title"],
                        updated["input"],
                        domain.digest(updated["input"]),
                        updated["criteria"],
                        updated["reference"],
                        updated["provenance"],
                    )
                applied = entry["hash"]
            testing_repo.bind_builtin(
                conn, entry["key"], binding["case_id"], applied, entry["hash"]
            )


def initialize() -> str:
    try:
        entries = catalog.load(settings.jira_testing_cases_dir)
        with open_jira_agent_db() as conn:
            synchronize(conn, entries)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
        log.exception("内置测试用例加载失败，已保留现有用例")
        return "内置测试用例加载失败，现有用例不受影响；请管理员检查用例资源并重启服务。"
    return ""
