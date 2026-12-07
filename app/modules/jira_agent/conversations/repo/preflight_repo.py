"""Conversation-scoped alias to shared preflight repository helpers."""

from __future__ import annotations

from app.modules.jira_agent.shared.preflight_repo import (  # noqa: F401
    consume_preflight,
    get_preflight,
    get_preflight_by_request,
    get_test_version_case_id,
    insert_consumed_auto_preflight,
    insert_key_claim,
    insert_preflight,
    issue_locked,
    key_claim_exists,
    list_latest_test_cases,
)
