"""Backend adapters for an isolated project, separate from reviewed skill files."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from .contracts import ALLOWED_ACTIONS, COMMENT_INSTRUCTIONS, RESULT_SCHEMA

_RUNTIME_DIR = Path(__file__).resolve().parent
ROOT = _RUNTIME_DIR.parents[2]


def opencode_files(
    agent: str = "hpc-jira",
    *,
    result_schema: dict | None = None,
    allowed_actions: dict | None = None,
    comment_instructions: str | None = None,
    jira_result_source: str | None = None,
):
    assets = ROOT / "deploy/jira-agent/opencode"
    schema = RESULT_SCHEMA if result_schema is None else result_schema
    actions = ALLOWED_ACTIONS if allowed_actions is None else allowed_actions
    instructions = COMMENT_INSTRUCTIONS if comment_instructions is None else comment_instructions
    jira_result_text = (
        jira_result_source
        if jira_result_source is not None
        else (_RUNTIME_DIR / "jira_result.py").read_text()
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
        "tools/result_schema.py": (_RUNTIME_DIR / "result_schema.py").read_text(),
        "tools/jira_result.py": jira_result_text,
        "contracts/result.schema.json": json.dumps(schema, ensure_ascii=False, indent=2) + "\n",
        "contracts/allowed-actions.json": json.dumps(
            {k: sorted(v) for k, v in actions.items()}, ensure_ascii=False, indent=2
        )
        + "\n",
        "contracts/comment-instructions.txt": instructions,
    }


async def check_location(client, workspace, formal):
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


async def check_loaded(client, workspace, backend, root=None, pack=None):
    paths = (pack or {}).get("files", {}).keys() | (pack or {}).get("binary", {}).keys()
    entries = {
        path
        for path in paths
        if path.startswith(".agents/skills/")
        and path.endswith("/SKILL.md")
        and len(PurePosixPath(path).parts) == 4
    }
    entries.add(".agents/skills/hpc-jira-agent/SKILL.md")
    if backend == "opencode":
        await client.reload_skills(workspace)
        skills = await client.list_skills(workspace)
        field, errors = "location", []
    else:
        response = await client.request("skills/list", {"cwds": [workspace], "forceReload": True})
        groups = [item for item in response.get("data", []) if item.get("cwd") == workspace]
        skills = [skill for item in groups for skill in item.get("skills", [])]
        field, errors = "path", [error for item in groups for error in item.get("errors", [])]
    missing = []
    for entry in sorted(entries):
        paths = {workspace + "/" + entry, (root or workspace) + "/" + entry}
        found = [
            skill for skill in skills if skill.get(field) in paths and skill.get("enabled", True)
        ]
        if len(found) != 1 or any(error.get("path") in paths for error in errors):
            missing.append(entry)
    if missing:
        raise ValueError("执行后端未确认加载指定的 Skill：" + "、".join(missing))
