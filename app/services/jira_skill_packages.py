"""Upload, compare and freeze the knowledge used by a learning task."""
import asyncio
import json
from pathlib import PurePosixPath

from app.api.errors import ApiError
from app.db.connection import transaction
from app.integrations import knowledge_pack as packs, knowledge_service, jira_executor
from app.repositories.base import new_id
from app.services import jira_agent_connections as connections, jira_skill_sources as sources
from app.timeutil import beijing_timestamp


def profile(user, group, backend='', connection_id=''):
    connections._authorize(user)
    groups = connections.attach(connections._configured())
    if group not in groups:
        raise ApiError(404, '数字员工组不存在')
    if not backend:
        from app.repositories import jira_agent_repo
        with sources.db() as conn:
            saved = jira_agent_repo.model_defaults(conn, group)
        backend = saved['executor_backend'] if saved else groups[group].executor_backend
        connection_id = saved['connection_id'] if saved else groups[group].connection_id
    return jira_executor.select(groups[group], backend, connection_id)


def target(config):
    return {'backend': config.executor_backend, 'connection_id': config.connection_id,
            'endpoint': config.endpoint, 'workspace_root': config.workspace_root}


def upload(user, group, filename, data):
    connections._authorize(user)
    profile(user, group)
    pack = packs.read_zip(data)
    key = packs.save(pack)
    uid = new_id('jsu')
    with sources.db() as conn, transaction(conn):
        conn.execute('INSERT INTO jira_skill_uploads (id,agent_group,created_by,created_at,filename,pack_id) VALUES (?,?,?,?,?,?)',
                     (uid, group, user['username'], beijing_timestamp(), PurePosixPath(filename or 'skill.zip').name[:200], key))
    return {'id': uid, 'pack_id': key, 'filename': PurePosixPath(filename or 'skill.zip').name,
            'files': len(pack['hashes'])}


def get(user, uid, group=None, conn=None):
    if conn is None:
        with sources.db() as db:
            return get(user, uid, group, db)
    row = conn.execute('SELECT * FROM jira_skill_uploads WHERE id=?', (uid,)).fetchone()
    if not row or row['created_by'] != user['username'] or (group and row['agent_group'] != group):
        raise ApiError(404, '上传的 Skill 包不存在，请重新上传')
    return dict(row)


async def actual(config):
    data = await knowledge_service._read(config, 'archive')
    import base64
    pack = packs.from_bytes({p: base64.b64decode(v, validate=True) for p, v in data['files'].items()}, data['modes'])
    return pack, data


async def compare(user, uid, backend='', connection_id=''):
    row = get(user, uid)
    config = profile(user, row['agent_group'], backend, connection_id)
    record = {'target': target(config), 'captured_at': beijing_timestamp(), 'actual_id': '', 'error': '', 'changes': []}
    try:
        pack, _ = await actual(config)
        record['actual_id'] = await asyncio.to_thread(packs.save, pack)
        record['changes'] = await asyncio.to_thread(packs.compare, pack, packs.load(row['pack_id']))
    except (ValueError, RuntimeError, OSError, TimeoutError):
        record['error'] = '未能读取分析服务当前 Skill，请重试，或明确选择仅使用上传包。'
    with sources.db() as conn, transaction(conn):
        if get(user, uid, conn=conn)['job_id']:
            raise ApiError(409, '该包已用于学习，请重新上传以开始新任务')
        conn.execute('UPDATE jira_skill_uploads SET comparison_json=? WHERE id=?', (json.dumps(record, ensure_ascii=False), uid))
    return {**record, 'pack_id': row['pack_id'], 'matched': bool(record['actual_id'] == row['pack_id']),
            'comparison_id': fingerprint(record)}


def fingerprint(record):
    import hashlib
    return hashlib.sha256(json.dumps(record, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def freeze(conn, user, group, uid, comparison_id, choice):
    row = get(user, uid, group, conn)
    if row['job_id']:
        raise ApiError(409, '每次新建学习任务都需要重新上传 Skill 包')
    record = json.loads(row['comparison_json'])
    if not record or fingerprint(record) != comparison_id:
        raise ApiError(409, '请先比对上传包与分析服务的 Skill')
    chosen = record['target']
    config = profile(user, group, chosen['backend'], chosen['connection_id'])
    if target(config) != chosen:
        raise ApiError(409, '分析服务连接已改变，请重新比对')
    if record['error'] and choice != 'upload_only':
        raise ApiError(409, '请重试读取，或明确选择仅使用上传包')
    if record['changes'] and choice != 'uploaded':
        raise ApiError(409, '上传包与部署内容不同，请确认以上传包为学习基线')
    return {'kind': 'upload', 'pack_id': row['pack_id'], 'commit': 'upload:' + row['pack_id'],
            'name': row['filename'], 'scope': '.agents/skills/hpc-jira-agent', 'directory': '',
            'upload_id': uid, 'comparison': {**record, 'changes': [{k: c[k] for k in ('path', 'status')} for c in record['changes']]}, 'choice': choice}


def learning(source):
    target_pack = packs.snapshot(source)
    record = source['comparison']
    actual_pack = packs.load(record['actual_id']) if record['actual_id'] else {'files': {}, 'hashes': {}}
    # Binary resources remain in the immutable package for export and testing;
    # the curator receives an index of them, rather than base64 in its prompt.
    def reference(pack, key):
        return {**{k: v for k, v in pack.items() if k != 'binary'}, 'pack_id': key,
                'binary_files': {p: pack['hashes'][p] for p in pack.get('binary', {})}}
    return {'repository': reference(target_pack, source['pack_id']),
            'analysis': reference(actual_pack, record['actual_id']),
            'repository_only': not bool(record['actual_id']), 'differences': [c['path'] for c in record['changes']],
            'captured_at': record['captured_at']}
