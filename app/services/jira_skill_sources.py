"""Read the baseline frozen for a learning job, including legacy Git snapshots."""
import json

from app.config import settings
from app.db.jira_agent_connection import connect_jira_agent
from app.integrations import knowledge_repository as repository
from app.repositories import jira_learning_repo as repo


def db():
    return connect_jira_agent(settings.jira_agent_database_url)


def frozen(job):
    """Never fall back to today's website configuration for an old job."""
    return json.loads(job.get('repository_json') or '{}') or None


def for_job(job_id):
    with db() as conn:
        job = repo.get_job(conn, job_id)
    return frozen(job) if job else None


def current(job, fallback):
    source = frozen(job)
    ref = source['commit'] if source and source.get('kind') == 'upload' else 'refs/heads/' + source['branch'] if source else fallback
    return repository.snapshot(ref, source=source)
