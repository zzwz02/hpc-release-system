"""Select the native executor and keep existing conversations on their host."""
import json
from dataclasses import replace

from app.integrations.codex_app_server import CodexAppServerClient, CodexAppServerError
from app.integrations.opencode import OpenCodeClient


def binding(group):
    return {'backend': group.executor_backend, 'endpoint': group.endpoint,
            'workspace_root': group.workspace_root, 'ssh_key_path': group.ssh_key_path,
            'model_catalogs': list(group.model_catalogs), 'model': group.model}


def for_conversation(group, conversation):
    saved = json.loads(conversation.get('executor_binding_json') or '{}')
    if not saved:
        if group.executor_backend != 'codex':
            raise CodexAppServerError('旧对话尚未绑定执行后端；请先迁移绑定信息或新建对话')
        return group
    backend = saved.get('backend')
    endpoint = group.ws_url if backend == 'codex' else group.opencode_url if backend == 'opencode' else ''
    if not endpoint or endpoint != saved.get('endpoint'):
        raise CodexAppServerError('本对话绑定的执行服务已改变；不能将旧会话发送到另一实例')
    return replace(group, executor_backend=backend, workspace_root=saved['workspace_root'],
                   model=group.model if backend == group.executor_backend else saved.get('model', ''),
                   ssh_key_path=saved.get('ssh_key_path', group.ssh_key_path),
                   model_catalogs=tuple(tuple(item) for item in saved.get('model_catalogs', group.model_catalogs)))


def create_client(group, *, workspace="", **kwargs):
    if group.executor_backend == 'codex':
        return CodexAppServerClient(group.ws_url, group.ws_token, **kwargs)
    return OpenCodeClient(group.opencode_url, directory=group.workspace_root, file_root=workspace,
        agent=group.opencode_agent, provider=group.opencode_provider, model=group.model,
        auth_type=group.opencode_auth_type, token=group.opencode_token,
        username=group.opencode_username, password=group.opencode_password,
        ca_file=group.opencode_ca_file, public_key_path=group.ssh_key_path + '.pub' if group.ssh_key_path else '', **kwargs)
