"""One read model for the QA report page, including independent section errors."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core.api.errors import ApiError, AppError
from app.modules.release_lifecycle.apps import state_service
from app.modules.release_lifecycle.qa import results_service, verdict_service


def get_report(
    conn: sqlite3.Connection,
    *,
    user: dict[str, Any],
    release_id: str = "",
) -> dict[str, Any]:
    payload = state_service.get_state(conn, user=user, release_id_param=release_id)
    report: dict[str, Any] = {
        "failure_summary": None,
        "delivery_images": None,
        "errors": {},
    }
    release = payload["release"]
    if release:
        for section, read in (
            ("failure_summary", lambda: results_service.failure_summary(conn, release["id"])),
            (
                "delivery_images",
                lambda: verdict_service.delivery_images_view(
                    conn, release["id"], entries=release["entries"]
                ),
            ),
        ):
            try:
                report[section] = read()
            except (ApiError, AppError, ValueError, RuntimeError) as exc:
                report["errors"][section] = str(exc)
    return {**payload, "qa_report": report}
