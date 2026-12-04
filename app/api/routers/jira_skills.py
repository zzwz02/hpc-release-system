"""RM operations on uploaded and deployed knowledge packages."""
import base64
import binascii

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.deps import require_roles
from app.api.jira_execution_models import OptionalBackend
from app.integrations import knowledge_pack as packs
from app.services import jira_skill_packages as packages, jira_skill_updates as updates

router = APIRouter(prefix='/api/jira-agent/skills')
reviewer = require_roles('RM', message='只有 RM 可以管理 Skill')


class Upload(BaseModel):
    agent_group: str = 'HPC'
    filename: str = Field(max_length=250)
    content_base64: str = Field(max_length=12 * 1024 * 1024)


class Target(BaseModel):
    agent_group: str = 'HPC'
    executor_backend: OptionalBackend = ''
    connection_id: str = ''


class Preview(Target):
    upload_id: str = ''
    candidate_id: str = ''


class Apply(Preview):
    before_id: str
    after_id: str
    target: dict[str, str]


@router.post('/uploads')
def upload(body: Upload, user: dict = Depends(reviewer)):
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except binascii.Error as exc:
        raise ValueError('上传文件编码无效') from exc
    return packages.upload(user, body.agent_group, body.filename, data)


@router.post('/uploads/{uid}/compare')
async def compare(uid: str, body: Target, user: dict = Depends(reviewer)):
    packages.get(user, uid, body.agent_group)
    return await packages.compare(user, uid, body.executor_backend, body.connection_id)


@router.post('/preview')
async def preview(body: Preview, user: dict = Depends(reviewer)):
    return await updates.preview(user, body.agent_group, body.executor_backend, body.connection_id, body.upload_id, body.candidate_id)


@router.post('/apply')
async def apply(body: Apply, user: dict = Depends(reviewer)):
    return await updates.apply(user, body.agent_group, body.executor_backend, body.connection_id,
                               body.upload_id, body.candidate_id, body.before_id, body.after_id, body.target)


@router.post('/history')
def history(body: Target, user: dict = Depends(reviewer)):
    return updates.history(user, body.agent_group, body.executor_backend, body.connection_id)


@router.post('/updates/{uid}/reconcile')
async def reconcile(uid: str, body: Target, user: dict = Depends(reviewer)):
    return await updates.reconcile(user, body.agent_group, body.executor_backend, body.connection_id, uid)


def response(data):
    return Response(data, media_type='application/zip', headers={
        'Content-Disposition': 'attachment; filename="skill.zip"', 'Cache-Control': 'no-store'})


@router.get('/candidates/{cid}/download')
def candidate(cid: str, user: dict = Depends(reviewer)):
    from app.services import jira_skill_candidates
    return response(packs.download(jira_skill_candidates.get(cid, include_pack=True)['pack']))


@router.get('/jobs/{jid}/download')
def baseline(jid: str, user: dict = Depends(reviewer)):
    from app.services import jira_skill_sources
    from app.integrations import knowledge_repository
    source = jira_skill_sources.for_job(jid)
    if not source or source.get('kind') != 'upload':
        raise ValueError('该历史任务没有上传包')
    return response(packs.download(knowledge_repository.snapshot(source['commit'], source=source, complete=True)))


@router.get('/updates/{uid}/backup')
def backup(uid: str, user: dict = Depends(reviewer)):
    from app.services import jira_skill_sources
    with jira_skill_sources.db() as conn:
        row = conn.execute('SELECT before_id FROM jira_skill_updates WHERE id=?', (uid,)).fetchone()
    if not row:
        raise ValueError('更新记录不存在')
    return response(packs.download(packs.load(row['before_id'])))
