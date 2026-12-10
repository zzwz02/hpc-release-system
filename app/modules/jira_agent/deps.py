"""FastAPI dependencies for JIRA agent routers backed by AppContext."""

from __future__ import annotations

from typing import cast

from fastapi import Request

from app.modules.jira_agent.conversations.runner.service import JiraAgentRunner
from app.modules.jira_agent.learning.runner import JiraLearningRunner
from app.modules.jira_agent.learning.worker import LearningWorkerPool
from app.modules.jira_agent.shared.ssh_key_service import KeySessionManager
from app.modules.jira_agent.testing.runner import TestingRunner


def get_jira_agent_runner(request: Request) -> JiraAgentRunner:
    return cast(JiraAgentRunner, request.app.state.context.jira_agent_runner)


def get_jira_learning_runner(request: Request) -> JiraLearningRunner:
    return cast(JiraLearningRunner, request.app.state.context.jira_learning_runner)


def get_jira_testing_runner(request: Request) -> TestingRunner:
    return cast(TestingRunner, request.app.state.context.jira_testing_runner)


def get_ssh_key_sessions(request: Request) -> KeySessionManager:
    return cast(KeySessionManager, request.app.state.context.ssh_key_sessions)


def get_learning_worker_pool(request: Request) -> LearningWorkerPool:
    return cast(LearningWorkerPool, request.app.state.context.learning_worker_pool)
