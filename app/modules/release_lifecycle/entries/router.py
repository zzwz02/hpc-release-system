"""Signup entries and QA scope requests."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.modules.release_lifecycle.deps import get_db, require_login
from app.modules.release_lifecycle.entries import service as entries_service

router = APIRouter(tags=["entries"])


@router.post("/api/entries/signup-batch")
def post_signup_batch(
    body: dict,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {
        "entries": entries_service.signup_batch(
            conn,
            body["release_id"],
            body.get("app_ids"),
            user=user["username"],
            role=user["role"],
        )
    }


@router.post("/api/entries/signup")
def post_signup(
    body: dict,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    entry = entries_service.signup(
        conn,
        body["release_id"],
        body["app_id"],
        base_image_id=body.get("base_image_id"),
        target_version=body.get("target_version", ""),
        planned_features=body.get("planned_features", ""),
        excluded_tests=body.get("excluded_tests") or [],
        user=user["username"],
        role=user["role"],
    )
    return {"entry": entry}


@router.post("/api/entries/update")
def post_entry_update(
    body: dict,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    entry = entries_service.update_entry(
        conn,
        int(body["entry_id"]),
        body.get("changes") or {},
        user=user["username"],
        role=user["role"],
    )
    return {"entry": entry}


@router.post("/api/entries/withdraw")
def post_entry_withdraw(
    body: dict,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    return {
        "entry": entries_service.withdraw(
            conn, int(body["entry_id"]), user=user["username"], role=user["role"]
        )
    }


@router.post("/api/entries/scope-requests/decide")
def post_scope_decide(
    body: dict,
    user: dict = Depends(require_login),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    request = entries_service.decide_scope_request(
        conn,
        int(body["request_id"]),
        approve=bool(body.get("approve")),
        note=body.get("note", ""),
        user=user["username"],
        role=user["role"],
    )
    return {"request": request}
