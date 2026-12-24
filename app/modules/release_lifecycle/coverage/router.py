"""Role-checked workbench facade: users never submit their own application catalog."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, timedelta
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.core.api.errors import ApiError
from app.core.timeutil import beijing_now, beijing_timestamp
from app.integrations import cicd_agent_client
from app.modules.release_lifecycle.apps.catalog_service import is_owner
from app.modules.release_lifecycle.cicd.repo import release_gate_repo
from app.modules.release_lifecycle.cycles.repo import list_release_rows
from app.modules.release_lifecycle.deps import get_db, require_tab_access
from . import catalog
from .reconcile import reconcile

Mode = Literal["master", "release"]
router = APIRouter(prefix="/api/coverage", tags=["coverage"])
reader = require_tab_access("coverage")
manager = require_tab_access("platform-config")


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    ecc_off: StrictBool
    project: Literal["maca", "hpcc", "insicc", "luca"]
    apps: list[str] = Field(max_length=500)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    rules: dict[str, Rule]


@router.get("/policy")
def read_policy(
    mode: Mode, user: dict = Depends(reader), conn: sqlite3.Connection = Depends(get_db)
):
    return {**catalog.policy(conn, mode), "presets": catalog.default_rules()}


@router.post("/policy")
def update_policy(
    mode: Mode,
    body: Edit,
    user: dict = Depends(manager),
    conn: sqlite3.Connection = Depends(get_db),
):
    rules = {}
    for raw, rule in body.rules.items():
        name = raw.strip()
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", name):
            raise ApiError(
                422, "芯片型号需以英文字母或数字开头，最多 64 位，可包含点、下划线和短横线"
            )
        chip = name.upper()
        if chip in rules:
            raise ApiError(422, f"芯片型号 {chip} 重复")
        preset = catalog.DEFAULTS.get(chip)
        if preset and rule.project != preset[0]:
            raise ApiError(422, f"{chip} 的所属项目须为 {preset[0]}")
        if preset and not preset[1] and rule.ecc_off:
            raise ApiError(422, f"{chip} 仅支持 ECC ON")
        names = sorted({n.strip().lower() for n in rule.apps})
        if any(not n or len(n) > 128 for n in names):
            raise ApiError(422, "APP 名称不能为空或超过 128 个字符")
        rules[chip] = {**rule.model_dump(), "apps": names}
    try:
        saved = catalog.save(conn, mode, body.revision, rules, user["username"])
        return {**saved, "presets": catalog.default_rules()}
    except ValueError as exc:
        raise ApiError(409, str(exc)) from None


def releases(conn):
    versions = release_gate_repo.list_versions(conn)
    return [
        dict(
            id=r["id"],
            name=r["name"],
            sealed=bool(r["released_locked"]),
            sealed_at=r["released_locked_at"],
            versions=[
                dict(name=v["maca_version"], enabled=bool(v["enabled"]))
                for v in versions
                if v["release_id"] == r["id"]
            ],
        )
        for r in reversed(list_release_rows(conn))
    ]


@router.get("/board")
def board(
    response: Response,
    mode: Mode = "master",
    day: date | None = None,
    version: str = Query("", max_length=128),
    release_id: str = "",
    user: dict = Depends(reader),
    conn: sqlite3.Connection = Depends(get_db),
    scope: Literal["mine", "all"] | None = None,
):
    response.headers["Cache-Control"] = "no-store"
    scope = "mine" if user["role"] == "Owner" and scope != "all" else "all"
    today = beijing_now().date()
    day = day or today - timedelta(days=1)
    if day > today:
        raise ApiError(422, "不能查询未来日期")
    choices = releases(conn)
    release = None
    enabled = True
    if mode == "release":
        if not choices:
            raise ApiError(404, "尚无发布周期")
        if version and not release_id:
            release_id = next(
                (r["id"] for r in choices if any(v["name"] == version for v in r["versions"])), ""
            )
        if not release_id:
            release_id = next(
                (
                    r["id"]
                    for r in choices
                    if not r["sealed"] and any(v["enabled"] for v in r["versions"])
                ),
                choices[0]["id"],
            )
        release = next((r for r in choices if r["id"] == release_id), None)
        if not release:
            raise ApiError(404, "发布周期不存在")
        versions = release["versions"]
        if not version and versions:
            version = next((v["name"] for v in versions if v["enabled"]), versions[0]["name"])
        if version and not any(v["name"] == version for v in versions):
            raise ApiError(422, "MACA_VERSION 未关联该发布周期")
        enabled = any(v["enabled"] and v["name"] == version for v in versions)
    else:
        release_id = ""
    sealed = bool(release and release["sealed"])
    source = catalog.capture(conn, day, release_id, sealed)
    if mode == "master" and day == today:
        source["policy"] = catalog.policy(conn, mode)
    if mode == "release" and not version:
        data = {k: [] for k in ("builds", "events", "images", "mysql", "batches", "failures")}
    else:
        query = urlencode({"mode": mode, "day": day.isoformat(), "version": version})
        status, data = cicd_agent_client._request_agent_payload(
            "GET", "/api/v1/coverage/evidence", query=query, actor=user
        )
        if status != 200 or not isinstance(data, dict) or "builds" not in data:
            raise ApiError(502, "无法取得 CICD 构建和测试记录，请检查开发服务及网关配置")
    if sealed:
        cutoff = (release["sealed_at"] or source["captured_at"]).replace(" ", "T")
        for bucket in ("builds", "events", "images", "mysql", "batches", "failures"):
            stamp = {"failures": "created_at", "batches": "build_started_at"}.get(
                bucket, "started_at"
            )
            data[bucket] = [v for v in data[bucket] if v[stamp].replace(" ", "T") <= cutoff]
    ongoing = (mode == "release" and not sealed) or (mode == "master" and day == today)
    if mode == "master":
        # A workbench sync can occur days after Jenkins built that exact commit.
        # Prefer that immutable version over an older date-based approximation.
        apps = {a["id"]: a for a in source["apps"]}
        commits = {
            b.get("source_revision") for b in data["builds"] if b.get("source_kind") == "git"
        }
        for row in conn.execute(
            """SELECT app_id,commit_id,raw_json FROM app_info_versions
              WHERE commit_id IN (SELECT value FROM json_each(?))""",
            (json.dumps(list(commits)),),
        ):
            if row["app_id"] in apps and row["commit_id"]:
                try:
                    apps[row["app_id"]].setdefault("by_commit", {})[row["commit_id"].lower()] = (
                        catalog.compact(row["raw_json"])
                    )
                except (TypeError, ValueError, AttributeError):
                    continue
    try:
        report = reconcile(source, data, mode, version, ongoing, sealed)
    except ValueError as exc:
        raise ApiError(422, str(exc)) from None
    # Match evidence against the full roster first. Filtering earlier can make
    # a shared XML manifest look unique and attach a build to the wrong branch.
    total_apps = len(source["apps"])
    if scope == "mine":
        owned = {a["id"] for a in source["apps"] if is_owner(a, user["username"])}
        report["rows"] = [row for row in report["rows"] if row["app_id"] in owned]
        total_apps = len(owned)
    return dict(
        **report,
        scope=scope,
        snapshot_at=data.get("snapshot_at"),
        database_available=data.get("database_available", True),
        day=day,
        mode=mode,
        version=version,
        release_id=release_id,
        releases=choices,
        authorized=enabled,
        sealed=sealed,
        ongoing=ongoing,
        estimated=source["estimated"],
        total_apps=total_apps,
        captured_at=source["captured_at"],
        updated_at=beijing_timestamp(),
        rules=source["policy"]["rules"],
    )
