"""SQLite persistence for test evaluations and human review links."""

from __future__ import annotations

import json
import sqlite3

from app.core.db.sqlite import dumps_json, new_id
from app.core.timeutil import beijing_timestamp
from app.modules.jira_agent.conversations.repo import (
    event_repo,
    machine_repo,
    turn_repo,
)
from app.modules.jira_agent.testing.domain import scoring
from app.modules.jira_agent.testing.domain import testing as domain


def one(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> dict | None:
    row = conn.execute(sql, args).fetchone()
    return dict(row) if row else None


def enroll(conn: sqlite3.Connection, cid: str, version: dict) -> str:
    snapshot = scoring.snapshot(version["criteria"], version["reference"])
    snapshot["sha256"] = domain.digest(snapshot)
    eid = new_id("jte")
    conn.execute(
        """
        INSERT INTO jira_test_evaluations
            (id, conversation_id, status, snapshot_json, created_at)
        VALUES (?, ?, 'awaiting', ?, ?)
        """,
        (eid, cid, dumps_json(snapshot), beijing_timestamp()),
    )
    return eid


def latest(conn: sqlite3.Connection, cid: str) -> dict | None:
    return one(
        conn,
        "SELECT * FROM jira_test_evaluations WHERE conversation_id = ? ORDER BY rowid DESC LIMIT 1",
        (cid,),
    )


def previous_error(conn: sqlite3.Connection, row: dict) -> str:
    previous = one(
        conn,
        """
        SELECT status, error, snapshot_json, evidence_key
        FROM jira_test_evaluations
        WHERE conversation_id = ?
          AND rowid < (SELECT rowid FROM jira_test_evaluations WHERE id = ?)
        ORDER BY rowid DESC LIMIT 1
        """,
        (row["conversation_id"], row["id"]),
    )
    if (
        previous
        and previous["status"] == "failed"
        and row["evidence_key"]
        and previous["evidence_key"] == row["evidence_key"]
        and previous["snapshot_json"] == row["snapshot_json"]
    ):
        return str(previous["error"])
    return ""


def update(conn: sqlite3.Connection, eid: str, **values: object) -> None:
    allowed = {
        "status",
        "material_json",
        "material_hash",
        "evidence_key",
        "config_json",
        "result_json",
        "error",
        "thread_id",
        "turn_id",
        "phase",
        "started_at",
        "finished_at",
        "retry_count",
        "retry_at",
    }
    if not set(values) <= allowed:
        raise ValueError("评价字段无效")
    assignments = ", ".join(key + " = ?" for key in values)
    conn.execute(
        f"UPDATE jira_test_evaluations SET {assignments} WHERE id = ?",
        (*values.values(), eid),
    )


def evidence_key(conn: sqlite3.Connection, cid: str) -> str:
    turn = one(
        conn,
        """
        SELECT id, status, delivery_status, result_json
        FROM jira_agent_turns
        WHERE conversation_id = ?
        ORDER BY seq DESC LIMIT 1
        """,
        (cid,),
    )
    files = [
        dict(row)
        for row in conn.execute(
            """
            SELECT id, name, size, sha256, remote_path
            FROM jira_agent_files
            WHERE conversation_id = ? AND direction = 'output'
            ORDER BY id
            """,
            (cid,),
        )
    ]
    return domain.digest({"turn": turn, "files": files})


def public(row: dict | None) -> dict | None:
    if not row:
        return None
    result = {
        key: row[key]
        for key in (
            "id",
            "status",
            "error",
            "created_at",
            "started_at",
            "finished_at",
            "material_hash",
            "evidence_key",
        )
    }
    result.update(
        snapshot=json.loads(row["snapshot_json"]),
        result=json.loads(row["result_json"]),
    )
    config = json.loads(row["config_json"])
    result["config"] = {key: config.get(key, "") for key in ("model", "effort", "rule_sha256")}
    return result


def annotate(conn: sqlite3.Connection, item: dict) -> None:
    cid = item["conversation_id"]
    row = latest(conn, cid)
    key = evidence_key(conn, cid)
    item["evidence_key"] = key
    item["evaluation"] = public(row)
    for review in item["reviews"]:
        link = one(
            conn,
            "SELECT * FROM jira_test_review_links WHERE review_id = ?",
            (review["id"],),
        )
        review["current"] = link["evidence_key"] == key if link else row is None
    review = next((value for value in item["reviews"] if value["current"]), None)
    result = (
        json.loads(row["result_json"])
        if row and row["status"] == "completed" and row["evidence_key"] == key
        else None
    )
    if review:
        item["current"] = {
            "decision": review["decision"],
            "source": "human",
            "note": review["note"],
        }
    elif result:
        item["current"] = {
            "decision": result["decision"],
            "source": "ai",
            "note": result["summary"],
        }
    else:
        code = "pending" if row else "legacy"
        if row:
            code = {"failed": "evaluation_failed", "skipped": "skipped"}.get(
                row["status"], "pending"
            )
            if row["status"] == "skipped":
                code = (
                    "no_criteria"
                    if row["error"] == "未设置通过标准"
                    else "cancelled"
                    if "取消或中断" in row["error"]
                    else "no_result"
                )
            if row["status"] == "completed":
                code = "stale"
        item["current"] = {
            "decision": code,
            "source": "system",
            "note": row["error"] if row else "历史运行未启用 AI 初评，可人工评价",
        }
        if code == "evaluation_failed":
            item["current"]["retest"] = {"action": "reevaluate", "reasons": []}
        elif item.get("failure_kind") in ("model", "startup") and item.get("status") == "failed":
            item["current"]["retest"] = {
                "action": "retest",
                "reasons": [
                    {
                        "kind": "service",
                        "reason": item.get("error", ""),
                        "condition": "确认执行服务、授权或模型可用后重试",
                        "criterion_id": "",
                        "evidence_ids": [],
                    }
                ],
            }
    if result:
        item["current"].update({k: result[k] for k in ("score", "retest") if k in result})


def counts(runs: list[dict]) -> dict[str, int]:
    result: dict[str, int] = {}
    for run in runs:
        key = run["current"]["decision"]
        result[key] = result.get(key, 0) + 1
    return result


def collect_source_inputs(
    conn: sqlite3.Connection, cid: str
) -> tuple[dict, str, list[dict], list[dict], str]:
    conn.execute("BEGIN")
    turn = turn_repo.latest_turn(conn, cid)
    assert turn is not None
    key = evidence_key(conn, cid)
    files = [row for row in machine_repo.list_files(conn, cid) if row["direction"] == "output"]
    events = event_repo.list_events(conn, cid)
    row = one(
        conn,
        """
        SELECT v.input_json
        FROM jira_test_runs r
        JOIN jira_test_batches b ON b.id = r.batch_id
        JOIN jira_test_versions v ON v.id = b.version_id
        WHERE r.conversation_id = ?
        """,
        (cid,),
    )
    assert row is not None
    return turn, key, files, events, row["input_json"]


def list_evaluations(conn: sqlite3.Connection, cid: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM jira_test_evaluations WHERE conversation_id = ? ORDER BY rowid DESC",
            (cid,),
        )
    ]


def get_evaluation_material(conn: sqlite3.Connection, cid: str, eid: str) -> dict | None:
    return one(
        conn,
        "SELECT material_json FROM jira_test_evaluations WHERE id = ? AND conversation_id = ?",
        (eid, cid),
    )


def insert_evaluation(conn: sqlite3.Connection, eid: str, cid: str, snapshot: str) -> None:
    conn.execute(
        """
        INSERT INTO jira_test_evaluations
            (id, conversation_id, status, snapshot_json, created_at)
        VALUES (?, ?, 'awaiting', ?, ?)
        """,
        (eid, cid, snapshot, beijing_timestamp()),
    )


def list_awaiting_evaluations(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM jira_test_evaluations WHERE status = 'awaiting' ORDER BY rowid"
        )
    ]


def next_pending_evaluation(conn: sqlite3.Connection, now_ts: str) -> dict | None:
    return one(
        conn,
        """
        SELECT * FROM jira_test_evaluations
        WHERE status = 'running' OR (status = 'queued' AND retry_at <= ?)
        ORDER BY status DESC, rowid LIMIT 1
        """,
        (now_ts,),
    )


def insert_review_and_link(
    conn: sqlite3.Connection,
    *,
    review_id: str,
    conversation_id: str,
    decision: str,
    note: str,
    reviewer: str,
    created_at: str,
    evaluation_id: str,
    key: str,
) -> None:
    conn.execute(
        """
        INSERT INTO jira_test_reviews
            (id, conversation_id, decision, note, reviewer, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (review_id, conversation_id, decision, note, reviewer, created_at),
    )
    conn.execute(
        "INSERT INTO jira_test_review_links VALUES (?, ?, ?)",
        (review_id, evaluation_id, key),
    )
