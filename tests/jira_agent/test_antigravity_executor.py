"""Exercise the HTTP API, queue and real SSH/SFTP against a local ACP peer."""
import asyncio
import base64
import json
import os
import shlex
import shutil
import sys
import threading
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import asyncssh
import pytest
from anyio.from_thread import start_blocking_portal

from app.core.config import settings
from app.modules.jira_agent.shared.domain import config as jira_agent
from app.integrations.agent_runtime import jira_executor
from app.modules.jira_agent.skills.knowledge import service as knowledge_service
from app.integrations.agent_runtime.antigravity import AntigravityClient, _ISSUE_LOADER, _USAGE_READER, _final_json
from app.integrations.agent_runtime.antigravity_usage import session_usage
from app.modules.jira_agent.conversations.repo import machine_repo, event_repo, turn_repo
from app.modules.jira_agent.testing import repo as jira_testing_repo
from app.modules.jira_agent.shared import usage_repo as jira_usage_repo
from app.core.db.registries import open_jira_agent_db as open_db
from app.modules.jira_agent.shared.group_config import load_groups
from app.modules.jira_agent.conversations.runner import turn_executor
from app.core.db.sqlite import transaction
from tests.jira_agent.test_jira_agent import PATCH, PUBKEY, RESULT, _done, _handover, _latest, _phase, _until, _wait, env
from tests.jira_agent.test_jira_testing import forbid_jira, setup, start
from tests.jira_agent.test_jira_testing_resume import resume
from tests.jira_agent.test_jira_usage import metrics

URL = '/api/jira-agent/connections/HPC'


def test_final_json_accepts_commentary_followed_by_a_single_schema_valid_document():
    schema = {'type': 'object', 'properties': {'summary': {'type': 'string'}}, 'required': ['summary']}
    body = json.dumps({'summary': 'nested {text}, "quotes" and ``` in a JSON string'}, indent=2)
    for reply in (body, '等待 SSH 写入完成。\n\n' + body, '查询已完成。\r\n  ```JSON\r\n' + body + '\r\n```'):
        assert _final_json(reply, schema) == body
    for reply in (body + '\n' + body, body + '\n仍在执行', '{\n' + body, '结果如下\n```json\n' + body,
                  '等待 SSH 写入完成。\n{}', '等待 SSH 写入完成。'):
        with pytest.raises(ValueError):
            _final_json(reply, schema)


def test_static_acp_profile_keeps_codex_as_default_and_isolates_credentials():
    groups = {'HPC': {'DISPLAY_NAME': 'HPC', 'CODEX_WS_URL': 'ws://codex', 'CODEX_WS_TOKEN': 'only-codex',
                      'WORKSPACE_ROOT': '/codex/work', 'MAX_CONCURRENT': '1', 'TURN_TIMEOUT_SECONDS': '60'}}
    profile = {'ANTIGRAVITY_SSH_URL': 'ssh://agent@localhost:4610', 'ANTIGRAVITY_CREDENTIAL': 'antigravity-4610',
               'WORKSPACE_ROOT': '/project/workspaces', 'SSH_KEY_PATH': '/keys/worker'}
    groups['OTHER'] = dict(groups['HPC'])
    profiles = jira_agent.groups_from_sections(groups, {'HPC:antigravity': profile})
    base = profiles['HPC']
    with pytest.raises(ValueError, match='尚未配置'):
        jira_executor.select(profiles['OTHER'], 'antigravity')
    selected = jira_executor.select(base, 'antigravity')
    assert base.executor_backend == 'codex' and selected.endpoint == profile['ANTIGRAVITY_SSH_URL']
    assert selected.ws_token == '' and selected.antigravity_credential == 'antigravity-4610'
    assert 'only-codex' not in json.dumps(jira_executor.binding(selected))


@contextmanager
def local_peer(tmp_path, conf):
    root = tmp_path / 'ssh'
    (root / 'project/workspaces').mkdir(parents=True)
    (root / 'keys').mkdir()
    (root / 'keys/worker.pub').write_bytes(PUBKEY)
    credential = settings.jira_agent_data_dir / 'credentials/agy-test'
    credential.mkdir(parents=True)
    key, host = (asyncssh.generate_private_key('ssh-ed25519') for _ in range(2))
    key.write_private_key(credential / 'id_ed25519')
    peer = SimpleNamespace(prompts=[], sessions={}, hold=False, invalid=False, root=root,
                           cancels=[], switches=[], machine_authorized=True, commands=[], listing='', approvals=[], evidence=False)

    class Server(asyncssh.SSHServer):
        def public_key_auth_supported(self):
            return True

        def validate_public_key(self, username, offered):
            return username == 'agent' and offered == key.convert_to_public()

    async def process(proc):
        if not proc.command.endswith('exec agy acp'):
            cmd = shlex.split(proc.command)[4:]  # remove the remote timeout wrapper
            peer.commands.append(cmd)
            if cmd[:2] == ['python3', '-c'] and (cmd[2] == knowledge_service._READ_PACK
                    or 'hashlib.sha256((root/name).read_bytes())' in cmd[2]):
                job = await asyncio.create_subprocess_exec(sys.executable, '-c', cmd[2],
                    str(root / cmd[3].lstrip('/')), *cmd[4:], stdout=asyncio.subprocess.PIPE)
                out, _ = await job.communicate()
                proc.stdout.write(out.decode())
                proc.exit(job.returncode)
            elif cmd[:4] == ['python3', '-I', '-c', _USAGE_READER]:
                usage = session_usage(root / 'brain', cmd[4], float(cmd[5]))
                proc.stdout.write(json.dumps(usage))
                proc.exit(0)
            elif cmd[:2] == ['python3', '-c'] and 'os.chmod' in cmd[2]:
                for path, mode in json.loads(cmd[4]).items():
                    (root / cmd[3].lstrip('/') / path).chmod(mode)
                proc.exit(0)
            elif cmd[:3] == ['chmod', 'u+x', '--']:
                for name in cmd[3:]:
                    path = root / name.lstrip('/')
                    path.chmod(path.stat().st_mode | 0o100)
                proc.exit(0)
            else:
                proc.exit(0 if peer.machine_authorized and cmd[0] == 'ssh' and cmd[-1] == 'true' else 1)
            return
        session, waiting = '', None
        options = [{'id': 'model', 'category': 'model', 'currentValue': 'gemini', 'options': [
                        {'name': 'Gemini Test', 'value': 'gemini'}]},
                   {'id': 'thinking', 'category': 'thought_level', 'currentValue': 'high', 'options': [
                        {'name': 'High', 'value': 'high'}, {'name': 'Low', 'value': 'low'}]}]

        def send(**msg):
            proc.stdout.write(json.dumps({'jsonrpc': '2.0', **msg}) + '\n')

        def update(**data):
            send(method='session/update', params={'sessionId': session, 'update': data})

        async for line in proc.stdin:
            msg = json.loads(line)
            method, args = msg['method'], msg['params']
            if method == 'initialize':
                result = {'protocolVersion': 1, 'agentCapabilities': {'loadSession': True, 'sessionCapabilities': {'close': {}}}}
            elif method == 'session/new':
                session = uuid4().hex
                peer.sessions[session] = args['cwd']
                result = {'sessionId': session, 'configOptions': options}
            elif method == 'session/close':
                result = {}
            elif method == 'session/load':
                session = args['sessionId']
                assert peer.sessions[session] == args['cwd']
                update(sessionUpdate='agent_message_chunk', content={'type': 'text', 'text': 'stale answer'})
                result = {'configOptions': options}
            elif method == 'session/set_config_option':
                next(o for o in options if o['id'] == args['configId'])['currentValue'] = args['value']
                peer.switches.append(args['value'])
                result = {'configOptions': options}
            elif method == 'session/cancel':
                peer.cancels.append(session)
                send(id=waiting, result={'stopReason': 'cancelled'})
                continue
            elif method == 'session/prompt':
                peer.prompts.append(args)
                attempt = sum(p['sessionId'] == session for p in peer.prompts)
                logs = root / 'brain' / session / '.system_generated/logs'
                logs.mkdir(parents=True, exist_ok=True)
                index = 2 * (attempt - 1)
                with (logs / 'transcript.jsonl').open('a') as log:
                    log.write(json.dumps({'step_index': index, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT'}) + '\n')
                    log.write(json.dumps({'step_index': index + 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE',
                        'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'DONE',
                        'input_tokens': 15567 if attempt == 1 else 60, 'cache_read_tokens': 0 if attempt == 1 else 25,
                        'output_tokens': 466 if attempt == 1 else 15}) + '\n')
                if peer.hold:
                    update(sessionUpdate='usage_update', used=123, size=64000)
                    waiting = msg['id']
                    continue
                if peer.listing:
                    cli = peer.listing.replace('{workspace}', peer.sessions[session])
                    raw = {'CommandLine': cli, 'WaitMsBeforeAsync': 5000, 'toolSummary': 'List files'}
                    call = {'toolCallId': 'ls', 'kind': 'execute', 'name': 'run_command', 'title': cli,
                            'rawInput': raw, 'args': raw, 'locations': []}
                    update(sessionUpdate='tool_call', **call, status='pending')
                    send(id='ask', method='session/request_permission', params={'sessionId': session, 'toolCall': call,
                         'options': [{'kind': 'allow_once', 'optionId': 'yes'}, {'kind': 'reject_once', 'optionId': 'no'}]})
                    reply = json.loads(await proc.stdin.readline())
                    permitted = reply['result']['outcome'].get('optionId') == 'yes'
                    peer.approvals.append(permitted)
                    update(sessionUpdate='tool_call_update', **call, status='completed' if permitted else 'failed')
                    if not permitted:
                        send(id=msg['id'], result={'stopReason': 'end_turn'})
                        continue
                folder = root / peer.sessions[session].lstrip('/')
                (folder / 'artifacts/fix.patch').write_bytes(PATCH)
                if peer.evidence:
                    with open_db() as conn:
                        current = conn.execute('''SELECT c.issue_key, t.id FROM jira_agent_conversations c
                            JOIN jira_agent_turns t ON t.conversation_id=c.id WHERE c.workspace=?
                            ORDER BY t.seq DESC LIMIT 1''', (peer.sessions[session],)).fetchone()
                    key = json.loads((folder / 'issue.json').read_text())['issue']['key']
                    evidence = folder / 'work/runs' / (key + '-' + current['id']) / 'evidence'
                    evidence.mkdir(parents=True)
                    (evidence / 'good_base.log').write_text('baseline result: 3.14\n')
                    (evidence / 'jira.json').write_text('input snapshot, already indexed')
                    other = folder / 'work/runs' / (key + '-other') / 'evidence'
                    other.mkdir(parents=True, exist_ok=True)
                    (other / 'unrelated.log').write_text('another turn')
                    if peer.evidence == 'symlink':
                        (evidence / 'outside').symlink_to(other, target_is_directory=True)
                    update(sessionUpdate='tool_call', toolCallId='baseline', kind='execute', title='read baseline',
                           status='in_progress', rawInput={'CommandLine': 'cat good_base.log'})
                    update(sessionUpdate='tool_call_update', toolCallId='baseline',
                           content=[{'type': 'content', 'content': {'type': 'text', 'text': 'verified\n' * 4000}}])
                    update(sessionUpdate='tool_call_update', toolCallId='baseline', status='completed',
                           rawOutput={'exitCode': 0, 'stdout': 'baseline result: 3.14'})
                    update(sessionUpdate='tool_call_update', toolCallId='baseline', status='completed',
                           rawInput=None, rawOutput=None)
                update(sessionUpdate='tool_call', toolCallId='edit', kind='edit', title='fix.patch', status='completed')
                answer = {**RESULT, 'comment': {'kind': 'fix', 'outcome': '验证通过', 'body': '请审核候选修改',
                          'evidence_indices': [0], 'commands': [], 'link_text': '候选修改'}}
                update(sessionUpdate='agent_message_chunk', content={'type': 'text', 'text': '等待 SSH 完成。'})
                update(sessionUpdate='agent_message_chunk', content={'type': 'text',
                       'text': '\n\n' + ('{}' if peer.invalid else json.dumps(answer))})
                result = {'stopReason': 'end_turn'}
            else:
                raise AssertionError(method)
            send(id=msg['id'], result=result)
        proc.exit(0)

    async def listen():
        return await asyncssh.create_server(Server, '127.0.0.1', 0, server_host_keys=[host], allow_pty=False,
            process_factory=process, sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=str(root)))

    with start_blocking_portal() as portal:
        server = portal.call(listen)
        port = server.get_port()
        (credential / 'known_hosts').write_text(f'[127.0.0.1]:{port} ' + host.export_public_key().decode())
        peer.body = {'executor_backend': 'antigravity', 'name': 'Antigravity', 'url': f'ssh://agent@127.0.0.1:{port}',
                     'workspace_root': '/project/workspaces', 'antigravity_credential': 'agy-test', 'ssh_key_path': '/keys/worker'}
        with conf.open('a') as stream:
            stream.write(f"\n[jira_executor:HPC:antigravity]\nANTIGRAVITY_SSH_URL={peer.body['url']}\n"
                         "ANTIGRAVITY_CREDENTIAL=agy-test\nWORKSPACE_ROOT=/project/workspaces\nSSH_KEY_PATH=/keys/worker\n")
        try:
            yield peer
        finally:
            portal.call(server.close)
            portal.call(server.wait_closed)


@pytest.fixture
def peer(env, tmp_path):
    env.as_user('carol')
    with local_peer(tmp_path, env.conf) as server:
        yield server


def test_ssh_connection_model_attachment_and_continuation(env, peer):
    for path in (URL, URL + '/check'):
        assert env.client.post(path, json={**peer.body, 'url': 'ssh://other@elsewhere:4610'}).status_code == 403
    assert env.client.put(URL + '/configured-antigravity', json=peer.body).status_code == 403
    query = '/api/jira-agent/models?group=HPC&executor_backend=antigravity'
    env.as_user('alice')
    assert env.client.get(query).status_code == 403
    env.as_user('carol')
    checked = env.client.get(query)
    assert checked.status_code == 200, checked.text
    assert checked.json()['default_model'] == 'gemini'
    row = next(r for r in env.client.get(URL).json()['connections'] if r['executor_backend'] == 'antigravity')
    assert not row['editable'] and not row['has_token'] and 'agy-test' not in json.dumps(row)
    options = env.client.get('/api/jira-agent/executors?group=HPC').json()
    assert options['default_executor'] == 'codex'
    assert {'name': 'Antigravity', 'id': 'antigravity'} in options['executors']
    public = env.client.get('/api/jira-agent/ssh-key-info?group=HPC&executor_backend=antigravity')
    assert public.status_code == 200 and public.json()['path'] == '/keys/worker.pub'
    data = b'\x00\xffuploaded'
    conv = _handover(env, executor_backend='antigravity', model_provider='google', effort='low',
                     files=[{'filename': 'probe.bin', 'content_base64': base64.b64encode(data).decode()}])['conversation']
    first = _wait(env, conv['id'], _done)
    turn = _latest(first)
    assert (turn['status'], turn['delivery_status']) == ('completed', 'complete'), turn
    work = peer.root / conv['workspace'].lstrip('/')
    assert [path.read_bytes() for path in (work / 'uploads').rglob('*') if path.is_file()] == [data]
    assert (settings.jira_agent_data_dir / conv['id'] / turn['id']).is_dir()
    assert any(f['source'] == 'artifact' and f['name'] == 'fix.patch' for f in first['files'])
    assert 'low' in peer.switches
    peer.invalid = True
    assert env.client.post(f"/api/jira-agent/conversations/{conv['id']}/messages", json={'text': '续办'}).status_code == 200
    second = _wait(env, conv['id'], lambda d: _done(d) and _latest(d)['seq'] == 2)
    assert _latest(second)['status'] == 'failed' and _latest(second)['failure_kind'] == 'response'
    assert len(peer.prompts) == 2 and peer.prompts[0]['sessionId'] == peer.prompts[1]['sessionId']
    assert 'stale answer' not in json.dumps(second)
    assert not env.jira.comments


@pytest.mark.parametrize('restart', [False, True])
def test_cancel_or_restart_inflight_does_not_repeat_prompt(env, peer, restart):
    peer.hold = True
    cid = _handover(env, executor_backend='antigravity')['conversation']['id']
    _wait(env, cid, _phase('running'))
    _until(lambda: len(peer.prompts) == 1)
    def partial_usage():
        with open_db() as conn:
            return jira_usage_repo.metrics(conn, cid)['tokens']
    _until(lambda: (partial_usage() or {}).get('status') == 'partial')
    assert partial_usage()['total_tokens'] == 16033
    if restart:
        env.stop_site()
        env.start_site()
    else:
        assert env.client.post(f'/api/jira-agent/conversations/{cid}/cancel').status_code == 200
    turn = _latest(_wait(env, cid, _done))
    assert turn['status'] == ('interrupted' if restart else 'cancelled'), turn
    assert partial_usage()['status'] == 'partial'
    if restart:
        assert '无法确认本轮完成' in turn['error']
    assert bool(peer.cancels) is (not restart)
    assert len(peer.prompts) == 1 and not env.jira.comments


def install_test_pack(knowledge, peer):
    shutil.copyfile(knowledge / 'AGENTS.md', peer.root / 'project/AGENTS.md')
    shutil.copytree(knowledge / '.agents', peer.root / 'project/.agents')


def test_frozen_test_uses_its_own_pack_and_input(setup, peer, monkeypatch):
    env, knowledge, _, case = setup
    install_test_pack(knowledge, peer)
    peer.listing = 'ls -la {workspace}/ && ls -la {workspace}/attachments/ {workspace}/uploads/ 2>/dev/null || true'
    calls = forbid_jira(monkeypatch)
    batch = start(env, case, executor_backend='antigravity', model_provider='google', model='gemini', effort='low')
    result = _wait(env, batch['runs'][0]['conversation_id'], _done)
    assert _latest(result)['delivery_status'] == 'complete', _latest(result)
    assert peer.approvals == [True]
    workspace = result['conversation']['workspace']
    assert (peer.root / workspace.lstrip('/') / 'AGENTS.md').read_bytes() == (knowledge / 'AGENTS.md').read_bytes()
    assert (peer.root / workspace.lstrip('/') / 'uploads/input.txt').read_bytes() == b'original input'
    assert workspace + '/.agents/skills/hpc-jira-agent/SKILL.md' in peer.prompts[0]['prompt'][0]['text']
    assert not calls


@pytest.mark.parametrize('evidence', [True, 'symlink'])
def test_evaluation_can_read_complete_acp_output_and_unlisted_current_turn_logs(setup, peer, tmp_path, evidence):
    from app.modules.jira_agent.testing import evaluation_service as jira_test_evaluation
    from app.modules.jira_agent.learning.materials import MaterialStore
    from tests.jira_agent.test_jira_learning_materials import request
    from tests.jira_agent.test_jira_test_evaluation_materials import read_all

    env, knowledge, _, case = setup
    install_test_pack(knowledge, peer)
    peer.evidence = evidence
    batch = start(env, case, executor_backend='antigravity', model_provider='google', model='gemini', effort='low')
    cid = batch['runs'][0]['conversation_id']
    detail = _wait(env, cid, _done)
    if evidence == 'symlink':
        assert _latest(detail)['delivery_status'] == 'incomplete'
        assert '符号链接' in json.dumps(_latest(detail), ensure_ascii=False)
        assert not any(f['name'] == 'execution-evidence.zip' for f in detail['files'])
        return
    assert _latest(detail)['delivery_status'] == 'complete', _latest(detail)
    with open_db() as conn:
        files = machine_repo.list_files(conn, cid)
    packet = next(f for f in files if f['name'] == 'execution-evidence.zip')
    with zipfile.ZipFile(packet['local_path']) as archive:
        assert archive.read('evidence/good_base.log') == b'baseline result: 3.14\n'
        assert not any('jira.json' in n or 'unrelated' in n for n in archive.namelist())
        tools = [n for n in archive.namelist() if n.startswith('tools/')]
        assert len(tools) == 1
        output = json.loads(archive.read(tools[0]))
        assert output['input']['CommandLine'] == 'cat good_base.log'
        assert json.loads(output['output'])['content'][0]['content']['text'] == 'verified\n' * 4000
        assert json.loads(output['output'])['rawOutput'] == {'exitCode': 0, 'stdout': 'baseline result: 3.14'}
    assert any('baseline result: 3.14' in e['payload'].get('output', '') or 'verified' in e['payload'].get('output', '')
               for e in detail['events'])
    material, _ = jira_test_evaluation.collect(cid, tmp_path / 'evaluation')
    assert packet['id'] in [f['id'] for f in material['files']]
    store = MaterialStore(tmp_path / 'evaluation')
    indexed = store.archive.get('agent:artifact:' + packet['id'])
    assert indexed['name'] == 'execution-evidence.zip'
    response, listing = request(store, indexed['id'], action='list')
    assert response['success']
    log = next(f for f in listing['items'] if f['name'] == 'evidence/good_base.log')
    assert read_all(store, log['id']) == 'baseline result: 3.14\n'
    tool = next(f for f in listing['items'] if f['name'].startswith('tools/'))
    saved = json.loads(read_all(store, tool['id']))
    assert json.loads(saved['output'])['content'][0]['content']['text'] == 'verified\n' * 4000


def test_non_acp_tool_output_remains_in_timeline(env):
    from app.modules.jira_agent.conversations.runner.models import ActiveTurn

    cid = _handover(env)['conversation']['id']
    detail = _wait(env, cid, _done)
    active = ActiveTurn(turn_id=_latest(detail)['id'], conversation_id=cid,
                        group='HPC', workspace=detail['conversation']['workspace'])
    with open_db() as conn:
        turn_executor.record_item(conn, active, {'id': 'tool-with-output', 'type': 'customTool',
                                          'output': {'text': 'verified result'}}, True)
        event = event_repo.event_by_item_id(conn, cid, 'tool-with-output')
    assert json.loads(event['payload']['detail'])['output'] == {'text': 'verified result'}


def test_usage_across_failure_queued_resume_and_historical_backfill(setup, peer, monkeypatch):
    env, knowledge, _, case = setup
    install_test_pack(knowledge, peer)
    peer.invalid = True
    batch = start(env, case, executor_backend='antigravity', model_provider='google', model='gemini', effort='low')
    cid = batch['runs'][0]['conversation_id']
    failed = _latest(_wait(env, cid, _done))
    assert failed['status'] == 'failed'
    tokens = metrics(env, case)['tokens']
    assert (tokens['input_tokens'], tokens['output_tokens'], tokens['total_tokens']) == (15567, 466, 16033)
    assert tokens['status'] == 'reported' and tokens['sources'] == ['antigravity']
    assert tokens['cache_read_tokens'] == 0 and tokens['reasoning_tokens'] is None
    url = f'/api/jira-agent/testing/runs/{cid}/usage/refresh'
    with open_db() as conn, transaction(conn):
        conn.execute('DELETE FROM jira_agent_usage WHERE conversation_id=?', (cid,))
    peer.invalid = False
    with monkeypatch.context() as paused:
        allow_resume = threading.Event()
        can_schedule = jira_testing_repo.can_schedule
        paused.setattr(jira_testing_repo, 'can_schedule', lambda *args: allow_resume.is_set() and can_schedule(*args))
        assert resume(env, cid, failed).status_code == 200
        for _ in range(2):
            res = env.client.post(url)
            assert res.status_code == 200, res.text
            assert res.json()['tokens']['total_tokens'] == 16033 and res.json()['tokens']['status'] == 'partial'
        assert len(peer.prompts) == 1
        original_read = AntigravityClient.read_session_usage

        async def resume_during_read(client, thread_id):
            snapshot = await original_read(client, thread_id)
            allow_resume.set()
            env.client.app.state.context.jira_agent_runner.wake()
            async with asyncio.timeout(10):
                with open_db() as conn:
                    while turn_repo.latest_turn(conn, cid)['status'] == 'queued':
                        await asyncio.sleep(.01)
            return snapshot

        paused.setattr(AntigravityClient, 'read_session_usage', resume_during_read)
        changed = env.client.post(url)
        assert changed.status_code == 409 and '测试状态已改变' in changed.text
    done = _wait(env, cid, lambda d: _done(d) and _latest(d)['seq'] == 2)
    assert _latest(done)['status'] == 'completed'
    tokens = metrics(env, case)['tokens']
    assert (tokens['input_tokens'], tokens['output_tokens'], tokens['total_tokens']) == (15652, 481, 16133)
    assert tokens['cache_read_tokens'] == 25 and tokens['cache_write_tokens'] is None and tokens['status'] == 'reported'
    assert env.client.post(url).json()['tokens']['total_tokens'] == 16133
    transcript = peer.root / 'brain' / done['conversation']['thread_id'] / '.system_generated/logs/transcript.jsonl'
    rows = transcript.read_text().splitlines()
    transcript.write_text('\n'.join(rows[2:]) + '\n')
    assert env.client.post(url).json()['tokens']['total_tokens'] == 16133
    transcript.unlink()
    assert env.client.post(url).status_code == 409
    assert metrics(env, case)['tokens']['total_tokens'] == 16133
    env.as_user('alice')
    assert env.client.post(url).status_code == 403
    assert len(peer.prompts) == 2


def test_backfill_after_website_disconnect_keeps_unconfirmed_counts_partial(setup, peer):
    env, knowledge, _, case = setup
    install_test_pack(knowledge, peer)
    peer.hold = True
    batch = start(env, case, executor_backend='antigravity', model_provider='google', model='gemini', effort='low')
    cid = batch['runs'][0]['conversation_id']
    _until(lambda: (metrics(env, case)['tokens'] or {}).get('status') == 'partial')
    env.stop_site()
    env.start_site()
    assert _latest(_wait(env, cid, _done))['status'] == 'interrupted'
    with open_db() as conn, transaction(conn):
        conn.execute('DELETE FROM jira_agent_usage WHERE conversation_id=?', (cid,))
    result = env.client.post(f'/api/jira-agent/testing/runs/{cid}/usage/refresh')
    assert result.status_code == 200, result.text
    assert result.json()['tokens']['total_tokens'] == 16033 and result.json()['tokens']['status'] == 'partial'
    assert len(peer.prompts) == 1


def test_empty_turn_after_denied_tool_explains_the_failure(env, peer):
    peer.listing = 'ls -la /keys'
    cid = _handover(env, executor_backend='antigravity')['conversation']['id']
    turn = _latest(_wait(env, cid, _done))
    assert turn['status'] == 'failed' and turn['failure_kind'] == 'model'
    assert '工具请求未获授权（run_command）' in turn['error'] and 'JSON' not in turn['error']
    assert peer.approvals == [False] and len(peer.prompts) == 1 and not env.jira.comments


@pytest.mark.parametrize('offline', [False, True])
def test_restart_after_native_completion_recovers_only_that_result(env, peer, monkeypatch, offline):
    received = threading.Event()
    original = AntigravityClient.next_event

    async def hold_completion(client, timeout=None):
        event = await original(client, timeout)
        if event and event['method'] == 'turn/completed':
            received.set()
            await asyncio.Event().wait()  # website shuts down before the runner sees the receipt
        return event

    with monkeypatch.context() as patch:
        patch.setattr(AntigravityClient, 'next_event', hold_completion)
        cid = _handover(env, executor_backend='antigravity')['conversation']['id']
        assert received.wait(10)
        env.stop_site()
    hosts = settings.jira_agent_data_dir / 'credentials/agy-test/known_hosts'
    if offline:
        original_hosts = hosts.read_bytes()
        hosts.write_text('')  # the old connection closed and B cannot be authenticated
    env.start_site()
    turn = _latest(_wait(env, cid, _done))
    assert turn['status'] == 'completed'
    if offline:
        assert turn['delivery_status'] == 'incomplete'
        hosts.write_bytes(original_hosts)
        retried = env.client.post(f"/api/jira-agent/turns/{turn['id']}/delivery/retry")
        assert retried.status_code == 200 and retried.json()['turn']['delivery_status'] == 'complete'
    else:
        assert turn['delivery_status'] == 'complete'
    assert len(peer.prompts) == 1 and not env.jira.comments


def test_local_evidence_uses_only_the_matching_readonly_loader(env, peer, monkeypatch):
    group = jira_executor.select(load_groups()['HPC'], 'antigravity')
    work = '/project/workspaces/task'
    formal = peer.root / ('project' + _ISSUE_LOADER)
    frozen = peer.root / (work + _ISSUE_LOADER).lstrip('/')
    for path in (formal, frozen):
        path.parent.mkdir(parents=True)
        path.write_text('import sys\nassert sys.flags.isolated and sys.flags.no_site\n'
                        'assert sys.argv[1:5] == ["--issue-id","DEMO-1","--source","local"]\n'
                        'print(\'{"success":true,"marker":"from-the-loader"}\')\n')
    (peer.root / work.lstrip('/') / 'issue.json').write_text('{"schema_version":1,"issue":{"key":"DEMO-1"}}')
    readonly = False
    calls = []

    async def verify():
        nonlocal readonly
        async with jira_executor.create_client(group, workspace=work, conversation_id='proof',
                website_turn_id='t-local', test_workspace=True) as client:
            async def statvfs(path):
                assert path == '/project' + _ISSUE_LOADER
                return SimpleNamespace(flags=os.ST_RDONLY if readonly else 0)

            async def run(argv, *, timeout_ms):
                calls.append(argv)
                assert '/project' + _ISSUE_LOADER in argv and work + _ISSUE_LOADER not in argv
                translated = [str(peer.root / a.lstrip('/')) if a.startswith('/project/') else a for a in argv]
                proc = await asyncio.create_subprocess_exec(*translated)
                return {'exitCode': await proc.wait()}

            monkeypatch.setattr(client.sftp, 'statvfs', statvfs)
            monkeypatch.setattr(client, 'exec_command', run)
            assert not await client._prepare_issue_evidence()
            readonly = True
            result_path = work + '/work/runs/DEMO-1-t-local/evidence/jira.json'
            assert result_path in await client._prepare_issue_evidence()
            assert json.loads(await client.read_file(result_path))['marker'] == 'from-the-loader'
            frozen.write_text('raise RuntimeError("modified copy")')
            assert not await client._prepare_issue_evidence()
            assert len(calls) == 1

    asyncio.run(verify())


def test_permission_is_scoped_to_native_operation_and_current_workspace(env, peer):
    group = jira_executor.select(load_groups()['HPC'], 'antigravity')
    base = '/project/workspaces/task'
    (peer.root / base.lstrip('/')).mkdir()
    (peer.root / 'project/AGENTS.md').write_text('rules')
    (peer.root / base.lstrip('/') / 'link').symlink_to('/keys/worker.pub')

    async def verify():
        async with jira_executor.create_client(group, workspace=base, conversation_id='permission-test') as client:
            client.session_id = 'session'
            async def allowed(name, kind, path, *, session='session', location=None):
                reply, _ = await client._permission({'sessionId': session,
                    'options': [{'kind': 'allow_once', 'optionId': 'yes'}, {'kind': 'reject_once', 'optionId': 'no'}],
                    'toolCall': {'name': name, 'kind': kind, 'rawInput': {'Path': path}, 'locations': [{'path': location or path}]}}, True)
                return reply['optionId'] == 'yes'
            assert await allowed('write_file', 'edit', base + '/new.txt')
            assert await allowed('read_file', 'read', '/project/AGENTS.md')
            assert not await allowed('read_file', 'read', base + '/link')
            assert not await allowed('write_file', 'edit', '/project/AGENTS.md')
            assert not await allowed('read_file', 'read', '/project/workspaces/other/issue.json')
            assert not await allowed('write_file', 'edit', base + '/new.txt', location='/other')
            assert not await allowed('read_file', 'read', base + '/new.txt', session='wrong')
            assert not await allowed('run_command', 'execute', base + '/new.txt')
            async def listing(command, **overrides):
                raw = {'CommandLine': command}
                call = {'name': 'run_command', 'kind': 'execute', 'rawInput': raw, 'args': raw, **overrides}
                _, approved = await client._permission({'sessionId': 'session', 'toolCall': call,
                    'options': [{'kind': 'allow_once', 'optionId': 'yes'}]}, True)
                return approved
            assert await listing(f'ls -la {base} {base}/attachments {base}/uploads 2>&1')
            assert await listing(f'ls -la "{base}/with spaces" && ls -l {base}/ 2>/dev/null || true')
            for command in (f'ls -L {base}', 'ls -la /keys', f'ls -la {base}/../other',
                            f'ls -la {base}/link/', f'ls -l {base} > {base}/output',
                            f'ls -la {base} && pwd', f'ls -la {base}\npwd', 'ls -l "$PWD"'):
                assert not await listing(command)
            assert not await listing(f'ls -la {base}', args={'CommandLine': 'pwd'})
            assert not await listing(f'ls -la {base}', locations=[{'path': '/keys'}])
    asyncio.run(verify())


def test_custom_machine_with_no_pty_requires_working_worker_key(env, peer):
    endpoint = '/api/jira-agent/ssh-key-sessions'
    body = {'agent_group': 'HPC', 'executor_backend': 'antigravity', 'target': 'tester@node-a'}
    peer.machine_authorized = False
    denied = env.client.post(endpoint, json=body)
    assert denied.status_code == 502 and '预先授权' in denied.text
    peer.machine_authorized = True
    accepted = env.client.post(endpoint, json=body)
    assert accepted.status_code == 200, accepted.text
    key = accepted.json()['id']
    _until(lambda: env.client.get(f'{endpoint}/{key}').json()['status'] == 'succeeded')
    assert any('IdentitiesOnly=yes' in cmd and '/keys/worker' in cmd and cmd[-2:] == ['tester@node-a', 'true']
               for cmd in peer.commands)
