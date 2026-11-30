"""Website-managed OpenCode connections; credentials never enter task snapshots."""
from __future__ import annotations

import asyncio
import json
import os
import ssl
import threading
from dataclasses import replace
from urllib.parse import urlsplit

from app import runtime_config
from app.api.errors import ApiError, AuthzError
from app.config import settings
from app.db.connection import transaction
from app.db.jira_agent_connection import connect_jira_agent
from app.domain import jira_agent as domain
from app.integrations import jira_executor
from app.integrations.codex_app_server import CodexAppServerError
from app.repositories import jira_agent_repo as repo
from app.repositories.base import new_id
from app.services import jira_agent_models

_KEY_LOCK = threading.Lock()
_CONFIGURED = 'configured-opencode'


def _db():
    return connect_jira_agent(settings.jira_agent_database_url)


def _cipher(create=False):
    from cryptography.fernet import Fernet
    path = settings.jira_agent_data_dir / 'credentials' / 'opencode.key'
    with _KEY_LOCK:
        if create and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
                stream.write(Fernet.generate_key())
                stream.flush()
                os.fsync(stream.fileno())
        try:
            return Fernet(path.read_bytes())
        except (OSError, ValueError) as exc:
            raise ApiError(503, 'OpenCode 授权加密密钥不可用，请恢复网站数据目录中的 credentials/opencode.key') from exc


def _decrypt(row):
    from cryptography.fernet import InvalidToken
    try:
        return _cipher().decrypt(row['token_ciphertext'].encode()).decode()
    except (InvalidToken, UnicodeError) as exc:
        raise ApiError(503, 'OpenCode 授权无法解密，请恢复与数据库配套的 credentials/opencode.key') from exc


def _configured():
    return domain.groups_from_sections(*runtime_config.agent_execution_sections())


def _authorize(user):
    from app.services.jira_agent_service import _is_rm
    if not _is_rm(user):
        raise AuthzError('只有 RM 可以管理服务连接')


def _profile(base, row):
    config = json.loads(row['config_json'])
    return replace(base, executor_backend='opencode', connection_id='' if row['id'] == _CONFIGURED else row['id'],
                   ws_url='', ws_token='', model_catalogs=(), model_provider='', executors=(),
                   opencode_url=row['endpoint'], opencode_token=_decrypt(row), opencode_auth_type='bearer',
                   opencode_username='', opencode_password='', **config)


def attach(groups):
    """Keep configured profiles and add stable, independently bound website connections."""
    with _db() as conn:
        for name, base in groups.items():
            profiles = list(base.executors or (base,))
            for row in repo.connections(conn, name):
                profile = _profile(base, row)
                if row['id'] == _CONFIGURED:
                    profiles = [p for p in profiles if p.executor_backend != 'opencode' or p.connection_id]
                    if base.executor_backend == 'opencode' and not base.connection_id:
                        base = profile
                    profiles.insert(0, profile)
                else:
                    profiles.append(profile)
            groups[name] = replace(base, executors=tuple(profiles))
    return groups


def _view(profile, row=None):
    return {'id': row['id'] if row else 'configured-' + profile.executor_backend,
            'connection_id': profile.connection_id, 'executor_backend': profile.executor_backend,
            'name': row['name'] if row else ('OpenCode' if profile.executor_backend == 'opencode' else 'Codex') + '（配置文件）',
            'url': profile.endpoint, 'agent': profile.opencode_agent, 'workspace_root': profile.workspace_root,
            'ssh_key_path': profile.ssh_key_path, 'has_token': bool(profile.opencode_token),
            'has_custom_ca': bool(profile.opencode_ca_pem),
            'editable': profile.executor_backend == 'opencode' and profile.opencode_auth_type == 'bearer',
            'revision': row['revision'] if row else 0,
            'updated_by': row['updated_by'] if row else '', 'updated_at': row['updated_at'] if row else ''}


def list_connections(user, name):
    _authorize(user)
    groups = attach(_configured())
    if name not in groups:
        raise ApiError(404, '数字员工组不存在')
    with _db() as conn:
        rows = {row['id']: row for row in repo.connections(conn, name)}
    return {'connections': [_view(p, rows.get(p.connection_id or 'configured-' + p.executor_backend))
                            for p in groups[name].executors]}


def _candidate(user, name, body, key):
    _authorize(user)
    groups = _configured()
    if name not in groups:
        raise ApiError(404, '数字员工组不存在')
    base = groups[name]
    with _db() as conn:
        rows = repo.connections(conn, name)
    row = next((item for item in rows if item['id'] == key), None)
    original = _profile(base, row) if row else (
        jira_executor.select(base, 'opencode', '') if key == _CONFIGURED else None)
    if key and not original:
        raise ApiError(404, '服务连接不存在')
    if original and original.opencode_auth_type != 'bearer':
        raise ValueError('该连接使用账号密码授权，请继续在原配置文件中维护')
    if body['revision'] != (row['revision'] if row else 0):
        raise ApiError(409, '连接已被其他人修改，请重新打开后再保存')
    endpoint = body['url'].strip().rstrip('/')
    try:
        parsed = urlsplit(endpoint)
        valid = (parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password
                 and not parsed.query and not parsed.fragment and '\\' not in endpoint
                 and not any(c.isspace() or ord(c) < 32 for c in endpoint)
                 and (parsed.port is None or 0 < parsed.port <= 65535))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError('请填写不含账号、查询参数和片段的 HTTPS 服务地址')
    if original and endpoint != original.endpoint:
        raise ApiError(409, '更换服务地址请添加新连接，已有对话继续使用原服务')
    configured = base.executors or (base,)
    if not original and (any(r['endpoint'] == endpoint for r in rows)
                         or any(p.endpoint == endpoint for p in configured)):
        raise ApiError(409, '该地址已有连接，请编辑已有服务')
    token = body['token'] or (original.opencode_token if original else '')
    if not token or len(token) > 16384 or any(c.isspace() or ord(c) < 32 for c in token):
        raise ValueError('请填写有效的 OpenCode Token')
    title = body['name'].strip()
    if not title:
        raise ValueError('请填写服务名称')
    workspace, ssh = body['workspace_root'].strip().rstrip('/'), body['ssh_key_path'].strip()
    for path in (workspace, ssh):
        if path and (not path.startswith('/') or any(ord(c) < 32 for c in path)):
            raise ValueError('任务目录和 SSH 密钥路径必须是服务上的绝对路径')
    agent = body['agent'].strip()
    ca = body.get('ca_pem')
    ca = original.opencode_ca_pem if ca is None and original else ca or ''
    if ca:
        if len(ca.encode()) > 128 * 1024 or 'PRIVATE KEY' in ca:
            raise ValueError('请上传不含私钥、大小不超过 128 KiB 的 CA 证书')
        try:
            ssl.create_default_context(cadata=ca)
        except (ssl.SSLError, ValueError) as exc:
            raise ValueError('CA 证书格式不正确，请使用 PEM 格式证书') from exc
    trust = original or next((p for p in configured if p.executor_backend == 'opencode'), None)
    candidate = replace(base, executors=(), executor_backend='opencode', connection_id=key,
                        ws_url='', ws_token='', model_catalogs=(), model_provider='', model='',
                        opencode_url=endpoint, opencode_auth_type='bearer', opencode_token=token,
                        opencode_username='', opencode_password='', opencode_provider='', opencode_agent=agent,
                        workspace_root=workspace, ssh_key_path=ssh,
                        opencode_ca_file=trust.opencode_ca_file if trust else '', opencode_ca_pem=ca)
    return candidate, title


async def _inspect(profile):
    try:
        async with asyncio.timeout(25), jira_executor.create_client(profile, request_timeout=10) as client:
            info = await client.connection_info()
            workspace = profile.workspace_root or info['directory']
            agent = profile.opencode_agent or ('hpc-jira' if 'hpc-jira' in info['agents'] else (
                info['agents'][0] if len(info['agents']) == 1 else ''))
            if agent and agent not in info['agents']:
                raise ValueError('所选 Agent 在服务中不存在，请重新选择')
            profile = replace(profile, workspace_root=workspace, opencode_agent=agent,
                              opencode_provider=info['provider'], model=info['model'])
            client.provider, client.model = info['provider'], info['model']
            catalog = await jira_agent_models.read_catalog(client, profile)
            return profile, {'agents': info['agents'], 'agent': agent, 'workspace_root': workspace,
                             'catalog': catalog.view()}
    except TimeoutError as exc:
        raise ApiError(502, '检查连接超时，请检查服务地址和网络后重试') from exc
    except CodexAppServerError as exc:
        raise ApiError(502, str(exc)) from exc


async def check(user, name, body, key=''):
    profile, _ = _candidate(user, name, body, key)
    _, info = await _inspect(profile)
    return info


async def save(user, name, body, key=''):
    profile, title = _candidate(user, name, body, key)
    # Validate the submitted values again; a client-side check is not a receipt.
    profile, _ = await _inspect(profile)
    if not profile.opencode_agent or not profile.workspace_root.startswith('/'):
        raise ValueError('请选择 Agent 并填写任务目录')
    fields = ('workspace_root', 'ssh_key_path', 'opencode_agent', 'opencode_provider', 'model',
              'opencode_ca_file', 'opencode_ca_pem')
    values = {'name': title, 'endpoint': profile.endpoint,
              'config': {field: getattr(profile, field) for field in fields},
              'token_ciphertext': _cipher(create=True).encrypt(profile.opencode_token.encode()).decode()}
    key = key or new_id('jec')
    with _db() as conn, transaction(conn):
        if not repo.save_connection(conn, name, key, values, body['revision'], user['username']):
            raise ApiError(409, '连接已存在或已被其他人修改，请重新读取后再保存')
        row = next(r for r in repo.connections(conn, name) if r['id'] == key)
    return _view(replace(profile, connection_id='' if key == _CONFIGURED else key), row)
