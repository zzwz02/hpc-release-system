"""SQLite persistence for test cases, versions, batches, runs, suites, and builtins."""

from __future__ import annotations

import json
import sqlite3

from app.core.config import settings
from app.core.db.sqlite import dumps_json, new_id
from app.core.timeutil import beijing_timestamp
from app.modules.jira_agent.shared import usage_repo
from app.modules.jira_agent.testing import evaluation_repo
from app.modules.jira_agent.testing.domain import testing as domain


def one(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> dict | None:
    row = conn.execute(sql, args).fetchone()
    return dict(row) if row else None


def versions(conn: sqlite3.Connection, case_id: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM jira_test_versions WHERE case_id = ? ORDER BY version DESC",
            (case_id,),
        )
    ]


def cases(conn: sqlite3.Connection) -> list[dict]:
    rows = [
        dict(row)
        for row in conn.execute(
            """
            SELECT v.case_id AS id, v.title, v.id AS version_id, v.criteria, v.version,
                   v.created_at, v.created_by, COALESCE(b.key, '') AS builtin_key,
                   COALESCE(
                       b.available_hash != '' AND b.available_hash != b.applied_hash, 0
                   ) AS builtin_update
            FROM jira_test_versions v
            LEFT JOIN jira_test_builtins b ON b.case_id = v.case_id
            WHERE v.version = (
                SELECT MAX(version) FROM jira_test_versions WHERE case_id = v.case_id
            )
            ORDER BY v.created_at DESC, v.rowid DESC
            """
        )
    ]
    for row in rows:
        row["builtin_update"] = bool(row["builtin_update"])
    return rows


def builtin(conn: sqlite3.Connection, case_id: str) -> dict | None:
    row = one(
        conn,
        """
        SELECT key, available_hash != '' AND available_hash != applied_hash AS update_available
        FROM jira_test_builtins
        WHERE case_id = ?
        """,
        (case_id,),
    )
    if row:
        row["update_available"] = bool(row["update_available"])
    return row


def get_builtin_by_key(conn: sqlite3.Connection, key: str) -> dict | None:
    return one(conn, "SELECT * FROM jira_test_builtins WHERE key = ?", (key,))


def clear_builtin_available_hashes(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE jira_test_builtins SET available_hash = ''")


def bind_builtin(
    conn: sqlite3.Connection, key: str, case_id: str, applied: str, available: str
) -> None:
    conn.execute(
        """
        INSERT INTO jira_test_builtins VALUES (?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            applied_hash = excluded.applied_hash,
            available_hash = excluded.available_hash
        """,
        (key, case_id, applied, available),
    )


def matching_cases(
    conn: sqlite3.Connection,
    digest: str,
    title: str,
    criteria: str = "",
    reference: str = "",
) -> dict:
    rows = [
        dict(row)
        for row in conn.execute(
            """
            SELECT v.case_id AS id, v.title, v.input_sha256, v.criteria, v.reference
            FROM jira_test_versions v
            WHERE v.version = (
                SELECT MAX(version) FROM jira_test_versions WHERE case_id = v.case_id
            )
              AND (v.input_sha256 = ? OR v.title = ?)
            ORDER BY v.rowid DESC
            """,
            (digest, title),
        )
    ]
    return {
        "duplicates": [
            {
                "id": row["id"],
                "title": row["title"],
                "criteria": row["criteria"],
                "reference": row["reference"],
                "review_differs": (
                    row["criteria"].strip() != criteria.strip()
                    or row["reference"].strip() != reference.strip()
                ),
            }
            for row in rows
            if row["input_sha256"] == digest
        ],
        "same_name": [
            {"id": row["id"], "title": row["title"]}
            for row in rows
            if row["title"] == title and row["input_sha256"] != digest
        ],
    }


def save_version(
    conn: sqlite3.Connection,
    user: str,
    case_id: str,
    title: str,
    inputs: dict,
    digest: str,
    criteria: str,
    reference: str,
    provenance: dict,
) -> str:
    if not case_id:
        case_id = new_id("jtc")
        conn.execute(
            "INSERT INTO jira_test_cases VALUES (?, ?, ?)",
            (case_id, user, beijing_timestamp()),
        )
    version = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 FROM jira_test_versions WHERE case_id = ?",
        (case_id,),
    ).fetchone()[0]
    conn.execute(
        """
        INSERT INTO jira_test_versions (
            id, case_id, version, title, input_json, input_sha256,
            criteria, reference, provenance_json, created_by, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_id("jtv"),
            case_id,
            version,
            title,
            dumps_json(inputs),
            digest,
            criteria,
            reference,
            dumps_json(provenance),
            user,
            beijing_timestamp(),
        ),
    )
    return case_id


def context(conn: sqlite3.Connection, conversation_id: str) -> dict:
    row = one(
        conn,
        """
        SELECT v.input_json, v.input_sha256, b.config_json, b.pack_json
        FROM jira_test_runs r
        JOIN jira_test_batches b ON b.id = r.batch_id
        JOIN jira_test_versions v ON v.id = b.version_id
        WHERE r.conversation_id = ?
        """,
        (conversation_id,),
    )
    if row is None:
        raise ValueError("测试运行记录缺失")
    return {
        key.removesuffix("_json"): json.loads(value) if key.endswith("_json") else value
        for key, value in row.items()
    }


def _targets(row: dict) -> tuple[str, ...]:
    config = json.loads(row["config_json"])
    if config.get("execution"):
        execution = config["execution"]
        if execution["mode"] == "custom":
            return tuple(item["target"] for item in execution["targets"])
        return tuple(
            item["target"] for item in config.get("execution_snapshot", {}).get("results", [])
        )
    if row["machine"]:
        return (row["machine"],)
    return tuple(item["ssh_target"] for item in json.loads(row["config_json"]).get("machines", []))


def machine_targets(conn: sqlite3.Connection, conversation_id: str) -> tuple[str, ...]:
    row = one(
        conn,
        """
        SELECT c.machine, b.config_json
        FROM jira_test_runs r
        JOIN jira_test_batches b ON b.id = r.batch_id
        JOIN jira_agent_conversations c ON c.id = r.conversation_id
        WHERE c.id = ?
        """,
        (conversation_id,),
    )
    if row is None:
        raise ValueError("测试运行记录缺失")
    return _targets(row)


def can_schedule(conn: sqlite3.Connection, conversation_id: str) -> bool:
    """Bound active tests; agents choose hosts and honor the GPU resource locks."""
    active = conn.execute(
        """
        SELECT count(*)
        FROM jira_agent_turns t
        JOIN jira_test_runs r ON r.conversation_id = t.conversation_id
        WHERE t.conversation_id != ?
          AND (t.status = 'running' OR t.delivery_status = 'collecting')
        """,
        (conversation_id,),
    ).fetchone()[0]
    return bool(active < max(1, settings.jira_testing_max_concurrent))


def batches(conn: sqlite3.Connection, case_id: str, batch_id: str = "") -> list[dict]:
    rows = conn.execute(
        """
        SELECT b.id, b.version_id, b.config_json, b.created_by, b.created_at, v.version
        FROM jira_test_batches b
        JOIN jira_test_versions v ON v.id = b.version_id
        WHERE v.case_id = ? AND (? = '' OR b.id = ?)
        ORDER BY b.rowid DESC
        """,
        (case_id, batch_id, batch_id),
    )
    result = []
    for row in rows:
        batch = dict(row)
        batch["config"] = json.loads(batch.pop("config_json"))
        for key in ("instructions", "prompt", "output_schema"):
            batch["config"].pop(key, None)
        batch["runs"] = []
        for run in conn.execute(
            """
            SELECT r.*, t.id AS turn_id, t.status, t.delivery_status, t.error,
                   t.conclusion, t.failure_kind, t.result_json, t.codex_turn_id,
                   c.thread_id, c.status AS conversation_status,
                   EXISTS(
                       SELECT 1 FROM jira_agent_turns prior
                       WHERE prior.conversation_id = c.id AND prior.codex_turn_id != ''
                   ) AS has_remote_turn,
                   (
                       SELECT count(*) FROM jira_agent_turns attempts
                       WHERE attempts.conversation_id = c.id AND attempts.resume_from != ''
                   ) AS resume_count,
                   t.started_at, t.finished_at, c.machine_used, t.machines_used_json
            FROM jira_test_runs r
            JOIN jira_agent_conversations c ON c.id = r.conversation_id
            JOIN jira_agent_turns t ON t.id = (
                SELECT id FROM jira_agent_turns
                WHERE conversation_id = c.id
                ORDER BY seq DESC LIMIT 1
            )
            WHERE r.batch_id = ?
            ORDER BY r.ordinal
            """,
            (batch["id"],),
        ):
            item = dict(run)
            item["metrics"] = usage_repo.metrics(conn, item["conversation_id"])
            action = domain.recovery_action(
                item,
                item["thread_id"],
                item["conversation_status"],
                has_remote_turn=item["has_remote_turn"],
            )
            item["can_resume"] = action == "resume"
            item["can_retry_start"] = action == "start"
            for key in (
                "result_json",
                "codex_turn_id",
                "thread_id",
                "conversation_status",
                "has_remote_turn",
            ):
                item.pop(key)
            item["machines_used"] = json.loads(item.pop("machines_used_json", "[]"))
            item["reviews"] = [
                dict(review)
                for review in conn.execute(
                    "SELECT * FROM jira_test_reviews WHERE conversation_id = ? ORDER BY rowid DESC",
                    (item["conversation_id"],),
                )
            ]
            evaluation_repo.annotate(conn, item)
            item.pop("failure_kind", None)
            batch["runs"].append(item)
        batch["counts"] = {
            key: 0
            for key in (
                "pending",
                "pass",
                "partial",
                "fail",
                "environment",
                "platform",
                "cancelled",
                "unknown",
            )
        }
        for item in batch["runs"]:
            key = item["reviews"][0]["decision"] if item["reviews"] else "pending"
            batch["counts"][key] += 1
        batch["current_counts"] = evaluation_repo.counts(batch["runs"])
        result.append(batch)
    return result


def get_batch_pack_and_config(conn: sqlite3.Connection, batch_id: str) -> dict | None:
    return one(
        conn,
        "SELECT pack_json, config_json FROM jira_test_batches WHERE id = ?",
        (batch_id,),
    )


def get_version_for_run(conn: sqlite3.Connection, cid: str) -> dict | None:
    return one(
        conn,
        """
        SELECT v.*
        FROM jira_test_runs r
        JOIN jira_test_batches b ON b.id = r.batch_id
        JOIN jira_test_versions v ON v.id = b.version_id
        WHERE r.conversation_id = ?
        """,
        (cid,),
    )


def get_resumed_turn_id(conn: sqlite3.Connection, cid: str, turn_id: str) -> dict | None:
    return one(
        conn,
        "SELECT id FROM jira_agent_turns WHERE conversation_id = ? AND resume_from = ?",
        (cid, turn_id),
    )


def get_version_by_case(conn: sqlite3.Connection, case_id: str, version_id: str) -> dict | None:
    return one(
        conn,
        "SELECT * FROM jira_test_versions WHERE case_id = ? AND id = ?",
        (case_id, version_id),
    )


def get_version(conn: sqlite3.Connection, version_id: str) -> dict | None:
    return one(conn, "SELECT * FROM jira_test_versions WHERE id = ?", (version_id,))


def insert_batch(
    conn: sqlite3.Connection,
    *,
    batch_id: str,
    version_id: str,
    config_json: str,
    pack_json: str,
    created_by: str,
    created_at: str,
) -> None:
    conn.execute(
        "INSERT INTO jira_test_batches VALUES (?, ?, ?, ?, ?, ?)",
        (batch_id, version_id, config_json, pack_json, created_by, created_at),
    )


def insert_run(conn: sqlite3.Connection, cid: str, batch_id: str, ordinal: int = 1) -> None:
    conn.execute("INSERT INTO jira_test_runs VALUES (?, ?, ?)", (cid, batch_id, ordinal))


def has_test_run(conn: sqlite3.Connection, cid: str) -> bool:
    return (
        one(
            conn,
            "SELECT 1 FROM jira_test_runs WHERE conversation_id = ?",
            (cid,),
        )
        is not None
    )


def list_runs_turns_for_batch(conn: sqlite3.Connection, batch_id: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT t.id, t.conversation_id, t.status
            FROM jira_test_runs r
            JOIN jira_agent_turns t ON t.conversation_id = r.conversation_id
            WHERE r.batch_id = ?
            """,
            (batch_id,),
        )
    ]


def occupied_cases(conn: sqlite3.Connection, ids: list[str]) -> set[str]:
    active = {
        row["case_id"]
        for row in conn.execute(
            """
            SELECT v.case_id
            FROM jira_test_runs r
            JOIN jira_test_batches b ON b.id = r.batch_id
            JOIN jira_test_versions v ON v.id = b.version_id
            JOIN jira_agent_turns t ON t.conversation_id = r.conversation_id
            WHERE t.status IN ('queued', 'running') OR t.delivery_status = 'collecting'
            """
        )
    }
    active.update(
        row["case_id"]
        for row in conn.execute(
            """
            SELECT i.case_id
            FROM jira_test_suite_items i
            JOIN jira_test_suites s ON s.id = i.suite_id
            WHERE s.status = 'preparing'
            """
        )
    )
    return active.intersection(ids)


def get_suite_by_request_id(conn: sqlite3.Connection, request_id: str) -> dict | None:
    return one(conn, "SELECT * FROM jira_test_suites WHERE request_id = ?", (request_id,))


def get_suite(conn: sqlite3.Connection, sid: str) -> dict | None:
    return one(conn, "SELECT * FROM jira_test_suites WHERE id = ?", (sid,))


def get_suite_summary(conn: sqlite3.Connection, sid: str) -> dict | None:
    return one(
        conn,
        "SELECT id, status, error, created_at, config_json FROM jira_test_suites WHERE id = ?",
        (sid,),
    )


def get_legacy_batch_suite(conn: sqlite3.Connection, batch_id: str) -> dict | None:
    return one(
        conn,
        """
        SELECT b.id, b.version_id, b.created_at, b.config_json, v.case_id, v.title
        FROM jira_test_batches b
        JOIN jira_test_versions v ON v.id = b.version_id
        WHERE b.id = ?
        """,
        (batch_id,),
    )


def insert_suite(
    conn: sqlite3.Connection,
    *,
    sid: str,
    request_id: str,
    request_hash: str,
    status: str,
    config_json: str,
    user_json: str,
    error: str,
    created_at: str,
) -> None:
    conn.execute(
        "INSERT INTO jira_test_suites VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            sid,
            request_id,
            request_hash,
            status,
            config_json,
            user_json,
            error,
            created_at,
        ),
    )


def insert_suite_item(
    conn: sqlite3.Connection,
    *,
    sid: str,
    case_id: str,
    version_id: str,
    batch_id: str,
    ordinal: int,
) -> None:
    conn.execute(
        "INSERT INTO jira_test_suite_items VALUES (?, ?, ?, ?, ?)",
        (sid, case_id, version_id, batch_id, ordinal),
    )


def list_suite_items_with_title(conn: sqlite3.Connection, sid: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT i.*, v.title
            FROM jira_test_suite_items i
            JOIN jira_test_versions v ON v.id = i.version_id
            WHERE i.suite_id = ?
            ORDER BY i.ordinal
            """,
            (sid,),
        )
    ]


def list_suite_items(conn: sqlite3.Connection, sid: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM jira_test_suite_items WHERE suite_id = ? ORDER BY ordinal",
            (sid,),
        )
    ]


def list_suite_case_ids(conn: sqlite3.Connection, sid: str) -> list[str]:
    return [
        row["case_id"]
        for row in conn.execute(
            "SELECT case_id FROM jira_test_suite_items WHERE suite_id = ?", (sid,)
        )
    ]


def list_suite_ids(conn: sqlite3.Connection, limit: int = 50) -> list[str]:
    return [
        row["id"]
        for row in conn.execute(
            """
            SELECT id, created_at FROM jira_test_suites
            UNION ALL
            SELECT 'legacy:' || b.id, b.created_at
            FROM jira_test_batches b
            WHERE NOT EXISTS (
                SELECT 1 FROM jira_test_suite_items i WHERE i.batch_id = b.id
            )
            ORDER BY created_at DESC, id DESC LIMIT ?
            """,
            (limit,),
        )
    ]


def mark_suite_stopped(conn: sqlite3.Connection, sid: str) -> None:
    conn.execute("UPDATE jira_test_suites SET status = 'stopped' WHERE id = ?", (sid,))


def list_queued_turns_for_suite(conn: sqlite3.Connection, sid: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT t.id, t.conversation_id
            FROM jira_test_suite_items i
            JOIN jira_test_runs r ON r.batch_id = i.batch_id
            JOIN jira_agent_turns t ON t.conversation_id = r.conversation_id
            WHERE i.suite_id = ? AND t.status = 'queued'
            """,
            (sid,),
        )
    ]


def set_suite_preparing(conn: sqlite3.Connection, sid: str) -> None:
    conn.execute(
        "UPDATE jira_test_suites SET status = 'preparing', error = '' WHERE id = ?",
        (sid,),
    )


def list_preparing_suites(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM jira_test_suites WHERE status = 'preparing' ORDER BY rowid LIMIT 1"
        )
    ]


def set_suite_item_batch(conn: sqlite3.Connection, sid: str, case_id: str, batch_id: str) -> None:
    conn.execute(
        "UPDATE jira_test_suite_items SET batch_id = ? WHERE suite_id = ? AND case_id = ?",
        (batch_id, sid, case_id),
    )


def mark_suite_ready(conn: sqlite3.Connection, sid: str) -> None:
    conn.execute(
        "UPDATE jira_test_suites SET status = 'ready', error = '' WHERE id = ?",
        (sid,),
    )


def mark_suite_failed(conn: sqlite3.Connection, sid: str, error: str) -> None:
    conn.execute(
        "UPDATE jira_test_suites SET status = 'failed', error = ? WHERE id = ? AND status "
        "= 'preparing'",
        (error, sid),
    )
