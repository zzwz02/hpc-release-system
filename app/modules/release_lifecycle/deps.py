"""Shared FastAPI dependencies for the ``release_lifecycle`` subsystem."""

from __future__ import annotations

from app.core.api.deps import get_app_context, get_session_token, get_settings
from app.modules.platform.public import (
    get_db,
    require_capability,
    require_login,
    require_roles,
    require_tab_access,
)

__all__ = [
    "get_app_context",
    "get_db",
    "get_session_token",
    "get_settings",
    "require_capability",
    "require_login",
    "require_roles",
    "require_tab_access",
]
