"""One immutable Skill version for review, isolated tests, and explicit updates."""
import json
from pathlib import PurePosixPath

from app.api.errors import ApiError
from app.db.connection import transaction
from app.domain import jira_testing
from app.integrations import knowledge_repository as repository
from app.repositories import jira_learning_repo as learning
from app.services import jira_skill_sources as sources
from app.timeutil import beijing_timestamp


def versions(proposals):
    return [{'id': p['id'], 'version': p['version'], 'title': p['title'],
             'sha256': jira_testing.digest(p['files'])} for p in proposals]


def current(conn, job_id):
    return [p for p in learning.list_proposals(conn, job_id) if not p['superseded_by']
            and p['status'] != 'rejected' and p['kind'] in ('skill_update', 'new_skill')]


def describe(conn, job_id):
    from app.services.jira_learning_handoff import merged_files, combined_patch
    proposals = current(conn, job_id)
    if not proposals:
        return None
    revision = jira_testing.digest(versions(proposals))
    cid = 'jsc_' + jira_testing.digest([job_id, proposals[0]['base_commit'], revision])[:24]
    saved = learning.skill_candidate(conn, cid)
    result = {'id': cid, 'revision': revision, 'proposal_ids': [p['id'] for p in proposals],
              'base_commit': proposals[0]['base_commit'], 'review': json.loads(saved['review_json']) if saved else {},
              'files': [], 'patch_text': '', 'blocker': ''}
    try:
        if len({p['base_commit'] for p in proposals}) != 1 or not result['base_commit']:
            raise ApiError(409, '修改基线不一致，请统一整理')
        result['files'] = merged_files(proposals)
        result['patch_text'] = combined_patch(result['files'])
        if any(p['status'] == 'needs_revision' for p in proposals):
            result['blocker'] = '修改意见尚未整理完成'
    except ApiError as exc:
        result['blocker'] = str(exc)
    return result


def idle(conn, job_id):
    job = learning.get_job(conn, job_id)
    if not job or job['status'] in ('queued', 'collecting', 'running') or job['cancel_requested'] or job['phase'] == 'recovering':
        raise ApiError(409, '学习仍在整理，请完成后再测试或审核此版本')


def create(user, job_id, ids, revision=""):
    from app.services.jira_learning_handoff import selected
    with sources.db() as conn:
        idle(conn, job_id)
        view = describe(conn, job_id)
        if not view or set(ids) != set(view['proposal_ids']) or (revision and revision != view['revision']):
            raise ApiError(409, '本次修改已变化，请刷新后查看完整版本')
        if view['blocker']:
            raise ApiError(409, view['blocker'])
        job, proposals, files, _ = selected(conn, job_id, view['proposal_ids'], ('pending', 'approved', 'published'))
    snapshot = repository.snapshot(proposals[0]['base_commit'], complete=True, source=sources.frozen(job))
    for proposal in proposals:
        expected = proposal['dependencies'] | {item['path']: item['base_hash'] for item in proposal['files']}
        if any(snapshot['hashes'].get(path) != digest for path, digest in expected.items()):
            raise ApiError(409, '提案文件或依赖与基线不一致，请重新整理')
    snapshot['files'].update({item['path']: item['updated_text'] for item in files})
    pack = repository.package(snapshot)
    if pack.get('modes'):
        pack['modes'].update({p: pack['modes'].get(p, 0o644) for p in pack['files']})
    cid = view['id']
    pack.update(candidate_id=cid, skill_source='candidate', deployed_commit='', server='',
                base_commit=snapshot['commit'], job_id=job_id, skill_sha256=jira_testing.pack_digest(pack))
    with sources.db() as conn, transaction(conn, immediate=True):
        idle(conn, job_id)
        latest = describe(conn, job_id)
        if not latest or latest['revision'] != view['revision']:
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
    result['review'] = json.loads(result.pop('review_json'))
    pack = json.loads(result.pop('pack_json'))
    if jira_testing.pack_digest(pack) != pack['skill_sha256']:
        raise ApiError(409, '候选 skill 快照校验失败')
    result.update(base_commit=pack['base_commit'], skill_sha256=pack['skill_sha256'], repository=pack.get('source'))
    if include_pack:
        result['pack'] = pack
    return result


def check(conn, candidate, group, *, approved=False):
    if candidate['agent_group'] != group:
        raise ValueError('候选 skill 与测试分析组不一致')
    idle(conn, candidate['job_id'])
    proposals = current(conn, candidate['job_id'])
    if any(p['status'] not in ('pending', 'approved', 'published') for p in proposals) or versions(proposals) != candidate['proposals']:
        raise ApiError(409, '本次修改已变化，请重新生成候选 Skill')
    if approved and not json.loads(learning.skill_candidate(conn, candidate['id'])['review_json']):
        raise ApiError(409, '请先审核此完整版本，再更新分析服务')


def approve(user, cid, note=''):
    from app.services import jira_learning_service as service
    from app.domain import jira_learning as domain
    if len(note) > 4000:
        raise ValueError('审核意见不超过 4000 字符')
    candidate = get(cid)
    with sources.db() as conn:
        check(conn, candidate, candidate['agent_group'])
        job = learning.get_job(conn, candidate['job_id'])
        proposals = current(conn, job['id'])
    config = domain.load_groups()[job['agent_group']]
    baseline = sources.current(job, config.repository_ref)
    for proposal in proposals:
        service._baseline(proposal, config.repository_ref, baseline)
    with sources.db() as conn, transaction(conn, immediate=True):
        check(conn, candidate, candidate['agent_group'])
        if not json.loads(learning.skill_candidate(conn, cid)['review_json']):
            for proposal in current(conn, job['id']):
                if proposal['status'] == 'pending' and not learning.review(conn, proposal['id'], user['username'], 'approved', note.strip()):
                    raise ApiError(409, '修改状态已变化，请刷新后重试')
            review = {'reviewer': user['username'], 'created_at': beijing_timestamp(), 'note': note.strip()}
            conn.execute('UPDATE jira_skill_candidates SET review_json=? WHERE id=?', (json.dumps(review, ensure_ascii=False), cid))
    return get(cid)


def workspace(root, cid):
    project = PurePosixPath(root).parent
    if not project.is_absolute() or project == PurePosixPath('/') or '..' in project.parts:
        raise ValueError('执行服务工作目录不适合创建独立验证项目')
    return str(project.parent / (project.name + '-skill-tests') / cid)
