"""Platform FastAPI dependencies backed by app.core.api.deps and platform auth."""

from __future__ import annotations

from app.core.api.deps import (
    get_app_context,
    get_session_token,
    get_settings,
    make_db_dep,
    make_require_capability,
    make_require_login,
    make_require_roles,
    make_require_tab_access,
)
from app.core.db.registries import open_main_db
from app.modules.platform.auth import permissions
from app.modules.platform.auth import repo as auth_repo

get_db = make_db_dep(open_main_db)
require_login = make_require_login(auth_repo.get_session, get_db, get_session_token)
require_roles = make_require_roles(require_login)
require_tab_access = make_require_tab_access(permissions.roles_for_tab, require_roles)
require_capability = make_require_capability(permissions.roles_for_capability, require_roles)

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
