"""Tests for normalized runtime_config schema validation and tools/migrate_runtime_conf.py."""

from __future__ import annotations

import configparser
from pathlib import Path

import pytest

from app.core.config import PROJECT_ROOT
from app.core.runtime_config import ConfigError, detect_legacy_config_issues, validate_normalized
from tools import migrate_runtime_conf

FULL_NORMALIZED_INI = """\
[auth]
SESSION_COOKIE_NAME = hpc_session_test

[ldap]
ENABLED = true
URI = ldaps://ad.example.com
BASE = DC=example,DC=com
BINDDN = CN=bind,DC=example,DC=com
BINDPW = secret
USER_FILTER = (sAMAccountName={uid})
UID_ATTR = sAMAccountName
NAME_ATTR = displayName
TIMEOUT = 10

[jira]
BASE_URL = https://jira.example.com
TOKEN = token-123
AGENT_OWNER_QA_REPORTER_GROUP = dl.sw_qa
ASSIGNEE = m001
PARENT_ISSUE = SPD-1

[jira_agent_users]
owner_a = jira_a

[cicd_agent]
BASE_URL = http://127.0.0.1:8056
TIMEOUT_SECONDS = 90
REPRO_GATEWAY_TOKEN = gw-tok

[jenkins:pde]
BASE_URL = https://jenkins-pde.example.com/
USERNAME = bot
API_TOKEN = tok
TIMEOUT_SECONDS = 30

[jenkins:cicd]
BASE_URL = https://cicd.example.com/
USERNAME = bot
API_TOKEN = tok2
TIMEOUT_SECONDS = 30

[xwiki]
BASE_URL = https://wiki.example.com/
USERNAME = reader
PASSWORD = pw
TIMEOUT_SECONDS = 15

[gerrit]
SSH_BASE_URL = ssh://gerrit.example.com:29418
HPC_PROJECT = PDE/HPC
MANIFEST_PROJECT = manifest
MANIFEST_BRANCH = master

[hpc_manifest_archive]
BASE_URL = https://s3.example.com/bucket

[site]
PUBLIC_BASE_URL = http://site.example.com:8000

[proxy]
URL = http://proxy.example.com:1080

[jira_agent:HPC]
DISPLAY_NAME = HPC 数字员工
EXECUTOR_BACKEND = codex
COMPONENTS = PDE_HPC
JIRA_MEMBERS_GROUP = pde_hpc
TURN_TIMEOUT_SECONDS = 7200
MAX_CONCURRENT = 2

[jira_executor:HPC:codex]
WORKSPACE_ROOT = /opt/hpc/codex/ws
SSH_KEY_PATH = /opt/hpc/.ssh/id_ed25519
CODEX_WS_URL = ws://127.0.0.1:4510
CODEX_WS_TOKEN = ws-tok

[jira_executor:HPC:opencode]
WORKSPACE_ROOT = /opt/hpc/opencode/ws
SSH_KEY_PATH = /opt/hpc/.ssh/id_ed25519
OPENCODE_URL = https://opencode.example.com
OPENCODE_AGENT = hpc-jira
OPENCODE_PROVIDER = litellm
OPENCODE_AUTH_TYPE = bearer
OPENCODE_TOKEN = oc-tok
MODEL = deepseek-v4

[jira_learning:HPC]
CODEX_WS_URL = ws://127.0.0.1:4520
CODEX_WS_TOKEN = learn-tok
WORKSPACE_ROOT = /opt/hpc/learning/ws
TURN_TIMEOUT_SECONDS = 7200
REPOSITORY_REF = refs/remotes/origin/main

[jira_evaluation:HPC]
CODEX_WS_URL = ws://127.0.0.1:4520
CODEX_WS_TOKEN = eval-tok
WORKSPACE_ROOT = /opt/hpc/eval/ws
MODEL = eval-model
REASONING_EFFORT = high
TURN_TIMEOUT_SECONDS = 1800
"""

LEGACY_INI = """\
# top comment preserved
[jira]
JIRA_BASE_URL = https://jira.example.com
JIRA_TOKEN = tok
JIRA_ASSIGNEE = m001
JIRA_PARENT_ISSUE = SPD-1
JIRA_AGENT_OWNER_QA_REPORTER_GROUP = dl.sw_qa

[qa_llm]
QA_LLM_BASE_URL = http://llm.example.com/v1
QA_LLM_MODEL = qwen
QA_LLM_API_KEY = k

[cicd_agent]
BASE_URL = http://127.0.0.1:8056
TIMEOUT_SECONDS = 60
JENKINS_BASE_URL = https://jenkins-pde.example.com/
JENKINS_USERNAME = bot
JENKINS_API_TOKEN = pde-tok
JENKINS_TIMEOUT_SECONDS = 25

[jenkins_cicd]
BASE_URL = https://cicd.example.com/
USERNAME = bot
API_TOKEN = cicd-tok
TIMEOUT_SECONDS = 30

[dingtalk]
WEBHOOK = https://oapi.dingtalk.com/robot/send?access_token=abc
SECRET = sec

[jira_agent:HPC]
DISPLAY_NAME = HPC
EXECUTOR_BACKEND = codex
WORKSPACE_ROOT = /opt/hpc/ws
CODEX_WS_URL = ws://127.0.0.1:4510
CODEX_WS_TOKEN = ws-tok
TURN_TIMEOUT_SECONDS = 3600
MAX_CONCURRENT = 1
"""


def test_validate_normalized_accepts_complete_normalized_config() -> None:
    cfg = validate_normalized(FULL_NORMALIZED_INI)
    assert cfg.auth and cfg.auth.SESSION_COOKIE_NAME == "hpc_session_test"
    assert cfg.jira and cfg.jira.BASE_URL == "https://jira.example.com"
    assert cfg.gerrit and cfg.gerrit.SSH_BASE_URL == "ssh://gerrit.example.com:29418"
    assert set(cfg.jenkins) == {"pde", "cicd"}
    assert "HPC:codex" in cfg.jira_executor
    assert "HPC:opencode" in cfg.jira_executor
    assert "HPC" in cfg.jira_learning
    assert "HPC" in cfg.jira_evaluation


def test_detect_legacy_config_issues_and_schema_rejections() -> None:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read_string(
        LEGACY_INI
        + "\n[jenkins_pde]\nBASE_URL = https://p.example.com\nUSERNAME = u\nTIMEOUT_SECONDS = 10\n"
        + "\n[llm]\nBASE_URL = http://llm/v1\nMODEL = m\n"
    )
    issues = detect_legacy_config_issues(parser)
    joined = "\n".join(issues)
    assert "[jenkins_pde]" in joined
    assert "[jenkins_cicd]" in joined
    assert "JIRA_BASE_URL" in joined
    assert "[qa_llm]" in joined
    assert "[llm]" in joined
    assert "JENKINS_BASE_URL" in joined
    assert "[dingtalk]" in joined

    with pytest.raises(ConfigError):
        validate_normalized(LEGACY_INI)

    with pytest.raises(ConfigError, match="HTTPS"):
        validate_normalized("[xwiki]\nBASE_URL = http://insecure.example.com\n")

    with pytest.raises(ConfigError, match="WORKSPACE_ROOT"):
        validate_normalized(
            "[jira_agent:HPC]\nDISPLAY_NAME = HPC\nEXECUTOR_BACKEND = codex\n"
            "CODEX_WS_URL = ws://127.0.0.1:4510\nCODEX_WS_TOKEN = t\n"
            "TURN_TIMEOUT_SECONDS = 60\nMAX_CONCURRENT = 1\n"
        )


def test_migrate_runtime_conf_check_and_write_output(tmp_path: Path) -> None:
    src = tmp_path / "release_system.conf"
    out = tmp_path / "migrated.conf"
    src.write_text(LEGACY_INI, encoding="utf-8")

    # --check fails on legacy input
    assert migrate_runtime_conf.main(["--config", str(src), "--check"]) == 1

    # --write --output writes migrated file without modifying source
    assert migrate_runtime_conf.main(["--config", str(src), "--write", "--output", str(out)]) == 0
    assert src.read_text(encoding="utf-8") == LEGACY_INI

    migrated_text = out.read_text(encoding="utf-8")
    assert "# top comment preserved" in migrated_text
    assert "[jenkins:pde]" in migrated_text
    assert "[jenkins:cicd]" in migrated_text
    assert "# [qa_llm]" in migrated_text
    assert "JIRA_BASE_URL" not in migrated_text
    assert "JENKINS_BASE_URL" not in migrated_text
    assert "# [已废弃]" in migrated_text
    assert "# [dingtalk]" in migrated_text
    assert migrate_runtime_conf.main(["--config", str(out), "--check"]) == 0


def test_migrate_runtime_conf_inplace_creates_bak_and_handles_example_conf(tmp_path: Path) -> None:
    assert (
        migrate_runtime_conf.main(
            ["--config", str(PROJECT_ROOT / "release_system.conf.example"), "--check"]
        )
        == 0
    )

    legacy_copy = tmp_path / "release_system.conf"
    legacy_copy.write_text(LEGACY_INI, encoding="utf-8")

    assert migrate_runtime_conf.main(["--config", str(legacy_copy), "--check"]) == 1
    assert migrate_runtime_conf.main(["--config", str(legacy_copy), "--write"]) == 0

    baks = list(tmp_path.glob("release_system.conf.*.bak"))
    assert len(baks) == 1
    assert baks[0].read_text(encoding="utf-8") == LEGACY_INI
    assert migrate_runtime_conf.main(["--config", str(legacy_copy), "--check"]) == 0


def test_migrate_cicd_jenkins_url_and_comments_deprecated_llm_sections() -> None:
    raw = """\
[cicd_agent]
BASE_URL = http://127.0.0.1:8056
TIMEOUT_SECONDS = 60
JENKINS_URL = https://jenkins-pde.example.com/
JENKINS_USERNAME = bot
JENKINS_API_TOKEN = pde-tok
JENKINS_TIMEOUT_SECONDS = 30

[llm]
BASE_URL = http://llm-primary.example.com/v1
MODEL = qwen

[qa_llm]
QA_LLM_BASE_URL = http://qa-llm.example.com/v1
QA_LLM_MODEL = qwen-qa
QA_LLM_API_KEY = qa-key
"""
    migrated, changes = migrate_runtime_conf.migrate_ini_text(raw)
    assert "# [llm]" in migrated
    assert "# [qa_llm]" in migrated
    cfg = validate_normalized(migrated)
    assert "pde" in cfg.jenkins
    assert cfg.jenkins["pde"].BASE_URL == "https://jenkins-pde.example.com/"
    assert any("BASE_URL" in ch for ch in changes)
    assert any("[llm]" in ch for ch in changes)
    assert any("[qa_llm]" in ch for ch in changes)


def test_validate_normalized_rejects_duplicate_section_as_config_error() -> None:
    with pytest.raises(ConfigError, match="格式错误"):
        validate_normalized(
            "[site]\nPUBLIC_BASE_URL = http://a\n\n[site]\nPUBLIC_BASE_URL = http://b\n"
        )
