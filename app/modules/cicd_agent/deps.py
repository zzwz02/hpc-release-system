"""CICD Agent FastAPI dependencies backed by registries and platform.public."""

from __future__ import annotations

from app.core.api.deps import make_db_dep
from app.core.db.registries import open_assistant_db
from app.modules.platform.public import (
    require_capability,
    require_login,
    require_roles,
    require_tab_access,
)

get_assistant_db = make_db_dep(open_assistant_db)

require_jenkins_access = require_tab_access(
    "jenkins-failures",
    message="无权访问 Jenkins 失败查询",
)
require_assistant_access = require_tab_access(
    "cicd-assistant",
    message="无权访问 CICD 助手",
)
require_failure_lifecycle = require_roles(
    "RM",
    message="只有 RM 可以管理 Jenkins 失败回收站",
)
require_known_fault_manager = require_jenkins_access
require_repro_manager = require_roles(
    "RM",
    message="只有 RM 可以配置复议诊断 Agent",
)
require_node_manager = require_roles(
    "RM",
    message="只有 RM 可以配置复议节点",
)
require_operations_manager = require_roles("RM", message="仅 RM 可以查看运行状态和通知记录")

__all__ = [
    "get_assistant_db",
    "require_assistant_access",
    "require_capability",
    "require_failure_lifecycle",
    "require_jenkins_access",
    "require_known_fault_manager",
    "require_login",
    "require_node_manager",
    "require_repro_manager",
    "require_roles",
    "require_tab_access",
]
