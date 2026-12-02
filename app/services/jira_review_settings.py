"""Independent, website-managed learning and evaluation defaults."""
import json
from dataclasses import replace

from app import runtime_config
from app.api.errors import ApiError
from app.db.connection import transaction
from app.integrations import jira_executor
from app.services import jira_agent_connections as connections, jira_agent_models
from app.timeutil import beijing_timestamp

PURPOSES = ('learning', 'evaluation')


def _check(purpose):
    if purpose not in PURPOSES:
        raise ValueError('未知服务用途')


def _row(name, purpose):
    _check(purpose)
    with connections._db() as conn:
        row = conn.execute('SELECT * FROM jira_review_defaults WHERE agent_group=? AND purpose=?', (name, purpose)).fetchone()
    return dict(row) if row else None


def resolve(name, purpose, saved=None):
    """Resolve credentials separately from the immutable, secret-free task binding."""
    _check(purpose)
    row = _row(name, purpose) if saved is None else None
    section = runtime_config.section('jira_' + purpose + ':' + name)
    values = saved if saved is not None else json.loads(row['config_json']) if row else {
        'connection_id': 'configured-' + purpose + '-codex', 'backend': 'codex',
        'model': section.get('MODEL', ''), 'model_provider': '',
        'effort': section.get('REASONING_EFFORT', ''),
        'timeout': int(section.get('TURN_TIMEOUT_SECONDS', 3600)),
    }
    if values['timeout'] < 60:
        raise ValueError('任务超时至少为 60 秒')
    if purpose == 'evaluation' and (not values.get('model') or not values.get('effort')):
        raise ValueError('请在平台配置中设置 AI 初评的模型和思考深度')
    key = values.get('connection_id', 'configured-' + purpose + '-codex')
    profile = next((p for p in connections.profiles(name, 'review') if p.connection_id == key), None)
    if profile is None:
        raise ValueError('尚未配置' + ('知识学习' if purpose == 'learning' else 'AI 初评') + '服务，请在平台配置中设置')
    connections.validate_review(name, profile)
    if saved and ((values.get('endpoint') and profile.endpoint != values['endpoint'])
                  or profile.executor_backend != values.get('backend', 'codex')):
        raise ValueError('本任务绑定的服务已改变，不能将原会话发送到另一实例')
    profile = replace(profile, model=values['model'], model_provider=values.get('model_provider', ''),
                      workspace_root=values.get('root') or profile.workspace_root,
                      opencode_agent=values.get('opencode_agent', profile.opencode_agent),
                      opencode_provider=values.get('opencode_provider', profile.opencode_provider))
    config = {**values, 'backend': profile.executor_backend, 'connection_id': profile.connection_id,
              'endpoint': profile.endpoint, 'root': profile.workspace_root,
              'opencode_agent': profile.opencode_agent, 'opencode_provider': profile.opencode_provider}
    return profile, config


def view(user, name, purpose):
    connections._authorize(user)
    row = _row(name, purpose)
    try:
        _, config = resolve(name, purpose)
    except ValueError as exc:
        if row:
            config = json.loads(row['config_json'])
        else:
            config = {'backend': 'codex', 'connection_id': '', 'model': '', 'model_provider': '', 'effort': '', 'timeout': 3600}
        return {**config, 'revision': row['revision'] if row else 0, 'error': str(exc)}
    return {**config, 'revision': row['revision'] if row else 0, 'error': ''}


async def catalog(user, name, connection_id):
    connections._authorize(user)
    profile = next((p for p in connections.profiles(name, 'review') if p.connection_id == connection_id), None)
    if profile is None:
        raise ApiError(404, '服务连接不存在')
    connections.validate_review(name, profile)
    async with jira_executor.create_client(profile) as client:
        return (await jira_agent_models.read_catalog(client, replace(profile, model=''))).view()


async def save(user, name, purpose, body):
    connections._authorize(user)
    _check(purpose)
    profile = next((p for p in connections.profiles(name, 'review') if p.connection_id == body['connection_id']), None)
    if profile is None or profile.executor_backend != body['backend']:
        raise ValueError('请选择有效的服务连接')
    connections.validate_review(name, profile)
    async with jira_executor.create_client(profile) as client:
        models = await jira_agent_models.read_catalog(client, replace(profile, model=''))
    provider = body['model_provider'] or models.default_provider
    model, effort = models.select(provider, body['model'], body['effort'])
    config = {'backend': profile.executor_backend, 'connection_id': profile.connection_id,
              'model_provider': provider, 'model': model, 'effort': effort, 'timeout': body['timeout']}
    with connections._db() as conn, transaction(conn, immediate=True):
        current = conn.execute('SELECT revision FROM jira_review_defaults WHERE agent_group=? AND purpose=?', (name, purpose)).fetchone()
        if (current['revision'] if current else 0) != body['revision']:
            raise ApiError(409, '设置已被修改，请重新读取后保存')
        conn.execute('''INSERT INTO jira_review_defaults VALUES(?,?,?,?,?,?)
            ON CONFLICT(agent_group,purpose) DO UPDATE SET config_json=excluded.config_json,
            revision=excluded.revision,updated_by=excluded.updated_by,updated_at=excluded.updated_at''',
            (name, purpose, json.dumps(config), body['revision'] + 1, user['username'], beijing_timestamp()))
    return view(user, name, purpose)
