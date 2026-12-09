"""CICD SPD dispatch JIRA issue title, description, and creation rules."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from typing import Any

from app.core.config import settings
from app.integrations import jira
from app.modules.release_lifecycle.cicd.domain import cicd_config

logger = logging.getLogger(__name__)

# Fixed target project, component, issue types, and ETA fields for SPD CICD dispatch.
DISPATCH_PROJECT = "SPD"
DISPATCH_COMPONENT = "SPD_CICD"
DISPATCH_ISSUE_TYPE = "Task"
DISPATCH_SUBTASK_TYPE = "Sub-task"
EXPECTED_ETA_FIELD = "customfield_10115"
ESTIMATED_ETA_FIELD = "customfield_10116"

_FIELD_LABEL: dict[str, str] = {
    "app_name": "应用名称",
    "app_version": "应用版本",
    "repo_url": "代码仓库",
    "repo_name": "仓库名",
    "branch": "分支",
    "build_product": "构建产物",
    "pipeline_url": "流水线地址",
    "build_cmd": "构建命令",
    "deploy_cmd": "部署命令",
    "rollback_cmd": "回滚命令",
    "test_cmd": "测试命令",
    "env": "环境",
    "owner_username": "负责人",
    "qa_username": "QA负责人",
    "status": "状态",
    "description": "描述",
    "jira_id": "Jira",
}

_BASE_FIELD_LABELS: dict[str, str] = {
    **_FIELD_LABEL,
    **cicd_config.CICD_PAYLOAD_CONFIG_LABELS,
}

_REQ_TYPE_LABEL: dict[str, str] = {
    "create": "新建任务",
    "modify": "修改任务",
    "owner_transfer": "负责人变更",
}


def _change_side(payload: Mapping[str, Any], field: str, side: str) -> str:
    value = payload.get(field)
    if not isinstance(value, Mapping):
        return ""
    return str(value.get(side) or "").strip()


def _is_stop_modify_request(request_type: str, payload: Mapping[str, Any]) -> bool:
    return request_type == "modify" and _change_side(payload, "status", "new") == "stopped"


def compute_title(
    request_type: str = "",
    payload: Mapping[str, Any] | None = None,
    task_id: str | None = None,
    task_context: Mapping[str, Any] | None = None,
    *,
    append_create: bool | None = None,
    is_append_create: Callable[[str], bool] | None = None,
    lookup_app_name: Callable[[str], str] | None = None,
) -> str:
    """Compute the Jira issue title for a CICD request."""
    payload = payload or {}
    app_name = payload.get("app_name", "") or (task_context or {}).get("app_name", "")
    if not app_name and task_id and lookup_app_name is not None:
        app_name = lookup_app_name(task_id)
    app_name_text = str(app_name or "").strip()
    if _is_stop_modify_request(request_type, payload):
        branch = str((task_context or {}).get("branch") or "").strip()
        if branch:
            return f"[Stop] {app_name_text} 【停止发布 {branch} 分支】"
        return f"[Stop] {app_name_text} 【停止发布】"
    if request_type == "create":
        if append_create is None:
            if is_append_create is not None:
                append_create = bool(app_name_text and is_append_create(app_name_text))
            else:
                append_create = False
        if append_create:
            return f"[Append] {app_name_text} 【追加发布新版本】"
        return f"[New] {app_name_text} 【新发布项目】"
    return f"[Change] {app_name_text} 【修改项目】"


def _stringify_value(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value or "")


def _payload_context_value(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if isinstance(value, Mapping):
        return _stringify_value(value.get("old") or value.get("new") or "")
    return _stringify_value(value)


def _strip_known_prefix(value: str, prefix: str) -> str | None:
    prefix = prefix.rstrip("/")
    if value == prefix:
        return ""
    with_slash = f"{prefix}/"
    if value.startswith(with_slash):
        return value[len(with_slash) :]
    return None


def _format_repo_path(repo_name: str, repo_type: str = "") -> str:
    value = repo_name.strip()
    if not value:
        return ""
    hpc_project = settings.gerrit_hpc_project.strip("/")
    manifest_project = settings.gerrit_manifest_project.strip("/")
    ssh_base = settings.gerrit_ssh_base_url.rstrip("/")
    hpc_base = f"{ssh_base}/{hpc_project}"
    manifest_repo_url = f"{hpc_base}/{manifest_project}"

    manifest_relative = _strip_known_prefix(value, manifest_repo_url)
    if manifest_relative is not None:
        return manifest_relative.lstrip("/")

    marker = f"/{hpc_project}/"
    index = value.find(marker)
    hpc_path = value[index + len(marker) :] if index >= 0 else value
    manifest_prefix = f"{manifest_project}/"
    if (repo_type == "repo" or hpc_path.endswith(".xml")) and hpc_path.startswith(manifest_prefix):
        return hpc_path[len(manifest_prefix) :]
    return hpc_path


def _basic_task_context(
    payload: Mapping[str, Any], task_context: Mapping[str, Any] | None
) -> dict[str, str]:
    context: dict[str, str] = {}
    repo_type = _stringify_value(
        (task_context or {}).get("repo_type", "")
    ) or _payload_context_value(payload, "repo_type")
    for key in ("app_name", "app_version", "repo_name", "branch"):
        value = _stringify_value((task_context or {}).get(key, ""))
        if not value:
            value = _payload_context_value(payload, key)
        if key == "repo_name":
            value = _format_repo_path(value, repo_type)
        if value:
            context[key] = value
    return context


def _ordered_change_items(payload: Mapping[str, Any]) -> list[tuple[str, object]]:
    priority = ("repo_name", "branch")
    ordered: list[tuple[str, object]] = []
    seen: set[str] = set()
    for key in priority:
        if key in payload:
            ordered.append((key, payload[key]))
            seen.add(key)
    ordered.extend((key, value) for key, value in payload.items() if key not in seen)
    return ordered


def _field_value(field: str, value: object, repo_type: str = "") -> str:
    text = _stringify_value(value)
    if field == "repo_name":
        return _format_repo_path(text, repo_type)
    return text


def _format_table_cell(value: str, *, empty_placeholder: str = "(空)") -> str:
    """Keep empty values and delimiters from changing Jira table structure."""
    cleaned = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return empty_placeholder
    return cleaned.replace("|", "\\|").replace("\n", " ")


def build_description(
    *,
    request_id: int | None,
    request_type: str,
    payload: Mapping[str, Any],
    task_id: str | None,
    submitter: str,
    title: str,
    review_note: str = "",
    task_context: Mapping[str, Any] | None = None,
    field_labels: Mapping[str, str] | None = None,
) -> str:
    """Build a Jira wiki-markup description string from a CICD request."""
    labels = {**_BASE_FIELD_LABELS, **(field_labels or {})}
    lines: list[str] = []
    lines.append("由 CICD 发布系统自动创建（审批模式：下发给 SPD 执行交付）。")
    lines.append("")

    lines.append("h3. 基本信息")
    lines.append("||字段||值||")
    if request_id is not None:
        lines.append(f"|申请 ID|#{request_id}|")
    lines.append(f"|类型|{_REQ_TYPE_LABEL.get(request_type, request_type)}|")
    lines.append(f"|申请人|{submitter}|")
    if task_id:
        lines.append(f"|任务 ID|{task_id}|")
    context = _basic_task_context(payload, task_context)
    if context.get("app_name"):
        lines.append(f"|项目名称|{context['app_name']}|")
    if context.get("app_version"):
        lines.append(f"|版本|{context['app_version']}|")
    if context.get("repo_name"):
        lines.append(f"|仓库名|{context['repo_name']}|")
    if context.get("branch"):
        lines.append(f"|分支|{context['branch']}|")
    lines.append("")

    lines.append("h3. 变更详情")
    if request_type == "create":
        lines.append("||字段||值||")
        for k, v in payload.items():
            if k == "app_id" or k.startswith("_"):
                continue
            if v is None or v == "" or v == []:
                continue
            label = labels.get(k, k)
            val = _format_table_cell(_stringify_value(v))
            lines.append(f"|{label}|{val}|")
    elif payload:
        lines.append("||字段||原值||新值||")
        repo_type = _stringify_value(
            (task_context or {}).get("repo_type", "")
        ) or _payload_context_value(payload, "repo_type")
        for k, ch in _ordered_change_items(payload):
            if not isinstance(ch, Mapping):
                continue
            label = labels.get(k, k)
            old_v = _format_table_cell(_field_value(k, ch.get("old"), repo_type))
            new_v = _format_table_cell(_field_value(k, ch.get("new"), repo_type))
            lines.append(f"|{label}|{old_v}|{new_v}|")
    else:
        lines.append("（无变更详情）")
    lines.append("")

    if review_note and review_note.strip():
        lines.append(f"*审批备注：* {review_note.strip()}")
        lines.append("")

    lines.append("----")
    lines.append(f"摘要：{title}")
    return "\n".join(lines)


def create_dispatch_issue(
    title: str,
    description: str | None = None,
    *,
    jira_config: Mapping[str, Any],
) -> str:
    """Create a CICD SPD dispatch Jira issue and return its key (e.g. 'SPD-456')."""
    parent_key = str(jira_config.get("PARENT_ISSUE") or "")
    eta = (date.today() + timedelta(days=2)).strftime("%Y-%m-%d")

    fields: dict[str, Any] = {
        "project": {"key": DISPATCH_PROJECT},
        "summary": title,
        "issuetype": {"name": DISPATCH_SUBTASK_TYPE if parent_key else DISPATCH_ISSUE_TYPE},
        "components": [{"name": DISPATCH_COMPONENT}],
        EXPECTED_ETA_FIELD: eta,
        ESTIMATED_ETA_FIELD: eta,
    }
    if parent_key:
        fields["parent"] = {"key": parent_key}
    assignee = jira_config.get("ASSIGNEE")
    if assignee:
        fields["assignee"] = {"name": assignee}
    fields["description"] = (
        description
        or f"由 CICD 发布系统自动创建（审批模式：下发给 SPD 执行交付）。\n\n摘要：{title}"
    )

    key = jira.create_issue(fields, jira_config=jira_config)
    logger.info("Jira issue created: %s — %s", key, title)
    return key
