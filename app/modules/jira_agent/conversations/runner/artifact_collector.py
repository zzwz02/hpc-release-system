"""Artifact download and JIRA comment draft rendering after turn completion."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import posixpath
import sqlite3
from pathlib import Path

from app.core.config import settings
from app.core.db.sqlite import dumps_json, transaction
from app.integrations.agent_runtime import jira_executor
from app.modules.jira_agent.conversations.domain.schema import parse_stored_result
from app.modules.jira_agent.conversations.domain.wiki_markup import (
    comment_quality_warnings,
    render_jira_comment,
)
from app.modules.jira_agent.conversations.repo import (
    conversation_repo,
    event_repo,
    machine_repo,
    turn_repo,
)
from app.modules.jira_agent.conversations.runner import execution_evidence, models
from app.modules.jira_agent.conversations.runner.models import (
    ActiveTurn,
    error_text,
)
from app.modules.jira_agent.shared.domain.config import (
    AgentGroup,
    resolve_workspace_path,
    safe_filename,
)
from app.modules.jira_agent.shared.group_config import conversation_url

logger = logging.getLogger(__name__)


def delivery_state(
    conn: sqlite3.Connection, cid: str, tid: str, status: str, errors: list[dict]
) -> None:
    labels = {
        "collecting": "分析已完成，正在回收交付文件",
        "incomplete": "分析已完成，交付不完整；可单独重试回收文件",
        "complete": "交付文件已全部回收",
    }
    with transaction(conn):
        turn_repo.update_turn(
            conn, tid, delivery_status=status, delivery_errors_json=dumps_json(errors)
        )
        conversation_repo.touch_conversation(conn, cid)
        event_repo.add_event(
            conn,
            conversation_id=cid,
            turn_id=tid,
            kind="delivery",
            item_id=f"delivery:{tid}",
            payload={"status": status, "errors": errors, "text": labels[status]},
        )


async def pull_artifacts(
    conn: sqlite3.Connection, active: ActiveTurn, conversation: dict, result: dict
) -> tuple[list[dict], list[dict]]:
    cid, tid, workspace = conversation["id"], active.turn_id, conversation["workspace"]
    local_dir = Path(settings.jira_agent_data_dir) / cid / tid
    records: list[dict] = []
    errors: list[dict] = []
    seen: set[str] = set()
    pulled = {
        record["remote_path"]: record
        for record in machine_repo.list_files(conn, cid)
        if record["turn_id"] == tid and record["source"] == "artifact"
    }
    for path in result.get("artifacts") or []:
        remote = resolve_workspace_path(workspace, path)
        if remote is None:
            errors.append({"path": path, "error": "产物路径不在工作目录内"})
            continue
        if remote in seen:
            continue
        seen.add(remote)
        relative = posixpath.relpath(remote, workspace)
        previous = pulled.get(relative)
        try:
            if previous:
                local = Path(previous["local_path"])
                if (
                    local.is_file()
                    and hashlib.sha256(local.read_bytes()).hexdigest() == previous["sha256"]
                ):
                    records.append(previous)
                    continue
            data = await active.client.read_file(remote)  # type: ignore[union-attr]
            if len(data) > models.ARTIFACT_MAX_BYTES:
                errors.append({"path": path, "error": "文件超过 10 MiB，请提供大小合规的交付文件"})
                continue
            local_dir.mkdir(parents=True, exist_ok=True)
            name = safe_filename(posixpath.basename(remote))
            local = local_dir / name
            index = 1
            while local.exists():
                local = local_dir / f"{index}-{name}"
                index += 1
            local.write_bytes(data)
            with transaction(conn):
                if previous:
                    record = machine_repo.update_artifact(
                        conn,
                        previous["id"],
                        local_path=str(local),
                        size=len(data),
                        sha256=hashlib.sha256(data).hexdigest(),
                    )
                else:
                    record = machine_repo.add_file(
                        conn,
                        conversation_id=cid,
                        turn_id=tid,
                        direction="output",
                        source="artifact",
                        name=name,
                        size=len(data),
                        sha256=hashlib.sha256(data).hexdigest(),
                        local_path=str(local),
                        remote_path=relative,
                    )
                records.append(record)
        except Exception as exc:
            errors.append({"path": path, "error": f"产物回收失败：{error_text(exc)}"})
    if isinstance(active.client, jira_executor.AntigravityClient):
        try:
            record, missing = await execution_evidence.collect(conn, active.client, conversation, tid, local_dir)
            if record:
                records.append(record)
            errors.extend(missing)
        except Exception as exc:
            errors.append({"path": "execution-evidence.zip", "error": f"证据回收失败：{error_text(exc)}"})
    return records, errors


async def deliver_result(
    conn: sqlite3.Connection,
    active: ActiveTurn,
    group: AgentGroup,
    conversation: dict,
    turn: dict,
    result: dict,
) -> None:
    try:
        _, errors = await pull_artifacts(conn, active, conversation, result)
        body = render_jira_comment(
            group=group,
            result=result,
            turn_seq=turn["seq"],
            owner=conversation["owner"],
            conversation_url=conversation_url(conversation["id"]),
            patches=[],
        )
        warnings = comment_quality_warnings(result, body)
        if warnings:
            with transaction(conn):
                event_repo.add_event(
                    conn,
                    conversation_id=conversation["id"],
                    turn_id=turn["id"],
                    kind="status",
                    payload={
                        "status": "completed",
                        "text": "；".join(warnings),
                        "comment_quality_warnings": warnings,
                    },
                    item_id=f"comment-quality:{turn['id']}",
                )
    except asyncio.CancelledError:
        delivery_state(
            conn,
            conversation["id"],
            turn["id"],
            "incomplete",
            [{"path": "", "error": "文件回收中断，请重试"}],
        )
        raise
    except Exception as exc:
        logger.exception("JIRA agent delivery %s failed", turn["id"])
        delivery_state(
            conn,
            conversation["id"],
            turn["id"],
            "incomplete",
            [{"path": "", "error": error_text(exc)}],
        )
        return
    # Analysis only renders a draft. Publication requires an explicit reviewed send.
    with transaction(conn):
        turn_repo.update_turn(
            conn,
            turn["id"],
            post_comment=0,
            comment_status="",
            comment_body=body,
            comment_error="",
        )
        delivery_state(
            conn,
            conversation["id"],
            turn["id"],
            "incomplete" if errors else "complete",
            errors,
        )
        if not errors:
            event_repo.add_event(
                conn,
                conversation_id=conversation["id"],
                turn_id=turn["id"],
                kind="jira_comment",
                item_id=f"comment-skipped:{turn['id']}",
                payload={"status": "skipped"},
            )


async def retry_delivery(
    conn: sqlite3.Connection, group: AgentGroup, conversation: dict, turn: dict
) -> None:
    active = ActiveTurn(
        turn_id=turn["id"],
        conversation_id=conversation["id"],
        group=group.name,
        workspace=conversation["workspace"],
        phase="finishing",
    )
    group = jira_executor.for_conversation(group, conversation)
    active.client = jira_executor.create_client(group, workspace=conversation["workspace"])
    try:
        try:
            await active.client.connect()
        except Exception as exc:
            delivery_state(
                conn,
                conversation["id"],
                turn["id"],
                "incomplete",
                [{"path": "", "error": error_text(exc)}],
            )
            return
        result = parse_stored_result(turn["result_json"])
        await deliver_result(conn, active, group, conversation, turn, result)
    finally:
        await active.client.close()
        latest = turn_repo.get_turn(conn, turn["id"])
        if latest and latest["delivery_status"] == "collecting":
            delivery_state(
                conn,
                conversation["id"],
                turn["id"],
                "incomplete",
                [{"path": "", "error": "文件回收中断，请重试"}],
            )
