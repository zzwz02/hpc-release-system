"""Automatic weekly report rules, source validation and Markdown rendering."""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any

from app.core.timeutil import BEIJING_TZ, beijing_now
from app.modules.ai_tools.weekly_report.domain.weekly_report import week_of

DEFAULT_GROUP = "pde_hpc"
MAX_WINDOW_DAYS = 31
WINDOW_END_HOUR = 3
WINDOW_END_MINUTE = 0
DEFAULT_SCHEDULE_WEEKDAY = 6
DEFAULT_SCHEDULE_HOUR = 3
DEFAULT_SCHEDULE_MINUTE = 0
# Scheduled runs keep retrying for 4 hours (e.g. Sunday 03:00 -> 07:00) until
# they succeed, to ride out unstable LLM backends.
SCHEDULE_RETRY_WINDOW_MINUTES = 4 * 60
SCHEDULE_CATCHUP_MINUTES = SCHEDULE_RETRY_WINDOW_MINUTES
# Minimum spacing between consecutive scheduled triggers (seconds) so rapid
# preflight failures do not spam the LLM endpoint or DB on every 30s tick.
SCHEDULE_RETRY_INTERVAL_SECONDS = 120
WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
TAGS = {"风险", "客户进展", "研发进展", "卡点", "需支持"}
TRIVIAL_FIELDS = {
    "Sprint",
    "Rank",
    "RemoteIssueLink",
    "Workflow",
    "labels",
    "Link",
    "Epic Child",
    "Target end",
}
SECRET_PATTERNS = [
    (r"(--token[= ]+|token[:：=]\s*|Bearer\s+)\S+", r"\1[已打码]"),
    (r"((?:密码|口令|password|passwd|pwd)\s*[:：=]\s*)\S+", r"\1[已打码]"),
    (r"\b(?:ms|ghp|github_pat|hf|sk)[-_][A-Za-z0-9_-]{16,}\b", "[已打码]"),
]


def mask(text: str) -> str:
    for pattern, replacement in SECRET_PATTERNS:
        text = re.sub(pattern, replacement, text, flags=re.I)
    return text


def report_evidence_summary(evidence: dict[str, Any]) -> dict[str, Any]:
    """Only final source metadata belongs in history. Checkpoints use a separate format."""
    fields = ("group", "previous_id", "skipped", "warnings", "validation_warnings")
    summary = {key: evidence[key] for key in fields if key in evidence}
    for name, keys in (
        ("issues", ("key", "summary", "involvement")),
        ("member_roster", ("username", "display_name", "active_keys", "assigned_only_keys")),
    ):
        if name in evidence:
            summary[name] = [
                {key: item[key] for key in keys if key in item}
                for item in evidence[name] if isinstance(item, dict)
            ]
    return summary


def validate_group(group: str) -> str:
    cleaned = group.strip()
    if not re.fullmatch(r"[\w.@ -]{1,100}", cleaned):
        raise ValueError("JIRA 组名无效")
    return cleaned


def week_info(report_date: str) -> dict[str, str]:
    """Return ISO week key and human label for a Friday YYYY-MM-DD report_date."""
    try:
        day = dt.date.fromisoformat(report_date.strip())
    except ValueError:
        return {"week_key": "", "week_start": "", "week_end": "", "week_label": report_date}
    info = week_of(day)
    return {
        "week_key": info["week_key"],
        "week_start": info["week_start"],
        "week_end": info["week_end"],
        "week_label": info["label"],
    }


def report_date_for_week_key(week_key: str) -> str | None:
    """Resolve ``YYYY-Www`` to its ISO Friday ``YYYY-MM-DD``, or None if invalid."""
    match = re.fullmatch(r"(\d{4})-W(\d{2})", week_key.strip())
    if not match:
        return None
    try:
        friday = dt.date.fromisocalendar(int(match.group(1)), int(match.group(2)), 5)
    except ValueError:
        return None
    return friday.isoformat()


def window_for_report_date(
    report_date: str, now: dt.datetime | None = None
) -> tuple[str, str, str]:
    """Derive [last Sunday 00:00, min(this Sunday 03:00, now)] for a Friday report_date."""
    try:
        friday = dt.date.fromisoformat(report_date)
    except ValueError as exc:
        raise ValueError("请填写有效的周报日期") from exc
    if friday.weekday() != 4:
        raise ValueError("周报日期必须是周五")
    current = (now or beijing_now()).replace(second=0, microsecond=0)
    start = dt.datetime.combine(friday - dt.timedelta(days=5), dt.time(0, 0))
    nominal_end = dt.datetime.combine(
        friday + dt.timedelta(days=2), dt.time(WINDOW_END_HOUR, WINDOW_END_MINUTE)
    )
    end = min(nominal_end, current)
    if end <= start:
        raise ValueError("该周统计窗口尚未开始，请选择本周或历史周五")
    return start.strftime("%Y-%m-%d %H:%M"), end.strftime("%Y-%m-%d %H:%M"), friday.isoformat()


def defaults(now: dt.datetime | None = None, *, group: str = DEFAULT_GROUP) -> dict[str, str]:
    current = (now or beijing_now()).replace(second=0, microsecond=0)
    friday = current.date() + dt.timedelta(days=4 - current.weekday())
    since, until, report_date = window_for_report_date(friday.isoformat(), now=current)
    return {
        "group": validate_group(group),
        "since": since,
        "until": until,
        "report_date": report_date,
    }


def options(
    group: str,
    report_date: str,
    *,
    since: str | None = None,
    until: str | None = None,
    now: dt.datetime | None = None,
) -> dict[str, str]:
    del since, until  # Manual and scheduled runs always derive the window from report_date.
    cleaned_group = validate_group(group)
    derived_since, derived_until, friday = window_for_report_date(report_date, now=now)
    return {
        "group": cleaned_group,
        "since": derived_since,
        "until": derived_until,
        "report_date": friday,
    }


def validate_schedule(
    *, enabled: bool, jira_group: str, weekday: int, hour: int, minute: int
) -> dict[str, Any]:
    if not isinstance(enabled, bool):
        raise ValueError("定时开关参数无效")
    if isinstance(weekday, bool) or not 0 <= weekday <= 6:
        raise ValueError("执行星期必须是周一至周日")
    if isinstance(hour, bool) or not 0 <= hour <= 23:
        raise ValueError("执行小时必须在 0 到 23 之间")
    if isinstance(minute, bool) or not 0 <= minute <= 59:
        raise ValueError("执行分钟必须在 0 到 59 之间")
    return {
        "enabled": enabled,
        "jira_group": validate_group(jira_group),
        "weekday": weekday,
        "hour": hour,
        "minute": minute,
    }


def scheduled_slot_for_week(
    reference_date: dt.date, weekday: int, hour: int, minute: int
) -> tuple[dt.datetime, str]:
    """Return (scheduled Beijing datetime, Friday report_date) for reference_date's week."""
    monday = reference_date - dt.timedelta(days=reference_date.weekday())
    friday = monday + dt.timedelta(days=4)
    scheduled_at = dt.datetime.combine(monday + dt.timedelta(days=weekday), dt.time(hour, minute))
    return scheduled_at, friday.isoformat()


def next_scheduled_run(
    schedule: dict[str, Any], now: dt.datetime | None = None
) -> dict[str, str]:
    if not schedule.get("enabled"):
        return {
            "next_run_at": "",
            "next_report_date": "",
            "next_window_since": "",
            "next_window_until": "",
        }
    current = (now or beijing_now()).replace(second=0, microsecond=0)
    weekday = int(schedule["weekday"])
    hour = int(schedule["hour"])
    minute = int(schedule["minute"])
    slot_at, report_date = scheduled_slot_for_week(current.date(), weekday, hour, minute)
    last_date = str(schedule.get("last_scheduled_report_date") or "")
    if slot_at <= current or last_date >= report_date:
        slot_at, report_date = scheduled_slot_for_week(
            current.date() + dt.timedelta(days=7), weekday, hour, minute
        )
    since, until, report_date = window_for_report_date(report_date, now=slot_at)
    return {
        "next_run_at": slot_at.strftime("%Y-%m-%d %H:%M"),
        "next_report_date": report_date,
        "next_window_since": since,
        "next_window_until": until,
    }


def _parse_beijing_timestamp(value: str) -> dt.datetime | None:
    text = value.strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def active_scheduled_slot(
    current: dt.datetime, weekday: int, hour: int, minute: int
) -> tuple[dt.datetime, str] | None:
    """Return (slot_at, report_date) if *current* falls inside the 4h retry window."""
    window = dt.timedelta(minutes=SCHEDULE_RETRY_WINDOW_MINUTES)
    for delta_days in (0, -7):
        slot_at, report_date = scheduled_slot_for_week(
            current.date() + dt.timedelta(days=delta_days), weekday, hour, minute
        )
        if slot_at <= current < slot_at + window:
            return slot_at, report_date
    return None


def due_scheduled_run(
    schedule: dict[str, Any],
    now: dt.datetime | None = None,
    *,
    active_run: bool = False,
) -> dict[str, str] | None:
    if not schedule.get("enabled"):
        return None
    current = (now or beijing_now()).replace(microsecond=0)
    active = active_scheduled_slot(
        current,
        int(schedule["weekday"]),
        int(schedule["hour"]),
        int(schedule["minute"]),
    )
    if active is None:
        return None
    _slot_at, report_date = active
    last_date = str(schedule.get("last_scheduled_report_date") or "")
    if last_date > report_date:
        return None
    if last_date == report_date:
        last_status = str(schedule.get("last_status") or "")
        if last_status in {"completed", "cancelled"}:
            return None
        if active_run:
            return None
        last_triggered = _parse_beijing_timestamp(str(schedule.get("last_triggered_at") or ""))
        if (
            last_triggered is not None
            and current >= last_triggered
            and (current - last_triggered).total_seconds() < SCHEDULE_RETRY_INTERVAL_SECONDS
        ):
            return None
    return options(group=str(schedule["jira_group"]), report_date=report_date, now=current)


def local_time(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo:
        parsed = parsed.astimezone(BEIJING_TZ).replace(tzinfo=None)
    return parsed


def in_window(value: str, opts: dict) -> bool:
    return bool(value) and local_time(opts["since"]) <= local_time(value) < local_time(
        opts["until"]
    )


def attributed_comment(comment: dict[str, Any], publisher: dict[str, str]) -> dict[str, Any]:
    """Use the verified publisher in report evidence, preserving a distinct later editor."""
    author = comment.get("author") or {}
    editor = comment.get("updateAuthor") or {}
    result = {**comment, "author": publisher}
    if editor and (editor.get("name") or editor.get("key")) == (
        author.get("name") or author.get("key")
    ):
        result["updateAuthor"] = publisher
    # Strip only the generated footer. Never infer identity from user-editable text.
    result["body"] = re.sub(
        r"\r?\n\r?\n----\r?\n_由 [^\r\n]+ 通过发布系统 MCP 发布_\s*\Z",
        "",
        str(comment.get("body") or ""),
    )
    return result


def substantive(issue: dict, opts: dict) -> bool:
    f = issue["fields"]
    return bool(
        in_window(f.get("created", ""), opts)
        or f.get("comment", {}).get("comments")
        or f.get("attachment")
        or any(
            x["field"] not in TRIVIAL_FIELDS
            for h in issue.get("changelog", {}).get("histories", [])
            for x in h["items"]
        )
    )


def width(text: str) -> float:
    return sum(0.5 if ord(c) < 128 else 1 for c in text)


def _render_core(
    payload: dict, opts: dict, issues: list[dict], epics: list[dict]
) -> tuple[str, str, list[str]]:
    """Build Markdown/notes and collect all validation errors without raising on rule issues."""
    if not isinstance(payload, dict):
        raise TypeError("周报输出不是 JSON 对象")
    known = {i["key"] for i in issues}
    epic_names = {e["key"]: e["name"] for e in epics}
    errors: list[str] = []
    sources: list[str] = []
    assigned: dict[str, str] = {}
    project_names: set[str] = set()
    notes: list[str] = []

    def keys(value: Any, label: str) -> list[str]:
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(k, str) or k not in known for k in value)
        ):
            errors.append(f"{label} 缺少来源或引用了不存在的工单")
            return []
        return list(dict.fromkeys(value))

    def preview(value: str) -> str:
        collapsed = " ".join(mask(value).split())
        return collapsed if len(collapsed) <= 40 else collapsed[:40] + "…"

    def sentence(text: Any, label: str = "条目") -> str:
        if not isinstance(text, str) or not text.strip():
            errors.append(f"{label} 内容为空")
            return ""
        if "\n" in text:
            errors.append(f"{label} 必须为单行（当前含换行）：「{preview(text)}」")
        current_w = width(text)
        if current_w > 60:
            excess = math.ceil(current_w - 60)
            errors.append(
                f"{label} 超过 60 字上限（当前 {current_w:g} 字，请精简至少 {excess} 字）："
                f"「{preview(text)}」"
            )
        found_keys = list(dict.fromkeys(re.findall(r"\b(?:PHS|CCPM|MC3|SPD)-\d+\b", text)))
        if found_keys:
            errors.append(
                f"{label} 正文不应包含工单号（{'、'.join(found_keys)}），"
                f"请从 text 删除并保留在 keys 中：「{preview(text)}」"
            )
        found_dates = list(dict.fromkeys(re.findall(r"\d{4}-\d{2}-\d{2}", text)))
        if found_dates:
            errors.append(
                f"{label} 正文不应包含日期（{'、'.join(found_dates)}）：「{preview(text)}」"
            )
        return mask(text.strip())

    def items(rows: Any, owner: str) -> list[str]:
        out: list[str] = []
        if not isinstance(rows, list):
            errors.append(f"{owner} 条目列表格式无效")
            return out
        if not rows:
            errors.append(f"{owner} 为空")
        for idx, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                errors.append(f"{owner} 第 {idx} 条格式无效")
                continue
            text = sentence(row.get("text"), f"{owner} 第 {idx} 条")
            ks = keys(row.get("keys"), owner)
            sources.extend(ks)
            for key in ks:
                if key in assigned and assigned[key] != owner:
                    errors.append(f"{key} 出现在多个项目")
                assigned[key] = owner
            out.append(f"- {text}")
            notes.append(f"- {owner} / {text} → {' / '.join(ks)}")
        return out

    raw_highlights = payload.get("highlights", [])
    if not isinstance(raw_highlights, list):
        errors.append("本周要点格式无效")
        highlights: list[Any] = []
    else:
        highlights = raw_highlights
    if not 3 <= len(highlights) <= 5:
        errors.append("本周要点必须有 3～5 条")
    seen_tags = set()
    head = [f"# 周报 {opts['report_date']}（简洁版）", "", "## 本周要点", ""]
    highlighted = []
    for idx, row in enumerate(highlights, 1):
        if not isinstance(row, dict):
            errors.append(f"本周要点第 {idx} 条格式无效")
            continue
        tag = row.get("tag")
        if tag not in TAGS or tag in seen_tags:
            errors.append("本周要点标签无效或重复")
        seen_tags.add(tag)
        highlighted.extend(keys(row.get("keys"), "本周要点"))
        label = f"本周要点第 {idx} 条（{tag}）"
        head.append(f"- {tag}：{sentence(row.get('text'), label)}")
        total_w = width(f"{tag}：{row.get('text', '')}")
        if total_w > 60:
            excess_h = math.ceil(total_w - 60)
            errors.append(
                f"{label} 含标签后超过 60 字（当前 {total_w:g} 字，请精简至少 {excess_h} 字）："
                f"「{preview(str(row.get('text', '')))}」"
            )
    head += ["", "## 第一部分：客户项目", ""]

    def project(block: Any, level: str) -> None:
        if not isinstance(block, dict):
            errors.append("项目块格式无效")
            return
        title = block.get("name", "")
        if (
            not isinstance(title, str)
            or not title.strip()
            or "\n" in title
            or re.search(r"[#<>]|\b[A-Z]+-\d+\b", title)
        ):
            errors.append("项目名称无效")
            title = "项目"
        raw_rows = block.get("items", [])
        rows = raw_rows if isinstance(raw_rows, list) else []
        if not isinstance(raw_rows, list):
            errors.append(f"{title} 条目列表格式无效")
        if title in project_names:
            errors.append(f"{title} 重复成块")
        project_names.add(title)
        if len(rows) > (6 if title == "其他客户支持" else 5):
            errors.append(f"{title} 条目过多")
        ks = keys(block.get("keys"), title)
        if any(not k.startswith(("PHS-", "CCPM-")) for k in ks):
            errors.append("项目标题只能引用 PHS/CCPM 工单")
        row_keys = {
            k
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("keys"), list)
            for k in row["keys"]
            if isinstance(k, str)
        }
        if not set(ks) <= row_keys:
            errors.append(f"{title} 标题工单缺少对应正文")
        head.extend([f"{level} {mask(title)}（{' / '.join(ks)}）", ""])
        if level == "###":
            head.extend([opts["report_date"], ""])
        head.extend(items(rows, title))
        head.append("")

    customers = payload.get("customers", [])
    if isinstance(customers, list):
        for block in customers:
            project(block, "###")
    else:
        errors.append("客户项目列表格式无效")
    support = payload.get("customer_support", [])
    if support:
        if not isinstance(support, list):
            errors.append("其他客户支持格式无效")
        else:
            if len(support) > 6:
                errors.append("其他客户支持最多 6 条")
            head.extend(
                [
                    "### 其他客户支持",
                    "",
                    opts["report_date"],
                    "",
                    *items(support, "其他客户支持"),
                    "",
                ]
            )
    head.extend(["---", "", "## 第二部分：内部研发 Weekly Update", "", opts["report_date"], ""])
    epics_list = payload.get("epics", [])
    if isinstance(epics_list, list):
        for epic in epics_list:
            if not isinstance(epic, dict):
                errors.append("Epic 块格式无效")
                continue
            key = epic.get("key", "")
            if key not in epic_names:
                errors.append(f"Epic {key} 不在 PHS Epic 列表")
            head.extend([f"### {epic_names.get(key, key)}（{key}）", ""])
            projects = epic.get("projects", [])
            if isinstance(projects, list):
                for block in projects:
                    project(block, "####")
            else:
                errors.append(f"Epic {key} 项目列表格式无效")
    else:
        errors.append("Epic 列表格式无效")
    other = payload.get("other", [])
    if other:
        head.extend(["### 其他", "", *items(other, "其他"), ""])
    if not set(highlighted) <= set(sources):
        errors.append("本周要点缺少正文对应内容")
    raw_omitted = payload.get("omitted", [])
    omitted = raw_omitted if isinstance(raw_omitted, list) else []
    if not isinstance(raw_omitted, list):
        errors.append("未写进周报的工单列表格式无效")
    omitted_keys = set()
    notes += ["", "## 未写进周报的工单", ""]
    for row in omitted:
        if not isinstance(row, dict):
            errors.append("未写入说明条目格式无效")
            continue
        ks = keys([row.get("key")], "未写入说明")
        reason = row.get("reason", "")
        if not isinstance(reason, str) or not reason.strip():
            errors.append("未写入的工单必须说明原因")
        omitted_keys.update(ks)
        notes.append(f"- {' / '.join(ks)}：{mask(str(reason))}")
    missing = known - set(sources) - omitted_keys
    if missing:
        errors.append("工单未覆盖：" + "、".join(sorted(missing)))
    if set(sources) & omitted_keys:
        errors.append("同一工单同时被写入和列为未写入")
    raw_notes = payload.get("notes", [])
    notes_list = raw_notes if isinstance(raw_notes, list) else []
    notes += ["", "## 归属、附件与待确认事项", ""]
    notes += [f"- {mask(str(note))}" for note in notes_list]
    return "\n".join(head).strip() + "\n", "## 条目 → 工单\n\n" + "\n".join(notes) + "\n", errors


def render(payload: dict, opts: dict, issues: list[dict], epics: list[dict]) -> tuple[str, str]:
    """Reject invented IDs, duplicate ownership, uncovered sources and malformed output."""
    markdown, notes, errors = _render_core(payload, opts, issues, epics)
    if errors:
        raise ValueError("；".join(errors[:12]))
    return markdown, notes


def render_lenient(
    payload: dict, opts: dict, issues: list[dict], epics: list[dict]
) -> tuple[str, str, list[str]]:
    """Render Markdown/notes even when validation issues remain, returning all issue messages."""
    return _render_core(payload, opts, issues, epics)


def annotate_validation_warnings(markdown: str, warnings: list[str]) -> str:
    """Prepend a visible warning blockquote under the title when final validation had issues."""
    cleaned = [mask(w.strip()) for w in warnings if isinstance(w, str) and w.strip()]
    if not cleaned:
        return markdown
    lines = [
        f"> **自动校验提示（共 {len(cleaned)} 项未通过，请人工核对修改后删除本提示）：**",
        *(f"> - {w}" for w in cleaned),
    ]
    banner = "\n".join(lines)
    stripped = markdown.lstrip("\n")
    first_nl = stripped.find("\n")
    if stripped.startswith("# ") and first_nl != -1:
        title = stripped[:first_nl]
        rest = stripped[first_nl + 1 :].lstrip("\n")
        return f"{title}\n\n{banner}\n\n{rest}" if rest else f"{title}\n\n{banner}\n"
    return f"{banner}\n\n{stripped}" if stripped else f"{banner}\n"
