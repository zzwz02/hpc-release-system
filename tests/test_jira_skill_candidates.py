"""Candidate packages use real Git objects and isolated files, never deployed files."""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.errors import ApiError
from app.db.connection import transaction
from app.domain import jira_learning, jira_testing
from app.integrations import knowledge_repository as repository, knowledge_runtime
from app.repositories import jira_learning_repo as learning, jira_agent_repo as agent
from app.services import jira_skill_candidates as candidates, jira_skill_sources as sources
from app.services import jira_learning_service, jira_testing_service, jira_testing_execution
from tests.learning_helpers import commit, git
from tests.test_jira_learning_workflow import env, stage, RM, PREFIX
from tests.test_opencode_executor import native


def approved(conn, **kwargs):
    job, proposal = stage(conn, **kwargs)
    jira_learning_service.review(RM, proposal['id'], 'approved', '')
    return job, proposal


def test_candidate_uses_committed_baseline_and_does_not_change_source(env):
    root, _, conn = env
    commit(root, {PREFIX + 'run.sh': '#!/bin/sh\nexit 0\n'})
    (root / PREFIX / 'run.sh').chmod(0o755)
    git(root, 'add', '.'); git(root, 'commit', '-qm', 'executable')
    job, proposal = approved(conn)
    (root / 'AGENTS.md').write_text('Uncommitted edits stay here')
    before = git(root, 'status', '--porcelain')
    value = candidates.create(RM, job['id'], [proposal['id']])
    pack = candidates.get(value['id'], include_pack=True)['pack']
    assert pack['files'][PREFIX + 'SKILL.md'] == proposal['files'][0]['updated_text']
    assert pack['files']['AGENTS.md'] != (root / 'AGENTS.md').read_text()
    assert PREFIX + 'run.sh' in pack['executable']
    assert git(root, 'status', '--porcelain') == before
    assert 'pack' not in value
    candidates.check(conn, value, 'HPC')
    with pytest.raises(ValueError, match='分析组'):
        candidates.check(conn, value, 'OTHER')
    conn.execute("UPDATE jira_learning_proposals SET status='rejected' WHERE id=?", (proposal['id'],))
    conn.commit()
    with pytest.raises(ApiError, match='变化'):
        candidates.check(conn, value, 'HPC')


@pytest.mark.parametrize('bad', [[], ['missing'], ['same', 'same']])
def test_candidate_requires_approved_current_proposals(env, bad):
    _, _, conn = env
    job, proposal = stage(conn)
    with pytest.raises((ValueError, ApiError)):
        candidates.create(RM, job['id'], bad or [proposal['id']])


def test_legacy_repository_subdirectory_preserves_snapshot_and_patch_paths(env):
    root, _, conn = env
    source = {'url': 'git@example.invalid:skills.git', 'branch': 'main',
              'directory': 'packages/hpc', 'scope': PREFIX.rstrip('/'), 'name': 'skills'}
    cache = repository.location(source)
    cache.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(root, cache)
    sha = commit(cache, {'packages/hpc/AGENTS.md': 'Identity\n',
                         'packages/hpc/' + PREFIX + 'SKILL.md': '# Workflow\n'})
    source['commit'] = sha
    with transaction(conn):
        job = learning.create_job(conn, 'MC3-2', 'HPC', 'rm', repository_source=source)
    snapshot = repository.snapshot(sha, source=source, complete=True)
    assert set(repository.package(snapshot)['files']) == {'AGENTS.md', PREFIX + 'SKILL.md'}
    assert repository.allowed('packages/hpc/' + PREFIX + 'SKILL.md', source=source, writable=True)
    assert not repository.allowed(PREFIX + 'SKILL.md', source=source, writable=True)
    assert not repository.allowed('packages/hpc/AGENTS.md', source=source, writable=True)
    commit(cache, {'packages/hpc/' + PREFIX + 'SKILL.md': '# Newer workflow\n'})
    (cache / 'AGENTS.md').write_text('Uncommitted edits stay here')
    before = git(cache, 'status', '--porcelain')
    frozen = sources.for_job(job['id'])
    assert frozen['commit'] == sha
    assert repository.snapshot(frozen['commit'], source=frozen, complete=True) == snapshot
    assert git(cache, 'status', '--porcelain') == before
    patch = jira_learning._proposal_patch('packages/hpc/' + PREFIX + 'SKILL.md', '# Newer workflow\n', '# Edited\n')
    subprocess.run(['git', 'apply', '--check', '-'], cwd=cache, input=patch, text=True, check=True)


class LocalFiles:
    """Filesystem transport only: execute the real preparation/check scripts."""
    async def exec_command(self, command, timeout_ms):
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout_ms / 1000)
        return {'exitCode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}

    async def create_directory(self, path):
        Path(path).mkdir(parents=True, exist_ok=True)

    async def write_file(self, path, content):
        Path(path).write_bytes(content)

    async def request(self, method, params):
        assert method == 'skills/list' and params['forceReload']
        root = params['cwds'][0]
        path = Path(root) / PREFIX / 'SKILL.md'
        assert path.is_file()
        return {'data': [{'cwd': root, 'skills': [{'name': 'hpc-jira-agent', 'path': str(path)}]}]}


@pytest.mark.parametrize('uploaded', [False, True])
def test_candidate_preparation_runs_outside_formal_project_and_detects_changes(env, tmp_path, uploaded):
    _, _, conn = env
    if uploaded:
        from app.integrations import knowledge_pack
        from tests.test_jira_skill_packages import bundle
        original = bundle()
        key = knowledge_pack.save(original)
        source = {'kind':'upload','pack_id':key,'commit':'upload:'+key,'scope':PREFIX.rstrip('/'),'directory':'','name':'Skill ZIP'}
        job, proposal = approved(conn, snapshot=knowledge_pack.snapshot(source))
    else:
        job, proposal = approved(conn)
    if uploaded:
        from app.services import jira_learning_handoff
        jira_learning_service.record_publication(RM, proposal['id'], 'a'*40, 'Manually committed')
        assert jira_learning_handoff.export(job['id'], [proposal['id']]).startswith(b'PK')
    candidate = candidates.create(RM, job['id'], [proposal['id']])
    pack = candidates.get(candidate['id'], include_pack=True)['pack']
    formal = tmp_path / 'formal'
    formal.mkdir()
    (formal / 'AGENTS.md').write_text('PRODUCTION')
    group = SimpleNamespace(name='HPC', display_name='HPC', workspace_root=str(formal / 'workspaces'),
        executor_backend='codex', connection_id='', endpoint='ws://isolated', ssh_key_path='', model_catalogs=(),
        model='test', model_provider='', opencode_agent='hpc-jira', opencode_provider='')
    data = {'issue': {'key': 'MC3-1', 'summary': 'Regression', 'description': 'Input only', 'comments': [], 'attachments': []}, 'note': 'Investigate', 'files': []}
    case = jira_testing_service.save(RM, {'title': 'Fixture', 'input': data, 'provenance': {}})
    with transaction(conn):
        version = case['versions'][0]
        _, cid = jira_testing_service.enqueue(conn, RM, version, group, pack,
            {'model': 'test', 'effort': 'high', 'machine': '', 'machines': [], 'executor_backend': 'codex',
             'executor_binding': {'workspace_root': group.workspace_root}})
    conversation = agent.get_conversation(conn, cid)
    assert not Path(conversation['workspace']).is_relative_to(formal)
    turn = agent.latest_turn(conn, cid)
    asyncio.run(jira_testing_execution.prepare(conn, LocalFiles(), conversation, turn['id']))
    assert (formal / 'AGENTS.md').read_text() == 'PRODUCTION'
    path = Path(conversation['workspace']) / PREFIX / 'SKILL.md'
    assert path.read_text() == proposal['files'][0]['updated_text']
    if uploaded:
        assert (path.parent/'image.png').read_bytes() == knowledge_pack.content(original)[PREFIX+'image.png']
        assert (path.parent/'run.sh').stat().st_mode & 0o777 == 0o750
        assert knowledge_pack.load(key)['files'][PREFIX+'SKILL.md'] != path.read_text()
    asyncio.run(jira_testing_execution.check_workspace(conn, LocalFiles(), conversation))
    path.write_text('Changed after test')
    with pytest.raises(ValueError):
        asyncio.run(jira_testing_execution.check_workspace(conn, LocalFiles(), conversation))


def test_candidate_directory_cannot_resolve_to_formal_files(tmp_path):
    formal = tmp_path / 'formal'
    formal.mkdir()
    link = tmp_path / 'formal-skill-tests'
    link.symlink_to(formal, target_is_directory=True)
    target = candidates.workspace(str(formal / 'workspaces'), 'jtr_example')
    with pytest.raises(ValueError, match='重叠或存在软链接'):
        asyncio.run(knowledge_runtime.check_location(LocalFiles(), target, str(formal / 'workspaces')))


def test_unconfirmed_skill_loading_stops_before_execution():
    class WrongDirectory(LocalFiles):
        async def request(self, method, params):
            return {'data': [{'cwd': params['cwds'][0], 'skills': [
                {'name': 'hpc-jira-agent', 'path': '/formal/' + PREFIX + 'SKILL.md'}]}]}
    with pytest.raises(ValueError, match='未确认加载'):
        asyncio.run(knowledge_runtime.check_loaded(WrongDirectory(), '/candidate', 'codex'))


def test_adapter_files_are_part_of_frozen_test_digest():
    pack = {'files': {'AGENTS.md': 'base'}, 'adapter_files': knowledge_runtime.opencode_files('hpc-jira')}
    before = jira_testing.pack_digest(pack)
    assert 'hpc-jira' in json.loads(pack['adapter_files']['opencode.json'])['agent']
    pack['adapter_files']['OPENCODE.md'] += 'changed'
    assert jira_testing.pack_digest(pack) != before


def test_opencode_candidate_reloads_only_its_project_and_uses_local_entry(native):
    disposed = []

    @native.app.post('/instance/dispose')
    async def dispose(directory: str):
        disposed.append(directory)
        return True

    @native.app.get('/skill')
    async def skills(directory: str):
        path = Path(directory) / PREFIX / 'SKILL.md'
        return [{'name': 'hpc-jira-agent', 'location': str(path), 'content': path.read_text()}] if path.exists() else []

    formal = native.root
    (formal / 'AGENTS.md').write_text('Production identity')
    workspace = candidates.workspace(str(formal / 'workspaces'), 'jtr_candidate')
    files = {'AGENTS.md': 'Candidate identity', PREFIX + 'SKILL.md': '# Candidate workflow'}
    files.update(knowledge_runtime.opencode_files())

    async def run():
        async with native.client() as client:
            await knowledge_runtime.check_location(client, workspace, str(formal / 'workspaces'))
            await client.restore_snapshot(workspace, files, [])
            await knowledge_runtime.check_loaded(client, workspace, 'opencode')
            thread = await client.start_thread(cwd=workspace, developer_instructions='Use this project', model='deepseek')
            assert native.sessions[thread['id']]['directory'] == workspace
    asyncio.run(run())
    assert disposed == [workspace]
    assert (formal / 'AGENTS.md').read_text() == 'Production identity'
    assert (Path(workspace) / PREFIX / 'SKILL.md').read_text() == '# Candidate workflow'
