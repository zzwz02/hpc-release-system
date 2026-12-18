"""Pure domain logic for per-member personal weekly reports."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any

from app.modules.ai_tools.weekly_report.domain import auto_weekly_report as rules

MAX_MEMBER_EVIDENCE_CHARS = 80000
MAX_BACKGROUND_DESC_CHARS = 1500
MAX_PERSONAL_ITEM_WIDTH = 200
PERSONAL_CATEGORIES = ("客户项目", "内部研发", "其他支持")


def normalize_username(username: object) -> str:
    """Return canonical lowercase username for matching across JIRA and site auth."""
    return str(username or "").strip().lower()


def parse_names_table(names_md: str) -> dict[str, str]:
    """Parse ``| Display Name (username) | 中文全名 | ... |`` rows into {username: name}."""
    mapping: dict[str, str] = {}
    for raw_line in names_md.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 2 or cells[0].startswith("---") or "JIRA" in cells[0]:
            continue
        match = re.search(r"\(([^()\s]+)\)", cells[0])
        chinese_name = cells[1].strip()
        if match and chinese_name:
            mapping[normalize_username(match.group(1))] = chinese_name
    return mapping


def resolve_member_display_name(
    username: str,
    *,
    jira_display: str = "",
    names_map: Mapping[str, str] | None = None,
    db_names: Mapping[str, str] | None = None,
) -> str:
    """Resolve display name preferring names.md, then DB users.display_name, then JIRA."""
    norm = normalize_username(username)
    if names_map and norm in names_map and names_map[norm].strip():
        return names_map[norm].strip()
    if db_names:
        for key, value in db_names.items():
            if normalize_username(key) == norm and str(value or "").strip():
                return str(value).strip()
    if jira_display.strip():
        return jira_display.strip()
    return username.strip()


def _person_info(person: Any) -> dict[str, str]:
    if not isinstance(person, Mapping):
        return {"username": "", "display_name": ""}
    username = str(person.get("name") or person.get("key") or "").strip()
    display_name = str(person.get("displayName") or person.get("display_name") or "").strip()
    return {"username": username, "display_name": display_name}


def _status_name(status: Any) -> str:
    if isinstance(status, Mapping):
        return str(status.get("name") or "").strip()
    return str(status or "").strip()


def build_member_issue_snapshot(
    issue: dict[str, Any],
    attachments: list[dict[str, Any]],
    opts: dict[str, Any],
    epic_names: Mapping[str, str],
) -> dict[str, Any]:
    """Build a compact, masked snapshot of one substantive issue with author attribution."""
    fields = issue.get("fields") or {}
    epic_key = str(issue.get("epic_key") or "")
    attachment_authors: dict[str, str] = {}
    for raw_att in fields.get("attachment") or []:
        if not isinstance(raw_att, Mapping):
            continue
        filename = str(raw_att.get("filename") or "")
        att_author = _person_info(raw_att.get("author"))["username"]
        if filename and att_author:
            attachment_authors[filename] = att_author

    comments: list[dict[str, str]] = []
    for raw_comment in (fields.get("comment") or {}).get("comments") or []:
        if not isinstance(raw_comment, Mapping):
            continue
        author = _person_info(raw_comment.get("author"))
        update_author = _person_info(raw_comment.get("updateAuthor"))
        comments.append(
            {
                "author": author["username"],
                "author_display": author["display_name"],
                "update_author": update_author["username"],
                "created": str(raw_comment.get("created") or ""),
                "updated": str(raw_comment.get("updated") or ""),
                "body": rules.mask(str(raw_comment.get("body") or "")),
            }
        )

    changes: list[dict[str, Any]] = []
    for raw_history in (issue.get("changelog") or {}).get("histories") or []:
        if not isinstance(raw_history, Mapping):
            continue
        non_trivial = [
            {
                "field": str(item.get("field") or ""),
                "from": rules.mask(str(item.get("fromString") or "")),
                "to": rules.mask(str(item.get("toString") or "")),
            }
            for item in raw_history.get("items") or []
            if (
                isinstance(item, Mapping)
                and str(item.get("field") or "") not in rules.TRIVIAL_FIELDS
            )
        ]
        if not non_trivial:
            continue
        author = _person_info(raw_history.get("author"))
        changes.append(
            {
                "author": author["username"],
                "author_display": author["display_name"],
                "created": str(raw_history.get("created") or ""),
                "items": non_trivial,
            }
        )

    snapshot_attachments: list[dict[str, str]] = []
    for att in attachments:
        filename = str(att.get("filename") or "")
        snapshot_attachments.append(
            {
                "filename": filename,
                "author": attachment_authors.get(filename, ""),
                "text": rules.mask(str(att.get("text") or "")),
            }
        )

    description = rules.mask(str(fields.get("description") or ""))
    if len(description) > MAX_BACKGROUND_DESC_CHARS:
        description = description[:MAX_BACKGROUND_DESC_CHARS] + "…"

    return {
        "key": str(issue.get("key") or ""),
        "summary": rules.mask(str(fields.get("summary") or "")),
        "status": _status_name(fields.get("status")),
        "description": description,
        "epic_key": epic_key,
        "epic_name": str(epic_names.get(epic_key, "")),
        "linked_main": list(issue.get("linked_main") or []),
        "assignee": _person_info(fields.get("assignee")),
        "creator": _person_info(fields.get("creator")),
        "reporter": _person_info(fields.get("reporter")),
        "created_in_window": bool(rules.in_window(str(fields.get("created") or ""), opts)),
        "comments": comments,
        "changes": changes,
        "attachments": snapshot_attachments,
    }


def _classify_snapshot_for_member(
    norm_user: str, snapshot: dict[str, Any]
) -> tuple[str | None, dict[str, Any], dict[str, Any]]:
    """Split a snapshot into member primary evidence vs ticket background context."""
    created_by_member = bool(
        snapshot.get("created_in_window")
        and normalize_username((snapshot.get("creator") or {}).get("username")) == norm_user
    )
    member_comments: list[dict[str, str]] = []
    other_comments: list[dict[str, str]] = []
    for comment in snapshot.get("comments") or []:
        author_norm = normalize_username(comment.get("author"))
        updater_norm = normalize_username(comment.get("update_author"))
        if norm_user in (author_norm, updater_norm):
            member_comments.append(dict(comment))
        else:
            other_comments.append(dict(comment))

    member_changes: list[dict[str, Any]] = []
    other_changes: list[dict[str, Any]] = []
    for change in snapshot.get("changes") or []:
        if normalize_username(change.get("author")) == norm_user:
            member_changes.append(dict(change))
        else:
            other_changes.append(dict(change))

    member_attachments: list[dict[str, str]] = []
    other_attachments: list[dict[str, str]] = []
    for att in snapshot.get("attachments") or []:
        if normalize_username(att.get("author")) == norm_user:
            member_attachments.append(dict(att))
        else:
            other_attachments.append(dict(att))

    has_action = bool(
        created_by_member or member_comments or member_changes or member_attachments
    )
    is_assignee = normalize_username((snapshot.get("assignee") or {}).get("username")) == norm_user
    if has_action:
        involvement: str | None = "active"
    elif is_assignee:
        involvement = "assigned_only"
    else:
        involvement = None

    primary = {
        "created_by_member": created_by_member,
        "member_comments": member_comments,
        "member_changes": member_changes,
        "member_attachments": member_attachments,
    }
    background = {
        "description": str(snapshot.get("description") or ""),
        "other_comments": other_comments,
        "other_changes": other_changes,
        "other_attachments": other_attachments,
    }
    return involvement, primary, background


def involves_member(username: str, snapshot: dict[str, Any]) -> bool:
    return _classify_snapshot_for_member(normalize_username(username), snapshot)[0] is not None


def _author_candidates_from_snapshots(snapshots: list[dict[str, Any]]) -> dict[str, str]:
    """Collect active authors when the JIRA group member list is unavailable."""
    found: dict[str, str] = {}

    def add(username: object, display_name: object = "") -> None:
        raw = str(username or "").strip()
        norm = normalize_username(raw)
        if not norm:
            return
        if norm not in found or (not found[norm] and str(display_name or "").strip()):
            found[norm] = str(display_name or "").strip()

    for snap in snapshots:
        if snap.get("created_in_window"):
            creator = snap.get("creator") or {}
            add(creator.get("username"), creator.get("display_name"))
        for comment in snap.get("comments") or []:
            add(comment.get("author"), comment.get("author_display"))
            add(comment.get("update_author"))
        for change in snap.get("changes") or []:
            add(change.get("author"), change.get("author_display"))
        for att in snap.get("attachments") or []:
            add(att.get("author"))
    return found


def build_member_roster(
    snapshots: list[dict[str, Any]],
    members: list[dict[str, Any]],
    *,
    names_map: Mapping[str, str],
    db_names: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Build sorted roster with per-member active and assigned-only ticket keys."""
    candidates: dict[str, tuple[str, str]] = {}
    for member in members:
        if not isinstance(member, Mapping):
            continue
        raw_name = str(member.get("name") or member.get("key") or "").strip()
        norm = normalize_username(raw_name)
        if not norm:
            continue
        jira_display = str(member.get("displayName") or member.get("display_name") or "").strip()
        if norm not in candidates:
            candidates[norm] = (raw_name, jira_display)

    if not candidates:
        for norm, disp in _author_candidates_from_snapshots(snapshots).items():
            candidates[norm] = (norm, disp)

    roster: list[dict[str, Any]] = []
    for norm, (raw_username, jira_display) in candidates.items():
        active_keys: list[str] = []
        assigned_only_keys: list[str] = []
        for snap in snapshots:
            involvement, _, _ = _classify_snapshot_for_member(norm, snap)
            key = str(snap.get("key") or "")
            if not key:
                continue
            if involvement == "active":
                active_keys.append(key)
            elif involvement == "assigned_only":
                assigned_only_keys.append(key)
        display_name = resolve_member_display_name(
            raw_username,
            jira_display=jira_display,
            names_map=names_map,
            db_names=db_names,
        )
        roster.append(
            {
                "username": norm,
                "display_name": display_name,
                "active_keys": active_keys,
                "assigned_only_keys": assigned_only_keys,
            }
        )

    roster.sort(
        key=lambda item: (
            -len(item["active_keys"]),
            -len(item["assigned_only_keys"]),
            str(item["display_name"]),
            str(item["username"]),
        )
    )
    return roster


def _encoded_len(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def build_member_evidence_packet(
    username: str,
    snapshots: list[dict[str, Any]],
    *,
    max_chars: int = MAX_MEMBER_EVIDENCE_CHARS,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Assemble member evidence separating primary member actions from background context."""
    norm = normalize_username(username)
    entries: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for snap in snapshots:
        involvement, primary, background = _classify_snapshot_for_member(norm, snap)
        if involvement is None:
            continue
        key = str(snap.get("key") or "")
        summary = str(snap.get("summary") or "")
        entries.append(
            {
                "key": key,
                "summary": summary,
                "status": str(snap.get("status") or ""),
                "epic_key": str(snap.get("epic_key") or ""),
                "epic_name": str(snap.get("epic_name") or ""),
                "linked_main": list(snap.get("linked_main") or []),
                "assignee": dict(snap.get("assignee") or {}),
                "involvement": involvement,
                "primary_evidence": primary,
                "background_context": background,
            }
        )
        summaries.append({"key": key, "summary": summary, "involvement": involvement})

    # Prioritize preserving the member's primary_evidence when enforcing max_chars;
    # trim background_context fields from least direct to most direct context.
    if _encoded_len(entries) > max_chars:
        for entry in entries:
            entry["background_context"]["other_attachments"] = []
            if _encoded_len(entries) <= max_chars:
                break
    if _encoded_len(entries) > max_chars:
        for entry in entries:
            entry["background_context"]["other_comments"] = []
            entry["background_context"]["other_changes"] = []
            if _encoded_len(entries) <= max_chars:
                break
    if _encoded_len(entries) > max_chars:
        for entry in entries:
            entry["background_context"]["description"] = ""
            if _encoded_len(entries) <= max_chars:
                break

    return entries, summaries


def _render_personal_core(
    payload: dict[str, Any],
    *,
    opts: dict[str, Any],
    member: dict[str, Any],
    issues: list[dict[str, Any]],
) -> tuple[str, str, list[str]]:
    if not isinstance(payload, dict):
        raise TypeError("个人周报输出不是 JSON 对象")
    known = {str(item["key"]) for item in issues if item.get("key")}
    active_keys = {
        str(item["key"])
        for item in issues
        if item.get("key") and item.get("involvement") == "active"
    }
    errors: list[str] = []
    sources: set[str] = set()
    note_mappings: list[str] = []

    def preview(value: str) -> str:
        collapsed = " ".join(rules.mask(value).split())
        return collapsed if len(collapsed) <= 40 else collapsed[:40] + "…"

    def check_keys(value: Any, label: str, *, required: bool = True) -> list[str]:
        if not isinstance(value, list) or (required and not value):
            errors.append(f"{label} 缺少来源工单")
            return []
        if any(not isinstance(k, str) or k not in known for k in value):
            errors.append(f"{label} 引用了不存在或不属于该成员的工单")
            return []
        return list(dict.fromkeys(value))

    def check_text(value: Any, label: str) -> str:
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{label} 内容为空")
            return ""
        if "\n" in value:
            errors.append(f"{label} 必须为单行：「{preview(value)}」")
        current_w = rules.width(value)
        if current_w > MAX_PERSONAL_ITEM_WIDTH:
            excess = math.ceil(current_w - MAX_PERSONAL_ITEM_WIDTH)
            errors.append(
                f"{label} 超过 {MAX_PERSONAL_ITEM_WIDTH} 字上限（超出 {excess} 字）："
                f"「{preview(value)}」"
            )
        return rules.mask(value.strip())

    def render_items(rows: Any, owner: str) -> list[str]:
        out: list[str] = []
        if not isinstance(rows, list):
            errors.append(f"{owner} 条目列表格式无效")
            return out
        if not rows:
            errors.append(f"{owner} 条目为空")
            return out
        for idx, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                errors.append(f"{owner} 第 {idx} 条格式无效")
                continue
            text = check_text(row.get("text"), f"{owner} 第 {idx} 条")
            ks = check_keys(row.get("keys"), f"{owner} 第 {idx} 条")
            sources.update(ks)
            out.append(f"- {text}")
            note_mappings.append(f"- {owner} / {text} → {' / '.join(ks)}")
        return out

    display_name = str(member.get("display_name") or member.get("username") or "").strip()
    head = [f"# 个人周报 {opts['report_date']} · {rules.mask(display_name)}", ""]
    raw_summary = payload.get("summary", "")
    if raw_summary is not None and not isinstance(raw_summary, str):
        errors.append("summary 必须为字符串")
    elif isinstance(raw_summary, str) and raw_summary.strip():
        head.extend([f"> **本周总览：** {rules.mask(raw_summary.strip())}", ""])

    raw_sections = payload.get("sections", [])
    if not isinstance(raw_sections, list):
        errors.append("sections 必须为数组")
        sections: list[Any] = []
    else:
        sections = raw_sections

    for sec_idx, sec in enumerate(sections, 1):
        if not isinstance(sec, dict):
            errors.append(f"sections 第 {sec_idx} 项格式无效")
            continue
        category = str(sec.get("category") or "").strip()
        if category not in PERSONAL_CATEGORIES:
            errors.append(f"分类无效：{category or '空'}")
        projects = sec.get("projects", [])
        if not isinstance(projects, list):
            errors.append(f"{category or '分类'} projects 必须为数组")
            continue
        if not projects:
            continue
        head.extend([f"## {category or '工作内容'}", ""])
        for proj_idx, proj in enumerate(projects, 1):
            if not isinstance(proj, dict):
                errors.append(f"{category} 第 {proj_idx} 个项目格式无效")
                continue
            pname = str(proj.get("name") or "").strip()
            if not pname or "\n" in pname:
                errors.append(f"{category} 第 {proj_idx} 个项目名称无效")
                pname = pname or "工作项"
            pkeys = check_keys(proj.get("keys", []), f"{pname} 标题", required=False)
            sources.update(pkeys)
            suffix = f"（{' / '.join(pkeys)}）" if pkeys else ""
            head.extend([f"### {rules.mask(pname)}{suffix}", ""])
            head.extend(render_items(proj.get("items"), pname))
            head.append("")

    raw_risks = payload.get("risks", [])
    if raw_risks:
        if not isinstance(raw_risks, list):
            errors.append("risks 必须为数组")
        else:
            head.extend(["## 风险与卡点", ""])
            head.extend(render_items(raw_risks, "风险与卡点"))
            head.append("")

    raw_next = payload.get("next_steps", [])
    if raw_next:
        if not isinstance(raw_next, list):
            errors.append("next_steps 必须为数组")
        else:
            head.extend(["## 下周计划", ""])
            head.extend(render_items(raw_next, "下周计划"))
            head.append("")

    omitted_keys: set[str] = set()
    omitted_lines: list[str] = []
    raw_omitted = payload.get("omitted", [])
    if not isinstance(raw_omitted, list):
        errors.append("omitted 必须为数组")
    else:
        for row in raw_omitted:
            if not isinstance(row, dict):
                errors.append("omitted 条目格式无效")
                continue
            ks = check_keys([row.get("key")], "未写入说明")
            reason = str(row.get("reason") or "").strip()
            if not reason:
                errors.append("未写入的工单必须说明原因")
            omitted_keys.update(ks)
            omitted_lines.append(f"- {' / '.join(ks)}：{rules.mask(reason)}")

    missing = active_keys - sources - omitted_keys
    if missing:
        errors.append("本人有更新的工单未覆盖：" + "、".join(sorted(missing)))
    overlap = sources & omitted_keys
    if overlap:
        errors.append("同一工单同时出现在正文和未写入列表：" + "、".join(sorted(overlap)))

    notes_parts = ["## 参与工单与角色", ""]
    for issue in issues:
        role_label = (
            "本人有更新（主证据）"
            if issue.get("involvement") == "active"
            else "名下工单（无本人更新，仅作背景）"
        )
        notes_parts.append(
            f"- {issue['key']} · {rules.mask(str(issue.get('summary') or ''))}（{role_label}）"
        )
    notes_parts.extend(["", "## 条目 → 工单", ""])
    notes_parts.extend(note_mappings or ["- 无"])
    notes_parts.extend(["", "## 未写入正文的工单", ""])
    notes_parts.extend(omitted_lines or ["- 无"])
    raw_notes = payload.get("notes", [])
    notes_parts.extend(["", "## 归属与备注", ""])
    if isinstance(raw_notes, list) and raw_notes:
        notes_parts.extend(f"- {rules.mask(str(item))}" for item in raw_notes)
    else:
        notes_parts.append("- 无")

    return "\n".join(head).strip() + "\n", "\n".join(notes_parts).strip() + "\n", errors


def render_personal(
    payload: dict[str, Any],
    *,
    opts: dict[str, Any],
    member: dict[str, Any],
    issues: list[dict[str, Any]],
) -> tuple[str, str]:
    """Validate and render a personal weekly report; raise ValueError on rule violations."""
    markdown, notes, errors = _render_personal_core(
        payload, opts=opts, member=member, issues=issues
    )
    if errors:
        raise ValueError("；".join(errors[:12]))
    return markdown, notes


def render_personal_lenient(
    payload: dict[str, Any],
    *,
    opts: dict[str, Any],
    member: dict[str, Any],
    issues: list[dict[str, Any]],
) -> tuple[str, str, list[str]]:
    """Render personal Markdown/notes even with validation warnings."""
    return _render_personal_core(payload, opts=opts, member=member, issues=issues)
