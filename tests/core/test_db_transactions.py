"""SQLite transaction nesting, helper commit suppression, and backup tests."""

from __future__ import annotations

import pytest

from app.core.db.sqlite import backup_sqlite, transaction
from app.db_registries import connect, reset_init_state
from tests.conftest import seed_app, seed_cycle


def test_transaction_rolls_back_helper_commits(temp_db) -> None:
    conn = temp_db
    app_id = seed_app(conn)
    release_id = seed_cycle(conn)

    with pytest.raises(RuntimeError, match="boom"):
        with transaction(conn):
            conn.execute(
                "INSERT INTO audit(ts, user, role, app_id, release_id, event, message) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("2026-06-01 00:00:00", "rm", "RM", app_id, release_id, "rollback_probe", "probe"),
            )
            conn.commit()  # must be suppressed inside transaction()
            conn.execute(
                "UPDATE apps SET description = ? WHERE id = ?",
                ("should rollback", app_id),
            )
            raise RuntimeError("boom")

    app_row = conn.execute("SELECT description FROM apps WHERE id = ?", (app_id,)).fetchone()
    events = [
        r["event"]
        for r in conn.execute(
            "SELECT event FROM audit WHERE app_id = ? AND release_id = ?",
            (app_id, release_id),
        ).fetchall()
    ]
    assert app_row["description"] != "should rollback"
    assert "rollback_probe" not in events


def test_nested_transaction_savepoint_rolls_back_only_inner_on_caught_error(temp_db) -> None:
    conn = temp_db
    app_id = seed_app(conn)

    with transaction(conn):
        conn.execute("UPDATE apps SET description = ? WHERE id = ?", ("outer kept", app_id))
        with pytest.raises(ValueError, match="inner boom"):
            with transaction(conn):
                conn.execute(
                    "UPDATE apps SET description = ? WHERE id = ?",
                    ("inner reverted", app_id),
                )
                conn.commit()  # suppressed even inside savepoint
                raise ValueError("inner boom")

    row = conn.execute("SELECT description FROM apps WHERE id = ?", (app_id,)).fetchone()
    assert row["description"] == "outer kept"


def test_nested_transaction_rolls_back_both_when_outer_fails(temp_db) -> None:
    conn = temp_db
    app_id = seed_app(conn)

    with pytest.raises(RuntimeError, match="outer boom"):
        with transaction(conn):
            conn.execute("UPDATE apps SET description = ? WHERE id = ?", ("outer", app_id))
            with transaction(conn):
                conn.execute(
                    "UPDATE apps SET official_url = ? WHERE id = ?",
                    ("https://inner", app_id),
                )
            raise RuntimeError("outer boom")

    row = conn.execute(
        "SELECT description, official_url FROM apps WHERE id = ?",
        (app_id,),
    ).fetchone()
    assert row["description"] == ""
    assert row["official_url"] == ""


def test_backup_sqlite_produces_readable_wal_consistent_copy(tmp_dir) -> None:
    reset_init_state()
    src_path = tmp_dir / "source.db"
    backup_path = tmp_dir / "backup.sqlite"
    conn = connect(src_path)
    try:
        app_id = seed_app(conn)
        release_id = seed_cycle(conn)
        # Write another committed change while WAL is open before backing up.
        with transaction(conn):
            conn.execute("UPDATE apps SET description = ? WHERE id = ?", ("wal-committed", app_id))

        backup_sqlite(src_path, backup_path)
        assert backup_path.exists()

        copy = connect(backup_path)
        try:
            apps = copy.execute("SELECT id, description FROM apps").fetchall()
            releases = {r["id"] for r in copy.execute("SELECT id FROM releases").fetchall()}
            assert len(apps) == 1
            assert apps[0]["id"] == app_id
            assert apps[0]["description"] == "wal-committed"
            assert release_id in releases
        finally:
            copy.close()
    finally:
        conn.close()
        reset_init_state()
