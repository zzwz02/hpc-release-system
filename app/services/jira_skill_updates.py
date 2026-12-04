"""Explicit RM updates, separate from learning review and Git publication."""
import asyncio
import hashlib
import json

from app.api.errors import ApiError
from app.db.connection import transaction
from app.integrations import jira_executor, knowledge_pack as packs, knowledge_runtime, knowledge_update
from app.repositories.base import new_id
from app.repositories import jira_learning_repo
from app.services import jira_skill_packages as packages, jira_skill_sources as sources
from app.timeutil import beijing_timestamp


def selected(user, group, upload_id='', candidate_id=''):
    if bool(upload_id) == bool(candidate_id):
        raise ValueError('请选择上传包或已审核的候选包')
    if upload_id:
        row = packages.get(user, upload_id, group)
        return packs.load(row['pack_id'])
    from app.services import jira_skill_candidates
    candidate = jira_skill_candidates.get(candidate_id, include_pack=True)
    with sources.db() as conn:
        jira_skill_candidates.check(conn, candidate, group, approved=True)
    return candidate['pack']


def identity(endpoint):
    # Block new dispatches to this endpoint while replacement is in flight.
    return hashlib.sha256(endpoint.rstrip('/').encode()).hexdigest()


def busy(conn, endpoint):
    return conn.execute("SELECT 1 FROM jira_skill_updates WHERE target=? AND status IN ('updating','uncertain')", (identity(endpoint),)).fetchone() is not None


def proposal_updates(conn, job_id='', group=''):
    """Check each proposal against the latest recorded service package."""
    from app.integrations.knowledge_repository import prefix
    from app.services.jira_skill_candidates import versions
    result, cache = {}, {}
    for row in jira_learning_repo.skill_updates(conn, job_id, group):
        pack = json.loads(row['pack_json'])
        key = row['latest_pack'] if row['latest_status'] == 'succeeded' else ''
        if key and key not in cache:
            try:
                cache[key] = packs.load(key)
            except (OSError, ValueError):
                cache[key] = {}  # An unreadable snapshot cannot confirm deployment.
        actual = cache.get(key, {})
        for version in json.loads(row['proposals_json']):
            proposal = jira_learning_repo.get_proposal(conn, version['id'])
            if not proposal or versions([proposal])[0] != version:
                continue
            paths = {item['path'] for item in proposal['files']} | proposal['dependencies'].keys()
            paths = {path.removeprefix(prefix(pack.get('source'))) for path in paths}
            current = row['status'] == 'succeeded' and bool(actual) and all(
                actual['hashes'].get(p) == pack['hashes'][p]
                and actual['modes'].get(p) == pack.get('modes', {}).get(p, 0o755 if p in pack.get('executable', []) else 0o644)
                for p in paths)
            result.setdefault(proposal['id'], []).append({
                **{k: row[k] for k in ('id', 'status', 'target_name', 'created_by', 'created_at', 'error')},
                'current': current})
    return result


def _update_profile(user, group, backend, connection_id):
    config = packages.profile(user, group, backend, connection_id)
    if config.executor_backend == 'antigravity':
        raise ApiError(409, 'Antigravity 使用容器挂载的只读知识包，请在部署端更新')
    return config


async def preview(user, group, backend, connection_id, upload_id='', candidate_id=''):
    config = _update_profile(user, group, backend, connection_id)
    after = selected(user, group, upload_id, candidate_id)
    before, _ = await packages.actual(config)
    return {'before_id': await asyncio.to_thread(packs.save, before), 'after_id': await asyncio.to_thread(packs.save, after),
            'target': packages.target(config), 'changes': await asyncio.to_thread(packs.compare, before, after)}


async def apply(user, group, backend, connection_id, upload_id, candidate_id, before_id, after_id, expected_target):
    config = _update_profile(user, group, backend, connection_id)
    if packages.target(config) != expected_target:
        raise ApiError(409, '服务连接已改变，请重新预览')
    after = selected(user, group, upload_id, candidate_id)
    if packs.digest(after) != after_id:
        raise ApiError(409, '待更新内容已改变，请重新预览')
    backend = config.executor_backend
    connection_id = config.connection_id
    connections = packages.connections.list_connections(user, group)['connections']
    label = next((row['name'] for row in connections if row['executor_backend'] == backend
                  and row['connection_id'] == connection_id), backend)
    uid = new_id('jsd')
    with sources.db() as conn, transaction(conn, immediate=True):
        if busy(conn, config.endpoint):
            raise ApiError(409, '该服务正在更新或有待核对的更新，请先查看更新记录')
        running = conn.execute("SELECT c.executor_binding_json FROM jira_agent_conversations c JOIN jira_agent_turns t ON t.conversation_id=c.id WHERE t.status='running'").fetchall()
        if any(json.loads(r[0] or '{}').get('endpoint') in (None, '', config.endpoint) for r in running):
            raise ApiError(409, '执行服务仍有任务运行，请在任务结束后更新')
        conn.execute('''INSERT INTO jira_skill_updates
            (id,target,agent_group,backend,connection_id,before_id,after_id,status,created_by,created_at,error,candidate_id,target_name)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (uid, identity(config.endpoint), group, backend, connection_id, before_id, after_id, 'updating',
             user['username'], beijing_timestamp(), '', candidate_id, label))
    status, error, changed = 'failed', '', False
    try:
        async with jira_executor.create_client(config, client_name='skill_update') as client:
            await knowledge_update.idle(client, backend, config.workspace_root.rstrip('/').rsplit('/', 1)[0])
            before, data = await packages.actual(config)
            if packs.digest(before) != before_id:
                raise ApiError(409, '部署 Skill 已在预览后改变，请重新预览')
            root = data['root']
            await knowledge_update.stage(client, root, uid, before, after)
            await knowledge_update.idle(client, backend, root)
            changed = True  # A lost response is ambiguous; attempt rollback too.
            await knowledge_update.execute(client, root, uid, 'apply')
            try:
                await knowledge_runtime.check_loaded(client, config.workspace_root.rstrip('/').rsplit('/', 1)[0], backend, root, after)
                actual, _ = await packages.actual(config)
                if packs.digest(actual) != after_id:
                    raise ValueError('更新后内容校验不一致')
            except BaseException:
                await knowledge_update.execute(client, root, uid, 'rollback')
                await knowledge_runtime.check_loaded(client, config.workspace_root.rstrip('/').rsplit('/', 1)[0], backend, root, before)
                changed = False
                raise
            await knowledge_update.execute(client, root, uid, 'finalize')
            status = 'succeeded'
    except BaseException as exc:
        error = str(exc) if isinstance(exc, (ValueError, ApiError)) else '连接中断或加载校验失败，请读取当前 Skill 核对更新结果'
        if changed:
            status = 'uncertain'
        raise
    finally:
        with sources.db() as conn, transaction(conn):
            conn.execute('UPDATE jira_skill_updates SET status=?,error=? WHERE id=?', (status, error, uid))
    return {'id': uid, 'status': status, 'skill_sha256': after_id}


def history(user, group, backend, connection_id):
    config = packages.profile(user, group, backend, connection_id)
    with sources.db() as conn:
        return {'updates': [dict(r) for r in conn.execute('SELECT id,before_id,after_id,status,created_by,created_at,error FROM jira_skill_updates WHERE target=? ORDER BY rowid DESC LIMIT 20', (identity(config.endpoint),))]}


async def reconcile(user, group, backend, connection_id, uid):
    config = packages.profile(user, group, backend, connection_id)
    with sources.db() as conn:
        row = conn.execute('SELECT * FROM jira_skill_updates WHERE id=? AND target=?', (uid, identity(config.endpoint))).fetchone()
    if not row or row['status'] != 'uncertain':
        raise ApiError(409, '该记录不需要核对')
    async with jira_executor.create_client(config, client_name='skill_update_check') as client:
        await knowledge_update.idle(client, config.executor_backend, config.workspace_root.rstrip('/').rsplit('/', 1)[0])
        actual, data = await packages.actual(config)
        key = packs.digest(actual)
        if key not in (row['before_id'], row['after_id']):
            raise ApiError(409, '当前内容与更新前后都不一致，请下载核对并人工恢复')
        await knowledge_runtime.check_loaded(client, config.workspace_root.rstrip('/').rsplit('/', 1)[0], config.executor_backend, data['root'], actual)
        await knowledge_update.execute(client, data['root'], uid, 'finalize')
    with sources.db() as conn, transaction(conn):
        conn.execute("UPDATE jira_skill_updates SET status=?,error='' WHERE id=? AND status='uncertain'", ('succeeded' if key == row['after_id'] else 'failed', uid))
    return history(user, group, backend, connection_id)
