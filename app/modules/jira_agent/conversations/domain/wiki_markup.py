"""JIRA wiki-markup comment rendering, attachment linking, and quality checks."""

from __future__ import annotations

import re

from app.integrations.jira.formatting import (
    _MONOSPACE,
    _outside_macros,
    format_jira_comment,
    jira_monospace_spacing,  # noqa: F401
)
from app.modules.jira_agent.conversations.domain.schema import CONCLUSIONS, result_state
from app.modules.jira_agent.shared.domain.config import AgentGroup, safe_filename

_COMMENT_LIMIT = 30000
_COMMENT_NOTICE = (
    "本评论由 JIRA 数字员工根据本轮分析自动生成，不会修改 assignee、状态或代码；"
    "后续操作由 assignee 审核决定。"
)
_SITE_LINK = re.compile(r"\[[^\]\n|]+\|https?://[^\]\s]*[?&]conversation=[^\]\s]+\]")


def _clip(text: str, limit: int) -> str:
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    return value[:limit] + "\n…（已截断，完整内容见网站对话记录）"


def _macro_safe(text: str) -> str:
    return text.replace("{noformat}", "{ noformat}").replace("{code}", "{ code}")


def jira_attachment_name(name: str, turn_id: str, file_id: str) -> str:
    """Readable and unique: SOLUTION.md -> SOLUTION-<turn>-<file>.md, keeping .tar.gz whole."""
    base = safe_filename(name)
    match = re.fullmatch(r"(.+?)((?:\.tar)?\.[A-Za-z0-9]{1,16})", base)
    stem, ext = match.groups() if match else (base, "")
    return f"{stem}-{turn_id}-{file_id}{ext}"


def link_jira_attachments(body: str, attachments: list[tuple[str, str]]) -> str:
    """Link uploaded artifacts given as (artifact name, JIRA attachment name)."""
    targets: dict[str, str] = {}
    for name, attachment in attachments:
        targets.setdefault(name, attachment)
    used: set[str] = set()

    def link(name: str, attachment: str) -> str:
        label = re.sub(r"[\[\]|\r\n]", " ", name).strip() or attachment
        return f"[{label}|^{attachment}]"

    def linked(segment: str) -> str:
        def fix(match: re.Match) -> str:
            attachment = targets.get(match.group(1))
            if not attachment:
                return str(match.group(0))
            used.add(attachment)
            return link(match.group(1), attachment)

        return _MONOSPACE.sub(fix, segment)

    body = _outside_macros(body, linked)
    rest = [link(name, attachment) for name, attachment in attachments if attachment not in used]
    if not rest:
        return body
    line = "附件：" + "、".join(rest)
    lines = body.split("\n")
    index = next(
        (i for i in range(len(lines) - 1, -1, -1) if _SITE_LINK.fullmatch(lines[i].strip())),
        None,
    )
    if index is None:
        index = next(
            (i for i in range(len(lines) - 1, -1, -1) if lines[i].strip() == "----"),
            None,
        )
    if index is None:
        return body.rstrip() + "\n\n" + line
    lines[index:index] = ([""] if index and lines[index - 1].strip() else []) + [line, ""]
    return "\n".join(lines)


def _comment_projection(result: dict) -> dict | None:
    comment = result.get("comment")
    if (
        not isinstance(comment, dict)
        or not isinstance(comment.get("outcome"), str)
        or not comment["outcome"].strip()
    ):
        return None
    if comment.get("kind") not in {"analysis", "blocked", "fix", "explanation", "status"}:
        return None
    commands = comment.get("commands")
    if not isinstance(commands, list) or any(not isinstance(cmd, str) for cmd in commands):
        return None
    if "body" in comment:
        indices = comment.get("evidence_indices")
        if (
            not isinstance(comment["body"], str)
            or not isinstance(comment.get("link_text"), str)
            or not isinstance(indices, list)
            or len(indices) > 2
            or any(type(i) is not int for i in indices)
        ):
            return None
        return comment
    if any(not isinstance(comment.get(key), str) for key in ("limitations", "correction")):
        return None
    evidence = comment.get("evidence")
    if not isinstance(evidence, list) or len(evidence) > 2:
        return None
    for item in evidence:
        if (
            not isinstance(item, dict)
            or type(item.get("index")) is not int
            or not 0 <= item["index"] < len(result.get("evidence") or [])
            or not isinstance(item.get("summary"), str)
            or not item["summary"].strip()
        ):
            return None
    return comment


def comment_quality_warnings(result: dict, body: str) -> list[str]:
    warnings = []
    comment = _comment_projection(result)
    if comment is None:
        warnings.append("未提供有效的简短评论，已使用兼容摘要；完整结果仍保留")
    if comment is not None and "body" in comment:
        text = comment["body"].strip()
        if any(not 0 <= i < len(result.get("evidence") or []) for i in comment["evidence_indices"]):
            warnings.append(
                "评论证据索引超出本轮证据范围；正文保持原样，引用需核对，完整结果仍保留"
            )
        _, action = result_state(result)
        if not text and (
            action in {"needs_info", "needs_help", "needs_handoff"}
            or (result.get("fix") or {}).get("description")
        ):
            warnings.append("评论只有首句，请核对归属、协助请求或修复验证是否遗漏")
        paragraphs = [comment["outcome"], *re.split(r"\n\s*\n", text)]
        normalized = [re.sub(r"[\s*{}]", "", p).rstrip("。.;；") for p in paragraphs if p.strip()]
        if len(set(normalized)) < len(normalized):
            warnings.append("评论首句或整段内容重复，请合并重复表述")
        if _COMMENT_NOTICE in text or re.search(r"记录编号[：:]\s*jat_", text):
            warnings.append("评论正文包含固定页脚，发布时会重复追加")
        if re.search(
            r"(?:尚无|尚未|未取得|没有)[^。\n]{0,30}(?:JIRA\s*)?发布回执",
            text,
            re.I,
        ):
            warnings.append(
                "评论包含发布回执状态；请核对是否为本轮用户所问，常规技术评论应将发布状态留在网站"
            )
    return warnings


def comment_visible_length(body: str) -> int:
    text = re.sub(r"\[([^\]\n|]+)\|[^\]\n]+\]", r"\1", body)
    text = re.sub(r"\{(?:noformat|code)(?::[^}]*)?\}|\{\{|\}\}", "", text)
    text = re.sub(r"(?m)^\s*----\s*$", "", text)
    text = re.sub(r"(?m)^\* ", "", text)
    text = re.sub(r"(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w)", "", text)
    return len(text.strip())


def render_jira_comment(
    *,
    group: AgentGroup,
    result: dict,
    turn_seq: int,
    owner: str,
    conversation_url: str,
    patches: list[tuple[str, str]],
) -> str:
    conclusion, action = result_state(result)
    comment = _comment_projection(result)
    narrative = comment is not None and "body" in comment
    lines = [f"{group.display_name} · 第 {turn_seq} 轮", ""]
    seen: set[str] = set()

    def add(text: str, prefix: str = "") -> None:
        text = text.strip()
        key = re.sub(r"\s+", "", text).rstrip("。.;；")
        if key and not any(key in previous for previous in seen):
            lines.append(prefix + text)
            seen.add(key)

    if narrative:
        assert comment is not None
        outcome = " ".join(comment["outcome"].split()).strip("*")
        lines += [f"*{outcome}*", "", comment["body"].strip()]
    elif comment:
        add(comment["outcome"])
        add(comment["correction"], "*结论修正*：")
        for item in comment["evidence"]:
            add(item["summary"], "*依据*：")
        add(comment["limitations"], "*尚未确认*：")
    else:
        add(result.get("summary") or CONCLUSIONS.get(conclusion, conclusion))
        if conclusion in {"root_cause_confirmed", "fix_prepared", "fixed_pending_review"}:
            add(result.get("root_cause") or "")
        if conclusion in {"fix_prepared", "fixed_pending_review"}:
            add((result.get("fix") or {}).get("description") or "")

    assistance = result.get("assistance") or {}
    next_steps = result.get("next_steps") or []
    ownership = result.get("ownership") or {}
    if narrative:
        pass
    elif action in {"needs_info", "needs_help"}:
        if not comment:
            add(assistance.get("current_issue") or "")
        who = assistance.get("owner") or owner
        request = assistance.get("request") or ""
        if request:
            add(
                f"{who}：{request}",
                "*需要补充*：" if action == "needs_info" else "*需要协助*：",
            )
        else:
            for step in next_steps:
                add(step, "*待办*：")
    elif action == "needs_handoff":
        add(ownership.get("target_group") or "", "*建议接手*：")
        if not comment:
            add(ownership.get("reasoning") or "")
        for step in next_steps:
            add(step, "*待办*：")
    elif action == "needs_review":
        if next_steps:
            for step in next_steps:
                add(step, "*待办*：")
        else:
            review_msg = (
                f"请 {owner} 审核候选修改和验证材料。"
                if conclusion in {"fix_prepared", "fixed_pending_review"}
                else f"请 {owner} 审核分析结论和依据。"
            )
            add(review_msg, "*待审核*：")
    else:
        for step in next_steps:
            add(step, "*待办*：")

    commands = comment["commands"] if comment else []
    command_blocks = []
    for command in dict.fromkeys(cmd.strip() for cmd in commands if cmd.strip()):
        command_blocks += ["{noformat}", _macro_safe(command), "{noformat}"]
    label = comment["link_text"].strip() if narrative and comment else "详细报告、命令和日志"
    label = re.sub(r"[\[\]|\r\n]", " ", label).strip() or "详细记录"
    link = f"[{label}|{conversation_url}]" if conversation_url else f"{label}见网站本轮记录。"
    notice = f"_{_COMMENT_NOTICE}_"
    footer = ["", link, "", "----", "", notice]
    if len("\n".join(lines + command_blocks + footer)) <= _COMMENT_LIMIT:
        lines += command_blocks
    elif commands:
        lines.append("操作命令较长，请使用网站本轮记录中的完整命令。")
    lines += footer
    return format_jira_comment("\n".join(lines))
