"""SQLite persistence for per-job material archives (materials/sources.db)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.core.timeutil import beijing_timestamp


def material_category(item: dict) -> str:
    if item["kind"] in (
        "description",
        "comment",
        "custom_field",
        "owner_message",
        "agent_message",
        "case_overview",
    ):
        return "issue"
    if (
        item["kind"] in ("agent_comment", "agent_result", "agent_analysis_path")
        or Path(item.get("name", "")).name.lower() == "report.md"
    ):
        return "analysis"
    return "files"


@contextlib.contextmanager
def connect_archive(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    if write:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(path) if write else "file:" + str(path) + "?mode=ro",
        uri=not write,
        timeout=10,
    )
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        if write:
            conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize_archive(path: Path, issues: list[dict]) -> None:
    with connect_archive(path, write=True) as conn:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS cases (
                key TEXT PRIMARY KEY,
                issue TEXT NOT NULL,
                local_status TEXT NOT NULL DEFAULT 'pending',
                jira_status TEXT NOT NULL DEFAULT 'pending',
                acquisition TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '',
                captured_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS entries (
                id TEXT PRIMARY KEY,
                issue_key TEXT NOT NULL,
                category TEXT NOT NULL,
                kind TEXT NOT NULL,
                search TEXT NOT NULL,
                metadata TEXT NOT NULL,
                text TEXT,
                origin TEXT,
                evidence INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS entry_case ON entries(issue_key, category);
            CREATE TABLE IF NOT EXISTS cache (
                id TEXT PRIMARY KEY,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS cache_parent
                ON cache(json_extract(data, '$.origin.parent'));
            CREATE TABLE IF NOT EXISTS reads (
                id TEXT PRIMARY KEY,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge (
                id TEXT PRIMARY KEY,
                data TEXT NOT NULL
            );
            """
        )
        conn.executemany(
            "INSERT OR IGNORE INTO cases(key, issue) VALUES (?, ?)",
            [(issue["key"], json.dumps(issue, ensure_ascii=False)) for issue in issues],
        )
    path.chmod(0o600)


def put_entry(conn: sqlite3.Connection, item: dict, *, evidence: bool = False) -> None:
    metadata = {k: v for k, v in item.items() if k not in ("text", "origin")}
    search = " ".join(
        str(item.get(k, "")) for k in ("id", "name", "author", "issue_key", "kind")
    ).casefold()
    conn.execute(
        "INSERT OR IGNORE INTO entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item["id"],
            item.get("issue_key", ""),
            material_category(item),
            item["kind"],
            search,
            json.dumps(metadata, ensure_ascii=False),
            item.get("text"),
            json.dumps(item["origin"]) if "origin" in item else None,
            int(evidence),
        ),
    )


def put_case_data(
    path: Path, key: str, source: dict, *, local: bool = False, error: str = ""
) -> None:
    prefix = key + ":"
    with connect_archive(path, write=True) as conn:
        for original in source.get("sources", []) + source.get("_materials", []):
            item = {**original, "id": prefix + original["id"], "issue_key": key}
            put_entry(conn, item)
        now = beijing_timestamp()
        if local:
            conn.execute(
                """
                UPDATE cases
                SET local_status = ?,
                    error = CASE WHEN ? != '' THEN ? ELSE error END,
                    captured_at = ?
                WHERE key = ?
                """,
                ("failed" if error else "ready", error, error, now, key),
            )
        else:
            issue = source.get("issue") or {"key": key}
            acquisition = source.get("acquisition") or {"status": "missing"}
            conn.execute(
                """
                UPDATE cases
                SET issue = ?,
                    jira_status = ?,
                    acquisition = ?,
                    error = CASE WHEN ? != '' THEN ? ELSE error END,
                    captured_at = ?
                WHERE key = ?
                """,
                (
                    json.dumps(issue, ensure_ascii=False),
                    "failed" if error else "ready",
                    json.dumps(acquisition),
                    error,
                    error,
                    now,
                    key,
                ),
            )


def populate_legacy_archive(
    target_path: Path,
    cases: list[dict],
    membership: dict[str, str],
    source: dict,
    index: dict,
) -> None:
    initialize_archive(target_path, [case["issue"] for case in cases])
    with connect_archive(target_path, write=True) as conn:
        for item in source.get("sources", []):
            put_entry(
                conn,
                {
                    **item,
                    "issue_key": item.get("issue_key")
                    or membership.get(item["id"], cases[0]["issue"]["key"]),
                },
                evidence=True,
            )
        for item in index.get("items", {}).values():
            enriched = {
                **item,
                "issue_key": item.get("issue_key") or cases[0]["issue"]["key"],
            }
            put_entry(conn, enriched)
            conn.execute(
                "INSERT INTO cache VALUES (?, ?)",
                (enriched["id"], json.dumps(enriched, ensure_ascii=False)),
            )
        reads = index.get("reads") or {
            f"legacy:{i}": r for i, r in enumerate(source.get("material_reads", []))
        }
        conn.executemany(
            "INSERT INTO reads VALUES (?, ?)",
            [(key, json.dumps(value, ensure_ascii=False)) for key, value in reads.items()],
        )
        for case in cases:
            key = case["issue"]["key"]
            gaps = case.get("collection_gaps", []) + [
                gap
                for gap in source.get("collection_gaps", [])
                if (
                    gap.get("issue_key")
                    or membership.get(gap.get("source"))
                    or cases[0]["issue"]["key"]
                )
                == key
            ]
            errors = [case.get("error", "")] + [
                gap.get("reason", "")
                for gap in gaps
                if gap.get("category", "blocking") not in ("skipped", "indexed")
            ]
            error = "\n".join(dict.fromkeys(text for text in errors if text))
            conn.execute(
                """
                UPDATE cases
                SET local_status = 'ready',
                    jira_status = ?,
                    acquisition = ?,
                    error = ?,
                    captured_at = ?
                WHERE key = ?
                """,
                (
                    "failed" if error else "ready",
                    json.dumps(case.get("acquisition", {})),
                    error,
                    case.get("captured_at") or source.get("captured_at", ""),
                    key,
                ),
            )


def cases_from_conn(conn: sqlite3.Connection) -> list[dict]:
    return [
        {
            "issue": json.loads(row["issue"]),
            "local_status": row["local_status"],
            "jira_status": row["jira_status"],
            "acquisition": json.loads(row["acquisition"]),
            "error": row["error"],
            "captured_at": row["captured_at"],
            "source_ids": [],
            "collection_gaps": [],
        }
        for row in conn.execute("SELECT * FROM cases ORDER BY rowid")
    ]


def list_cases(path: Path) -> list[dict]:
    with connect_archive(path) as conn:
        return cases_from_conn(conn)


def get_entry(path: Path, sid: str, *, body: bool = False) -> dict | None:
    with connect_archive(path) as conn:
        cols = "metadata, origin" + (", text" if body else "")
        row = conn.execute(f"SELECT {cols} FROM entries WHERE id = ?", (sid,)).fetchone()
    if not row:
        return None
    item: dict[str, Any] = json.loads(row["metadata"])
    if row["origin"]:
        item["origin"] = json.loads(row["origin"])
    if body and row["text"] is not None:
        item["text"] = row["text"]
    return item


def query_listing(
    path: Path,
    *,
    issue: str = "",
    kind: str = "",
    query: str = "",
    offset: int = 0,
    limit: int = 20,
    include_cases: bool = False,
) -> dict:
    clauses = ["json_extract(metadata, '$.material_id') IS NULL"]
    params: list = []
    if issue:
        clauses.append("issue_key = ?")
        params.append(issue)
    if kind:
        clauses.append("category = ?")
        params.append(kind)
    for word in query.casefold().split():
        clauses.append("instr(search, ?) > 0")
        params.append(word)
    where = " AND ".join(clauses)
    with connect_archive(path) as conn:
        conn.execute("BEGIN")
        total = conn.execute("SELECT COUNT(*) FROM entries WHERE " + where, params).fetchone()[0]
        rows = conn.execute(
            f"SELECT metadata FROM entries WHERE {where} ORDER BY rowid LIMIT ? OFFSET ?",
            [*params, min(limit, 100), offset],
        ).fetchall()
        result: dict = {
            "items": [json.loads(row[0]) for row in rows],
            "total": total,
            "next_offset": offset + len(rows) if offset + len(rows) < total else None,
        }
        if include_cases:
            result["cases"] = [
                {"id": "case:" + case["issue"]["key"], **case} for case in cases_from_conn(conn)
            ]
    return result


def overview_data(path: Path, key: str) -> tuple[list[dict], dict]:
    with connect_archive(path) as conn:
        rows = conn.execute(
            """
            SELECT metadata, substr(text, 1, 400) AS text
            FROM entries
            WHERE issue_key = ?
              AND kind IN ('agent_result', 'owner_message')
              AND json_extract(metadata, '$.material_id') IS NULL
            ORDER BY rowid
            """,
            (key,),
        ).fetchall()
        messages = [
            json.loads(row["metadata"]) | {"preview": (row["text"] or "")[:400]} for row in rows
        ]
        counts = {
            row[0]: row[1]
            for row in conn.execute(
                """
                SELECT kind, COUNT(*)
                FROM entries
                WHERE issue_key = ? AND json_extract(metadata, '$.material_id') IS NULL
                GROUP BY kind
                """,
                (key,),
            )
        }
    return messages, counts


def insert_evidence(path: Path, item: dict) -> None:
    with connect_archive(path, write=True) as conn:
        put_entry(conn, item, evidence=True)


def put_entries(path: Path, items: list[dict], *, evidence: bool = False) -> None:
    with connect_archive(path, write=True) as conn:
        for item in items:
            put_entry(conn, item, evidence=evidence)


def record_read(path: Path, call_id: str, entry: dict) -> None:
    with connect_archive(path, write=True) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO reads VALUES (?, ?)",
            (call_id, json.dumps(entry, ensure_ascii=False)),
        )


def read_validation_rows(path: Path) -> tuple[list[dict], list[dict]]:
    with connect_archive(path) as conn:
        sources = [
            json.loads(row[0])
            for row in conn.execute("SELECT metadata FROM entries WHERE evidence = 1")
        ]
        reads = [
            json.loads(row[0]) for row in conn.execute("SELECT data FROM reads ORDER BY rowid")
        ]
    return sources, reads


def set_knowledge_snapshot(path: Path, knowledge: dict) -> None:
    with connect_archive(path, write=True) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO knowledge VALUES (?, ?)",
            ("snapshot", json.dumps(knowledge, ensure_ascii=False)),
        )
        for kind in ("repository", "analysis"):
            for item_path, text in knowledge.get(kind, {}).get("files", {}).items():
                put_entry(
                    conn,
                    {
                        "id": f"skill:{kind}:{item_path}",
                        "kind": "skill",
                        "name": item_path,
                        "text": text,
                        "independent": False,
                        "version": knowledge[kind].get("commit", ""),
                    },
                )
            for item_path, digest in knowledge.get(kind, {}).get("binary_files", {}).items():
                put_entry(
                    conn,
                    {
                        "id": f"skill:{kind}:{item_path}",
                        "kind": "skill",
                        "name": item_path,
                        "sha256": digest,
                        "independent": False,
                        "origin": {
                            "skill_pack": knowledge[kind]["pack_id"],
                            "member": item_path,
                        },
                    },
                )


def get_knowledge_snapshot(path: Path) -> dict:
    with connect_archive(path) as conn:
        row = conn.execute("SELECT data FROM knowledge WHERE id = 'snapshot'").fetchone()
    return json.loads(row[0]) if row else {}


def cancel_pending_cases(path: Path) -> None:
    with connect_archive(path, write=True) as conn:
        conn.execute(
            """
            UPDATE cases
            SET local_status = CASE
                    WHEN local_status = 'pending' THEN 'cancelled' ELSE local_status END,
                jira_status = CASE
                    WHEN jira_status = 'pending' THEN 'cancelled' ELSE jira_status END
            """
        )


def get_references(path: Path, ids: list[str], *, bodies: bool = False) -> list[dict]:
    if not ids:
        return []
    with connect_archive(path) as conn:
        cols = "metadata" + (", text" if bodies else "")
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT {cols} FROM entries WHERE id IN ({placeholders})", ids
        ).fetchall()
    items = {
        json.loads(row["metadata"])["id"]: json.loads(row["metadata"])
        | ({"text": row["text"]} if bodies and row["text"] is not None else {})
        for row in rows
    }
    return [items[sid] for sid in ids if sid in items]


def get_cached(path: Path, sid: str) -> dict | None:
    with connect_archive(path) as conn:
        row = conn.execute("SELECT data FROM cache WHERE id = ?", (sid,)).fetchone()
    return json.loads(row[0]) if row else None


def upsert_cache_items(path: Path, items: dict) -> None:
    with connect_archive(path, write=True) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO cache VALUES (?, ?)",
            [(sid, json.dumps(item, ensure_ascii=False)) for sid, item in items.items()],
        )


def query_cache_listing(
    path: Path, parent: str, query: str, offset: int, limit: int, *, public_fn: Any
) -> dict:
    clauses = ["json_extract(data, '$.origin.parent') = ?"]
    params: list = [parent]
    for word in query.casefold().split():
        clauses.append(
            "instr(lower(json_extract(data, '$.name') || ' ' "
            "|| coalesce(json_extract(data, '$.issue_key'), '')), ?) > 0"
        )
        params.append(word)
    where = " AND ".join(clauses)
    with connect_archive(path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM cache WHERE " + where, params).fetchone()[0]
        rows = conn.execute(
            f"SELECT data FROM cache WHERE {where} ORDER BY rowid LIMIT ? OFFSET ?",
            [*params, min(limit, 100), offset],
        ).fetchall()
    return {
        "items": [public_fn(json.loads(row[0])) for row in rows],
        "total": total,
        "next_offset": offset + len(rows) if offset + len(rows) < total else None,
    }


def inherit_archive_rows(
    target_path: Path, original_path: Path, *, prefix: str = ""
) -> dict[str, str]:
    aliases: dict[str, str] = {}

    def remap(item: dict) -> dict:
        item["id"] = prefix + item["id"]
        for field in ("material_id", "evidence_id", "source_id"):
            if item.get(field):
                item[field] = prefix + item[field]
        if item.get("origin", {}).get("parent"):
            item["origin"]["parent"] = prefix + item["origin"]["parent"]
        if item.get("origin", {}).get("parts"):
            item["origin"]["parts"] = [prefix + sid for sid in item["origin"]["parts"]]
        if isinstance(item.get("members"), list):
            item["members"] = [prefix + sid for sid in item["members"]]
        return item

    with connect_archive(target_path, write=True) as conn, connect_archive(original_path) as source:
        for row in source.execute("SELECT * FROM entries WHERE kind != 'skill' ORDER BY rowid"):
            item: dict[str, Any] = json.loads(row["metadata"])
            if row["text"] is not None:
                item["text"] = row["text"]
            if row["origin"]:
                item["origin"] = json.loads(row["origin"])
            item = remap(item)
            evidence = bool(row["evidence"])
            if (
                evidence
                and "text" in item
                and not item.get("material_id")
                and not item.get("origin")
            ):
                matches = conn.execute(
                    """
                    SELECT id, metadata FROM entries
                    WHERE issue_key = ? AND kind = ? AND text = ? AND evidence = 1
                    """,
                    (item.get("issue_key", ""), item["kind"], item["text"]),
                ).fetchall()
                match = next(
                    (
                        r
                        for r in matches
                        if bool(json.loads(r["metadata"]).get("independent"))
                        == bool(item.get("independent"))
                    ),
                    None,
                )
                if match and match["id"] != item["id"]:
                    aliases[item["id"]] = match["id"]
                    saved = json.loads(match["metadata"])
                    copies = saved.setdefault("copies", [])
                    if item["id"] not in {c["id"] for c in copies}:
                        copies.append(
                            {k: v for k, v in item.items() if k not in ("text", "copies")}
                        )
                    conn.execute(
                        "UPDATE entries SET metadata = ? WHERE id = ?",
                        (json.dumps(saved, ensure_ascii=False), match["id"]),
                    )
                    evidence = False
            put_entry(conn, item, evidence=evidence)
        for row in source.execute("SELECT data FROM cache"):
            item = remap(json.loads(row[0]))
            conn.execute(
                "INSERT OR IGNORE INTO cache VALUES (?, ?)",
                (item["id"], json.dumps(item, ensure_ascii=False)),
            )
        for row in source.execute("SELECT id, data FROM reads"):
            item = json.loads(row["data"])
            for field in ("source_id", "evidence_id"):
                if item.get(field):
                    item[field] = prefix + item[field]
            conn.execute(
                "INSERT OR IGNORE INTO reads VALUES (?, ?)",
                (prefix + row["id"], json.dumps(item, ensure_ascii=False)),
            )
        for case in cases_from_conn(source):
            failed = (
                bool(case["error"])
                or case["jira_status"] in ("pending", "deferred", "failed", "cancelled")
                or case["local_status"] in ("pending", "deferred", "failed", "cancelled")
            )
            previous = conn.execute(
                "SELECT acquisition, error FROM cases WHERE key = ?",
                (case["issue"]["key"],),
            ).fetchone()
            acquisition = dict(case["acquisition"])
            if previous and json.loads(previous["acquisition"]).get("status") in (
                "partial",
                "missing",
            ):
                acquisition["status"] = "partial"
            prev_err = previous["error"] if previous else ""
            error = "\n".join(dict.fromkeys(text for text in (prev_err, case["error"]) if text))
            conn.execute(
                """
                UPDATE cases
                SET issue = ?,
                    local_status = 'ready',
                    jira_status = CASE
                        WHEN jira_status = 'failed' OR ? THEN 'failed' ELSE 'ready' END,
                    acquisition = ?,
                    error = ?,
                    captured_at = ?
                WHERE key = ?
                """,
                (
                    json.dumps(case["issue"], ensure_ascii=False),
                    failed,
                    json.dumps(acquisition),
                    error,
                    case["captured_at"],
                    case["issue"]["key"],
                ),
            )
    return aliases
