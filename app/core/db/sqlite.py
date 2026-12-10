"""SQLite connection wrapper, transaction context manager, and data helpers."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class ManagedConnection(sqlite3.Connection):
    """SQLite connection that can defer helper-level commits in transaction()."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._transaction_depth = 0
        self._after_commit: list[Any] = []

    def commit(self) -> None:
        if self._transaction_depth:
            return
        super().commit()

    def commit_now(self) -> None:
        super().commit()


@contextmanager
def transaction(conn: sqlite3.Connection, *, immediate: bool = False) -> Iterator[None]:
    """Commit once on success and rollback all pending writes on failure.

    Connections returned by SqliteDbRegistry.open() suppress nested helper
    commit() calls inside this context, so helpers that still call commit()
    cannot split the transaction.

    SAVEPOINT nesting: if a transaction() is already active on a
    ManagedConnection, opens a SAVEPOINT instead of a plain BEGIN so that
    the inner block is atomic relative to the outer one.
    ``immediate=True`` reserves the write lock before validating mutable state.
    """
    if not isinstance(conn, ManagedConnection):
        if immediate and not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()
        return

    if conn._transaction_depth:
        savepoint = f"app_tx_{conn._transaction_depth}_{uuid.uuid4().hex}"
        conn.execute(f"SAVEPOINT {savepoint}")
        conn._transaction_depth += 1
        try:
            yield
        except Exception:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        else:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        finally:
            conn._transaction_depth -= 1
        return

    conn._transaction_depth = 1
    try:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        yield
    except Exception:
        conn.rollback()
        conn._after_commit.clear()
        raise
    else:
        conn.commit_now()
    finally:
        conn._transaction_depth = 0
    callbacks, conn._after_commit = conn._after_commit, []
    for callback in callbacks:
        callback()


def run_after_commit(conn: sqlite3.Connection, callback: Any) -> None:
    """Run *callback* once the enclosing transaction() commits (now if none)."""
    if isinstance(conn, ManagedConnection) and conn._transaction_depth:
        conn._after_commit.append(callback)
    else:
        callback()


def backup_sqlite(src_path: str | Path, dest_path: str | Path) -> None:
    """Write a consistent backup of the SQLite db at *src_path* to *dest_path*."""
    source = sqlite3.connect(src_path)
    try:
        dest = sqlite3.connect(dest_path)
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()


def ensure_column(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    ddl: str,
) -> None:
    """Add *column* to *table* if not already present."""
    columns = {
        row["name"] if isinstance(row, sqlite3.Row) else row[1]
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a sqlite3.Row to a plain dict."""
    return dict(row)


def loads_json(value: str | None, default: Any) -> Any:
    """Deserialize a JSON column; return *default* if value is empty/None."""
    if not value:
        return default
    return json.loads(value)


def dumps_json(value: Any) -> str:
    """Serialize a value to a compact, sorted JSON string."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def new_id(prefix: str) -> str:
    """Generate a short random ID like ``apps_abc123``."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"
