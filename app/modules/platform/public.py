"""Public facade for the ``platform`` subsystem (SPEC.md §2.2).

Other subsystems (``release_lifecycle``, ``cicd_agent``, ``jira_agent``,
``ai_tools``) MUST import ONLY from this module (or ``app.modules.platform``).
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter

from app.modules.platform.admin.audit_repo import (
    app_audit_log,
    log_audit,
    qa_audit_logs_by_app,
    release_audit_log,
)
from app.modules.platform.admin.router import router as admin_router
from app.modules.platform.auth.permissions import (
    ALL_ROLES,
    CAPABILITY_PERMISSIONS,
    LDAP_GROUP_GRANTS,
    ROLES,
    capabilities_for_role,
    has_capability,
    ldap_group_matches,
    ldap_role_from_groups,
    roles_for_capability,
    roles_for_tab,
)
from app.modules.platform.auth.repo import display_name_map, display_names_for, get_user
from app.modules.platform.auth.router import router as auth_router
from app.modules.platform.auth.service import (
    ensure_admin_user,
    ensure_default_users,
    jira_username_for_user,
    verify_local_or_ldap_credentials,
)
from app.modules.platform.auth.token_service import authenticate as authenticate_api_token
from app.modules.platform.auth.tokens_router import router as tokens_router
from app.modules.platform.deps import (
    get_app_context,
    get_db,
    get_session_token,
    get_settings,
    require_capability,
    require_login,
    require_roles,
    require_tab_access,
)
from app.modules.platform.llm.router import router as llm_router
from app.modules.platform.llm.service import load_runtime_config as load_llm_runtime_config
from app.modules.platform.notifications.poller import (
    POLLED_KINDS,
    REPLACER_NOTIFICATION_KIND,
    NotificationPoller,
)
from app.modules.platform.notifications.router import router as notifications_router
from app.modules.platform.notifications.service import (
    enabled_channel,
)
from app.modules.platform.notifications.service import (
    notify as send_notification,
)
from app.modules.platform.wiki.router import router as wiki_router


def notify_kind_enabled(conn: sqlite3.Connection, kind: str) -> bool:
    """Return True if *kind* has an enabled DingTalk robot configured."""
    return enabled_channel(conn, kind) is not None


def get_routers() -> tuple[APIRouter, ...]:
    """Return all FastAPI routers owned by the ``platform`` subsystem."""
    return (
        auth_router,
        tokens_router,
        notifications_router,
        llm_router,
        wiki_router,
        admin_router,
    )


__all__ = [
    "ALL_ROLES",
    "CAPABILITY_PERMISSIONS",
    "LDAP_GROUP_GRANTS",
    "NotificationPoller",
    "POLLED_KINDS",
    "REPLACER_NOTIFICATION_KIND",
    "ROLES",
    "app_audit_log",
    "authenticate_api_token",
    "capabilities_for_role",
    "display_name_map",
    "display_names_for",
    "ensure_admin_user",
    "ensure_default_users",
    "get_app_context",
    "get_db",
    "get_routers",
    "get_session_token",
    "get_settings",
    "get_user",
    "has_capability",
    "jira_username_for_user",
    "ldap_group_matches",
    "ldap_role_from_groups",
    "load_llm_runtime_config",
    "log_audit",
    "notify_kind_enabled",
    "qa_audit_logs_by_app",
    "release_audit_log",
    "require_capability",
    "require_login",
    "require_roles",
    "require_tab_access",
    "roles_for_capability",
    "roles_for_tab",
    "send_notification",
    "verify_local_or_ldap_credentials",
]
