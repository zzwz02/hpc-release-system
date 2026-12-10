"""Backend adapters for an isolated project, separate from reviewed skill files."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
from typing import Any

from app.core.config import PROJECT_ROOT
from app.modules.jira_agent.conversations.domain.contracts import (
    ALLOWED_ACTIONS,
    COMMENT_INSTRUCTIONS,
    RESULT_SCHEMA,
)

ROOT = PROJECT_ROOT
_RESULT_SOURCE_PATH = PROJECT_ROOT / "app/modules/jira_agent/shared/domain/result.py"
_RESULT_SCHEMA_PATH = PROJECT_ROOT / "app/integrations/agent_runtime/result_schema.py"


def opencode_files(
    agent: str = "hpc-jira",
    *,
    result_schema: dict[str, Any] | None = None,
    allowed_actions: Mapping[str, Iterable[str]] | None = None,
    comment_instructions: str | None = None,
    jira_result_source: str | None = None,
) -> dict[str, str]:
    assets = ROOT / "deploy/jira-agent/opencode"
    schema = RESULT_SCHEMA if result_schema is None else result_schema
    actions: Mapping[str, Iterable[str]] = (
        ALLOWED_ACTIONS if allowed_actions is None else allowed_actions
    )
    instructions = COMMENT_INSTRUCTIONS if comment_instructions is None else comment_instructions
    jira_result_text = (
        jira_result_source if jira_result_source is not None else _RESULT_SOURCE_PATH.read_text()
    )
    return {
        "opencode.json": json.dumps(
            {
                "$schema": "https://opencode.ai/config.json",
                "default_agent": agent,
                "agent": {
                    agent: {
                        "description": "HPC Jira 工单分析、复现、修复验证与证据交付",
                        "mode": "primary",
                        "prompt": "{file:./OPENCODE.md}",
                    }
                },
                "command": {
                    "jira-work": {
                        "description": "处理当前独立目录中的 Jira 材料并交付结果",
                        "agent": agent,
                        "template": (
                            "读取项目 AGENTS.md、OPENCODE.md 与 hpc-jira-agent skill。"
                            "以当前会话目录为本轮工作目录，读取 issue.json / issue.md 和 "
                            "HANDOFF.md。"
                            "按授权执行并保存 artifacts/result.json。本轮用户要求：$ARGUMENTS"
                        ),
                    }
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        "OPENCODE.md": (assets / "OPENCODE.md").read_text(),
        "tools/validate_result.py": (assets / "tools/validate_result.py").read_text(),
        "tools/result_schema.py": _RESULT_SCHEMA_PATH.read_text(),
        "tools/jira_result.py": jira_result_text,
        "contracts/result.schema.json": json.dumps(schema, ensure_ascii=False, indent=2) + "\n",
        "contracts/allowed-actions.json": json.dumps(
            {k: sorted(v) for k, v in actions.items()}, ensure_ascii=False, indent=2
        )
        + "\n",
        "contracts/comment-instructions.txt": instructions,
    }


async def check_location(client: Any, workspace: str, formal: str) -> None:
    script = """from pathlib import Path, PurePosixPath
import sys
target=Path(sys.argv[1]); formal=Path(sys.argv[2]).parent.resolve()
assert target.is_absolute() and not target.resolve().is_relative_to(formal)
assert not formal.is_relative_to(target.resolve())
assert all(not p.is_symlink() for p in (target,*target.parents))
for path in ('AGENTS.md','.agents','opencode.json','OPENCODE.md','tools','contracts'):
    root=target/path
    assert not root.is_symlink()
    if root.is_dir(): assert all(not p.is_symlink() for p in root.rglob('*'))
"""
    result = await client.exec_command(
        ["python3", "-c", script, workspace, formal], timeout_ms=30000
    )
    if result.get("exitCode") != 0:
        raise ValueError("候选测试目录与正式目录重叠或存在软链接，停止准备")


async def check_loaded(
    client: Any,
    workspace: str,
    backend: str,
    root: str | None = None,
    pack: dict[str, Any] | None = None,
) -> None:
    pack_paths = (pack or {}).get("files", {}).keys() | (pack or {}).get("binary", {}).keys()
    entries = {
        path
        for path in pack_paths
        if path.startswith(".agents/skills/")
        and path.endswith("/SKILL.md")
        and len(PurePosixPath(path).parts) == 4
    }
    entries.add(".agents/skills/hpc-jira-agent/SKILL.md")
    if backend == "antigravity":
        # ACP consumes these explicit paths in the prompt; it has no skills/list RPC.
        for entry in ["AGENTS.md", *sorted(entries)]:
            if (await client.exec_command(["test", "-r", workspace + "/" + entry], timeout_ms=10000))["exitCode"]:
                raise ValueError("Antigravity 无法读取测试知识包文件 " + entry)
        return
    if backend == "opencode":
        await client.reload_skills(workspace)
        skills = await client.list_skills(workspace)
        field, errors = "location", []
    else:
        response = await client.request("skills/list", {"cwds": [workspace], "forceReload": True})
        groups = [item for item in response.get("data", []) if item.get("cwd") == workspace]
        skills = [skill for item in groups for skill in item.get("skills", [])]
        field, errors = "path", [error for item in groups for error in item.get("errors", [])]
    missing: list[str] = []
    for entry in sorted(entries):
        entry_paths = {workspace + "/" + entry, (root or workspace) + "/" + entry}
        found = [
            skill
            for skill in skills
            if skill.get(field) in entry_paths and skill.get("enabled", True)
        ]
        if len(found) != 1 or any(error.get("path") in entry_paths for error in errors):
            missing.append(entry)
    if missing:
        raise ValueError("执行后端未确认加载指定的 Skill：" + "、".join(missing))
