"""Frozen inputs for the common runner, without a Jira client dependency."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Any

from app.core.db.sqlite import transaction
from app.integrations.agent_runtime import jira_executor
from app.modules.jira_agent.conversations.domain.prompts import (
    build_issue_snapshot,
    render_issue_markdown,
)
from app.modules.jira_agent.conversations.repo import event_repo, machine_repo
from app.modules.jira_agent.shared.domain.config import AgentGroup
from app.modules.jira_agent.skills.knowledge import runtime as knowledge_runtime
from app.modules.jira_agent.testing import repo as tests
from app.modules.jira_agent.testing.domain import testing as domain_testing


def group_for(conn: Any, conversation: dict, group: AgentGroup) -> AgentGroup:
    if conversation["source_kind"] != "test":
        return group
    group = jira_executor.for_conversation(group, conversation)
    context = tests.context(conn, conversation["id"])
    domain_testing.verify(context)
    config = context["config"]
    if group.endpoint != config["endpoint"]:
        raise ValueError("测试批次的执行服务地址已改变，请重新创建批次")
    return replace(group, turn_timeout_seconds=config["timeout_seconds"])


async def prepare(conn: Any, client: Any, conversation: dict, turn_id: str) -> dict:
    context = tests.context(conn, conversation["id"])
    domain_testing.verify(context)
    workspace = conversation["workspace"]
    files = {**context["pack"]["files"], **context["pack"].get("adapter_files", {})}
    executable = context["pack"].get("executable", [])
    preparation_details: dict = {}

    def progress(text: str, **extra: object) -> None:
        preparation_details.update(extra)
        with transaction(conn, immediate=True):
            event_repo.add_event(
                conn,
                conversation_id=conversation["id"],
                turn_id=turn_id,
                item_id="test-preparation-" + turn_id,
                kind="status",
                payload={
                    "status": "running",
                    "phase": "preparing",
                    "text": text,
                    **preparation_details,
                },
            )

    if context["pack"].get("candidate_id"):
        await knowledge_runtime.check_location(
            client, workspace, context["config"]["executor_binding"]["workspace_root"]
        )
    progress(f"正在准备测试知识包（{len(files)} 个文件）")
    restore = getattr(client, "restore_snapshot", None)
    if restore and not context["pack"].get("binary"):
        restored = await restore(
            workspace,
            files,
            executable,
            on_upload=lambda: progress(f"正在批量同步测试知识包（{len(files)} 个文件）"),
        )
        progress(
            "测试知识包已准备，正在同步工单和输入文件",
            cache_hit=restored["cache_hit"],
            cache_key=restored["cache_key"],
            files=len(files),
        )
    else:
        await client.create_directory(workspace + "/.git")
        for folder in ("attachments", "uploads", "work", "artifacts"):
            await client.create_directory(workspace + "/" + folder)
        for index, (path, text) in enumerate(files.items(), 1):
            await client.create_directory(str(PurePosixPath(workspace, path).parent))
            await client.write_file(workspace + "/" + path, text.encode())
            if index % 25 == 0:
                progress(f"正在准备测试知识包（{index}/{len(files)} 个文件）")
        for path, data in context["pack"].get("binary", {}).items():
            await client.create_directory(str(PurePosixPath(workspace, path).parent))
            await client.write_file(workspace + "/" + path, base64.b64decode(data, validate=True))
        if executable:
            result = await client.exec_command(
                [
                    "chmod",
                    "u+x",
                    "--",
                    *[workspace + "/" + path for path in executable],
                ],
                timeout_ms=30000,
            )
            if result.get("exitCode") != 0:
                raise ValueError("恢复 skill 脚本执行权限失败")
        progress("测试知识包已准备，正在同步工单和输入文件")
    if context["pack"].get("modes"):
        result = await client.exec_command(
            [
                "python3",
                "-c",
                (
                    "import os,json,sys; "
                    "[os.chmod(sys.argv[1]+'/'+p,m) for p,m in json.loads(sys.argv[2]).items()]"
                ),
                workspace,
                json.dumps(context["pack"]["modes"]),
            ],
            timeout_ms=30000,
        )
        if result.get("exitCode") != 0:
            raise ValueError("恢复 Skill 文件权限失败")
    inputs = context["input"]
    existing = machine_repo.remote_paths(conn, conversation["id"])
    for file in inputs["files"]:
        path = file["path"]
        data = base64.b64decode(file["content_base64"])
        await client.write_file(workspace + "/" + path, data)
        if path not in existing:
            with transaction(conn):
                machine_repo.add_file(
                    conn,
                    conversation_id=conversation["id"],
                    turn_id=turn_id,
                    direction="input",
                    source="upload",
                    name=PurePosixPath(path).name,
                    size=len(data),
                    sha256=file["sha256"],
                    remote_path=path,
                )
    issue = inputs["issue"]
    paths = {str(item["id"]): item["local_path"] for item in issue.get("attachments") or []}
    markdown = render_issue_markdown(issue, paths)
    await client.write_file(workspace + "/issue.md", markdown.encode())
    await client.write_file(
        workspace + "/issue.json",
        json.dumps(build_issue_snapshot(issue, paths, markdown), ensure_ascii=False).encode(),
    )
    if context["pack"].get("candidate_id"):
        await check_workspace(conn, client, conversation)
        await knowledge_runtime.check_loaded(
            client,
            workspace,
            context["config"].get("executor_backend", "codex"),
            pack=context["pack"],
        )
    progress("测试输入与知识包准备完成，正在启动模型")
    return context


async def check_workspace(conn: Any, client: Any, conversation: dict) -> None:
    context = tests.context(conn, conversation["id"])
    domain_testing.verify(context)
    if context["pack"].get("candidate_id"):
        await knowledge_runtime.check_location(
            client,
            conversation["workspace"],
            context["config"]["executor_binding"]["workspace_root"],
        )
    files = {**context["pack"]["files"], **context["pack"].get("adapter_files", {})}
    hashes = {path: hashlib.sha256(text.encode()).hexdigest() for path, text in files.items()}
    hashes.update(
        {
            p: hashlib.sha256(base64.b64decode(v, validate=True)).hexdigest()
            for p, v in context["pack"].get("binary", {}).items()
        }
    )
    script = """import hashlib,json,sys,os
from pathlib import Path
root=Path(sys.argv[1])
assert (root/'.git').is_dir() and (root/'issue.json').is_file()
for name,digest in json.loads(sys.argv[2]).items():
    assert hashlib.sha256((root/name).read_bytes()).hexdigest()==digest, name
for name in json.loads(sys.argv[3]):
    assert os.access(root/name,os.X_OK), name
"""
    executable = (
        context["pack"].get("executable", []) if context["pack"].get("candidate_id") else []
    )
    result = await client.exec_command(
        [
            "python3",
            "-c",
            script,
            conversation["workspace"],
            json.dumps(hashes),
            json.dumps(executable),
        ],
        timeout_ms=30000,
    )
    if result.get("exitCode") != 0:
        raise ValueError("原工作目录或 skill 快照不可用，未继续执行；请重新运行测试")
