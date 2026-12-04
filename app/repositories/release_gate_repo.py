"""Exact release-build versions; retain deleted rows for audit and monotonic revisions."""


def list_versions(conn):
    return [dict(row) for row in conn.execute(
        "SELECT v.*, r.name AS release_name, r.released_locked FROM release_build_versions v "
        "JOIN releases r ON r.id=v.release_id WHERE v.deleted_at='' ORDER BY v.updated_at DESC, v.maca_version")]


def get_version(conn, version, *, include_deleted=False):
    row = conn.execute("SELECT * FROM release_build_versions WHERE maca_version=?" +
                       ("" if include_deleted else " AND deleted_at=''"), (version,)).fetchone()
    return dict(row) if row else None


def save_version(conn, version, release_id, enabled, note, revision, user, ts):
    conn.execute(
        "INSERT INTO release_build_versions (maca_version, release_id, enabled, note, revision, updated_at, updated_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(maca_version) DO UPDATE SET release_id=excluded.release_id, enabled=excluded.enabled, note=excluded.note, deleted_at='', "
        "revision=excluded.revision, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (version, release_id, int(enabled), note, revision, ts, user))


def delete_version(conn, version, user, ts):
    conn.execute("UPDATE release_build_versions SET enabled=0, deleted_at=?, revision=revision+1, "
                 "updated_at=?, updated_by=? WHERE maca_version=?", (ts, ts, user, version))
