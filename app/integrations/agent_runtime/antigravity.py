"""Adapt Antigravity's ACP stdio sessions to the website's executor interface."""
import asyncio
import contextlib
import json
import os
import posixpath
import re
import shlex
import stat
import tempfile
import time
from pathlib import Path, PurePosixPath
from uuid import uuid4

import asyncssh

from app.integrations.agent_runtime.result_schema import check as check_result_schema
from app.integrations.agent_runtime.antigravity_ssh import ExecutorSSH
from app.integrations.agent_runtime.codex_app_server import CodexAppServerError, CodexTransportError


# Match literal absolute paths. Only these listing commands can receive an
# unattended ACP approval. Shell expansion and link traversal stay outside it.
_LS_PATH = r"""(?:/[\w./+,@:%=-]*|'/[\w ./+,@:%=-]*'|"/[\w ./+,@:%=-]*")"""
_LS_COMMAND = re.compile(
    rf'(?:ls|/bin/ls|/usr/bin/ls)(?:[ \t]+-[1aAdhltr]+)*(?:[ \t]+--)?'
    rf'(?P<paths>(?:[ \t]+{_LS_PATH})+)(?:[ \t]+2(?:>&1|>/dev/null))?'
)
_ISSUE_LOADER = '/.agents/skills/hpc-jira-agent/modules/jira-evidence/scripts/load_issue.py'
_USAGE_READER = Path(__file__).with_name('antigravity_usage.py').read_text(encoding='utf-8')
_USAGE_INTERVAL = 30  # Bound transcript reads while an ACP turn streams tool updates.


def _listing_paths(raw):
    """Return all operands of a workspace listing, or no paths for other commands."""
    if set(raw) - {'CommandLine', 'Cwd', 'WaitMsBeforeAsync', 'toolSummary', 'SafeToAutoRun'}:
        return ()
    command = raw.get('CommandLine')
    if not isinstance(command, str) or len(command) > 8192:
        return ()
    command = re.sub(r'[ \t]*\|\|[ \t]*true\Z', '', command.strip(' \t'))
    paths = []
    for clause in command.split('&&'):
        match = _LS_COMMAND.fullmatch(clause.strip(' \t'))
        if not match:
            return ()
        paths.extend(shlex.split(match['paths']))
    if raw.get('Cwd'):
        paths.append(raw['Cwd'])
    if len(paths) > 64 or not all(isinstance(p, str) for p in paths):
        return ()
    return tuple(dict.fromkeys(paths))


def _final_json(text, schema):
    # ACP may stream a progress sentence and the final reply consecutively.
    # Start at the first document boundary so a second document or trailing
    # prose fails validation instead of replacing an earlier result.
    start = re.search(r'(?m)^[ \t]*(?=[{\[]|```)', text)
    if start:
        text = text[start.start():].strip()
    if text.startswith('```'):
        opening, newline, body = text.partition('\n')
        if newline and opening.strip().lower() in ('```', '```json') and body.endswith('```'):
            text = body[:-3].strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f'Antigravity 最终回复不是有效 JSON（第 {exc.lineno} 行，第 {exc.colno} 列）') from exc
    try:
        check_result_schema(value, schema)
    except ValueError as exc:
        raise ValueError(f'Antigravity 本轮最终回复未通过 JSON 校验：{exc}') from exc
    return text


def _option(session, category):
    return next((o for o in session.get('configOptions', [])
                 if o.get('category', o.get('id')) == category), {})


def _values(option):
    # ACP permits both ungrouped choices and named option groups.
    return {entry['value']: entry.get('name') or entry['value']
            for group in option.get('options', []) for entry in group.get('options', [group])
            if isinstance(entry.get('value'), str)}


def _models(session):
    model = _option(session, 'model')
    thought = _option(session, 'thought_level')
    choices, levels = _values(model), _values(thought)
    legacy = session.get('models') or {}
    variants = {m['modelId']: m['name'] for m in legacy.get('availableModels', [])}
    current = model.get('currentValue') or legacy.get('currentModelId')
    models = []
    for key, name in (choices or variants).items():
        # thought_level describes the current model. The same session advertises
        # fully qualified per-model variants for the other models.
        efforts = (levels if key == current else
                   {v: label for v, label in levels.items() if f'{key}-{v}' in variants})
        default = thought.get('currentValue') if key == current and efforts else 'default'
        if default == 'default':
            efforts = {'default': '使用模型默认档位', **efforts}
        models.append({'model': key, 'displayName': name, 'isDefault': key == current,
                       'defaultReasoningEffort': default, 'supportedReasoningEfforts': [
                           {'reasoningEffort': value, 'description': label} for value, label in efforts.items()]})
    if not any(m['isDefault'] for m in models):
        raise CodexAppServerError('Antigravity 没有公布可用的当前模型，请检查容器登录状态')
    return current, models


class AntigravityClient(ExecutorSSH):
    supports_steer = False

    def __init__(self, group, credential_dir, *, workspace='', state_path=None, website_turn_id='',
                 test_workspace=False, open_timeout=15, request_timeout=60, **kwargs):
        super().__init__(group.endpoint, credential_dir, workspace or group.workspace_root,
                         group.ssh_key_path + '.pub' if group.ssh_key_path else '', open_timeout)
        self.endpoint = group.endpoint
        self.workspace = workspace or group.workspace_root
        self.pack_root = posixpath.dirname(group.workspace_root)
        self.knowledge_root = self.workspace if test_workspace else self.pack_root
        self.state_path, self.website_turn_id = state_path, website_turn_id
        self.request_timeout = request_timeout
        self.process = self.prompt_task = None
        self.capabilities = {}
        self.session = {}
        self.session_id = ''
        self.disposable = False
        self.sequence = 0
        self.state = {}
        self.cancelling = self.cancel_on_update = False
        self.cancel_timer = None

    async def close(self):
        if self.cancel_timer:
            self.cancel_timer.cancel()
        if self.prompt_task and not self.prompt_task.done():
            self.prompt_task.cancel()
            await asyncio.gather(self.prompt_task, return_exceptions=True)
        if self.process:
            if self.disposable and 'close' in self.capabilities.get('sessionCapabilities', {}):
                with contextlib.suppress(CodexAppServerError, TimeoutError):
                    await asyncio.wait_for(self._rpc('session/close', {'sessionId': self.session_id}), 2)
            self.process.close()
            self.process = None
        await super().close()

    async def _send(self, payload):
        try:
            self.process.stdin.write(json.dumps({'jsonrpc': '2.0', **payload}, ensure_ascii=False) + '\n')
            await self.process.stdin.drain()
        except (OSError, asyncssh.Error) as exc:
            raise CodexTransportError('Antigravity ACP 连接中断') from exc

    async def _tool_in_scope(self, tool):
        raw = tool.get('rawInput')
        args = tool.get('args', raw)
        locations = tool.get('locations', [])
        if not (isinstance(raw, dict) and isinstance(args, dict) and isinstance(locations, list)
                and all(isinstance(loc, dict) and isinstance(loc.get('path'), str) for loc in locations)):
            return False
        if tool.get('name') == 'run_command' and tool.get('kind') == 'execute':
            paths = _listing_paths(raw) if raw == args else ()
            if not paths:
                return False
            for path in (*paths, *(loc['path'] for loc in locations)):
                await self._path(path.rstrip('/') or '/')
            return True
        fields = {'read_file': ('read', 'Path'), 'write_file': ('edit', 'Path'), 'write_to_file': ('edit', 'TargetFile'),
                  'replace_file_content': ('edit', 'TargetFile'), 'multi_replace_file_content': ('edit', 'TargetFile')}
        kind, field = fields.get(tool.get('name'), (None, ''))
        path = raw.get(field)
        if (not kind or kind != tool.get('kind') or not isinstance(path, str)
                or args.get(field, path) != path or any(loc['path'] != path for loc in locations)):
            return False
        target = PurePosixPath(path)
        if not target.is_absolute() or str(target) != path or '..' in target.parts:
            return False
        if target.is_relative_to(self.workspace):
            await self._path(path)
            return True
        if kind == 'read' and (path == self.knowledge_root + '/AGENTS.md'
                               or target.is_relative_to(self.knowledge_root + '/.agents/skills')):
            return await self.sftp.realpath(path) == path
        return False

    async def _permission(self, params, active):
        options = {o['kind']: o['optionId'] for o in params.get('options', [])}
        permitted = False
        if active and not self.cancelling and self.state_path and params.get('sessionId') == self.session_id:
            with contextlib.suppress(CodexAppServerError, asyncssh.SFTPError):
                permitted = await self._tool_in_scope(params.get('toolCall') or {})
        choice = options.get('allow_once' if permitted else 'reject_once')
        return ({'outcome': 'selected', 'optionId': choice} if choice else {'outcome': 'cancelled'}), permitted and bool(choice)

    async def _begin(self, method, params):
        self.sequence += 1
        seq = self.sequence
        await self._send({'id': seq, 'method': method, 'params': params})
        return seq

    async def _rpc(self, method, params):
        return await self._receive(method, await self._begin(method, params))

    async def _receive(self, method, seq, update=None, denied=None):
        try:
            async with asyncio.timeout(None if method == 'session/prompt' else self.request_timeout):
                while True:
                    line = await self.process.stdout.readline()
                    if not line or len(line) > 16 * 1024 * 1024:
                        raise CodexTransportError('Antigravity ACP 连接中断或响应过大')
                    msg = json.loads(line)
                    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0':
                        raise CodexTransportError('Antigravity ACP 响应无效')
                    if 'method' not in msg:
                        if msg.get('id') != seq:
                            raise CodexTransportError('Antigravity ACP 响应编号不匹配')
                        if 'error' in msg:
                            error = msg['error']
                            raise CodexAppServerError(f"Antigravity {method} 失败 ({error.get('code')})："
                                                      + str(error.get('message', ''))[:350])
                        if not isinstance(msg.get('result'), dict):
                            raise CodexTransportError('Antigravity ACP 缺少结果')
                        return msg['result']
                    args = msg.get('params') or {}
                    if 'id' in msg:
                        if msg['method'] == 'session/request_permission':
                            outcome, allowed = await self._permission(args, update is not None)
                            reply = {'result': {'outcome': outcome}}
                            if update and not allowed and args.get('sessionId') == self.session_id:
                                tool = args.get('toolCall') or {}
                                if denied is not None:
                                    name = tool.get('name')
                                    denied.add(name if isinstance(name, str) and re.fullmatch(r'[\w.-]{1,80}', name) else 'tool')
                                update({'sessionUpdate': 'tool_call_update', 'toolCallId': tool.get('toolCallId', str(msg['id'])),
                                        'title': '此工具请求未获网站授权', 'status': 'failed'})
                        else:
                            reply = {'error': {'code': -32601, 'message': 'Unsupported client capability'}}
                        await self._send({'id': msg['id'], **reply})
                    elif update and msg['method'] == 'session/update' and args.get('sessionId') == self.session_id:
                        if self.cancel_on_update:
                            # A prompt and an immediate cancel can be dispatched concurrently by agy.
                            self.cancel_on_update = False
                            await self._send({'method': 'session/cancel', 'params': {'sessionId': self.session_id}})
                        update(args['update'])
        except (OSError, asyncssh.Error, TimeoutError, ValueError, KeyError) as exc:
            raise CodexTransportError(f'Antigravity {method} 连接中断或响应无效') from exc

    async def _acp(self):
        if self.process:
            return
        await self.connect()
        try:
            self.process = await self.connection.create_process(
                'cd ' + shlex.quote(self.workspace) + ' && exec agy acp', stderr=asyncssh.DEVNULL)
        except (OSError, asyncssh.Error) as exc:
            raise CodexTransportError('无法在工作目录启动 agy acp') from exc
        init = await self._rpc('initialize', {'protocolVersion': 1, 'clientCapabilities': {},
                               'clientInfo': {'name': 'jira-agent', 'version': '1'}})
        if init.get('protocolVersion') != 1:
            raise CodexAppServerError('Antigravity 不支持 ACP v1')
        self.capabilities = init.get('agentCapabilities', {})

    async def _new_session(self):
        await self._acp()
        self.session = await self._rpc('session/new', {'cwd': self.workspace, 'mcpServers': []})
        self.session_id = self.session.get('sessionId')
        if not isinstance(self.session_id, str) or not self.session_id:
            raise CodexAppServerError('Antigravity 未返回会话 ID')
        self.disposable = True

    async def check_ready(self):
        await self._acp()

    async def model_settings(self, cwd):
        if not self.session:
            await self._new_session()
        model, _ = _models(self.session)
        return {'model': model, 'provider': 'google', 'providers': {'google': {'name': 'Google Antigravity'}},
                'effort': ''}

    async def list_models(self):
        return _models(self.session)[1]

    async def _configure(self, model, effort):
        opt = _option(self.session, 'model')
        if model and opt and model != opt.get('currentValue'):
            await self._set_option(opt, model)
        elif model and not opt and model != self.session.get('models', {}).get('currentModelId'):
            if model not in {m['modelId'] for m in self.session['models']['availableModels']}:
                raise CodexAppServerError('该模型已不可用，请刷新模型列表')
            await self._rpc('session/set_model', {'sessionId': self.session_id, 'modelId': model})
            self.session['models']['currentModelId'] = model
        if effort and effort != 'default':
            opt = _option(self.session, 'thought_level')
            if effort != opt.get('currentValue'):
                await self._set_option(opt, effort)

    async def _set_option(self, option, value):
        if value not in _values(option):
            raise CodexAppServerError('Antigravity 不支持所选模型或思考档位，请刷新模型列表')
        reply = await self._rpc('session/set_config_option', {
            'sessionId': self.session_id, 'configId': option['id'], 'value': value})
        self.session['configOptions'] = reply['configOptions']
        if _option(self.session, option.get('category', option['id'])).get('currentValue') != value:
            raise CodexAppServerError('Antigravity 未确认所选模型或思考档位')

    async def _save(self):
        # Website-owned, per-conversation receipt. Atomic replace prevents a partial
        # reply or an agent-written workspace file from being mistaken for completion.
        data = json.dumps(self.state, ensure_ascii=False).encode()
        write = asyncio.create_task(asyncio.to_thread(self._write_receipt, self.state_path, data))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise

    @staticmethod
    def _write_receipt(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            try:
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, path)
                directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp.name)

    def _view(self):
        running = self.prompt_task and not self.prompt_task.done()
        return {'id': self.session_id, 'effective_model_provider': 'google',
                'status': {'type': 'active' if running else 'idle'}}

    async def start_thread(self, *, cwd, developer_instructions, model_provider='', **kwargs):
        if self.state_path is None or cwd != self.workspace or model_provider not in ('', 'google'):
            raise CodexAppServerError('Antigravity 对话工作目录或服务商不一致')
        if not self.session_id:
            await self._new_session()
        self.disposable = False
        self.state = {'session': self.session_id, 'endpoint': self.endpoint, 'cwd': cwd,
                      'instructions': developer_instructions, 'turn': None}
        await self._save()
        return self._view()

    async def resume_thread(self, thread_id, *, model_provider='', receipt_only=False, **kwargs):
        if self.state_path is None or model_provider not in ('', 'google'):
            raise CodexAppServerError('Antigravity 会话绑定不可用')
        try:
            self.state = json.loads(self.state_path.read_bytes())
        except (OSError, ValueError) as exc:
            raise CodexAppServerError('Antigravity 会话记录不可用，无法核对原轮次') from exc
        if (self.state.get('session'), self.state.get('endpoint'), self.state.get('cwd')) != (thread_id, self.endpoint, self.workspace):
            raise CodexAppServerError('Antigravity 会话与网站绑定不一致')
        if receipt_only and self.session_id in ('', thread_id):
            # The website can settle its own confirmed result while B is offline.
            # Loading the native session is only necessary for a subsequent prompt.
            self.session_id = thread_id
            return self._view()
        if self.session_id != thread_id or not self.session:
            await self._acp()
            if self.disposable and 'close' in self.capabilities.get('sessionCapabilities', {}):
                await self._rpc('session/close', {'sessionId': self.session_id})
            self.disposable = False
            # session/load may replay all earlier answers. Only session/prompt routes updates to a turn.
            self.session = await self._rpc('session/load', {'sessionId': thread_id, 'cwd': self.workspace, 'mcpServers': []})
            self.session_id = thread_id
        return self._view()

    async def list_turns(self, thread_id, **kwargs):
        if thread_id != self.session_id:
            raise CodexAppServerError('Antigravity 会话不一致')
        turn = self.state.get('turn')
        if not turn:
            return []
        if turn['status'] == 'inProgress' and not (self.prompt_task and not self.prompt_task.done()):
            return [{**turn, 'status': 'interrupted', 'error': {'message': 'ACP 连接已中断，无法确认本轮完成，请核对现场后续办'}}]
        return [turn]

    async def _native_usage(self, turn):
        reply = await self.exec_command(['python3', '-I', '-c', _USAGE_READER, self.session_id,
                                         str(turn['startedAt'])], timeout_ms=10000)
        if reply['exitCode'] != 0:
            raise CodexAppServerError('Antigravity 无法读取原会话的用量日志')
        try:
            usage = json.loads(reply['stdout'])
        except ValueError as exc:
            raise CodexAppServerError('Antigravity 用量读取结果无效') from exc
        if usage and turn['status'] in ('inProgress', 'interrupted'):
            # A running, cancelled or disconnected turn may still have unreported steps.
            usage['partial'] = True
        return usage

    async def read_session_usage(self, thread_id):
        # Verify the website-owned session/endpoint/workspace binding without loading ACP.
        await self.resume_thread(thread_id, receipt_only=True)
        turn = self.state.get('turn') or {}
        busy = self._view()['status']['type'] == 'active'
        usage = await self._native_usage(turn) if turn and not busy else None
        return {'usage': usage, 'remote_turn_id': turn.get('id', ''), 'busy': busy}

    async def evidence_files(self, turn_id):
        """List only this website turn's evidence, never other runs or symlink targets."""
        packet = json.loads(await self.read_file(self.workspace + '/issue.json'))
        # A saved test has an internal TEST-* conversation key; the loader uses
        # the original Jira key from its frozen issue snapshot.
        issue_key = packet['issue']['key']
        if not all(re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value) for value in (issue_key, turn_id)):
            raise ValueError('本轮证据目录标识无效')
        root = f'{self.workspace}/work/runs/{issue_key}-{turn_id}/evidence'
        pending, files, visited = [root], [], 0
        while pending:
            folder = pending.pop()
            await self._path(folder)
            try:
                async for entry in self.sftp.scandir(folder):
                    if entry.filename in ('.', '..'):
                        continue
                    visited += 1
                    if visited > 1000:
                        raise ValueError('本轮证据目录超过 1000 项，请精简后重试回收')
                    path = folder + '/' + entry.filename
                    await self._path(path)
                    if stat.S_ISDIR(entry.attrs.permissions or 0):
                        pending.append(path)
                    elif stat.S_ISREG(entry.attrs.permissions or 0) and path != root + '/jira.json':
                        files.append(path)
            except asyncssh.SFTPNoSuchFile:
                if folder != root:
                    raise
        return root, sorted(files)

    async def _prepare_issue_evidence(self):
        """Run the read-only knowledge pack's local loader against this turn's website snapshot."""
        loader = self.pack_root + _ISSUE_LOADER
        snapshot = self.workspace + '/issue.json'
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', self.website_turn_id):
            return ''
        try:
            if (await self.sftp.realpath(loader) != loader
                    or not (await self.sftp.statvfs(loader)).flags & os.ST_RDONLY):
                return ''
            if self.knowledge_root != self.pack_root:
                # A test is bound to the exact knowledge it froze. Never run its writable copy.
                frozen = await self.read_file(self.knowledge_root + _ISSUE_LOADER)
                async with self.sftp.open(loader, 'rb') as stream:
                    if await stream.read(len(frozen) + 1) != frozen:
                        return ''
            packet = json.loads(await self.read_file(snapshot))
            issue = packet.get('issue') if isinstance(packet, dict) and packet.get('schema_version') == 1 else None
            key = issue.get('key') if isinstance(issue, dict) else None
            if not isinstance(key, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]*-[0-9]+', key):
                return ''
            folder = f'{self.workspace}/work/runs/{key}-{self.website_turn_id}/evidence'
            await self.create_directory(folder)
            path = await self._path(folder + '/jira.json')
            temp = path + '.prepare-' + uuid4().hex
            try:
                # Redirect only to a new file, using positional arguments for every path.
                result = await self.exec_command(['/bin/sh', '-c', 'umask 077; set -C; exec "$@" > "$0"',
                    temp, '/usr/bin/python3', '-I', '-S', loader, '--issue-id', key,
                    '--source', 'local', '--bundle-dir', self.workspace], timeout_ms=60000)
                if result['exitCode'] != 0:
                    return '本轮本地工单加载器执行失败，请直接核对 issue.json 和 issue.md，并如实说明取证限制。\n'
                await self.sftp.posix_rename(temp, path)
            finally:
                with contextlib.suppress(asyncssh.SFTPNoSuchFile):
                    await self.sftp.remove(temp)
            return (f'网站已按本轮知识包执行 load_issue.py --source local，结果在 {path}。'
                    '现在用 read_file 读取该文件并检查采集覆盖情况，然后继续原任务。\n')
        except CodexTransportError:
            raise
        except (CodexAppServerError, asyncssh.SFTPError, ValueError):
            # A different pack or a legacy/non-issue session can still use the synced input directly.
            return ''

    async def start_turn(self, thread_id, text, *, output_schema=None, model='', effort='', **kwargs):
        if not self.website_turn_id or self.session_id != thread_id or self._view()['status']['type'] == 'active':
            raise CodexAppServerError('Antigravity 轮次绑定或状态不一致')
        if not self.session:
            await self.resume_thread(thread_id)
        await self._configure(model, effort)
        evidence = await self._prepare_issue_evidence()
        uid = uuid4().hex
        turn = {'id': uid, 'websiteTurnId': self.website_turn_id, 'startedAt': time.time(),
                'status': 'inProgress', 'items': []}
        self.state['turn'] = turn
        self.cancelling = self.cancel_on_update = False
        await self._save()
        prompt = (self.state['instructions'] + '\n\n本轮知识包根目录为 ' + self.knowledge_root
                  + '。使用 read_file 读取 ' + self.knowledge_root + '/AGENTS.md 和 '
                  + self.knowledge_root + '/.agents/skills/hpc-jira-agent/SKILL.md。'
                  + '查看附件目录时使用 ls -la 和本轮工作目录内的绝对路径，读取文件内容使用 read_file。\n\n' + text
                  + '\n\n' + evidence
                  + '\n\n请在最终回复中单独提交本轮 JSON 结论，引用本轮已生成的产物。JSON Schema 如下。\n'
                  + json.dumps(output_schema or {}, ensure_ascii=False))
        # Send before exposing a running turn, so an immediate cancel follows the prompt on the wire.
        seq = await self._begin('session/prompt', {'sessionId': self.session_id, 'prompt': [{'type': 'text', 'text': prompt}]})
        self.prompt_task = asyncio.create_task(self._prompt(turn, seq, output_schema or {}))
        return {'id': uid, 'status': 'inProgress'}

    def _event(self, method, attempt, **params):
        self.events.put_nowait({'method': method, 'params': {'threadId': self.session_id, 'turnId': attempt['id'], **params}})

    async def _prompt(self, turn, seq, schema):
        chunks, tools = [], {}
        denied = set()
        message_index = 0
        usage_task = None
        next_usage_read = 0.0

        async def report_progress_usage():
            with contextlib.suppress(CodexAppServerError, CodexTransportError):
                usage = await self._native_usage(turn)
                if usage:
                    self._event('session/usage', turn, usage=usage)

        def flush():
            nonlocal message_index
            if chunks:
                item = {'id': f"{turn['id']}:text:{message_index}", 'type': 'agentMessage', 'text': ''.join(chunks)}
                self._event('item/completed', turn, item=item)
                message_index += 1
                chunks.clear()

        def update(data):
            nonlocal usage_task, next_usage_read
            kind = data.get('sessionUpdate')
            if (kind in ('tool_call', 'tool_call_update', 'usage_update') and time.monotonic() >= next_usage_read
                    and (usage_task is None or usage_task.done())):
                next_usage_read = time.monotonic() + _USAGE_INTERVAL
                usage_task = asyncio.create_task(report_progress_usage())
            if kind == 'agent_message_chunk' and data.get('content', {}).get('type') == 'text':
                chunks.append(data['content']['text'])
            elif kind in ('tool_call', 'tool_call_update'):
                key = data['toolCallId']
                if key not in tools:
                    flush()
                item = tools.setdefault(key, {'id': turn['id'] + ':' + key, 'type': 'acpTool'})
                item.update({k: data[k] for k in ('kind', 'title', 'status') if k in data})
                if data.get('rawInput') is not None:
                    item['input'] = data['rawInput']
                output = json.loads(item.get('output') or '{}')
                output.update({k: data[k] for k in ('content', 'rawOutput') if data.get(k) is not None})
                if output:
                    item['output'] = json.dumps(output, ensure_ascii=False, indent=2)
                self._event('item/completed' if item.get('status') in ('completed', 'failed') else 'item/started',
                            turn, item=dict(item))

        try:
            result = await self._receive('session/prompt', seq, update, denied)
            reason = result.get('stopReason')
            if self.cancelling or reason == 'cancelled':
                turn.update(status='interrupted')
            elif reason == 'end_turn':
                text = ''.join(chunks).strip()
                if not text:
                    if denied:
                        raise CodexAppServerError('Antigravity 工具请求未获授权（' + '、'.join(sorted(denied))
                                                  + '），本轮结束时没有提交结论。请查看本轮工具记录')
                    if any(item.get('status') == 'failed' for item in tools.values()):
                        raise CodexAppServerError('Antigravity 工具执行失败，本轮结束时没有提交结论。请查看本轮工具记录')
                    raise ValueError('Antigravity 本轮结束时没有返回最终回复，未收到 JSON 结论')
                text = _final_json(text, schema)
                item = {'id': turn['id'] + ':result', 'type': 'agentMessage', 'text': text}
                turn.update(status='completed', items=[item])
            else:
                raise CodexAppServerError(f'Antigravity 结束原因：{reason}')
        except CodexTransportError as exc:
            if not self.cancelling:
                self.events.put_nowait(exc)
                return
            turn.update(status='interrupted')
        except (CodexAppServerError, ValueError) as exc:
            turn.update(status='interrupted' if self.cancelling else 'failed', failure_kind='response' if isinstance(exc, ValueError) else 'model',
                        error={'message': str(exc)}, items=list(tools.values()))
            if chunks and not self.cancelling:
                turn['items'].append({'id': turn['id'] + ':answer', 'type': 'agentMessage', 'text': ''.join(chunks)})
        except Exception as exc:
            self.events.put_nowait(CodexTransportError(f'Antigravity 响应处理失败 ({type(exc).__name__})'))
            return
        finally:
            if usage_task is not None:
                usage_task.cancel()
                await asyncio.gather(usage_task, return_exceptions=True)
            if self.cancel_timer:
                self.cancel_timer.cancel()
                self.cancel_timer = None
        try:
            await self._save()
        except OSError:
            self.events.put_nowait(CodexTransportError('Antigravity 本轮完成状态未能写入网站数据目录'))
            return
        # The confirmed outcome is already durable even if the accounting read fails.
        with contextlib.suppress(CodexAppServerError, CodexTransportError, OSError):
            usage = await self._native_usage(turn)
            if usage is not None:
                turn['sessionUsage'] = usage
                await self._save()
        for item in turn['items']:
            self._event('item/completed', turn, item=item)
        self._event('turn/completed', turn, turn=dict(turn))

    async def interrupt_turn(self, thread_id, turn_id):
        attempt = self.state.get('turn') or {}
        if (self.session_id == thread_id and attempt.get('id') == turn_id and attempt.get('status') == 'inProgress'
                and self.prompt_task and not self.prompt_task.done() and not self.cancelling):
            self.cancelling = self.cancel_on_update = True
            self.cancel_timer = asyncio.get_running_loop().call_later(5, self._end_cancelled_process)
            await self._send({'method': 'session/cancel', 'params': {'sessionId': thread_id}})

    def _end_cancelled_process(self):
        if self.process and self.prompt_task and not self.prompt_task.done():
            self.process.terminate()
            self.process.close()

    async def request(self, method, params, **kwargs):
        if method == 'command/exec':
            return await self.exec_command(params['command'], timeout_ms=params['timeoutMs'])
        raise CodexAppServerError(f'Antigravity 不支持 {method}')
