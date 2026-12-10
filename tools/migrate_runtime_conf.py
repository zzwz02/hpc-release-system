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
_CICD_JENKINS_KEY_MAP = {
    "JENKINS_URL": "BASE_URL",
}
_DEPRECATED_SECTIONS = {
    "dingtalk": "平台配置 → 通知设置",
    "llm": "平台配置 → 通用大模型",
    "qa_llm": "平台配置 → 通用大模型",
}


def migrate_ini_text(raw_text: str) -> tuple[str, list[str]]:
    """Transform legacy INI sections/keys into normalized form, preserving comments."""
    lines = raw_text.splitlines(keepends=True)
    changes: list[str] = []
    out_lines: list[str] = []

    has_jenkins_pde = any(
        (m := _SECTION_RE.match(line)) and m.group(1).strip() in {"jenkins:pde", "jenkins_pde"}
        for line in lines
    )

    current_section: str | None = None
    extracted_jenkins_pde: list[str] = []
    deprecated_noticed: set[str] = set()

    for line in lines:
        sec_match = _SECTION_RE.match(line)
        if sec_match:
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
            if sec_name in _DEPRECATED_SECTIONS:
                target_ui = _DEPRECATED_SECTIONS[sec_name]
                if sec_name not in deprecated_noticed:
                    out_lines.append(f"# [已废弃] 原 [{sec_name}] 节已迁移至「{target_ui}」管理\n")
                    deprecated_noticed.add(sec_name)
                out_lines.append(f"# {line}")
                changes.append(f"注释已废弃的 [{sec_name}] 节（请改在「{target_ui}」管理）")
                continue
            out_lines.append(line)
            continue

        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            out_lines.append(line)
            continue

        if current_section in _DEPRECATED_SECTIONS:
            out_lines.append(f"# {line}")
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
        if current_section == "cicd_agent" and key.startswith("JENKINS_"):
            new_key = _CICD_JENKINS_KEY_MAP.get(key, key[len("JENKINS_") :])
            if not has_jenkins_pde:
                extracted_jenkins_pde.append(f"{new_key}{rest}{line_ending}")
                changes.append(f"迁移 [cicd_agent] {key} -> [jenkins:pde] {new_key}")
            else:
                changes.append(f"移除 [cicd_agent] 中多余的旧键 {key}（已存在 [jenkins:pde]）")
            continue

        out_lines.append(line)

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
