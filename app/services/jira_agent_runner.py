"""Queue scheduling and Codex turn execution for JIRA agent conversations.

Runs inside the website process (single uvicorn worker).  The database queue
is authoritative; this module keeps the live app-server connections of the
turns currently running so that steer / interrupt can reach them.

Per group (one app-server host) at most ``MAX_CONCURRENT`` turns run at once;
queued turns start in FIFO order.  Machine-level resource locks (GPUs on
C/D/E) are a convention of the group's knowledge pack on the host, not here.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import logging
import posixpath
import time
import urllib.error
from dataclasses import dataclass, field
from pathlib import Path

from app import runtime_config
from app.config import settings
from app.db.connection import transaction
from app.db.jira_agent_connection import connect_jira_agent
from app.domain import jira_agent as domain
from app.domain import jira_execution, jira_testing
from app.domain.jira_usage import codex_usage
from app.integrations import jira
from app.integrations import jira_executor
from app.integrations.codex_app_server import CodexAppServerClient, CodexAppServerError, CodexTransportError
from app.repositories import jira_agent_repo as repo, jira_testing_repo
from app.repositories import jira_usage_repo
from app.services import jira_testing_execution
from app.repositories.base import dumps_json
from app.services import jira_agent_evidence, jira_agent_models
from app.timeutil import BEIJING_TZ, beijing_now, beijing_timestamp

logger = logging.getLogger(__name__)

_OUTPUT_LIMIT = 20_000
_ARTIFACT_MAX_BYTES = 10 * 1024 * 1024
_INTERRUPT_GRACE_SECONDS = 60
_SCAN_SECONDS = 5.0
# Shared budget for website recovery; server-side willRetry stays server-side.
_RECOVERY_LIMIT = 2
_RECOVERY_BACKOFF_SECONDS = 2.0
_GLM_COMPACTION_SECONDS = 15 * 60

_STOP_TEXT = {
    "user": "已由用户取消",
    "closed": "对话已关闭，本轮已中断",
}


def open_db():
    return connect_jira_agent(settings.jira_agent_database_url)


def load_groups() -> dict[str, domain.AgentGroup]:
    from app.services.jira_agent_connections import attach
    return attach(domain.groups_from_sections(*runtime_config.agent_execution_sections()))


def conversation_url(conversation_id: str) -> str:
    base = runtime_config.section("site").get("PUBLIC_BASE_URL", "").rstrip("/")
    return f"{base}/jira-agent?conversation={conversation_id}" if base else ""


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            body = ""
        return f"HTTP {exc.code} {exc.reason} {body}".strip()
    return str(exc) or type(exc).__name__


def _parse_timestamp(value: str) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _deadline(turn: dict, group: domain.AgentGroup) -> float:
    """Monotonic deadline of a turn; the limit counts from dequeue, also across restarts."""
    started = _parse_timestamp(turn["started_at"])
    elapsed = max(0.0, (beijing_now() - started).total_seconds()) if started else 0.0
    return time.monotonic() + group.turn_timeout_seconds - elapsed


def _event(conn, conversation_id: str, turn_id: str, kind: str, payload: dict, item_id: str = "") -> None:
    with transaction(conn):
        repo.add_event(
            conn,
            conversation_id=conversation_id,
            turn_id=turn_id,
            kind=kind,
            payload=payload,
            item_id=item_id,
        )


@dataclass
class ActiveTurn:
    turn_id: str
    conversation_id: str
    group: str
    workspace: str
    # preparing → starting → running → finishing; after a restart: recovering → running → finishing
    phase: str = "preparing"
    client: CodexAppServerClient | None = None
    thread_id: str = ""
    codex_turn_id: str = ""
    stop_reason: str = ""  # "", "user", "closed", "timeout"
    task: asyncio.Task | None = None
    # machines this turn may use, and the one its commands show it on
    machine_targets: tuple[str, ...] = ()
    machine_used: str = ""
    machines_used: tuple[str, ...] = ()
    failure_kind: str = ""
    output_schema: dict = field(default_factory=lambda: domain.RESULT_SCHEMA)
    result_schema: dict | None = None
    submitted_result: str = ""
    compaction_started: float = 0.0


# The website runs one worker. This prevents manual retry and recovery from
# racing in that worker; the durable ready -> sending claim is the crash boundary.
_POSTING: set[str] = set()


async def post_turn_comment(conn, turn_id: str) -> dict:
    """Publish once, or reconcile an uncertain send without repeating the POST."""
    if turn_id in _POSTING:
        return repo.get_turn(conn, turn_id)
    _POSTING.add(turn_id)
    try:
        turn = repo.get_turn(conn, turn_id)
        if (not turn["post_comment"] or turn["comment_status"] not in ("pending", "failed")
                or turn["status"] != "completed" or turn["delivery_status"] not in ("", "complete")):
            return turn
        conversation = repo.get_conversation(conn, turn["conversation_id"])
        if conversation["source_kind"] == "test":
            with transaction(conn):
                repo.update_turn(conn, turn_id, post_comment=0, comment_status="")
            return repo.get_turn(conn, turn_id)
        publication = repo.comment_publication(conn, turn_id)
        if publication is None:
            # Before this migration, pending/failed did not distinguish an
            # unsent request from a POST accepted by Jira. Never assume it did.
            with transaction(conn):
                publication = repo.prepare_comment(conn, turn_id, turn["comment_body"], legacy=True)
        if publication["manual"] and conn.execute(
                "SELECT 1 FROM jira_agent_comment_uploads WHERE turn_id=? AND state!='posted'", (turn_id,)).fetchone():
            return turn
        if not publication["manual"] and publication["state"] in {"ready", "rejected"}:
            return turn
        state, comment_id, error = publication["state"], publication["comment_id"], ""
        if state in {"sending", "uncertain"}:
            try:
                comment_id = await asyncio.to_thread(
                    jira.find_agent_comment, conversation["issue_key"], publication["body"], turn_id,
                )
                if comment_id:
                    state = "posted"
                else:
                    state, error = "uncertain", "尚未找到对应评论；原请求可能仍在处理，请稍后核对。未再次发送。"
            except Exception as exc:
                state, error = "uncertain", _error_text(exc)
        elif state in {"ready", "rejected"}:
            with transaction(conn):
                # Re-read user choice immediately before the irreversible I/O.
                latest = repo.get_turn(conn, turn_id)
                if not latest["post_comment"]:
                    return latest
                claimed = conn.execute(
                    "UPDATE jira_agent_comment_publications SET state = 'sending', updated_at = ? "
                    "WHERE turn_id = ? AND state IN ('ready', 'rejected')",
                    (beijing_timestamp(), turn_id),
                ).rowcount
            if not claimed:
                return repo.get_turn(conn, turn_id)
            try:
                comment_id = await asyncio.to_thread(jira.add_comment, conversation["issue_key"], publication["body"])
                if not comment_id:
                    raise ValueError("JIRA 未返回评论 ID")
                state = "posted"
            except Exception as exc:
                # Timeouts, connection loss, HTTP 408/5xx and malformed success
                # responses are ambiguous. A known rejection is safe to retry.
                rejected = isinstance(exc, urllib.error.HTTPError) and exc.code in {400, 401, 403, 404, 405, 413, 415, 422, 429}
                state, error = ("rejected" if rejected else "uncertain"), _error_text(exc)
        status = "posted" if state == "posted" else "failed"
        if state == "uncertain":
            error = "发布结果待确认：" + error
        with transaction(conn):
            repo.set_comment_publication(conn, turn_id, state, comment_id=comment_id, error=error)
            repo.update_turn(conn, turn_id, comment_status=status, comment_id=comment_id, comment_error=error)
            repo.add_event(conn, conversation_id=conversation["id"], turn_id=turn_id,
                           kind="jira_comment", item_id=f"comment-publication:{turn_id}",
                           payload={"status": "uncertain" if state == "uncertain" else status,
                                    "comment_id": comment_id, "error": error})
        return repo.get_turn(conn, turn_id)
    finally:
        _POSTING.discard(turn_id)


class JiraAgentRunner:
    def __init__(self) -> None:
        self._active: dict[str, ActiveTurn] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wakeup: asyncio.Event | None = None
        self._loop_task: asyncio.Task | None = None
        self._background: set[asyncio.Task] = set()

    # ── lifecycle ─────────────────────────────────────────────

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wakeup = asyncio.Event()
        groups = load_groups()
        conn = open_db()
        try:
            with transaction(conn):
                conn.execute("UPDATE jira_skill_updates SET status='uncertain',error='网站重启，请核对更新结果' WHERE status='updating'")
            # Interrupted file transfers retain the completed analysis and can
            # be retried explicitly without resuming a model turn.
            for turn in repo.collecting_deliveries(conn):
                self._delivery_state(conn, turn["conversation_id"], turn["id"], "incomplete", [
                    {"path": "", "error": "网站在文件回收期间停止，请重试回收文件"},
                ])
            for turn in repo.running_turns(conn):
                self._recover(conn, turn, groups)
            # Restart does not authorize external writes. Keep the frozen intent for manual reconciliation.
            with transaction(conn):
                for turn in repo.pending_comment_turns(conn):
                    repo.update_turn(conn, turn["id"], comment_status="failed", comment_error="网站重启，发送结果待核对，请手动重试")
        finally:
            conn.close()
        self._loop_task = asyncio.create_task(self._schedule_loop())

    def _recover(self, conn, turn: dict, groups: dict[str, domain.AgentGroup]) -> None:
        """Pick up a turn a previous process left running (see _reattach)."""
        conversation = repo.get_conversation(conn, turn["conversation_id"])
        cid, tid = conversation["id"], turn["id"]
        group = groups.get(conversation["agent_group"])
        closed = conversation["status"] != "open"
        if group is None or (closed and not conversation["thread_id"]):
            if group is None:
                status = "interrupted"
                error = f"网站重启后找不到数字员工组 {conversation['agent_group']}（release_system.conf）"
            else:  # closed before any turn could reach the app-server
                status, error = "cancelled", _STOP_TEXT["closed"]
            with transaction(conn):
                repo.update_turn(
                    conn, tid, status=status, error=error, finished_at=beijing_timestamp()
                )
                repo.add_event(
                    conn, conversation_id=cid, turn_id=tid,
                    kind="status", payload={"status": status, "text": error},
                )
            return
        if not conversation["thread_id"]:
            # No thread yet, so no turn can have reached the app-server.
            text = "网站重启，本轮尚未开始，已重新排队"
            with transaction(conn):
                if repo.requeue_turn(conn, tid):
                    repo.add_event(
                        conn, conversation_id=cid, turn_id=tid,
                        kind="status", payload={"status": "queued", "text": text},
                    )
            return
        active = ActiveTurn(
            turn_id=tid, conversation_id=cid, group=group.name,
            workspace=conversation["workspace"], phase="recovering",
        )
        if closed:
            active.stop_reason = "closed"
        self._active[tid] = active
        active.task = asyncio.create_task(self._run_turn(active, group, recover=True))

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def stop(self) -> None:
        tasks = [t for t in (self._loop_task, *(a.task for a in self._active.values())) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, *self._background, return_exceptions=True)
        self._loop_task = None
        self._loop = None

    def wake(self) -> None:
        if self._loop is None or self._wakeup is None:
            return
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is self._loop:
            self._wakeup.set()
        else:
            self._loop.call_soon_threadsafe(self._wakeup.set)

    # ── scheduling ────────────────────────────────────────────

    async def _schedule_loop(self) -> None:
        assert self._wakeup is not None
        while True:
            self._wakeup.clear()
            try:
                self._schedule_once()
            except Exception:
                logger.exception("JIRA agent scheduling failed")
            try:
                await asyncio.wait_for(self._wakeup.wait(), _SCAN_SECONDS)
            except asyncio.TimeoutError:
                pass

    def running_count(self, group: str) -> int:
        return sum(1 for active in self._active.values() if active.group == group)

    def _schedule_once(self) -> None:
        groups = load_groups()
        conn = open_db()
        try:
            for group_name in repo.queued_groups(conn):
                group = groups.get(group_name)
                if group is None:
                    for turn in repo.queued_turns(conn, group_name):
                        error = f"未配置数字员工组 {group_name}（release_system.conf）"
                        with transaction(conn):
                            if repo.cancel_queued_turn(conn, turn["id"], error):
                                repo.update_turn(conn, turn["id"], status="failed")
                                repo.add_event(
                                    conn, conversation_id=turn["conversation_id"], turn_id=turn["id"],
                                    kind="error", payload={"status": "failed", "text": error},
                                )
                    continue
                running = self.running_count(group_name)
                for turn in repo.queued_turns(conn, group_name):
                    if running >= group.max_concurrent:
                        break
                    conversation = repo.get_conversation(conn, turn["conversation_id"])
                    if conversation["status"] != "open":  # closing cancels queued turns; stay safe
                        with transaction(conn):
                            if repo.cancel_queued_turn(conn, turn["id"], _STOP_TEXT["closed"]):
                                repo.add_event(
                                    conn, conversation_id=conversation["id"], turn_id=turn["id"],
                                    kind="status",
                                    payload={"status": "cancelled", "text": _STOP_TEXT["closed"]},
                                )
                        continue
                    if conversation["source_kind"] == "test" and not jira_testing_repo.can_schedule(conn, conversation["id"]):
                        continue
                    from app.services import jira_skill_updates
                    with transaction(conn, immediate=True):
                        endpoint = json.loads(conversation.get("executor_binding_json") or "{}").get("endpoint") or group.endpoint
                        if jira_skill_updates.busy(conn, endpoint):
                            continue
                        claimed = repo.claim_turn(conn, turn["id"])
                    if not claimed:
                        continue
                    active = ActiveTurn(
                        turn_id=turn["id"],
                        conversation_id=turn["conversation_id"],
                        group=group_name,
                        workspace=conversation["workspace"],
                    )
                    self._active[turn["id"]] = active
                    active.task = asyncio.create_task(self._run_turn(active, group))
                    running += 1
        finally:
            conn.close()

    # ── control from the service layer ───────────────────────

    def active_for_conversation(self, conversation_id: str) -> ActiveTurn | None:
        for active in self._active.values():
            if active.conversation_id == conversation_id:
                return active
        return None

    async def steer(self, active: ActiveTurn, text: str) -> None:
        if active.phase != "running" or active.client is None or active.stop_reason:
            raise CodexAppServerError("本轮不在可接收补充信息的状态")
        await active.client.steer_turn(active.thread_id, active.codex_turn_id, text)

    async def upload_to_active(self, active: ActiveTurn, remote_path: str, data: bytes) -> None:
        if active.client is None:
            raise CodexAppServerError("本轮尚未连接执行服务")
        await active.client.write_file(remote_path, data)

    async def stop_turn(self, turn_id: str, reason: str) -> bool:
        """Interrupt a running turn; False if this process is not running it."""
        active = self._active.get(turn_id)
        if active is None:
            return False
        if active.stop_reason:
            return True
        active.stop_reason = reason
        if active.phase == "running" and active.client is not None:
            await self._interrupt(active)
        elif active.phase == "preparing" and active.task is not None:
            # Nothing is running on the app-server yet; cancelling is safe.
            active.task.cancel()
        # "starting" / "recovering": a turn may already be running on the
        # app-server, so only mark the stop; _run_turn interrupts as soon as
        # the turn id is known.  "finishing": the Codex turn is already over.
        return True

    async def _interrupt(self, active: ActiveTurn) -> None:
        try:
            await active.client.interrupt_turn(active.thread_id, active.codex_turn_id)  # type: ignore[union-attr]
        except CodexAppServerError as exc:
            logger.warning("interrupt of %s failed: %s", active.turn_id, exc)

    def schedule_archive(self, conversation_id: str) -> None:
        if self._loop is None:
            return
        self._spawn(self._archive_thread(conversation_id))

    async def _archive_thread(self, conversation_id: str) -> None:
        """Best effort: archive a closed conversation's thread on the host."""
        active = self.active_for_conversation(conversation_id)
        if active is not None and active.task is not None:
            await asyncio.wait([active.task], timeout=_INTERRUPT_GRACE_SECONDS + 30)
        conn = open_db()
        try:
            conversation = repo.get_conversation(conn, conversation_id)
            if not conversation or not conversation["thread_id"] or conversation["thread_archived"]:
                return
            group = load_groups().get(conversation["agent_group"])
            if group is None:
                return
            try:
                group = jira_executor.for_conversation(group, conversation)
                if group.executor_backend == 'antigravity':
                    # The SSH child ends with its connection. ACP has no archive operation.
                    return
                async with jira_executor.create_client(group) as client:
                    await client.archive_thread(conversation["thread_id"])
            except CodexAppServerError as exc:
                logger.warning("archive thread of %s failed: %s", conversation_id, exc)
                return
            with transaction(conn):
                repo.mark_thread_archived(conn, conversation_id)
        finally:
            conn.close()

    # ── one turn ──────────────────────────────────────────────

    async def _reserve_recovery(self, conn, active: ActiveTurn, deadline: float,
                                reason: str, *, retry_pending: bool = False, result_repair: bool = False) -> bool:
        turn = repo.get_turn(conn, active.turn_id)
        count = turn["recovery_attempts"]
        delay = _RECOVERY_BACKOFF_SECONDS * (count + 1)
        if active.stop_reason or count >= _RECOVERY_LIMIT or time.monotonic() + delay >= deadline:
            return False
        with transaction(conn):
            repo.update_turn(conn, active.turn_id, recovery_attempts=count + 1,
                             **({"retry_pending": 1} if retry_pending else {}))
            repo.add_event(conn, conversation_id=active.conversation_id, turn_id=active.turn_id,
                           item_id=f'result-repair:{active.turn_id}' if result_repair else '',
                           kind="status", payload={"status": "running", "recovery_attempt": count + 1,
                           'codex_turn_id': active.codex_turn_id,
                           "text": f"本轮第 {count + 1} 次恢复：{reason}；沿用原时间预算"})
        active.phase = "recovering"
        await asyncio.sleep(delay)
        return not active.stop_reason and time.monotonic() < deadline

    @staticmethod
    def _tool_free_failure(target: dict) -> bool:
        # A completed tool may have launched a background experiment. Without
        # a job-state contract we must not replay it, even if its exit code is 0.
        return (target.get("status") == "failed" and isinstance(target.get("items"), list)
                and all(item.get("type") in {"reasoning", "agentMessage"} for item in target["items"]))

    @staticmethod
    def _capacity_failure(error: str) -> bool:
        return domain.is_model_capacity_error(error)

    @staticmethod
    def _compaction_state(conn, active: ActiveTurn, **changes) -> dict:
        key = f'compaction-recovery:{active.turn_id}'
        event = repo.event_by_item_id(conn, active.conversation_id, key)
        state = {**(event['payload'] if event else {}), **changes}
        if changes:
            _event(conn, active.conversation_id, active.turn_id, 'status',
                   {'status': 'running', **state}, key)
        return state

    @staticmethod
    def _rollout_compaction_started(text: str, not_before: float) -> float:
        """Recover a missed start from Codex's persisted compaction output only."""
        started = 0.0
        for line in text.splitlines():
            try:
                item = json.loads(line)
                timestamp = dt.datetime.fromisoformat(item['timestamp']).timestamp()
            except (ValueError, KeyError, TypeError):
                continue  # tail may start in the middle of a JSON record
            if timestamp < not_before:
                continue
            if item.get('type') == 'response_item':
                if (item.get('metadata') or {}).get('compaction_output'):
                    started = started or timestamp
                else:
                    started = 0.0  # ordinary work resumed
            elif item.get('type') == 'compacted' or (
                item.get('type') == 'event_msg'
                and (item.get('payload') or {}).get('type') in ('task_started', 'task_complete', 'turn_aborted')
            ):
                started = 0.0
        return started

    async def _recover_compaction(self, conn, active: ActiveTurn, group: domain.AgentGroup,
                                  conversation: dict, deadline: float) -> tuple[str, str, str]:
        """Retry only compaction, once per business turn. Never replay original input."""
        conversation = repo.get_conversation(conn, active.conversation_id)
        active.thread_id = conversation['thread_id']
        active.phase = 'starting'
        state = self._compaction_state(conn, active)
        thread = await active.client.resume_thread(active.thread_id)
        turns = await active.client.list_turns(active.thread_id)
        if not turns:
            raise CodexAppServerError('无法核对压缩恢复状态，未启动新任务')
        latest = turns[0]
        if state['phase'] == 'interrupting':
            if latest['id'] != state['source_turn_id']:
                raise CodexAppServerError('压缩恢复时远端轮次已改变，未启动新任务')
            active.codex_turn_id = latest['id']
            # A normal completion racing the deadline must still be delivered.
            if latest['status'] == 'completed':
                self._compaction_state(conn, active, phase='done', text='本轮已完成，继续回收结果')
                return await self._reattach(conn, active, group, conversation, deadline)
            await self._stop_leftover_turn(conn, active, thread)
            latest = (await active.client.list_turns(active.thread_id))[0]
            if latest['id'] != active.codex_turn_id or latest['status'] == 'inProgress':
                raise CodexAppServerError('未确认原轮次停止，未重试压缩')
            if active.stop_reason or time.monotonic() >= deadline:
                active.stop_reason = active.stop_reason or 'timeout'
                return 'interrupted', '', ''
            if state.get('attempted'):
                self._compaction_state(conn, active, phase='failed')
                return 'failed', '上下文压缩再次超时；本轮已使用一次自动恢复，已有记录和产物保留', ''
            state = self._compaction_state(conn, active, phase='requested', attempted=True,
                started=time.time(), completed=False, text='压缩超时，正在重试（1/1）')
            # Persist intent first. If the acknowledgement is lost, reconcile;
            # never send this request twice after reconnect/restart.
            await active.client.request('thread/compact/start', {'threadId': active.thread_id})
            turns = await active.client.list_turns(active.thread_id)
            latest = turns[0]
        if state['phase'] == 'requested':
            end = min(deadline, time.monotonic() + _INTERRUPT_GRACE_SECONDS)
            while latest['id'] == state['source_turn_id'] and time.monotonic() < end:
                await asyncio.sleep(_SCAN_SECONDS)
                latest = (await active.client.list_turns(active.thread_id))[0]
            if (latest['id'] == state['source_turn_id']
                    or (latest.get('startedAt') or 0) < int(state['started'])):
                raise CodexAppServerError('无法确认压缩请求是否执行，未重复发送')
            state = self._compaction_state(conn, active, phase='compacting', remote_turn_id=latest['id'])
        if state['phase'] == 'compacting':
            if latest['id'] != state['remote_turn_id']:
                raise CodexAppServerError('压缩轮次与记录不一致，未继续执行')
            active.codex_turn_id = latest['id']
            with transaction(conn):
                repo.update_turn(conn, active.turn_id, codex_turn_id=latest['id'])
            if latest['status'] == 'inProgress':
                status, error, _ = await self._consume(conn, active, group, deadline, compaction_only=True)
            else:
                # The persisted checkpoint also covers a completion missed on disconnect.
                confirmed = state.get('completed') or any(i.get('type') == 'contextCompaction' for i in latest.get('items', []))
                status = 'compacted' if latest['status'] == 'completed' and not latest.get('error') and confirmed else 'failed'
                error = '未确认压缩成功，已有记录和产物保留'
            if status == 'compaction_timeout':
                thread = await active.client.resume_thread(active.thread_id)
                await self._stop_leftover_turn(conn, active, thread)
                status, error = 'failed', '上下文压缩重试超时，已有记录和产物保留'
            if status != 'compacted':
                self._compaction_state(conn, active, phase='failed')
                active.failure_kind = 'model'
                return status, error or '上下文压缩重试失败，已有记录和产物保留', ''
            state = self._compaction_state(conn, active, phase='ready', text='压缩完成，准备继续处理原任务')
        if state['phase'] == 'resuming':
            # The continuation may have been accepted before its reply was saved.
            if latest['id'] == state['remote_turn_id'] or (latest.get('startedAt') or 0) < int(state['resume_started']):
                raise CodexAppServerError('无法确认续办请求是否执行，未重复启动任务')
            with transaction(conn):
                repo.update_turn(conn, active.turn_id, codex_turn_id=latest['id'])
                self._compaction_state(conn, active, phase='done', remote_turn_id=latest['id'])
            return await self._reattach(conn, active, group, conversation, deadline)
        self._compaction_state(conn, active, phase='resuming', resume_started=time.time())
        active.compaction_started = 0
        return await self._start_retry(conn, active, group, conversation, deadline, compacted=True)

    async def _execute_with_recovery(self, conn, active: ActiveTurn, group: domain.AgentGroup,
                                     conversation: dict, deadline: float, run) -> tuple[str, str, str]:
        while True:
            try:
                if active.client is None:
                    active.client = jira_executor.create_client(group, workspace=conversation["workspace"],
                                                       conversation_id=active.conversation_id, website_turn_id=active.turn_id,
                                                       test_workspace=conversation['source_kind'] == 'test',
                                                       dynamic_tools=group.executor_backend == 'codex',
                                                       open_timeout=max(.1, min(15, deadline - time.monotonic())))
                    if group.executor_backend != 'antigravity' or run != self._reattach:
                        await active.client.connect()
                compact = self._compaction_state(conn, active)
                if compact.get('phase') in ('interrupting', 'requested', 'compacting', 'ready', 'resuming'):
                    result = await self._recover_compaction(conn, active, group, conversation, deadline)
                else:
                    if run == self._start:
                        # No remote turn exists yet: keep input merging and early
                        # cancellation available after a pre-start reconnect.
                        active.phase = "preparing"
                    result = await run(conn, active, group, conversation, deadline)
                status, error, _ = result
                if status == 'compaction_timeout':
                    continue
                if status == 'completed':
                    try:
                        if active.result_schema is not None and not result[2]:
                            raise ValueError('本轮未通过 submit_result 提交有效结论')
                        domain.parse_result(result[2], schema=active.output_schema)
                    except ValueError as exc:
                        reason = f'结论校验失败：{exc}'
                        if (not active.stop_reason
                                and not repo.event_by_item_id(conn, active.conversation_id, f'result-repair:{active.turn_id}')
                                and await self._reserve_recovery(conn, active, deadline,
                                    reason + '；仅补交已有结论，不重新执行任务', retry_pending=True, result_repair=True)):
                            conversation = repo.get_conversation(conn, active.conversation_id)
                            run = self._reattach
                            continue
                        if active.stop_reason:
                            return 'interrupted', '', ''
                        active.failure_kind = 'response'
                        return 'failed', reason + '；已有记录和产物保留', ''
                if status != "failed" or not self._capacity_failure(error) or active.stop_reason:
                    return result
                if group.executor_backend == 'antigravity':
                    # ACP doesn't certify that a failed prompt never ran a tool.
                    return result
                # The final failed notification (not an intermediate willRetry)
                # must agree with a complete remote snapshot before a new start.
                thread = await active.client.resume_thread(active.thread_id)
                latest = await active.client.list_turns(active.thread_id)
                safe = (latest and latest[0].get("id") == active.codex_turn_id
                        and (thread.get("status") or {}).get("type") == "idle"
                        and self._tool_free_failure(latest[0]))
                if not safe or not await self._reserve_recovery(
                    conn, active, deadline, "模型容量不足，已确认尚未执行工具", retry_pending=True,
                ):
                    return ("interrupted", "", "") if active.stop_reason else result
                conversation = repo.get_conversation(conn, active.conversation_id)
                run = self._reattach
            except CodexTransportError:
                phase = active.phase
                if not await self._reserve_recovery(conn, active, deadline, "连接中断，先核对远端执行状态"):
                    raise
                if active.client is not None:
                    await active.client.close()
                active.client = None
                conversation = repo.get_conversation(conn, active.conversation_id)
                run = (self._reattach if conversation["thread_id"] and phase in {"starting", "running", "recovering"}
                       else self._start)

    async def _start_retry(self, conn, active: ActiveTurn, group: domain.AgentGroup,
                           conversation: dict, deadline: float, *, compacted: bool = False) -> tuple[str, str, str]:
        if active.stop_reason or time.monotonic() >= deadline:
            active.stop_reason = active.stop_reason or "timeout"
            return "interrupted", "", ""
        config = (jira_testing_repo.context(conn, conversation["id"])["config"]
                  if conversation["source_kind"] == "test" else {})
        saved = repo.get_turn(conn, active.turn_id)
        result_only = repo.event_by_item_id(conn, active.conversation_id, f'result-repair:{active.turn_id}')
        prompt = (
            '上下文压缩已完成，继续本线程原任务。先核对已有进程、证据和产物，接着完成未完成的工作，'
            '不要从头重跑实验。原时间预算和机器授权继续有效。'
            if compacted else
            '上一轮已经结束，但未成功提交结构化结果。本轮仅补交已有结果：依据已保存的报告和证据，'
            '不要重新调查、实验、下载或修改报告。按本轮结果格式修正下方校验错误，填写全部必填字段；'
            '不要为通过校验改变事实或删去真实的协助请求。'
            'artifacts 必须是相对于工作目录的实际文件路径，保留 artifacts/ 等真实目录前缀。'
            if result_only else
            '这是同一业务轮次的容量故障恢复，不是用户新增轮次。继续处理本线程已收到的要求和补充；'
            '先核对已有任务及产物状态，不重复启动实验。原时间预算和机器授权继续有效。'
        )
        if result_only and not compacted:
            prompt += '\n校验反馈：\n' + result_only['payload']['text']
        active.phase = "starting"
        turn = await active.client.start_turn(
            active.thread_id,
            prompt + '\n' + domain.COMMENT_INSTRUCTIONS
            + (domain.RESULT_TOOL_INSTRUCTIONS if active.result_schema is not None else ""),
            output_schema=None if active.result_schema is not None else config.get("output_schema", domain.RESULT_SCHEMA),
            model=saved["model"] or config.get("model", group.model),
            effort=saved["effort"] or config.get("effort", ""),
        )
        active.codex_turn_id = turn["id"]
        with transaction(conn):
            repo.update_turn(conn, active.turn_id, codex_turn_id=turn["id"], retry_pending=0)
            repo.add_event(conn, conversation_id=active.conversation_id, turn_id=active.turn_id, kind="status",
                           payload={"status": "running", "text": "已恢复本轮执行", "codex_turn_id": turn["id"]})
            if compacted:
                self._compaction_state(conn, active, phase='done', remote_turn_id=turn['id'],
                                       text='压缩完成，继续处理原任务')
        active.phase = "running"
        if active.stop_reason:
            await self._interrupt(active)
        return await self._consume(conn, active, group, deadline)

    async def _run_turn(
        self, active: ActiveTurn, group: domain.AgentGroup, *, recover: bool = False
    ) -> None:
        conn = open_db()
        final_status, error = "failed", ""
        cancelled = False
        cid, tid = active.conversation_id, active.turn_id
        try:
            conversation = repo.get_conversation(conn, cid)
            group = jira_executor.for_conversation(group, conversation)
            group = jira_testing_execution.group_for(conn, conversation, group)
            active.output_schema = (jira_testing_repo.context(conn, cid)['config']['output_schema']
                                    if conversation['source_kind'] == 'test' else domain.RESULT_SCHEMA)
            if repo.event_by_item_id(conn, cid, f"result-tool:{conversation['thread_id']}"):
                active.result_schema = active.output_schema
            if conversation["source_kind"] == "test" and not conversation.get("execution_config_json"):
                historical = jira_testing_repo.context(conn, cid)["config"]
                conversation["execution_config_json"] = dumps_json(jira_execution.normalize(machine=historical.get("machine", "")))
                conversation["execution_snapshot_json"] = dumps_json(jira_execution.legacy_snapshot(historical.get("machine", ""), historical.get("machines", [])))
            active.machine_targets = (
                jira_testing_repo.machine_targets(conn, cid) if conversation["source_kind"] == "test"
                else tuple(t["target"] for t in jira_execution.configuration(conversation)["targets"])
                if jira_execution.configuration(conversation)["mode"] == "custom"
                else tuple(m["ssh_target"] for m in repo.list_machines(conn, group.name))
            )
            saved_snapshot = json.loads(repo.get_turn(conn, tid).get("execution_snapshot_json") or "{}")
            if (recover or repo.get_turn(conn, tid)['resume_from']) and saved_snapshot:
                active.machine_targets = tuple(saved_snapshot.get("available_targets", []))
            active.machine_used = ""
            active.machines_used = tuple(json.loads(repo.get_turn(conn, tid).get("machines_used_json", "[]")))
            deadline = _deadline(repo.get_turn(conn, tid), group)
            if recover:
                text, run = "网站已重启，正在重新连接执行服务查看本轮", self._reattach
            elif conversation['source_kind'] == 'test' and repo.get_turn(conn, tid)['resume_from']:
                active.phase = 'recovering'
                text = ("正在恢复测试，核对原任务及工作目录" if conversation['thread_id'] else
                        "正在重试启动，沿用原测试输入和配置")
                run = self._resume_test
            else:
                text, run = f"开始执行（{group.display_name}）", self._start
            _event(conn, cid, tid, "status", {"status": "running", "text": text})
            status, turn_error, final_text = await self._execute_with_recovery(
                conn, active, group, conversation, deadline, run,
            )
            turn = repo.get_turn(conn, tid)
            active.phase = "finishing"
            if status == "requeue" and active.stop_reason:
                # Never started, but cancelled or closed meanwhile: do not run it.
                final_status, error = "cancelled", _STOP_TEXT.get(active.stop_reason, "已中断")
            elif status == "requeue":
                final_status, error = "queued", turn_error
            elif status == "completed":
                try:
                    if active.result_schema is not None and not final_text:
                        raise ValueError('本轮未通过 submit_result 提交有效结论，请继续处理')
                    result = domain.parse_result(final_text, schema=active.output_schema)
                except ValueError:
                    active.failure_kind = 'response'
                    raise
                await self._finish_completed(conn, active, group, conversation, turn, result)
                final_status = "completed"
            elif status == "interrupted":
                if active.stop_reason == "timeout":
                    final_status, error = "failed", f"超过 {group.turn_timeout_seconds} 秒限时，已中断"
                elif active.stop_reason:
                    final_status, error = "cancelled", _STOP_TEXT.get(active.stop_reason, "已中断")
                elif group.executor_backend == 'antigravity' and turn_error:
                    final_status, error = 'interrupted', turn_error
                elif recover:
                    final_status = "interrupted"
                    error = (
                        "网站重启期间远端本轮已中断（执行服务可能重启过）；"
                        "发送消息可继续处理"
                    )
                else:
                    final_status, error = "interrupted", "远端本轮被中断"
            else:
                error = turn_error or "远端本轮执行失败"
        except asyncio.CancelledError:
            cancelled = True
            if repo.get_turn(conn, tid)["status"] == "completed":
                final_status = "completed"
            elif active.stop_reason:
                final_status, error = "cancelled", _STOP_TEXT.get(active.stop_reason, "已中断")
            elif active.phase == "preparing":
                final_status, error = "queued", "网站停止，本轮尚未开始，重启后重新排队"
            else:
                # The turn keeps running on the app-server without this
                # connection; the next start re-attaches to it.
                final_status, error = "running", "网站停止；本轮仍在执行服务上运行，重启后重新接管"
        except Exception as exc:
            logger.exception("JIRA agent turn %s failed", tid)
            error = _error_text(exc)
            if isinstance(exc, CodexAppServerError) and active.phase in ('starting', 'running', 'recovering'):
                active.failure_kind = 'model'
            if repo.get_turn(conn, tid)["status"] == "completed":
                # A local write after a remote POST may fail. Preserve the
                # completed analysis and durable publication intent for recovery.
                final_status = "completed"
            elif active.stop_reason in _STOP_TEXT:
                final_status = "cancelled"
                error = f"{_STOP_TEXT[active.stop_reason]}（{error}）"
            elif isinstance(exc, CodexAppServerError) and not repo.get_conversation(conn, cid)['thread_id']:
                active.failure_kind = 'startup'
                error = f"执行服务启动失败，尚未取得会话 ID（{error}）；可重试启动"
            elif active.phase == "recovering" and not repo.get_turn(conn, tid)['resume_from']:
                final_status = "interrupted"
                context = '网站重启后未能重新接管本轮' if recover else '连接中断后未能恢复本轮'
                error = f"{context}（{error}）；发送消息可继续处理"
        finally:
            if active.client is not None:
                await active.client.close()
            try:
                if final_status == "queued":
                    with transaction(conn):
                        if repo.requeue_turn(conn, tid):
                            repo.add_event(conn, conversation_id=cid, turn_id=tid, kind="status",
                                           payload={"status": "queued", "text": error})
                elif final_status == "running":
                    if repo.get_turn(conn, tid)["status"] == "running":
                        _event(conn, cid, tid, "status", {"status": "running", "text": error})
                elif final_status != "completed":
                    with transaction(conn):
                        repo.update_turn(
                            conn, tid, status=final_status, error=error, finished_at=beijing_timestamp(),
                            failure_kind=active.failure_kind if not active.stop_reason else ''
                        )
                        repo.add_event(
                            conn, conversation_id=cid, turn_id=tid,
                            kind="error" if final_status == "failed" else "status",
                            payload={"status": final_status, "text": error},
                        )
            finally:
                conn.close()
                self._active.pop(tid, None)
                self.wake()
        if cancelled:
            raise asyncio.CancelledError

    async def _start(
        self, conn, active: ActiveTurn, group: domain.AgentGroup, conversation: dict,
        deadline: float,
    ) -> tuple[str, str, str]:
        """Sync inputs, start or resume the thread, start the turn and consume it."""
        cid, tid = active.conversation_id, active.turn_id
        from app.services import jira_agent_preflight as preflight
        turn = repo.get_turn(conn, tid)
        first_execution = turn['seq'] == 1 or (conversation['source_kind'] == 'test' and
            not any(t['codex_turn_id'] for t in repo.list_turns(conn, cid)))
        snapshot = await preflight.refresh(group, conversation, first_turn=first_execution)
        active.machine_targets = tuple(snapshot["available_targets"])
        with transaction(conn):
            repo.update_turn(conn, tid, execution_snapshot_json=dumps_json(snapshot))
            if jira_execution.configuration(conversation)["mode"] == "custom":
                repo.add_event(conn, conversation_id=cid, turn_id=tid, kind="environment_check", payload=snapshot)
        if active.stop_reason or time.monotonic() >= deadline:
            return "interrupted", "", ""
        test = None
        if conversation["source_kind"] == "test":
            test = await jira_testing_execution.prepare(conn, active.client, conversation, tid)
            issue, uploaded = test["input"]["issue"], []
        else:
            issue = await asyncio.to_thread(
                jira.get_issue_snapshot, conversation["issue_key"],
                timeout_seconds=max(0, deadline - time.monotonic()),
            )
            uploaded = await self._sync_inputs(conn, active, conversation, issue)

        turn = repo.get_turn(conn, tid)
        provider = conversation["model_provider"]
        # Resolve old rows from their original thread, not today's default.
        if not provider and conversation["thread_id"]:
            thread = await active.client.resume_thread(conversation["thread_id"])
            provider = thread["effective_model_provider"]
        catalog = await jira_agent_models.read_catalog(active.client, group)
        provider = provider or catalog.default_provider
        model, effort = catalog.select(
            provider, test["config"]["model"] if test else turn["model"],
            test["config"]["effort"] if test else turn["effort"],
        )
        config = jira_agent_models.thread_config(group, provider)
        if group.executor_backend == 'codex' and provider == 'metax':
            if conversation['thread_id'] and active.result_schema is None:
                raise ValueError('此 MetaX 旧对话未注册结果提交工具，请新建对话后继续处理；原记录和产物保留')
            active.result_schema = test['config']['output_schema'] if test else domain.RESULT_SCHEMA
        with transaction(conn):
            repo.bind_model_provider(conn, cid, provider)
            repo.update_turn(conn, tid, model=model, effort=effort)

        if conversation["thread_id"]:
            active.thread_id = conversation["thread_id"]
            thread = await active.client.resume_thread(  # type: ignore[union-attr]
                active.thread_id, model=model, model_provider=provider, config=config,
            )
        else:
            thread = await active.client.start_thread(  # type: ignore[union-attr]
                cwd=conversation["workspace"],
                developer_instructions=(test["config"]["instructions"].replace("/TEST_WORKSPACE", conversation["workspace"])
                    if test else domain.developer_instructions(
                        group, conversation["issue_key"], conversation["workspace"]
                    )) + (domain.RESULT_TOOL_INSTRUCTIONS if active.result_schema is not None else ""),
                model=model,
                model_provider=provider,
                config=config,
                service_name="release-system-jira-agent",
                tools=[{'type': 'function', 'name': 'submit_result', 'description': 'Submit the final task result after completing and verifying the work.',
                        'inputSchema': domain.result_tool_schema(active.result_schema), 'deferLoading': False}] if active.result_schema is not None else None,
            )
            active.thread_id = thread["id"]
            with transaction(conn):
                repo.set_thread_id(conn, cid, thread["id"])
                if active.result_schema is not None:
                    repo.add_event(conn, conversation_id=cid, turn_id=tid, kind='metadata',
                                   item_id=f"result-tool:{thread['id']}",
                                   payload={'arguments_format': 'flat-v1'})

        if thread["effective_model_provider"] != provider:
            raise CodexAppServerError("实际 thread 的服务商与本对话不一致，请新建对话，未发送模型请求")
        await self._stop_leftover_turn(conn, active, thread)
        active.phase = "starting"
        turn = repo.get_turn(conn, tid)  # re-read: messages may have been merged
        machine = conversation["machine"]
        previous = [item for item in repo.list_turns(conn, cid)
                    if item["seq"] < turn["seq"] and item["result_json"]]
        previous = previous[-1] if previous else {}
        previous_result = domain.parse_stored_result(previous["result_json"]) if previous else {}
        previous_summary = domain.continuation_result(previous_result)
        prompt = domain.build_turn_prompt(
            trigger=turn["trigger"],
            seq=turn["seq"],
            issue=issue,
            owner=conversation["owner"],
            created_by=turn["created_by"],
            input_text=turn["input_text"],
            uploaded=uploaded,
            machine_text=jira_execution.instructions(jira_execution.configuration(conversation), snapshot),
            previous_result=dumps_json(previous_summary) if previous_summary else "",
            previous_comment=previous.get("comment_body", "") if previous.get("comment_status") == "posted" else "",
        )
        if active.stop_reason or time.monotonic() >= deadline:
            active.stop_reason = active.stop_reason or "timeout"
            return "interrupted", "", ""
        heading = "本轮执行机器" if jira_execution.configuration(conversation)["mode"] == "auto" else "出队环境复核"
        codex_turn = await active.client.start_turn(  # type: ignore[union-attr]
            active.thread_id, (test["config"]["prompt"] if test else prompt) + f"\n\n{heading}（以此为准）：\n" +
                             jira_execution.instructions(jira_execution.configuration(conversation), snapshot)
                             + (domain.RESULT_TOOL_INSTRUCTIONS if active.result_schema is not None else ""),
            output_schema=None if active.result_schema is not None else (test["config"]["output_schema"] if test else domain.RESULT_SCHEMA), model=model,
            effort=effort,
            **({'skill': ('hpc-jira-agent', conversation['workspace'] + '/.agents/skills/hpc-jira-agent/SKILL.md')}
               if test and test['pack'].get('candidate_id') and group.executor_backend == 'codex' else {}),
        )
        active.codex_turn_id = codex_turn["id"]
        active.phase = "running"
        with transaction(conn):
            repo.update_turn(conn, tid, codex_turn_id=codex_turn["id"])
        if active.stop_reason:
            await self._interrupt(active)
        return await self._consume(conn, active, group, deadline)

    async def _resume_test(self, conn, active: ActiveTurn, group: domain.AgentGroup,
                           conversation: dict, deadline: float) -> tuple[str, str, str]:
        """Continue an explicitly requested test attempt without replaying its inputs."""
        active.phase = 'recovering'
        saved = repo.get_turn(conn, active.turn_id)
        previous = repo.get_turn(conn, saved['resume_from'])
        if not previous or previous['conversation_id'] != conversation['id']:
            raise ValueError('原对话不可恢复，请重新运行测试')
        startup_retry = jira_testing.recovery_action(previous, '', conversation['status'],
            has_remote_turn=any(t['codex_turn_id'] for t in repo.list_turns(conn, conversation['id']))) == 'start'
        if not conversation['thread_id']:
            if not startup_retry:
                raise ValueError('原会话缺失且无法确认尚未执行，未重试启动')
            active.phase = 'preparing'
            return await self._start(conn, active, group, conversation, deadline)
        if group.executor_backend == 'codex' and conversation['model_provider'] == 'metax' and active.result_schema is None:
            raise ValueError('此 MetaX 旧测试未注册结果提交工具，请重新运行测试')
        if saved['codex_turn_id']:
            return await self._reattach(conn, active, group, conversation, deadline)
        active.thread_id = conversation['thread_id']
        try:
            thread = await active.client.resume_thread(
                active.thread_id, model=saved['model'], model_provider=conversation['model_provider'],
                config=jira_agent_models.thread_config(group, conversation['model_provider']))
            try:
                latest = await active.client.list_turns(active.thread_id)
            except CodexAppServerError as exc:
                if startup_retry and 'not materialized' in str(exc).casefold():
                    latest = []  # Codex has no turns before the first user prompt.
                else:
                    raise
        except CodexAppServerError as exc:
            if any(text in str(exc).casefold() for text in ('not found', 'no such file', 'not materialized')):
                raise ValueError('原对话不可用，请重新运行测试') from exc
            raise
        if thread['effective_model_provider'] != conversation['model_provider']:
            raise ValueError('原模型服务商已改变，请重新运行测试')
        target = next(iter(latest), None)
        if not target:
            # A website restart may occur after a startup retry created its
            # session but before it sent any model prompt. Reuse that empty
            # session only after checking that no previous experiment exists.
            if startup_retry and (thread.get('status') or {}).get('type') == 'idle':
                active.phase = 'preparing'
                return await self._start(conn, active, group, conversation, deadline)
            raise ValueError('原对话执行记录不可用，请重新运行测试')
        same = self._is_this_turn(target, previous)
        # A failed resume may never have sent a remote prompt. Follow only its
        # explicit ancestry, stopping at the first known native turn. Prefer
        # that identity to a same-second timestamp match for this new attempt.
        visited = {saved['id'], previous['id']}
        while not same and not previous['codex_turn_id'] and previous['resume_from']:
            ancestor = repo.get_turn(conn, previous['resume_from'])
            if not ancestor or ancestor['id'] in visited or ancestor['conversation_id'] != conversation['id']:
                raise ValueError('恢复记录无法核对，未启动新的执行')
            visited.add(ancestor['id'])
            previous = ancestor
            same = self._is_this_turn(target, previous)
        accepted = not same and self._is_this_turn(target, saved)
        if not same and not accepted:
            raise ValueError('远端对话已有其他轮次，无法确认恢复位置，请重新运行测试')
        await jira_testing_execution.check_workspace(conn, active.client, conversation)
        status = target.get('status')
        # A lost start reply or a still-running old attempt must be adopted, never replayed.
        adopt = accepted or status == 'inProgress'
        if same and status == 'completed' and previous['failure_kind'] != 'response':
            if active.result_schema is not None:
                adopt = bool(repo.event_by_item_id(conn, active.conversation_id, f"submitted-result:{target['id']}"))
            else:
                messages = [item.get('text', '') for item in target.get('items', []) if item.get('type') == 'agentMessage']
                try:
                    domain.parse_result(messages[-1] if messages else '', schema=active.output_schema)
                    adopt = True
                except ValueError:
                    pass
        if adopt:
            with transaction(conn):
                repo.update_turn(conn, active.turn_id, codex_turn_id=target['id'])
            return await self._reattach(conn, active, group, conversation, deadline)
        if status not in ('failed', 'interrupted', 'completed') or (thread.get('status') or {}).get('type') != 'idle':
            raise ValueError('远端执行状态尚未确定，未启动新的执行')
        if active.stop_reason or time.monotonic() >= deadline:
            active.stop_reason = active.stop_reason or 'timeout'
            return 'interrupted', '', ''
        config = jira_testing_repo.context(conn, conversation['id'])['config']
        # Use the error attached to this native turn, not a later reconnect-only
        # failure (timestamps alone can match attempts within the same second).
        failure = next((turn for turn in reversed(repo.list_turns(conn, conversation['id']))
                        if turn['codex_turn_id'] == target['id'] and turn['error']), previous)
        prompt = (
            '本次测试尚未完成，现按用户要求继续执行。沿用原任务、输入和机器范围；'
            '先核对已有实验和产物，接着完成原任务，不重复启动仍在运行的实验。\n'
            '上次执行结束信息（用于核对现场）：\n' + str(failure['error'] or '未记录具体原因') + '\n'
        )
        if failure['failure_kind'] == 'response':
            prompt += (
                '若已有结论和实验产物，只修正上述错误涉及的结论字段及必要的产物引用，'
                '复用已有证据，不重复已完成的实验。不要仅复制旧结论，'
                '也不要为通过校验改变事实或删去真实的协助请求。\n'
            )
        active.phase = 'starting'
        turn = await active.client.start_turn(
            active.thread_id, prompt + domain.COMMENT_INSTRUCTIONS
            + (domain.RESULT_TOOL_INSTRUCTIONS if active.result_schema is not None else ""),
            model=saved['model'], effort=saved['effort'],
            output_schema=None if active.result_schema is not None else config['output_schema'])
        active.codex_turn_id = turn['id']
        with transaction(conn):
            repo.update_turn(conn, active.turn_id, codex_turn_id=turn['id'])
        active.phase = 'running'
        if active.stop_reason:
            await self._interrupt(active)
        return await self._consume(conn, active, group, deadline)

    async def _reattach(
        self, conn, active: ActiveTurn, group: domain.AgentGroup, conversation: dict,
        deadline: float,
    ) -> tuple[str, str, str]:
        """Resume the thread of a turn a previous process left running.

        Verified against codex app-server 0.153: a turn keeps running when its
        client disconnects, and a connection that resumes the thread receives
        the rest of its notifications.  If the app-server itself restarted, the
        turn is reported as interrupted.  Returns (status, error, final text);
        status "requeue" means the turn never reached the app-server.
        """
        cid, tid = active.conversation_id, active.turn_id
        turn = repo.get_turn(conn, tid)
        if conversation['source_kind'] == 'test' and turn['resume_from'] and not turn['codex_turn_id']:
            if group.executor_backend == 'antigravity':
                await active.client.connect()
            return await self._resume_test(conn, active, group, conversation, deadline)
        active.thread_id = conversation["thread_id"]
        provider = conversation["model_provider"]
        thread = await active.client.resume_thread(  # type: ignore[union-attr]
            active.thread_id, model=turn["model"] if provider else "", model_provider=provider,
            config=jira_agent_models.thread_config(group, provider),
            **({'receipt_only': True} if group.executor_backend == 'antigravity' else {}),
        )
        with transaction(conn):
            repo.bind_model_provider(conn, cid, thread["effective_model_provider"])
        latest = await active.client.list_turns(active.thread_id)  # type: ignore[union-attr]
        if turn["retry_pending"] and not latest:
            return "failed", "无法核对远端恢复尝试，未启动新实验", ""
        if turn["retry_pending"] and latest:
            if latest[0].get("id") == turn["codex_turn_id"]:
                repair = repo.event_by_item_id(conn, cid, f'result-repair:{tid}')
                result_only = (repair
                               and repair['payload']['codex_turn_id'] == turn['codex_turn_id']
                               and latest[0].get('status') == 'completed')
                if ((thread.get("status") or {}).get("type") == "idle"
                        and (self._tool_free_failure(latest[0]) or result_only)):
                    return await self._start_retry(conn, active, group, conversation, deadline)
                return "failed", "恢复前远端状态与已记录的失败不一致，未启动重复实验", ""
            # A retry was accepted before the website persisted the new id.
            if self._is_this_turn(latest[0], {**turn, "codex_turn_id": ""}):
                with transaction(conn):
                    repo.update_turn(conn, tid, codex_turn_id=latest[0]["id"], retry_pending=0)
                turn = repo.get_turn(conn, tid)
            else:
                return "failed", "无法确认远端恢复尝试的身份，未启动新实验", ""
        target = latest[0] if latest and self._is_this_turn(latest[0], turn) else None
        if target is None:
            if group.executor_backend == 'antigravity' and turn['codex_turn_id']:
                return 'interrupted', '未找到本轮 ACP 完成记录，请核对现场后续办', ''
            return "requeue", "网站重启，本轮尚未在执行服务上开始，已重新排队", ""
        active.codex_turn_id = target["id"]
        with transaction(conn):
            jira_usage_repo.save(conn, cid, active.thread_id, target['id'], target.get('sessionUsage'),
                                 finalized=target.get('status') != 'inProgress')
        submission = repo.event_by_item_id(conn, cid, f"submitted-result:{active.codex_turn_id}")
        active.submitted_result = dumps_json(submission['payload']['result']) if submission else ""
        if turn["codex_turn_id"] != target["id"]:
            with transaction(conn):
                repo.update_turn(conn, tid, codex_turn_id=target["id"])

        final_text = ""
        progressed = False
        compact = repo.event_by_item_id(conn, cid, f'compaction:{active.codex_turn_id}')
        for item in target.get("items") or []:  # backfill what happened while the site was down
            # Completed compactions appear in snapshots; match this attempt,
            # since the same turn may also contain older compactions.
            if (compact and not compact['payload'].get('completed')
                    and ((item.get('type') == 'contextCompaction'
                          and item.get('id') == compact['payload'].get('item_id'))
                         or (item.get('type') in ('commandExecution', 'fileChange', 'agentMessage')
                             and not repo.event_by_item_id(conn, cid, item.get('id', ''))))):
                progressed = True
            text = self._record_item(conn, active, item, True)
            if text is not None:
                final_text = text
        active.compaction_started = (compact['payload']['started']
            if compact and not compact['payload'].get('completed') and not progressed else 0)
        if compact and progressed:
            _event(conn, cid, tid, 'status', {'status': 'running', 'text': '上下文压缩完成，继续执行',
                   'started': 0, 'completed': True}, f'compaction:{active.codex_turn_id}')
        status = target.get("status")
        thread_active = (thread.get("status") or {}).get("type") == "active"
        if status != "inProgress" or not thread_active:
            text = "本轮已在网站重启期间结束，正在收尾"
            _event(conn, cid, tid, "status", {"status": "running", "text": text})
            if status not in ("completed", "failed", "interrupted"):
                status = "interrupted"  # left inProgress by an app-server that restarted
            if status in ('failed', 'interrupted'):
                active.failure_kind = 'response' if target.get('failure_kind') == 'response' else 'model'
            return status, ((target.get("error") or {}).get("message") or ""), (active.submitted_result if active.result_schema is not None else final_text)

        if (not active.compaction_started and thread.get('path') and target.get('startedAt')
                and getattr(group, 'executor_backend', 'codex') == 'codex'
                and turn['model'].lower().startswith('glm-')):
            # Codex 0.162 omits an ongoing compaction from turns/list. Read a
            # bounded tail once on reattach, not the full conversation or logs.
            try:
                tail = await active.client.exec_command(
                    ['tail', '-c', '1048576', '--', thread['path']], timeout_ms=5000)
            except CodexAppServerError as exc:
                # This optional checkpoint must not prevent reattachment.
                tail = {'stderr': _error_text(exc)}
            if tail.get('exitCode') == 0:
                active.compaction_started = self._rollout_compaction_started(
                    tail.get('stdout', ''), target['startedAt'])
                if active.compaction_started:
                    _event(conn, cid, tid, 'status', {'status': 'running',
                           'text': '接管时发现未完成的上下文压缩，已恢复计时',
                           'started': active.compaction_started, 'completed': False},
                           f'compaction:{active.codex_turn_id}')
            else:
                logger.warning('Cannot inspect compaction checkpoint for %s: %s', tid, tail.get('stderr', ''))

        active.phase = "running"
        text = "已重新接管执行服务上仍在运行的本轮"
        _event(conn, cid, tid, "status", {"status": "running", "text": text})
        if active.stop_reason:
            await self._interrupt(active)
        return await self._consume(conn, active, group, deadline, final_text)

    @staticmethod
    def _is_this_turn(codex_turn: dict, turn: dict) -> bool:
        if turn["codex_turn_id"]:
            return codex_turn.get("id") == turn["codex_turn_id"]
        if 'websiteTurnId' in codex_turn:
            return codex_turn['websiteTurnId'] == turn['id']
        # Stopped while turn/start was in flight: the turn is ours if the
        # app-server started it after this turn left the queue.
        claimed = _parse_timestamp(turn["started_at"])
        started_at = codex_turn.get("startedAt")
        if not (claimed and started_at):
            return False
        return started_at >= claimed.replace(tzinfo=BEIJING_TZ).timestamp()

    async def _stop_leftover_turn(self, conn, active: ActiveTurn, thread: dict) -> None:
        """Interrupt a turn still running on the thread from an abandoned run.

        turn/start on an active thread does not start a new turn: the
        app-server merges the input into the running one.
        """
        if (thread.get("status") or {}).get("type") != "active":
            return
        client, cid, tid = active.client, active.conversation_id, active.turn_id
        turns = await client.list_turns(active.thread_id, items_view="notLoaded")  # type: ignore[union-attr]
        leftover = next((t for t in turns if t.get("status") == "inProgress"), None)
        if leftover is None:
            return
        text = "执行服务上本对话还有未结束的上一轮，先中断它"
        _event(conn, cid, tid, "status", {"status": "running", "text": text})
        try:
            await client.interrupt_turn(active.thread_id, leftover["id"])  # type: ignore[union-attr]
        except CodexAppServerError as exc:  # it may have just finished
            logger.warning("interrupt of leftover turn %s failed: %s", leftover["id"], exc)
        deadline = time.monotonic() + _INTERRUPT_GRACE_SECONDS
        while time.monotonic() < deadline:
            message = await client.next_event(timeout=_SCAN_SECONDS)  # type: ignore[union-attr]
            if message and message.get("method") == "turn/completed":
                if ((message.get("params") or {}).get("turn") or {}).get("id") == leftover["id"]:
                    return
        raise CodexAppServerError("执行服务上的上一轮未能在限时内中断，请稍后再发送")

    async def _sync_inputs(self, conn, active: ActiveTurn, conversation: dict, issue: dict) -> list[str]:
        """Write issue.md, new JIRA attachments and pending uploads to the workspace."""
        client, cid, tid = active.client, conversation["id"], active.turn_id
        workspace = conversation["workspace"]
        for sub in ("attachments", "uploads", "work", "artifacts"):
            await client.create_directory(f"{workspace}/{sub}")  # type: ignore[union-attr]

        attachment_paths = repo.jira_attachment_paths(conn, cid)
        used = repo.remote_paths(conn, cid)
        for att in issue.get("attachments") or []:
            if att["id"] in attachment_paths:
                continue
            rel = self._unique_rel("attachments", domain.safe_filename(att["filename"]), used, att["id"])
            try:
                data = await asyncio.to_thread(jira.download_attachment, att["content_url"])
            except Exception as exc:
                attachment_paths[att["id"]] = f"下载失败：{_error_text(exc)}"
                _event(conn, cid, tid, "error", {"text": f"附件 {att['filename']} 下载失败：{_error_text(exc)}"})
                continue
            await client.write_file(f"{workspace}/{rel}", data)  # type: ignore[union-attr]
            with transaction(conn):
                repo.add_file(
                    conn, conversation_id=cid, turn_id=tid, direction="input", source="jira",
                    source_ref=att["id"], name=att["filename"], size=len(data),
                    sha256=hashlib.sha256(data).hexdigest(), remote_path=rel,
                )
            attachment_paths[att["id"]] = rel
        markdown = domain.render_issue_markdown(issue, attachment_paths)
        await client.write_file(f"{workspace}/issue.md", markdown.encode("utf-8"))  # type: ignore[union-attr]
        snapshot = domain.build_issue_snapshot(issue, attachment_paths, markdown)
        await client.write_file(  # type: ignore[union-attr]
            f"{workspace}/issue.json", json.dumps(snapshot, ensure_ascii=False).encode("utf-8"),
        )
        acquisition = issue.get("acquisition") or {}
        if acquisition.get("status") != "complete":
            incomplete = [name for name, part in (acquisition.get("parts") or {}).items()
                          if part.get("status") != "complete"]
            _event(conn, cid, tid, "status", {"status": "running",
                   "text": "工单材料采集不完整，已保留可用内容与缺失原因：" + ", ".join(incomplete)})

        uploaded: list[str] = []
        for record in repo.pending_uploads(conn, cid):
            data = Path(record["local_path"]).read_bytes()
            rel = self._unique_rel("uploads", domain.safe_filename(record["name"]), used, record["id"])
            await client.write_file(f"{workspace}/{rel}", data)  # type: ignore[union-attr]
            with transaction(conn):
                repo.set_file_remote_path(conn, record["id"], rel)
            uploaded.append(rel)
        _event(conn, cid, tid, "status", {
            "status": "running",
            "text": f"已同步工单快照、{len(attachment_paths)} 个附件、{len(uploaded)} 个上传文件到 {workspace}",
        })
        return uploaded

    @staticmethod
    def _unique_rel(folder: str, name: str, used: set[str], salt: str) -> str:
        rel = f"{folder}/{name}"
        if rel in used:
            rel = f"{folder}/{salt}-{name}"
        used.add(rel)
        return rel

    async def _submit_result(self, conn, active: ActiveTurn, message: dict) -> None:
        params = message.get('params') or {}
        success = False
        try:
            if (active.result_schema is None or active.stop_reason or params.get('namespace')
                    or params.get('tool') != 'submit_result' or not params.get('callId')
                    or params.get('threadId') != active.thread_id or params.get('turnId') != active.codex_turn_id):
                raise ValueError('该请求不属于正在执行的结果提交任务')
            tool = repo.event_by_item_id(conn, active.conversation_id, f'result-tool:{active.thread_id}')
            flat = bool(tool and tool['payload'].get('arguments_format') == 'flat-v1')
            result = domain.parse_submitted_result(params.get('arguments'), active.result_schema, flat=flat)
            if active.submitted_result and json.loads(active.submitted_result) != result:
                raise ValueError('本轮已经接收结果，请结束本轮，不再修改或重复执行任务')
            if not active.submitted_result:
                # Commit before acknowledgement: reconnect can recover this exact
                # submission even if the reply or completed notification is lost.
                _event(conn, active.conversation_id, active.turn_id, 'tool',
                       {'type': 'submit_result', 'result': result, 'detail': '结构化结论已校验并接收'},
                       f'submitted-result:{active.codex_turn_id}')
                active.submitted_result = dumps_json(result)
            success, text = True, '结果已接收，请结束本轮，不再调用工具。'
        except ValueError as exc:
            text = f'结果未接收：{exc}。请修正参数后重试。'
        await active.client.respond_tool(message['id'], {
            'success': success, 'contentItems': [{'type': 'inputText', 'text': text}],
        })

    async def _consume(
        self, conn, active: ActiveTurn, group: domain.AgentGroup, deadline: float,
        final_text: str = "", *, compaction_only: bool = False,
    ) -> tuple[str, str, str]:
        """Record notifications until turn/completed; returns (status, error, final text)."""
        grace_deadline: float | None = None
        cid, tid = active.conversation_id, active.turn_id
        guarded = getattr(group, 'executor_backend', 'codex') == 'codex' and repo.get_turn(conn, tid)['model'].lower().startswith('glm-')
        if compaction_only:
            active.compaction_started = self._compaction_state(conn, active)['started']
        while True:
            now = time.monotonic()
            if not active.stop_reason and now >= deadline:
                active.stop_reason = "timeout"
                _event(conn, cid, tid, "status", {"status": "running", "text": "已到本轮限时，正在中断"})
                if not compaction_only:
                    await self._interrupt(active)
            if active.stop_reason and grace_deadline is None:
                if compaction_only:
                    await self._interrupt(active)
                grace_deadline = now + _INTERRUPT_GRACE_SECONDS
            if grace_deadline is not None and now >= grace_deadline:
                return "interrupted", "", final_text

            message = await active.client.next_event(timeout=_SCAN_SECONDS) or {}  # type: ignore[union-attr]
            method = message.get("method", "")
            params = message.get("params") or {}
            if method == 'item/tool/call':
                if compaction_only:
                    await active.client.respond_tool(message['id'], {'success': False, 'contentItems': [
                        {'type': 'inputText', 'text': '当前仅进行上下文压缩，不接收业务结果。'}]})
                    continue
                await self._submit_result(conn, active, message)
                continue
            if params.get("threadId") and params["threadId"] != active.thread_id:
                continue
            if params.get("turnId") and params["turnId"] != active.codex_turn_id:
                continue
            if method in ("error", "warning"):
                warning = (params.get("error") or {}).get("message") or params.get("message") or ""
                if domain.is_cybersecurity_risk_warning(warning):
                    _event(conn, cid, tid, "warning", {"text": warning})
            if method in ('thread/tokenUsage/updated', 'session/usage'):
                if params.get('threadId') != active.thread_id or params.get('turnId') != active.codex_turn_id:
                    continue
                usage = codex_usage(params.get('tokenUsage')) if method == 'thread/tokenUsage/updated' else params.get('usage')
                with transaction(conn):
                    jira_usage_repo.save(conn, cid, active.thread_id, active.codex_turn_id, usage)
            elif method in ("item/started", "item/completed"):
                if params.get("turnId") and params["turnId"] != active.codex_turn_id:
                    continue
                item = params.get('item') or {}
                completed = method == 'item/completed'
                if guarded and item.get('type') == 'contextCompaction':
                    if compaction_only:
                        if completed:
                            self._compaction_state(conn, active, completed=True)
                            active.compaction_started = 0
                            grace_deadline = time.monotonic() + _INTERRUPT_GRACE_SECONDS
                    else:
                        active.compaction_started = 0 if completed else active.compaction_started or time.time()
                        _event(conn, cid, tid, 'status', {'status': 'running',
                               'text': '上下文压缩完成' if completed else '正在压缩上下文',
                               'started': active.compaction_started, 'completed': completed,
                               'item_id': item.get('id')},
                               f'compaction:{active.codex_turn_id}')
                elif guarded and not compaction_only and active.compaction_started:
                    # Ordinary work resumed while the site was disconnected.
                    active.compaction_started = 0
                    _event(conn, cid, tid, 'status', {'status': 'running', 'text': '上下文压缩完成，继续执行',
                           'started': 0, 'completed': True}, f'compaction:{active.codex_turn_id}')
                text = None if compaction_only else self._record_item(conn, active, item, completed)
                if text is not None:
                    final_text = text
            elif method == "turn/completed":
                turn = params.get("turn") or {}
                if turn.get("id") != active.codex_turn_id:
                    continue
                with transaction(conn):
                    jira_usage_repo.save(conn, cid, active.thread_id, active.codex_turn_id, turn.get('sessionUsage'))
                    jira_usage_repo.finish(conn, cid, active.thread_id, active.codex_turn_id)
                if turn.get('status') in ('failed', 'interrupted'):
                    active.failure_kind = 'response' if turn.get('failure_kind') == 'response' else 'model'
                if compaction_only and turn.get('status') == 'completed':
                    confirmed = self._compaction_state(conn, active).get('completed')
                    return ('compacted', '', '') if confirmed else ('failed', '压缩轮次结束但未确认压缩成功', '')
                return turn.get("status") or "failed", ((turn.get("error") or {}).get("message") or ""), (active.submitted_result if active.result_schema is not None else final_text)
            elif method == "error" and not params.get("willRetry"):
                _event(conn, cid, tid, "error", {"text": (params.get("error") or {}).get("message", "执行服务错误")})
            elif method == "client/serverRequestRejected":
                _event(conn, cid, tid, "error", {
                    "text": f"app-server 请求了网站不处理的交互 {params.get('method')}，请检查 B 的 approval_policy",
                })
            if (guarded and active.compaction_started and not active.stop_reason
                    and time.time() - active.compaction_started >= _GLM_COMPACTION_SECONDS):
                if not compaction_only:
                    self._compaction_state(conn, active, phase='interrupting',
                        source_turn_id=active.codex_turn_id, text='上下文压缩超时，正在中断当前轮')
                active.failure_kind = 'model'
                return 'compaction_timeout', '上下文压缩超时', ''

    def _record_item(self, conn, active: ActiveTurn, item: dict, completed: bool) -> str | None:
        """Store one thread item as a timeline event; returns agent message text."""
        cid, tid = active.conversation_id, active.turn_id
        kind, item_id = item.get("type", ""), item.get("id", "")
        if kind == "agentMessage":
            if not completed:
                return None
            text = item.get("text") or ""
            try:
                domain.parse_result(text, schema=active.output_schema)
            except ValueError:
                _event(conn, cid, tid, "agent_message", {"text": text, "phase": item.get("phase") or ""}, item_id)
            return text
        if kind == "commandExecution":
            _event(conn, cid, tid, "command", {
                "command": item.get("command") or "",
                "cwd": item.get("cwd") if isinstance(item.get("cwd"), str) else "",
                "status": item.get("status") or "",
                "exit_code": item.get("exitCode"),
                "duration_ms": item.get("durationMs"),
                "output": _clip(item.get("aggregatedOutput") or "", _OUTPUT_LIMIT),
            }, item_id)
            for target in active.machine_targets:
                if domain.detect_machine(item.get("command") or "", (target,)):
                    self._note_machine(conn, active, target)
        elif kind == "fileChange" and completed:
            _event(conn, cid, tid, "file_change", {
                "status": item.get("status") or "",
                "changes": [
                    {
                        "path": change.get("path") or "",
                        "kind": (change.get("kind") or {}).get("type", ""),
                        "diff": _clip(change.get("diff") or "", _OUTPUT_LIMIT),
                    }
                    for change in item.get("changes") or []
                ],
            }, item_id)
        elif kind == "reasoning" and completed:
            parts = [
                part if isinstance(part, str) else str(part.get("text", ""))
                for part in item.get("summary") or []
            ]
            summary = "\n".join(p for p in parts if p).strip()
            if summary:
                _event(conn, cid, tid, "reasoning", {"text": summary}, item_id)
        elif kind == 'acpTool' or (completed and kind not in ("userMessage", "hookPrompt", "contextCompaction")):
            detail = {k: v for k, v in item.items() if k not in ("id", "type")}
            output = detail.pop('output', None) if kind == 'acpTool' else None
            if output:
                jira_agent_evidence.record(Path(settings.jira_agent_data_dir) / cid / tid, item)
            _event(conn, cid, tid, "tool", {
                "type": kind,
                "detail": _clip(json.dumps(detail, ensure_ascii=False), 2000),
                **({'output': _clip(output, _OUTPUT_LIMIT)} if output else {}),
            }, item_id)
        return None

    @staticmethod
    def _note_machine(conn, active: ActiveTurn, machine: str) -> None:
        """Show the machine on the conversation while the turn is still running."""
        if not machine or machine in active.machines_used:
            return
        if machine not in active.machine_targets:
            _event(conn, active.conversation_id, active.turn_id, "status", {"status": "warning", "text": f"结果报告了本轮允许范围之外的机器：{machine}"})
            return
        active.machines_used = (*active.machines_used, machine)
        active.machine_used = machine if len(active.machines_used) == 1 else ""
        with transaction(conn):
            repo.update_turn(conn, active.turn_id, machines_used_json=dumps_json(list(active.machines_used)))
            repo.set_machine_used(conn, active.conversation_id, active.machine_used)

    def _delivery_state(self, conn, cid: str, tid: str, status: str, errors: list[dict]) -> None:
        labels = {
            "collecting": "分析已完成，正在回收交付文件",
            "incomplete": "分析已完成，交付不完整；可单独重试回收文件",
            "complete": "交付文件已全部回收",
        }
        with transaction(conn):
            repo.update_turn(conn, tid, delivery_status=status, delivery_errors_json=dumps_json(errors))
            repo.touch_conversation(conn, cid)
            repo.add_event(conn, conversation_id=cid, turn_id=tid, kind="delivery",
                           item_id=f"delivery:{tid}", payload={"status": status, "errors": errors, "text": labels[status]})

    async def _finish_completed(
        self, conn, active: ActiveTurn, group: domain.AgentGroup,
        conversation: dict, turn: dict, result: dict,
    ) -> None:
        # Persist the analysis before any file I/O; a transfer failure must not
        # discard it or trigger a new model run on restart.
        with transaction(conn):
            repo.update_turn(conn, turn["id"], status="completed", result_json=dumps_json(result),
                             conclusion=result["conclusion"], delivery_status="collecting",
                             finished_at=beijing_timestamp())
            repo.add_event(conn, conversation_id=conversation["id"], turn_id=turn["id"],
                           kind="result", item_id=f"result:{turn['id']}", payload=result)
        self._delivery_state(conn, conversation["id"], turn["id"], "collecting", [])
        reported = result.get("machines_used")
        if not isinstance(reported, list):
            reported = [result.get("machine", "")]
        for target in reported:
            if isinstance(target, str):
                self._note_machine(conn, active, target.strip())
        await self.deliver_result(conn, active, group, conversation, turn, result)

    async def retry_delivery(self, conn, group: domain.AgentGroup, conversation: dict, turn: dict) -> None:
        active = ActiveTurn(turn_id=turn["id"], conversation_id=conversation["id"],
                            group=group.name, workspace=conversation["workspace"], phase="finishing")
        # File methods need no thread/start, thread/resume or turn/start.
        group = jira_executor.for_conversation(group, conversation)
        active.client = jira_executor.create_client(group, workspace=conversation["workspace"])
        try:
            try:
                await active.client.connect()
            except Exception as exc:
                self._delivery_state(conn, conversation["id"], turn["id"], "incomplete",
                                     [{"path": "", "error": _error_text(exc)}])
                return
            result = domain.parse_stored_result(turn["result_json"])
            await self.deliver_result(conn, active, group, conversation, turn, result)
        finally:
            await active.client.close()
            if repo.get_turn(conn, turn["id"])["delivery_status"] == "collecting":
                self._delivery_state(conn, conversation["id"], turn["id"], "incomplete",
                                     [{"path": "", "error": "文件回收中断，请重试"}])

    async def deliver_result(self, conn, active: ActiveTurn, group: domain.AgentGroup,
                             conversation: dict, turn: dict, result: dict) -> None:
        try:
            _, errors = await self._pull_artifacts(conn, active, conversation, result)
            body = domain.render_jira_comment(group=group, result=result, turn_seq=turn["seq"],
                                             owner=conversation["owner"],
                                             conversation_url=conversation_url(conversation["id"]), patches=[])
            warnings = domain.comment_quality_warnings(result, body)
            if warnings:
                _event(conn, conversation["id"], turn["id"], "status",
                       {"status": "completed", "text": "；".join(warnings), "comment_quality_warnings": warnings},
                       item_id=f"comment-quality:{turn['id']}")
        except asyncio.CancelledError:
            self._delivery_state(conn, conversation["id"], turn["id"], "incomplete",
                                 [{"path": "", "error": "文件回收中断，请重试"}])
            raise
        except Exception as exc:
            logger.exception("JIRA agent delivery %s failed", turn["id"])
            self._delivery_state(conn, conversation["id"], turn["id"], "incomplete",
                                 [{"path": "", "error": _error_text(exc)}])
            return
        # Analysis only renders a draft. Publication requires an explicit reviewed send.
        with transaction(conn):
            repo.update_turn(conn, turn["id"], post_comment=0, comment_status="",
                             comment_body=body, comment_error="")
            self._delivery_state(conn, conversation["id"], turn["id"], "incomplete" if errors else "complete", errors)
            if not errors:
                repo.add_event(conn, conversation_id=conversation["id"], turn_id=turn["id"], kind="jira_comment",
                               item_id=f"comment-skipped:{turn['id']}", payload={"status": "skipped"})

    async def _pull_artifacts(self, conn, active: ActiveTurn, conversation: dict, result: dict) -> tuple[list[dict], list[dict]]:
        cid, tid, workspace = conversation["id"], active.turn_id, conversation["workspace"]
        local_dir = Path(settings.jira_agent_data_dir) / cid / tid
        records: list[dict] = []
        errors: list[dict] = []
        seen: set[str] = set()
        pulled = {record["remote_path"]: record for record in repo.list_files(conn, cid)
                  if record["turn_id"] == tid and record["source"] == "artifact"}
        for path in result.get("artifacts") or []:
            remote = domain.resolve_workspace_path(workspace, path)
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
                    if local.is_file() and hashlib.sha256(local.read_bytes()).hexdigest() == previous["sha256"]:
                        records.append(previous)
                        continue
                data = await active.client.read_file(remote)  # type: ignore[union-attr]
                if len(data) > _ARTIFACT_MAX_BYTES:
                    errors.append({"path": path, "error": "文件超过 10 MiB，请提供大小合规的交付文件"})
                    continue
                local_dir.mkdir(parents=True, exist_ok=True)
                name = domain.safe_filename(posixpath.basename(remote))
                local = local_dir / name
                index = 1
                while local.exists():
                    local = local_dir / f"{index}-{name}"
                    index += 1
                local.write_bytes(data)
                with transaction(conn):
                    if previous:
                        record = repo.update_artifact(conn, previous["id"], local_path=str(local), size=len(data),
                                                      sha256=hashlib.sha256(data).hexdigest())
                    else:
                        record = repo.add_file(conn, conversation_id=cid, turn_id=tid, direction="output", source="artifact",
                                               name=name, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                                               local_path=str(local), remote_path=relative)
                    records.append(record)
            except Exception as exc:
                errors.append({"path": path, "error": f"产物回收失败：{_error_text(exc)}"})
        if isinstance(active.client, jira_executor.AntigravityClient):
            try:
                record, missing = await jira_agent_evidence.collect(
                    conn, active.client, conversation, tid, local_dir)
                if record:
                    records.append(record)
                errors.extend(missing)
            except Exception as exc:
                errors.append({'path': 'execution-evidence.zip', 'error': f'证据回收失败：{_error_text(exc)}'})
        return records, errors


runner = JiraAgentRunner()


async def check_health() -> list[dict]:
    """Connect + initialize against every configured group's app-server."""
    from app.services.jira_agent_service import execution_group
    report = []
    for group in load_groups().values():
        entry = {
            "group": group.name,
            "display_name": group.display_name,
            "ws_url": group.endpoint,
            "executor_backend": group.executor_backend,
            "max_concurrent": group.max_concurrent,
            "running": runner.running_count(group.name),
            "ok": False,
            "error": "",
        }
        try:
            group = execution_group({'role': 'RM'}, group)
            entry.update(ws_url=group.endpoint, executor_backend=group.executor_backend)
            async with jira_executor.create_client(
                group, open_timeout=5, request_timeout=10
            ) as client:
                if group.executor_backend == 'antigravity':
                    await client.check_ready()
                entry["ok"] = True
        except (CodexAppServerError, ValueError) as exc:
            entry["error"] = str(exc)
        report.append(entry)
    return report
