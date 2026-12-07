"""Migrate and validate ``release_system.conf`` against the normalized §4.4 schema.

Usage:
    python tools/migrate_runtime_conf.py --config release_system.conf --check
    python tools/migrate_runtime_conf.py --config release_system.conf --write
    python tools/migrate_runtime_conf.py --config release_system.conf --write --output migrated.conf
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.core.runtime_config import ConfigError, validate_normalized  # noqa: E402

_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(?:[#;].*)?$")
_KEY_VAL_RE = re.compile(r"^(\s*)([A-Za-z0-9_.-]+)(\s*=\s*.*)$")

_JIRA_KEY_MAP = {
    "JIRA_BASE_URL": "BASE_URL",
    "JIRA_TOKEN": "TOKEN",
    "JIRA_AGENT_OWNER_QA_REPORTER_GROUP": "AGENT_OWNER_QA_REPORTER_GROUP",
    "JIRA_ASSIGNEE": "ASSIGNEE",
    "JIRA_PARENT_ISSUE": "PARENT_ISSUE",
}
_LLM_KEY_MAP = {
    "LLM_BASE_URL": "BASE_URL",
    "LLM_MODEL": "MODEL",
    "LLM_API_KEY": "API_KEY",
    "QA_LLM_BASE_URL": "BASE_URL",
    "QA_LLM_MODEL": "MODEL",
    "QA_LLM_API_KEY": "API_KEY",
}
_CICD_JENKINS_KEY_MAP = {
    "JENKINS_URL": "BASE_URL",
}


def _strip_ini_val(rest: str) -> str:
    raw = rest.split("=", 1)[1].strip() if "=" in rest else ""
    if len(raw) >= 2 and raw[0] in ("'", '"') and raw[-1] == raw[0]:
        return raw[1:-1].strip()
    return raw


def migrate_ini_text(raw_text: str) -> tuple[str, list[str]]:
    """Transform legacy INI sections/keys into normalized form, preserving comments."""
    lines = raw_text.splitlines(keepends=True)
    changes: list[str] = []
    out_lines: list[str] = []

    has_jenkins_pde = any(
        (m := _SECTION_RE.match(line)) and m.group(1).strip() in {"jenkins:pde", "jenkins_pde"}
        for line in lines
    )
    has_llm = any((m := _SECTION_RE.match(line)) and m.group(1).strip() == "llm" for line in lines)

    # Pre-scan [qa_llm] entries when both [llm] and [qa_llm] exist so we can merge cleanly.
    qa_llm_entries: list[tuple[str, str, str]] = []
    if has_llm:
        scan_sec: str | None = None
        for line in lines:
            sec_match = _SECTION_RE.match(line)
            if sec_match:
                scan_sec = sec_match.group(1).strip()
                continue
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", ";")) or scan_sec != "qa_llm":
                continue
            kv_match = _KEY_VAL_RE.match(line.rstrip("\r\n"))
            if kv_match:
                _, raw_k, rest = kv_match.groups()
                norm_k = _LLM_KEY_MAP.get(raw_k, raw_k)
                qa_llm_entries.append((norm_k, rest, _strip_ini_val(rest)))

    qa_llm_nonempty: dict[str, str] = {}
    for norm_k, rest, val in qa_llm_entries:
        if val and norm_k not in qa_llm_nonempty:
            qa_llm_nonempty[norm_k] = rest

    current_section: str | None = None
    seen_llm_keys: set[str] = set()
    llm_flushed = False
    qa_llm_merged_noticed = False
    extracted_jenkins_pde: list[str] = []
    dingtalk_noticed = False

    def _flush_missing_qa_llm() -> None:
        nonlocal llm_flushed
        if llm_flushed or not (has_llm and qa_llm_entries):
            return
        llm_flushed = True
        trailing_blanks: list[str] = []
        while out_lines and not out_lines[-1].strip():
            trailing_blanks.append(out_lines.pop())
        for norm_k, rest, val in qa_llm_entries:
            if norm_k in seen_llm_keys:
                continue
            chosen_rest = (
                qa_llm_nonempty.get(norm_k, rest) if val or norm_k in qa_llm_nonempty else rest
            )
            seen_llm_keys.add(norm_k)
            if out_lines and not out_lines[-1].endswith("\n"):
                out_lines[-1] = out_lines[-1] + "\n"
            out_lines.append(f"{norm_k}{chosen_rest}\n")
        out_lines.extend(reversed(trailing_blanks))

    for line in lines:
        sec_match = _SECTION_RE.match(line)
        if sec_match:
            if current_section == "llm":
                _flush_missing_qa_llm()
            sec_name = sec_match.group(1).strip()
            current_section = sec_name
            if sec_name.startswith("jenkins_"):
                site = sec_name[len("jenkins_") :]
                new_sec = f"jenkins:{site}"
                line_ending = "\n" if line.endswith("\n") else ""
                out_lines.append(f"[{new_sec}]{line_ending}")
                changes.append(f"重命名节 [{sec_name}] -> [{new_sec}]")
                current_section = new_sec
                continue
            if sec_name == "qa_llm":
                if has_llm:
                    if not qa_llm_merged_noticed:
                        changes.append("合并 [qa_llm] 键到 [llm]")
                        qa_llm_merged_noticed = True
                    continue
                line_ending = "\n" if line.endswith("\n") else ""
                out_lines.append(f"[llm]{line_ending}")
                changes.append("重命名节 [qa_llm] -> [llm]")
                current_section = "llm"
                continue
            if sec_name == "dingtalk":
                if not dingtalk_noticed:
                    out_lines.append(
                        "# [已废弃] 原 [dingtalk] 节已迁移至「平台配置 → 通知设置」管理\n"
                    )
                    dingtalk_noticed = True
                out_lines.append(f"# {line}")
                changes.append("注释已废弃的 [dingtalk] 节（请改在「平台配置 → 通知设置」管理）")
                continue
            out_lines.append(line)
            continue

        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            if current_section == "qa_llm" and has_llm and not stripped:
                continue
            out_lines.append(line)
            continue

        if current_section == "dingtalk":
            out_lines.append(f"# {line}")
            continue

        if current_section == "qa_llm" and has_llm:
            continue

        body = line.rstrip("\r\n")
        line_ending = line[len(body) :]
        kv_match = _KEY_VAL_RE.match(body)
        if not kv_match:
            out_lines.append(line)
            continue

        indent, key, rest = kv_match.groups()
        if current_section == "jira" and key in _JIRA_KEY_MAP:
            new_key = _JIRA_KEY_MAP[key]
            out_lines.append(f"{indent}{new_key}{rest}{line_ending}")
            changes.append(f"[jira] {key} -> {new_key}")
            continue
        if current_section == "llm":
            new_key = _LLM_KEY_MAP.get(key, key)
            seen_llm_keys.add(new_key)
            val = _strip_ini_val(rest)
            if not val and new_key in qa_llm_nonempty:
                rest = qa_llm_nonempty[new_key]
                changes.append(f"[llm] 使用 [qa_llm] 填充空键 {new_key}")
            elif new_key != key:
                changes.append(f"[llm] {key} -> {new_key}")
            out_lines.append(f"{indent}{new_key}{rest}{line_ending}")
            continue
        if current_section == "cicd_agent" and key.startswith("JENKINS_"):
            new_key = _CICD_JENKINS_KEY_MAP.get(key, key[len("JENKINS_") :])
            if not has_jenkins_pde:
                extracted_jenkins_pde.append(f"{new_key}{rest}{line_ending}")
                changes.append(f"迁移 [cicd_agent] {key} -> [jenkins:pde] {new_key}")
            else:
                changes.append(f"移除 [cicd_agent] 中多余的旧键 {key}（已存在 [jenkins:pde]）")
            continue

        out_lines.append(line)

    if current_section == "llm":
        _flush_missing_qa_llm()

    if extracted_jenkins_pde:
        if out_lines and not out_lines[-1].endswith("\n"):
            out_lines[-1] = out_lines[-1] + "\n"
        out_lines.append("\n[jenkins:pde]\n")
        for item in extracted_jenkins_pde:
            if not item.endswith("\n"):
                item += "\n"
            out_lines.append(item)

    return "".join(out_lines), changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查并迁移 release_system.conf 到规范化格式")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("release_system.conf"),
        help="输入配置文件路径（默认：release_system.conf）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="仅检查配置是否符合规范化 schema",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="执行迁移并写入文件（原地写入时自动生成时间戳 .bak 备份）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="写入迁移后配置的目标路径（不修改原文件）",
    )
    args = parser.parse_args(argv)

    config_path: Path = args.config
    if not config_path.exists():
        print(f"错误：配置文件不存在：{config_path}", file=sys.stderr)
        return 2

    if args.check:
        try:
            validate_normalized(config_path)
        except ConfigError as exc:
            print(f"配置检查未通过：\n{exc}", file=sys.stderr)
            return 1
        print(f"配置检查通过：{config_path}")
        return 0

    raw_text = config_path.read_text(encoding="utf-8")
    migrated_text, changes = migrate_ini_text(raw_text)

    if not args.write and args.output is None:
        if changes:
            print("检测到以下待迁移项：")
            for change in changes:
                print(f"  - {change}")
        else:
            print("未检测到旧版配置键/节。")
        try:
            validate_normalized(migrated_text)
        except ConfigError as exc:
            print(f"迁移预览校验未通过：\n{exc}", file=sys.stderr)
            return 1
        print("迁移预览校验通过（使用 --write 可应用迁移）。")
        return 0

    try:
        validate_normalized(migrated_text)
    except ConfigError as exc:
        print(f"迁移后校验失败，已中止写入：\n{exc}", file=sys.stderr)
        return 1

    target_path = args.output if args.output is not None else config_path
    if target_path.resolve() == config_path.resolve():
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        backup_path = config_path.with_name(f"{config_path.name}.{stamp}.bak")
        shutil.copy2(config_path, backup_path)
        print(f"已备份原配置：{backup_path}")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(migrated_text, encoding="utf-8")
    validate_normalized(target_path)
    print(f"已写入并验证规范化配置：{target_path}（共 {len(changes)} 项变更）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
