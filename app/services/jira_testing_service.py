"""RM-managed test cases. Import is explicit; runs never fetch or update Jira."""
import copy
import json

from app.integrations import jira_executor
from app.api.errors import ApiError
from app.db.connection import transaction
from app.domain import jira_testing as domain, jira_agent, jira_test_package, jira_execution
from app.integrations import knowledge_service
from app.repositories import jira_testing_repo as repo, jira_agent_repo as agent, jira_test_evaluation_repo as evaluations
from app.repositories import jira_usage_repo
from app.repositories.base import dumps_json, new_id
from app.services import jira_agent_runner as execution
from app.services.jira_agent_service import assignee_name, _model_choice, execution_group
from app.services import jira_agent_preflight as preflight
from app.timeutil import beijing_timestamp


def detail(case_id):
    with execution.open_db() as conn:
        versions = repo.versions(conn, case_id)
        if not versions:
            raise ApiError(404, '测试用例不存在')
        for version in versions:
            version['input'] = json.loads(version.pop('input_json'))
            version['provenance'] = json.loads(version.pop('provenance_json'))
        return {'id': case_id, 'versions': versions, 'batches': repo.batches(conn, case_id),
                'builtin': repo.builtin(conn, case_id)}


def listing():
    with execution.open_db() as conn:
        return {'cases': repo.cases(conn), 'groups': [
            {'name': group.name, 'display_name': group.display_name, 'model': group.model,
             'machines': agent.list_machines(conn, group.name)}
            for group in execution.load_groups().values()
        ]}


def batches(case_id):
    with execution.open_db() as conn:
        return {'batches': repo.batches(conn, case_id)}


async def refresh_usage(cid):
    """Explicitly backfill retained native usage without rerunning the test."""
    with execution.open_db() as conn:
        conversation = agent.get_conversation(conn, cid)
        if not conversation or conversation['source_kind'] != 'test':
            raise ApiError(404, '测试运行不存在')
        turn = agent.latest_turn(conn, cid)
        group = execution.load_groups().get(conversation['agent_group'])
        if not group:
            raise ApiError(409, '原执行服务尚未配置')
        group = jira_executor.for_conversation(group, conversation)
        backend = group.executor_backend
        # A queued ACP continuation has not started writing to the previous native log.
        if turn['status'] == 'running' or (turn['status'] == 'queued' and
                                           (backend != 'antigravity' or not turn['resume_from'])):
            raise ApiError(409, '测试正在执行，用量会自动更新')
        if backend not in ('opencode', 'antigravity') or not conversation['thread_id']:
            raise ApiError(409, '仅支持从已绑定的 OpenCode 或 Antigravity 会话补录历史用量')
        name = jira_agent.EXECUTOR_NAMES[backend]
    async with jira_executor.create_client(group, workspace=conversation['workspace'], conversation_id=cid) as client:
        snapshot = await client.read_session_usage(conversation['thread_id'])
    if snapshot['busy']:
        raise ApiError(409, f'{name} 会话仍在执行，请结束后再补录')
    if snapshot['usage'] is None:
        raise ApiError(409, f'{name} 未保留可用的 Token 数据，不能补录为零')
    with execution.open_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        with transaction(conn):
            latest = agent.latest_turn(conn, cid)
            current = agent.get_conversation(conn, cid)
            if (not current or current['thread_id'] != conversation['thread_id'] or not latest
                    or latest['id'] != turn['id'] or latest['status'] != turn['status']):
                raise ApiError(409, '测试状态已改变，请刷新后再试')
            if backend == 'antigravity':
                bound = conn.execute('''SELECT codex_turn_id FROM jira_agent_turns
                    WHERE conversation_id=? AND codex_turn_id!='' ORDER BY seq DESC LIMIT 1''', (cid,)).fetchone()
                if not bound or bound['codex_turn_id'] != snapshot['remote_turn_id']:
                    raise ApiError(409, 'Antigravity 本轮记录与网站绑定不一致')
            jira_usage_repo.save(conn, cid, conversation['thread_id'], snapshot['remote_turn_id'],
                                 snapshot['usage'], finalized=True)
            return jira_usage_repo.metrics(conn, cid)


def resume(user, cid, turn_id):
    with execution.open_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        with transaction(conn):
            saved = repo.one(conn, '''SELECT v.* FROM jira_test_runs r JOIN jira_test_batches b ON b.id=r.batch_id
                JOIN jira_test_versions v ON v.id=b.version_id WHERE r.conversation_id=?''', (cid,))
            if not saved:
                raise ApiError(404, '测试运行不存在')
            previous = repo.one(conn, 'SELECT id FROM jira_agent_turns WHERE conversation_id=? AND resume_from=?', (cid, turn_id))
            if previous:
                return {'turn_id': previous['id']}
            turn = agent.latest_turn(conn, cid)
            if turn['id'] != turn_id:
                raise ApiError(409, '测试记录已更新，请刷新后再操作')
            conversation = agent.get_conversation(conn, cid)
            action = domain.recovery_action(turn, conversation['thread_id'], conversation['status'],
                has_remote_turn=any(t['codex_turn_id'] for t in agent.list_turns(conn, cid)))
            if not action:
                raise ApiError(409, '本次测试不能恢复，请重新运行测试')
            label = '重试启动' if action == 'start' else '继续执行'
            if turn['id'] in execution.runner._active:
                raise ApiError(409, '上次执行仍在收尾，请稍后再试')
            evaluation = evaluations.latest(conn, cid)
            if evaluation and evaluation['status'] in ('queued', 'running'):
                raise ApiError(409, '初评正在执行，请等待结束后继续')
            from app.services.jira_testing_batches import occupied
            if occupied(conn, [saved['case_id']]):
                raise ApiError(409, '该用例已有测试排队或执行中，请等待结束')
            group = execution.load_groups().get(conversation['agent_group'])
            if not group:
                raise ApiError(409, '原分析服务尚未配置')
            from app.services.jira_testing_execution import group_for
            group_for(conn, conversation, group)
            resumed = agent.create_turn(conn, conversation_id=cid, trigger='followup', created_by=user['username'],
                                        input_text=('重试启动：沿用原测试输入和配置。' if action == 'start' else
                                                    '继续执行：先核对已有实验和产物，再完成原测试。'),
                                        post_comment=False, model=turn['model'], effort=turn['effort'])
            agent.update_turn(conn, resumed['id'], resume_from=turn_id,
                              execution_snapshot_json=turn['execution_snapshot_json'], machines_used_json=turn['machines_used_json'])
            agent.add_event(conn, conversation_id=cid, turn_id=resumed['id'], kind='status', payload={
                'status': 'queued', 'text': f"{user['username']} 请求{label}，已加入队列；上次结束原因：{turn['error']}",
                'resume_from': turn_id})
            if evaluation and evaluation['status'] == 'awaiting':
                evaluations.update(conn, evaluation['id'], status='skipped', error='上次执行未形成结论，已请求继续执行', finished_at=beijing_timestamp())
            evaluations.enroll(conn, cid, saved)
    execution.runner.wake()
    return {'turn_id': resumed['id']}


def export_package(case_id, version_id):
    with execution.open_db() as conn:
        row = repo.one(conn, 'SELECT * FROM jira_test_versions WHERE case_id=? AND id=?', (case_id, version_id))
    if not row:
        raise ApiError(404, '测试输入不存在，请刷新后重试')
    row['input'] = json.loads(row.pop('input_json'))
    row['provenance'] = json.loads(row.pop('provenance_json'))
    return jira_test_package.encode(row)


def preview_package(raw):
    draft = jira_test_package.decode(raw)
    with execution.open_db() as conn:
        matches = repo.matching_cases(conn, domain.digest(draft['input']), draft['title'], draft['criteria'], draft['reference'])
    return {**draft, **matches}


def save(user, body, case_id=''):
    inputs = domain.validate(body['input'])
    domain.criteria_items(body.get('criteria', ''))
    if not body['title'].strip():
        raise ValueError('用例名称不能为空')
    if case_id:
        detail(case_id)
    if case_id and body.get('package_import') and body.get('import_update') != case_id:
        raise ApiError(409, '导入用例包只支持新建，不覆盖已有用例')
    existing = False
    with execution.open_db() as conn:
        # Serialize duplicate detection and creation, including simultaneous imports.
        conn.execute('BEGIN IMMEDIATE')
        with transaction(conn):
            if body.get('package_import'):
                matches = repo.matching_cases(conn, domain.digest(inputs), body['title'].strip(), body.get('criteria', ''), body.get('reference', ''))
                if body.get('import_update') and body['import_update'] not in {item['id'] for item in matches['duplicates']}:
                    raise ApiError(409, '选定用例的输入已变化，请重新导入并核对差异')
                if matches['duplicates']:
                    match = next((item for item in matches['duplicates'] if item['id'] == body.get('import_update')), matches['duplicates'][0])
                    case_id = match['id']
                    if match['review_differs'] and body.get('import_update') != case_id:
                        raise ApiError(409, '输入相同但通过标准或参考结果不同，请选择保留现有用例或确认更新标准')
                    existing = not match['review_differs']
                elif matches['same_name']:
                    raise ApiError(409, '已有同名但内容不同的用例，请修改名称后保存')
            if not existing:
                case_id = repo.save_version(conn, user['username'], case_id, body['title'].strip(),
                                           inputs, domain.digest(inputs), body.get('criteria', '').strip(),
                                           body.get('reference', ''), body['provenance'])
    return {**detail(case_id), 'existing': existing}


async def run(user, case_id, body):
    version = next((row for row in detail(case_id)['versions'] if row['id'] == body['version_id']), None)
    if not version:
        raise ApiError(404, '用例版本不存在')
    group = execution.load_groups().get(body['agent_group'])
    if not group:
        raise ValueError('请选择有效的分析组')
    group = execution_group(user, group, body.get('executor_backend', ''))
    with execution.open_db() as conn:
        prior = preflight.previous(conn, user, body)
        if prior:
            return {'batch_id': prior['consumed_by'], **detail(case_id)}
        scope = preflight.test_scope(conn, 'test', {**body, 'case_id': case_id})
        preflight.resolve(conn, user, group, body, scope)
    selection = await _model_choice(user, group.name, body, selected_group=group)
    pack = await knowledge_service.capture(group, complete=True)
    pack.update(commit=pack.get('deployed_commit', ''), ref='')
    with execution.open_db() as conn, transaction(conn):
        prior = preflight.previous(conn, user, body)
        if prior:
            return {'batch_id': prior['consumed_by'], **detail(case_id)}
        receipt = preflight.resolve(conn, user, group, body, scope)
        config = run_config(group, receipt, selection)
        bid, cid = enqueue(conn, user, version, group, pack, config)
        preflight.consume(conn, user, body, receipt, bid)
    execution.runner.wake()
    return {'batch_id': bid, **detail(case_id)}


def run_config(group, receipt, selection):
    config, snapshot = receipt['execution'], receipt['snapshot']
    model, effort, provider = selection
    machines = [{'ssh_target': r['target'], 'description': ''} for r in snapshot['results']]
    return {'agent_group': group.name, 'endpoint': group.endpoint,
            'executor_backend': group.executor_backend, 'executor_binding': jira_executor.binding(group),
            'model_provider': provider, 'model': model,
            'effort': effort, 'machine': jira_execution.legacy_machine(config), 'machines': machines,
            'execution': config, 'execution_snapshot': snapshot, 'timeout_seconds': group.turn_timeout_seconds}


def enqueue(conn, user, version, group, pack, settings):
    config = copy.deepcopy(settings)
    if "execution" not in config:
        config["execution"] = jira_execution.normalize(machine=config.get("machine", ""))
        config["execution_snapshot"] = jira_execution.legacy_snapshot(config.get("machine", ""), config.get("machines", []))
    config.update(skill_commit=pack.get('deployed_commit', ''), skill_source=pack.get('skill_source', 'analysis_service'),
                  skill_sha256=domain.pack_digest(pack), input_sha256=version['input_sha256'],
                  output_schema=jira_agent.RESULT_SCHEMA,
                  instructions=jira_agent.developer_instructions(group, version['input']['issue'].get('key', 'TEST'), '/TEST_WORKSPACE'))
    config['prompt'] = jira_agent.build_turn_prompt(
        trigger='handover', seq=1, issue=version['input']['issue'],
        owner=assignee_name(version['input']['issue']) or user['username'], created_by=user['username'],
        input_text=version['input'].get('note', ''),
        uploaded=[item['path'] for item in version['input']['files'] if item['path'].startswith('uploads/')],
        machine_text=jira_execution.instructions(config['execution'], config['execution_snapshot']))
    bid, cid = new_id('jtb'), new_id('jtr')
    from app.services import jira_skill_candidates
    workspace = (jira_skill_candidates.workspace(group.workspace_root, cid) if pack.get('candidate_id')
                 else f'{group.workspace_root}/tests/{cid}')
    if pack.get('candidate_id'):
        config['candidate_id'] = pack['candidate_id']
        config['base_commit'] = pack['base_commit']
        config['instructions'] += '\n本轮项目根目录就是工作目录。使用其中的 AGENTS.md 和 .agents/skills；不读取或修改其他项目的 skill。'
    conn.execute('INSERT INTO jira_test_batches VALUES(?,?,?,?,?,?)',
                 (bid, version['id'], dumps_json(config), dumps_json(pack), user['username'], beijing_timestamp()))
    agent.create_conversation(conn, conversation_id=cid, issue_key=cid, issue_summary=version['title'],
                              agent_group=group.name, owner=user['username'], created_by=user['username'],
                              workspace=workspace, machine=config['machine'], source_kind='test',
                              model_provider=config.get('model_provider', ''),
                              execution_config=config.get('execution'), execution_snapshot=config.get('execution_snapshot'),
                              executor_binding=jira_executor.binding(group))
    conn.execute('INSERT INTO jira_test_runs VALUES(?,?,?)', (cid, bid, 1))
    turn = agent.create_turn(conn, conversation_id=cid, trigger='handover', created_by=user['username'],
                             input_text=version['input']['note'], post_comment=False,
                             model=config['model'], effort=config['effort'])
    agent.add_event(conn, conversation_id=cid, turn_id=turn['id'], kind='user_message',
                    payload={'author': user['username'], 'text': version['input']['note'], 'files': [], 'post_comment': False})
    evaluations.enroll(conn, cid, version)
    return bid, cid


def review(user, conversation_id, body):
    with execution.open_db() as conn, transaction(conn, immediate=True):
        if not repo.one(conn, 'SELECT 1 FROM jira_test_runs WHERE conversation_id=?', (conversation_id,)):
            raise ApiError(404, '测试运行不存在')
        turn = agent.latest_turn(conn, conversation_id)
        if turn['status'] in ('queued', 'running') or turn['delivery_status'] == 'collecting':
            raise ApiError(409, '请等待测试结束后评价')
        if body['decision'] == 'pass' and (turn['status'] != 'completed' or turn['delivery_status'] != 'complete'):
            raise ValueError('执行或交付未完成，不能标记为通过')
        evaluation = evaluations.latest(conn, conversation_id)
        key = evaluations.evidence_key(conn, conversation_id)
        if body.get('evidence_key') and body['evidence_key'] != key:
            raise ApiError(409, '材料已更新，请刷新后复核')
        note = body['note'].strip()
        if body.get('confirm_ai'):
            if not evaluation or evaluation['status'] != 'completed' or evaluation['evidence_key'] != key or body.get('evaluation_id') != evaluation['id']:
                raise ApiError(409, '初评已更新，请刷新后确认')
            result = json.loads(evaluation['result_json'])
            if body['decision'] != result['decision']:
                raise ValueError('确认结果应与当前 AI 初评一致')
            note = note or '确认 AI 初评：' + result['summary']
        if not note:
            raise ValueError('请填写评价依据')
        rid = new_id('jrv')
        conn.execute('INSERT INTO jira_test_reviews(id,conversation_id,decision,note,reviewer,created_at) VALUES(?,?,?,?,?,?)',
                     (rid, conversation_id, body['decision'], note, user['username'], beijing_timestamp()))
        conn.execute('INSERT INTO jira_test_review_links VALUES(?,?,?)', (rid, evaluation['id'] if evaluation else '', key))
    return {'ok': True}


async def cancel_batch(batch_id):
    with execution.open_db() as conn, transaction(conn):
        rows = list(conn.execute("""SELECT t.id,t.conversation_id,t.status FROM jira_test_runs r
            JOIN jira_agent_turns t ON t.conversation_id=r.conversation_id WHERE r.batch_id=?""", (batch_id,)))
        if not rows:
            raise ApiError(404, '测试批次不存在')
        # Cancel queued repetitions together before interrupting the current one.
        for row in rows:
            if agent.cancel_queued_turn(conn, row['id'], '已取消测试批次'):
                agent.add_event(conn, conversation_id=row['conversation_id'], turn_id=row['id'],
                                kind='status', payload={'status': 'cancelled', 'text': '已取消测试批次'})
    for row in rows:
        if row['status'] == 'running':
            await execution.runner.stop_turn(row['id'], 'user')
    return {'ok': True}
