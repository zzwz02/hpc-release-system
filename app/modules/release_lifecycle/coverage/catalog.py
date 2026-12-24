"""A frozen denominator for each Shanghai calendar day and sealed release."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import closing
from datetime import timedelta

from app.core.db.registries import open_main_db
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_now, beijing_timestamp

# Project and initial ECC OFF selection. RM can change the selection per mode.
DEFAULTS = {
    "C500": ("maca", True),
    "X301": ("maca", False),
    "N300": ("maca", False),
    "X201": ("hpcc", True),
    "C588": ("maca", True),
    "C600": ("maca", True),
    "C600U": ("maca", True),
    "X302": ("maca", True),
    "X206": ("maca", True),
    "X201-A": ("hpcc", True),
    "X204": ("hpcc", True),
    "C600-PL": ("maca", True),
    "C100P": ("insicc", True),
    "X710E": ("luca", True),
}


def default_rules():
    return {
        k: dict(
            project=p,
            enabled=k in {"C500", "X301", "N300", "X201"},
            ecc_off=ecc,
            apps=["hpcg", "hpl", "pyfr", "vasp-openacc"] if k == "X201" else [],
        )
        for k, (p, ecc) in DEFAULTS.items()
    }


def policy(conn, mode):
    r = conn.execute(
        "SELECT * FROM coverage_policies WHERE mode=? ORDER BY revision DESC LIMIT 1", (mode,)
    ).fetchone()
    # Each revision is the complete list. Even an empty list is intentional.
    if r:
        return {**dict(r), "rules": json.loads(r["rules"])}
    return dict(mode=mode, revision=0, rules=default_rules(), updated_at="", updated_by="")


def save(conn, mode, revision, rules, actor):
    with transaction(conn, immediate=True):
        if policy(conn, mode)["revision"] != revision:
            raise ValueError("策略已更新，请刷新后重试")
        conn.execute(
            "INSERT INTO coverage_policies VALUES(?,?,?,?,?)",
            (mode, revision + 1, json.dumps(rules), beijing_timestamp(), actor),
        )
        updated = policy(conn, mode)
        if mode == "master":
            scope = "master:" + beijing_now().date().isoformat()
            current = stored(conn, scope)
            if current:
                current["policy"] = updated
                conn.execute(
                    "UPDATE coverage_catalogs SET payload=? WHERE scope=?",
                    (json.dumps(current, ensure_ascii=False), scope),
                )
    return updated


def compact(raw):
    """Keep only immutable planning fields, never shell commands or build args."""
    info = json.loads(raw or "{}")

    def fields(group, keys):
        return {
            k: {f: v[f] for f in keys.split() if f in v}
            for k, v in (info.get(group) or {}).items()
            if isinstance(v, dict)
        }

    return dict(
        app_name=info.get("app_name", ""),
        app_version=info.get("app_version", ""),
        include=bool(info.get("include")),
        app_build=fields("app_build", "enabled supported_chip os arch build_target"),
        app_test=fields(
            "app_test",
            "enabled supported_chip test_gres test_eccoff test_period img_target ignore_release",
        ),
    )


def read_apps(conn, release_id="", day=None):
    if release_id:
        join = """JOIN entries e ON e.app_id=a.id AND e.status='active' AND e.release_id=?
                  LEFT JOIN app_info_versions v ON v.id=e.locked_version_id AND v.app_id=a.id"""
        lock = "e.build_locked"
        args = (release_id,)
    else:
        join = """LEFT JOIN app_info_versions v ON v.id=(
            SELECT MAX(x.id) FROM app_info_versions x WHERE x.app_id=a.id AND x.fetched_at < ?)
            WHERE a.cicd_status <> 'stopped' AND a.created_at < ?"""
        lock = "0"
        cutoff = (day + timedelta(days=1)).isoformat()
        args = (cutoff, cutoff)
    apps = []
    for r in conn.execute(
        f"""SELECT a.id,a.official_name,a.git_url,a.git_branch,a.owners_json,
                           v.id as snapshot_id,v.commit_id,v.raw_json,{lock} AS locked
                           FROM apps a {join} ORDER BY a.official_name COLLATE NOCASE,a.id""",
        args,
    ):
        d = dict(r)
        d["owners"] = json.loads(d.pop("owners_json") or "[]")
        try:
            d["info"] = compact(d.pop("raw_json"))
        except (ValueError, TypeError, AttributeError):
            d["info"] = {}
        apps.append(d)
    return apps


def stored(conn, scope):
    row = conn.execute("SELECT * FROM coverage_catalogs WHERE scope=?", (scope,)).fetchone()
    return json.loads(row["payload"]) if row else None


def capture(conn, day, release_id="", sealed=False):
    key = "release:" + release_id if release_id else "master:" + day.isoformat()
    if (not release_id or sealed) and (old := stored(conn, key)):
        return old
    replay = not release_id and day != beijing_now().date()
    data = dict(
        apps=read_apps(conn, release_id, day),
        captured_at=beijing_timestamp(),
        policy=policy(conn, "release" if release_id else "master"),
        estimated=replay,
    )
    if replay or (release_id and not sealed):
        return data
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO coverage_catalogs VALUES(?,?,?)",
            (key, data["captured_at"], json.dumps(data, ensure_ascii=False)),
        )
    return stored(conn, key)


class CoverageSnapshots:
    """No Jenkins calls. Capture the roster even on days nobody visits the board."""

    task = None

    @staticmethod
    def tick():
        with closing(open_main_db()) as conn:
            today = beijing_now().date()

            def exists(scope):
                return conn.execute(
                    "SELECT 1 FROM coverage_catalogs WHERE scope=?", (scope,)
                ).fetchone()

            if not exists("master:" + today.isoformat()):
                capture(conn, today)
            for row in conn.execute("SELECT id FROM releases WHERE released_locked=1"):
                key = "release:" + row["id"]
                if not exists(key):
                    capture(conn, today, row["id"], True)

    async def run(self):
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except Exception:
                logging.getLogger(__name__).exception("Coverage roster capture failed")
            await asyncio.sleep(60)

    async def start(self):
        self.task = asyncio.create_task(self.run())

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def health(self):
        return {"ok": bool(self.task and not self.task.done())}
