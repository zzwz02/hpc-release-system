"""Application settings — canonical location for configuration constants and Settings."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import Field, PrivateAttr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Project root: three levels up from this file (app/core/config.py -> core -> app -> project/)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PROJECT_ROOT = PROJECT_ROOT

# Fallback Gerrit repository defaults used when release_system.conf omits [gerrit].
DEFAULT_GERRIT_SSH_BASE_URL = "ssh://gerrit.metax-internal.com:29418"
DEFAULT_GERRIT_HPC_PROJECT = "PDE/HPC"
DEFAULT_GERRIT_MANIFEST_PROJECT = "manifest"
DEFAULT_GERRIT_MANIFEST_BRANCH = "master"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Database ---------------------------------------------------------------
    db_path: Path = PROJECT_ROOT / "release_system.db"

    # --- Auth -------------------------------------------------------------------
    admin_password_file: Path = PROJECT_ROOT / "admin_password.local"

    # --- Runtime service configuration -----------------------------------------
    # LDAP, Jira, LLM, CICD Agent, Jenkins and JIRA agent groups all live in
    # this one sectioned file (see app/core/runtime_config.py).
    runtime_conf_path: Path = PROJECT_ROOT / "release_system.conf"

    # --- CICD Assistant ---------------------------------------------------------
    assistant_database_url: str = (
        f"sqlite:///{(PROJECT_ROOT / 'assistant_conversations.db').as_posix()}"
    )
    assistant_history_limit: int = 12
    assistant_summary_trigger_messages: int = 20
    assistant_summary_keep_messages: int = 12
    assistant_summary_max_chars: int = 4000

    # --- JIRA Agent -------------------------------------------------------------
    jira_agent_database_url: str = f"sqlite:///{(PROJECT_ROOT / 'jira_agent_tasks.db').as_posix()}"
    jira_agent_data_dir: Path = PROJECT_ROOT / "jira_agent_data"
    jira_agent_runner_enabled: bool = True
    jira_testing_cases_dir: Path = PROJECT_ROOT / "app/resources/jira_test_cases"
    jira_testing_runner_enabled: bool = True
    jira_testing_max_concurrent: int = 1

    # Independent CPU-only Codex service, configured in [jira_learning:<group>].
    jira_learning_runner_enabled: bool = True
    # Read-only Git checkout used to verify manually published commits. The
    # website code snapshot and the review repository may be separate mounts.
    jira_learning_repo_root: Path = PROJECT_ROOT.parent / "jira_agent_skill"

    # --- Gerrit -----------------------------------------------------------------
    # Configured in release_system.conf [gerrit]; GERRIT_SSH_BASE_URL in env/.env
    # remains supported as a fallback override when [gerrit] is omitted.
    gerrit_ssh_base_url_env: str = Field(default="", validation_alias="GERRIT_SSH_BASE_URL")
    _gerrit_ssh_base_url_override: str | None = PrivateAttr(default=None)

    # --- app_info sync ----------------------------------------------------------
    # Initial app_info fetch when a new App's CICD request takes effect.
    app_info_sync_enabled: bool = True

    # --- hpcbox -----------------------------------------------------------------
    # Used by the QA page to fetch developer-community release artifacts.
    hpcbox_bin: str = "/usr/bin/hpcbox"
    hpcbox_timeout_seconds: int = 120

    def _gerrit_runtime_values(self) -> dict[str, str] | None:
        from app.core import runtime_config

        return runtime_config.gerrit_config()

    def _resolved_gerrit_ssh_base_url(self) -> str:
        runtime = self._gerrit_runtime_values()
        if runtime is not None:
            return runtime["ssh_base_url"].rstrip("/")
        env_override = (
            os.environ.get("GERRIT_SSH_BASE_URL", "").strip()
            or self.gerrit_ssh_base_url_env.strip()
        )
        if env_override:
            return env_override.rstrip("/")
        return DEFAULT_GERRIT_SSH_BASE_URL.rstrip("/")

    @property
    def gerrit_ssh_base_url(self) -> str:
        if self._gerrit_ssh_base_url_override is not None:
            return self._gerrit_ssh_base_url_override.strip().rstrip("/")
        return self._resolved_gerrit_ssh_base_url()

    @gerrit_ssh_base_url.setter
    def gerrit_ssh_base_url(self, value: str) -> None:
        cleaned = value.strip().rstrip("/")
        if cleaned == self._resolved_gerrit_ssh_base_url():
            self._gerrit_ssh_base_url_override = None
        else:
            self._gerrit_ssh_base_url_override = cleaned

    @property
    def gerrit_hpc_project(self) -> str:
        runtime = self._gerrit_runtime_values()
        return runtime["hpc_project"] if runtime is not None else DEFAULT_GERRIT_HPC_PROJECT

    @property
    def gerrit_manifest_project(self) -> str:
        runtime = self._gerrit_runtime_values()
        return (
            runtime["manifest_project"] if runtime is not None else DEFAULT_GERRIT_MANIFEST_PROJECT
        )

    @property
    def gerrit_manifest_branch(self) -> str:
        runtime = self._gerrit_runtime_values()
        return runtime["manifest_branch"] if runtime is not None else DEFAULT_GERRIT_MANIFEST_BRANCH

    def gerrit_config(self) -> dict[str, str]:
        """Return effective public Gerrit path configuration for backend & frontend."""
        return {
            "ssh_base_url": self.gerrit_ssh_base_url,
            "hpc_project": self.gerrit_hpc_project,
            "manifest_project": self.gerrit_manifest_project,
            "manifest_branch": self.gerrit_manifest_branch,
        }

    @property
    def gerrit_hpc_base_url(self) -> str:
        return f"{self.gerrit_ssh_base_url.rstrip('/')}/{self.gerrit_hpc_project.strip('/')}"

    @property
    def hpc_gerrit_prefix(self) -> str:
        return f"{self.gerrit_hpc_base_url}/"

    @property
    def hpc_gerrit_root(self) -> str:
        return f"{self.gerrit_ssh_base_url.rstrip('/')}/"

    @property
    def manifest_repo_url(self) -> str:
        return f"{self.gerrit_hpc_base_url}/{self.gerrit_manifest_project.strip('/')}"

    @property
    def manifest_repo_base(self) -> str:
        return self.hpc_gerrit_prefix


# Singleton — import and use directly: `from app.core.config import settings`
settings = Settings()
