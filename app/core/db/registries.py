"""Generic SQLite database registry with once-per-process migration tracking."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from app.core.config import PROJECT_ROOT
from app.core.config import settings as default_settings
from app.core.db.migrations import MigrationStep, run_migrations
from app.core.db.sqlite import ManagedConnection

_DB_CONNECTORS: dict[str, Callable[[Any], sqlite3.Connection]] = {}
_DB_REGISTRIES: dict[str, SqliteDbRegistry] = {}


def register_db_connector(
    name: str,
    connector: Callable[[Any], sqlite3.Connection],
) -> None:
    """Register a process-level connector callback for *name*.

    Supported names include ``main``, ``jira_agent``, and ``assistant``.
    """
    _DB_CONNECTORS[name] = connector


def register_db_registry(name: str, registry: SqliteDbRegistry) -> None:
    """Register a process-level ``SqliteDbRegistry`` and its connector for *name*."""
    _DB_REGISTRIES[name] = registry
    _DB_CONNECTORS[name] = lambda target: registry.open(target, project_root=PROJECT_ROOT)


def reset_db_init_state(name: str | None = None) -> None:
    """Reset initialized-path tracking for *name* (or all registered DBs)."""
    if name is None:
        for registry in _DB_REGISTRIES.values():
            registry.reset()
        return
    reg = _DB_REGISTRIES.get(name)
    if reg is not None:
        reg.reset()


def open_main_db(path_or_url: str | Path | None = None) -> sqlite3.Connection:
    """Open the main ``release_system.db`` using the registered connector."""
    connector = _DB_CONNECTORS.get("main")
    if connector is None:
        raise RuntimeError("Main database connector is not registered")
    target = default_settings.db_path if path_or_url is None else path_or_url
    return connector(target)


def open_jira_agent_db(path_or_url: str | Path | None = None) -> sqlite3.Connection:
    """Open ``jira_agent_tasks.db`` using the registered connector."""
    connector = _DB_CONNECTORS.get("jira_agent")
    if connector is None:
        raise RuntimeError("JIRA agent database connector is not registered")
    target = default_settings.jira_agent_database_url if path_or_url is None else path_or_url
    return connector(target)


def open_assistant_db(path_or_url: str | Path | None = None) -> sqlite3.Connection:
    """Open ``assistant_conversations.db`` using the registered connector."""
    connector = _DB_CONNECTORS.get("assistant")
    if connector is None:
        raise RuntimeError("Assistant database connector is not registered")
    target = default_settings.assistant_database_url if path_or_url is None else path_or_url
    return connector(target)


def resolve_sqlite_target(
    path_or_url: str | Path,
    *,
    project_root: Path = PROJECT_ROOT,
) -> str | Path:
    """Resolve a filesystem path or ``sqlite:///...`` URL to a sqlite3 target."""
    if isinstance(path_or_url, Path):
        return path_or_url
    raw = str(path_or_url)
    if raw == "sqlite:///:memory:" or raw == ":memory:":
        return ":memory:"
    if raw.startswith("sqlite:///"):
        rel_or_abs = raw[len("sqlite:///") :]
        path = Path(rel_or_abs)
        return path if path.is_absolute() else project_root / path
    if "://" in raw:
        raise RuntimeError(f"Unsupported database URL scheme: {raw!r}; expected sqlite:///")
    return Path(raw) if raw != ":memory:" else raw


def default_has_existing_tables(conn: sqlite3.Connection) -> bool:
    """Return True if any non-system, non-migration table exists in the DB."""
    row = conn.execute(
        """
        SELECT 1 FROM sqlite_master
        WHERE type = 'table'
          AND name NOT LIKE 'sqlite_%'
          AND name != '_schema_migrations'
        LIMIT 1
        """
    ).fetchone()
    return row is not None


class SqliteDbRegistry:
    """Thread-safe SQLite opener that runs versioned migrations once per path."""

    def __init__(
        self,
        db_name: str,
        steps: Sequence[MigrationStep],
        *,
        has_existing_tables: Callable[[sqlite3.Connection], bool] = default_has_existing_tables,
        pre_baseline_hook: Callable[[sqlite3.Connection], None] | None = None,
        verify_tables: Sequence[str] = (),
    ) -> None:
        self.db_name = db_name
        self.steps = tuple(steps)
        self.has_existing_tables = has_existing_tables
        self.pre_baseline_hook = pre_baseline_hook
        self.verify_tables = tuple(verify_tables)
        self._init_lock = threading.Lock()
        self._initialized_dbs: set[str] = set()

    def open(
        self,
        path_or_url: str | Path,
        *,
        project_root: Path = PROJECT_ROOT,
    ) -> sqlite3.Connection:
        db_path = resolve_sqlite_target(path_or_url, project_root=project_root)
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(
            db_path,
            timeout=10.0,
            factory=ManagedConnection,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")

        key = (
            str(Path(db_path).resolve())
            if db_path != ":memory:" and not str(db_path).startswith(":")
            else str(db_path)
        )
        with self._init_lock:
            if key == ":memory:" or key not in self._initialized_dbs:
                try:
                    conn.execute("PRAGMA journal_mode = WAL")
                except sqlite3.OperationalError:
                    pass
                run_migrations(
                    conn,
                    self.db_name,
                    self.steps,
                    has_existing_tables=self.has_existing_tables,
                    pre_baseline_hook=self.pre_baseline_hook,
                    verify_tables=self.verify_tables,
                )
                if key != ":memory:":
                    self._initialized_dbs.add(key)
        return conn

    def reset(self) -> None:
        """Reset initialized-path tracking (for isolated test runs)."""
        with self._init_lock:
            self._initialized_dbs.clear()
