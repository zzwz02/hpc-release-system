"""Compare repository knowledge with the deployed analysis service."""
import asyncio

from app.integrations import knowledge_repository as repository, knowledge_service, jira_executor
from app.timeutil import beijing_timestamp


async def capture(group: str) -> dict:
    from app.services import jira_agent_runner
    config = jira_agent_runner.load_groups().get(group)
    if config is None:
        raise ValueError('未配置对应分析服务，无法采集实际 skill')
    from app.repositories import jira_agent_repo
    with jira_agent_runner.open_db() as conn:
        saved = jira_agent_repo.model_defaults(conn, group)
    if saved:
        config = jira_executor.select(config, saved['executor_backend'], saved['connection_id'])
    return await knowledge_service.capture(config)


async def collect(group: str, ref: str, repository_only: bool, source: dict | None = None) -> dict:
    if source and source.get('kind') == 'upload':
        from app.services import jira_skill_packages
        return await asyncio.to_thread(jira_skill_packages.learning, source)
    target = await asyncio.to_thread(repository.snapshot, source['commit'] if source else ref, source=source)
    actual = {'files': {}, 'hashes': {}, 'server': '', 'captured_at': '', 'deployed_commit': ''}
    if not repository_only:
        actual = await capture(group)
    packaged = repository.package(target)['files']
    differences = [
        path for path in sorted(set(packaged) | set(actual['files']))
        if packaged.get(path) != actual['files'].get(path)
    ] if not repository_only else []
    return {'repository': target, 'analysis': actual, 'repository_only': repository_only,
            'differences': differences, 'captured_at': beijing_timestamp()}
