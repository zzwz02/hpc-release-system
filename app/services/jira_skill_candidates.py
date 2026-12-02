"""Approved changes become an immutable test package, never a service update."""
import json
from pathlib import PurePosixPath

from app.api.errors import ApiError
from app.db.connection import transaction
from app.domain import jira_testing
from app.integrations import knowledge_repository as repository
from app.repositories import jira_learning_repo as learning
from app.services import jira_skill_sources as sources


def versions(proposals):
    return [{'id': p['id'], 'version': p['version'], 'title': p['title'],
             'sha256': jira_testing.digest(p['files'])} for p in proposals]


def create(user, job_id, ids):
    from app.services.jira_learning_handoff import selected
    with sources.db() as conn:
        job, proposals, files, _ = selected(conn, job_id, ids, ('approved', 'published'))
    snapshot = repository.snapshot(proposals[0]['base_commit'], complete=True, source=sources.frozen(job))
    for proposal in proposals:
        expected = proposal['dependencies'] | {item['path']: item['base_hash'] for item in proposal['files']}
        if any(snapshot['hashes'].get(path) != digest for path, digest in expected.items()):
            raise ApiError(409, '提案文件或依赖与基线不一致，请重新整理')
    snapshot['files'].update({item['path']: item['updated_text'] for item in files})
    pack = repository.package(snapshot)
    if pack.get('modes'):
        pack['modes'].update({p: pack['modes'].get(p, 0o644) for p in pack['files']})
    cid = 'jsc_' + jira_testing.digest([job_id, snapshot['commit'], versions(proposals), jira_testing.pack_digest(pack)])[:24]
    pack.update(candidate_id=cid, skill_source='candidate', deployed_commit='', server='',
                base_commit=snapshot['commit'], job_id=job_id, skill_sha256=jira_testing.pack_digest(pack))
    with sources.db() as conn, transaction(conn, immediate=True):
        _, current, _, _ = selected(conn, job_id, ids, ('approved', 'published'))
        if versions(current) != versions(proposals):
            raise ApiError(409, '提案已变化，请刷新后重试')
        learning.add_skill_candidate(conn, cid, job, versions(proposals), pack, user['username'])
    return get(cid)


def get(cid, *, include_pack=False):
    with sources.db() as conn:
        row = learning.skill_candidate(conn, cid)
    if not row:
        raise ApiError(404, '候选 skill 不存在')
    result = dict(row)
    result['proposals'] = json.loads(result.pop('proposals_json'))
    pack = json.loads(result.pop('pack_json'))
    if jira_testing.pack_digest(pack) != pack['skill_sha256']:
        raise ApiError(409, '候选 skill 快照校验失败')
    result.update(base_commit=pack['base_commit'], skill_sha256=pack['skill_sha256'], repository=pack.get('source'))
    if include_pack:
        result['pack'] = pack
    return result


def check(conn, candidate, group):
    if candidate['agent_group'] != group:
        raise ValueError('候选 skill 与测试分析组不一致')
    proposals = [learning.get_proposal(conn, p['id']) for p in candidate['proposals']]
    if any(not p or p['superseded_by'] or p['status'] not in ('approved', 'published') for p in proposals) or versions(proposals) != candidate['proposals']:
        raise ApiError(409, '所选提案已变化，请重新生成候选 skill')


def workspace(root, cid):
    project = PurePosixPath(root).parent
    if not project.is_absolute() or project == PurePosixPath('/') or '..' in project.parts:
        raise ValueError('执行服务工作目录不适合创建独立验证项目')
    return str(project.parent / (project.name + '-skill-tests') / cid)
