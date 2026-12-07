"""Generic versioned SQLite schema migration engine (_schema_migrations)."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.core.db.sqlite import ManagedConnection
from app.core.timeutil import beijing_timestamp

_MIGRATIONS_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS _schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""


@dataclass(frozen=True)
class MigrationStep:
    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]
    checksum_source: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.checksum_source.encode("utf-8")).hexdigest()


def _validate_steps(steps: Sequence[MigrationStep]) -> list[MigrationStep]:
    ordered = sorted(steps, key=lambda step: step.version)
    if not ordered:
        return []
    seen_versions: set[int] = set()
    for step in ordered:
        if step.version < 1:
            raise ValueError(f"Migration version must be >= 1, got {step.version}")
        if step.version in seen_versions:
            raise ValueError(f"Duplicate migration version: {step.version}")
        seen_versions.add(step.version)
    if ordered[0].version != 1:
        raise ValueError(f"First migration step must be version 1, got {ordered[0].version}")
    return ordered


def _has_migrations_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = '_schema_migrations'"
    ).fetchone()
    return row is not None


def _read_applied(conn: sqlite3.Connection) -> dict[int, tuple[str, str]]:
    rows = conn.execute(
        "SELECT version, name, checksum FROM _schema_migrations ORDER BY version"
    ).fetchall()
    return {int(row[0]): (str(row[1]), str(row[2])) for row in rows}


def _verify_applied_checksums(
    db_name: str,
    applied: dict[int, tuple[str, str]],
    steps_by_version: dict[int, MigrationStep],
) -> None:
    for version, (applied_name, applied_checksum) in sorted(applied.items()):
        step = steps_by_version.get(version)
        if step is None:
            raise RuntimeError(
                f"[{db_name}] Database has unknown migration version {version} ({applied_name})"
            )
        if applied_checksum != step.checksum:
            raise RuntimeError(
                f"[{db_name}] Migration checksum mismatch for version {version} ({step.name}): "
                f"db={applied_checksum}, code={step.checksum}"
            )


def _record_step(conn: sqlite3.Connection, step: MigrationStep) -> None:
    conn.execute(
        "INSERT INTO _schema_migrations (version, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
        (step.version, step.name, step.checksum, beijing_timestamp()),
    )


def _verify_required_tables(
    conn: sqlite3.Connection,
    db_name: str,
    verify_tables: Sequence[str],
) -> None:
    if not verify_tables:
        return
    existing = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    missing = [tbl for tbl in verify_tables if tbl not in existing]
    if missing:
        raise RuntimeError(
            f"[{db_name}] Baseline verification failed; missing tables: {', '.join(missing)}"
        )


def _commit_if_needed(conn: sqlite3.Connection) -> None:
    if isinstance(conn, ManagedConnection):
        if not conn._transaction_depth and conn.in_transaction:
            conn.commit_now()
    elif conn.in_transaction:
        conn.commit()


def run_migrations(
    conn: sqlite3.Connection,
    db_name: str,
    steps: Sequence[MigrationStep],
    *,
    has_existing_tables: Callable[[sqlite3.Connection], bool],
    pre_baseline_hook: Callable[[sqlite3.Connection], None] | None = None,
    verify_tables: Sequence[str] = (),
) -> None:
    """Apply pending versioned migrations inside BEGIN IMMEDIATE.

    - Fast path: when ``_schema_migrations`` already exists, checksums match,
      and ``applied_versions >= head``, executes ZERO DDL or DML.
    - Case A (empty DB): runs ``version >= 1`` steps, verifies ``verify_tables``
      exist after baseline, and records each in ``_schema_migrations``.
    - Case B (existing un-versioned DB): runs optional ``pre_baseline_hook``,
      runs ``version == 1`` baseline step, verifies ``verify_tables`` exist,
      records ``version == 1``, and runs any ``version > 1`` steps.
    """
    ordered = _validate_steps(steps)
    if not ordered:
        return
    steps_by_version = {step.version: step for step in ordered}

    # Fast read-only check: avoid any DDL/DML when already at head.
    if _has_migrations_table(conn):
        applied = _read_applied(conn)
        _verify_applied_checksums(db_name, applied, steps_by_version)
        head = ordered[-1].version
        if applied and max(applied) >= head and all(s.version in applied for s in ordered):
            return

    outer_tx = isinstance(conn, ManagedConnection) and conn._transaction_depth > 0
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")

    try:
        if not _has_migrations_table(conn):
            conn.execute(_MIGRATIONS_TABLE_DDL)

        applied = _read_applied(conn)
        _verify_applied_checksums(db_name, applied, steps_by_version)
        existing_unversioned = (1 not in applied) and bool(has_existing_tables(conn))
        pending = [step for step in ordered if step.version not in applied]
        if not pending:
            if not outer_tx:
                _commit_if_needed(conn)
            return

        if existing_unversioned and 1 not in applied:
            if pre_baseline_hook is not None:
                pre_baseline_hook(conn)
                if not outer_tx and not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")

            baseline = steps_by_version[1]
            baseline.apply(conn)
            if not outer_tx and not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")

            _verify_required_tables(conn, db_name, verify_tables)
            _record_step(conn, baseline)
            pending = [step for step in pending if step.version > 1]

        for step in pending:
            if not outer_tx and not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            step.apply(conn)
            if not outer_tx and not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            if step.version == 1:
                _verify_required_tables(conn, db_name, verify_tables)
            _record_step(conn, step)
    except Exception:
        if not outer_tx and conn.in_transaction:
            conn.rollback()
        raise
    else:
        if not outer_tx:
            _commit_if_needed(conn)
