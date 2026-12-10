from __future__ import annotations

from pathlib import Path

import pytest

from app.core import runtime_config
from app.core.config import settings
from app.integrations import cicd_agent_client as cicd_agent
from app.integrations import ldap
from app.modules.jira_agent.shared import group_config as jira_agent_runner


@pytest.fixture()
def conf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "release_system.conf"
    monkeypatch.setattr(settings, "runtime_conf_path", path)
    return path


@pytest.mark.parametrize("profile", [False, True])
def test_normalized_antigravity_config_loads_in_both_forms(conf: Path, profile: bool) -> None:
    text = (
        "[jira_agent:HPC]\nDISPLAY_NAME = HPC\nTURN_TIMEOUT_SECONDS = 60\nMAX_CONCURRENT = 1\n"
        "EXECUTOR_BACKEND = antigravity\n"
        + ("[jira_executor:HPC:antigravity]\n" if profile else "")
        + "WORKSPACE_ROOT = /project/workspaces\n"
        "ANTIGRAVITY_SSH_URL = ssh://agent@localhost:4610\n"
        "ANTIGRAVITY_CREDENTIAL = acp-test\nMODEL_PROVIDER = google\n"
    )
    conf.write_text(text)
    runtime_config.validate_normalized(conf)
    group = jira_agent_runner.load_groups()["HPC"]
    assert group.executor_backend == "antigravity"
    assert group.endpoint == "ssh://agent@localhost:4610"
    assert group.antigravity_credential == "acp-test"
    assert group.ws_token == ""

    conf.write_text(text.replace("ssh://agent@localhost:4610", "https://localhost"))
    with pytest.raises(runtime_config.ConfigError, match="ssh://"):
        runtime_config.validate_normalized(conf)


def test_sections_keep_key_case_and_missing_file_is_empty(conf: Path) -> None:
    assert runtime_config.section("jira") == {}
    assert runtime_config.agent_group_sections() == {}

    conf.write_text(
        "# comment\n[jira]\nBASE_URL = http://jira/\nTOKEN = a=b%c\n"
        "[ldap]\nENABLED = true\nURI = ldap://ad\n",
        encoding="utf-8",
    )

    assert runtime_config.section("jira") == {"BASE_URL": "http://jira/", "TOKEN": "a=b%c"}
    assert runtime_config.section("xwiki") == {}


def test_agent_groups_are_collected_by_prefix(conf: Path) -> None:
    conf.write_text(
        "[jira]\nBASE_URL = http://jira\n"
        "[jira_agent:HPC]\nCODEX_WS_URL = ws://b:1\nMODEL =\n"
        "[jira_agent:PYTORCH]\nCODEX_WS_URL = ws://p:1\n",
        encoding="utf-8",
    )

    assert runtime_config.agent_group_sections() == {
        "HPC": {"CODEX_WS_URL": "ws://b:1", "MODEL": ""},
        "PYTORCH": {"CODEX_WS_URL": "ws://p:1"},
    }


@pytest.mark.parametrize("quote", ["", "'", '"'])
def test_quoted_values_and_escaped_url_scheme(conf: Path, quote: str) -> None:
    conf.write_text(
        "[cicd_agent]\n"
        f"BASE_URL = {quote}http://agent{quote}\n"
        f"TIMEOUT_SECONDS = {quote}7{quote}\n"
        "[jira_agent:HPC]\n"
        f"CODEX_WS_URL = {quote}ws\\://127.0.0.1:4510{quote}\n"
        "[jira_learning:HPC]\n"
        f"CODEX_WS_URL = {quote}ws://127.0.0.1:4520{quote}\n",
        encoding="utf-8",
    )

    assert cicd_agent._agent_url("/x") == "http://agent/x"
    assert cicd_agent._agent_timeout_seconds() == 7
    assert runtime_config.agent_group_sections()["HPC"]["CODEX_WS_URL"] == "ws://127.0.0.1:4510"
    assert runtime_config.learning_group_sections()["HPC"]["CODEX_WS_URL"] == "ws://127.0.0.1:4520"


def test_quotes_preserve_literal_contents_and_empty_values(conf: Path) -> None:
    conf.write_text(
        "[jira]\n"
        'TOKEN =  " a=b%c#;\\token\' "  \n'
        "PATH = 'C:\\new\\tokens'\n"
        "NESTED = \"'literal'\"\n"
        "UNMATCHED = 'literal\"\n"
        "BARE = a'b\"c\\path\n"
        'EMPTY_DOUBLE = ""\n'
        "EMPTY_SINGLE = ''\n",
        encoding="utf-8",
    )

    values = runtime_config.section("jira")
    assert values == {
        "TOKEN": " a=b%c#;\\token' ",
        "PATH": r"C:\new\tokens",
        "NESTED": "'literal'",
        "UNMATCHED": "'literal\"",
        "BARE": "a'b\"c\\path",
        "EMPTY_DOUBLE": "",
        "EMPTY_SINGLE": "",
    }
    for key in ("EMPTY_DOUBLE", "EMPTY_SINGLE"):
        with pytest.raises(runtime_config.ConfigError, match=key):
            runtime_config.required("jira", values, key)


def test_edits_apply_on_next_read(conf: Path) -> None:
    conf.write_text(
        "[cicd_agent]\nBASE_URL = http://old:1/\nTIMEOUT_SECONDS = 5\n", encoding="utf-8"
    )
    assert cicd_agent._agent_url("/x") == "http://old:1/x"
    assert cicd_agent._agent_timeout_seconds() == 5

    conf.write_text(
        "[cicd_agent]\nBASE_URL = \"http://new:2\"\nTIMEOUT_SECONDS = '7'\n", encoding="utf-8"
    )
    assert cicd_agent._agent_url("/x") == "http://new:2/x"
    assert cicd_agent._agent_timeout_seconds() == 7


def test_missing_required_keys_are_named_not_defaulted(conf: Path) -> None:
    conf.write_text(
        "[cicd_agent]\nBASE_URL = http://agent\nTIMEOUT_SECONDS = soon\n", encoding="utf-8"
    )
    status, payload = cicd_agent._request_agent_payload("GET", "/x")
    assert status == 503
    assert payload == {
        "ok": False,
        "error": "release_system.conf [cicd_agent] TIMEOUT_SECONDS 必须是整数，当前为 'soon'",
    }

    conf.write_text(
        "[jira_agent:HPC]\nCODEX_WS_URL = ws://b:1\nWORKSPACE_ROOT = /w\n", encoding="utf-8"
    )
    with pytest.raises(runtime_config.ConfigError, match=r"\[jira_agent:HPC\] 缺少 MAX_CONCURRENT"):
        jira_agent_runner.load_groups()


def test_ldap_is_off_without_section_and_strict_once_enabled(conf: Path) -> None:
    assert ldap.current_ldap_config() == {"enabled": False}
    assert ldap.ldap_status() == {"enabled": False, "uri": ""}

    conf.write_text("[ldap]\nENABLED = true\nURI = ldap://ad\n", encoding="utf-8")
    assert ldap.ldap_status() == {"enabled": True, "uri": "ldap://ad"}
    with pytest.raises(runtime_config.ConfigError, match=r"\[ldap\] 缺少 BASE"):
        ldap.current_ldap_config()


def test_example_file_parses_into_every_section(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.jira_agent.shared import group_config as domain

    example = Path(__file__).resolve().parents[2] / "release_system.conf.example"
    monkeypatch.setattr(settings, "runtime_conf_path", example)

    assert ldap.current_ldap_config()["uri"].startswith(("ldap://", "ldaps://"))
    assert runtime_config.section("jira")["BASE_URL"]
    assert runtime_config.session_cookie_name() == "hpc_session_release"
    assert not runtime_config.has_section("llm")
    assert cicd_agent._agent_timeout_seconds() == 90
    jenkins = runtime_config.section("jenkins:pde")
    assert jenkins["BASE_URL"].startswith("https://")
    assert jenkins["USERNAME"] == "fu_pde-hpc_bot"
    assert jenkins["API_TOKEN"] == ""
    assert int(jenkins["TIMEOUT_SECONDS"]) > 0
    cicd_jenkins = runtime_config.section("jenkins:cicd")
    assert cicd_jenkins["BASE_URL"] == "https://cicd.sh.metax-internal.com/"
    assert cicd_jenkins["USERNAME"] == jenkins["USERNAME"]
    assert cicd_jenkins["API_TOKEN"] == ""
    assert int(cicd_jenkins["TIMEOUT_SECONDS"]) > 0
    assert not any(key.startswith("JENKINS_") for key in runtime_config.section("cicd_agent"))
    assert runtime_config.gerrit_config() == {
        "ssh_base_url": "ssh://gerrit.metax-internal.com:29418",
        "hpc_project": "PDE/HPC",
        "manifest_project": "manifest",
        "manifest_branch": "master",
    }
    assert runtime_config.section("hpc_manifest_archive")["BASE_URL"].startswith("https://")
    [group] = domain.groups_from_sections(runtime_config.agent_group_sections()).values()
    assert (group.name, group.max_concurrent, group.components) == ("HPC", 2, ("PDE_HPC",))
    assert group.ws_url == "ws://127.0.0.1:4510"

    from app.modules.jira_agent.learning import domain as jira_learning

    [learning] = jira_learning.load_groups().values()
    assert (learning.name, learning.timeout_seconds) == ("HPC", 7200)


def test_learning_servers_are_separate_and_apply_on_next_read(conf: Path) -> None:
    from app.modules.jira_agent.learning import domain as jira_learning

    assert jira_learning.load_groups() == {}
    text = (
        "[jira_agent:HPC]\nDISPLAY_NAME=HPC\nCODEX_WS_URL=ws://analysis:4510\n"
        "CODEX_WS_TOKEN=tok\nWORKSPACE_ROOT=/analysis/workspaces\n"
        "TURN_TIMEOUT_SECONDS=120\nMAX_CONCURRENT=1\n"
        "[jira_learning:HPC]\nCODEX_WS_URL=ws://learning:4520\n"
        "CODEX_WS_TOKEN=a=b%c\nWORKSPACE_ROOT=/learning/workspaces\n"
        "MODEL=learning-model\nREPOSITORY_REF=refs/remotes/origin/main\nTURN_TIMEOUT_SECONDS=120\n"
    )
    conf.write_text(text)
    group = jira_learning.load_groups()["HPC"]
    assert (group.ws_url, group.ws_token, group.model, group.timeout_seconds) == (
        "ws://learning:4520",
        "a=b%c",
        "learning-model",
        120,
    )
    assert runtime_config.agent_group_sections()["HPC"]["CODEX_WS_URL"] == "ws://analysis:4510"
    conf.write_text(text.replace("MODEL=learning-model", "MODEL=updated-model"))
    assert jira_learning.load_groups()["HPC"].model == "updated-model"


@pytest.mark.parametrize("timeout", ["", "TURN_TIMEOUT_SECONDS=soon\n", "TURN_TIMEOUT_SECONDS=0\n"])
def test_learning_timeout_requires_explicit_valid_configuration(conf: Path, timeout: str) -> None:
    from app.modules.jira_agent.learning import domain as jira_learning

    conf.write_text(
        "[jira_learning:HPC]\nCODEX_WS_URL=ws://learning:4520\n"
        "CODEX_WS_TOKEN=token\nWORKSPACE_ROOT=/learning/workspaces\n" + timeout
    )
    with pytest.raises(
        runtime_config.ConfigError, match=r"\[jira_learning:HPC\].*TURN_TIMEOUT_SECONDS"
    ):
        jira_learning.load_groups()


@pytest.mark.parametrize(
    ("content", "hint"),
    [
        (
            "[jira]\nJIRA_BASE_URL = http://jira\nJIRA_TOKEN = tok\n",
            r"\[jira\].*JIRA_BASE_URL.*BASE_URL",
        ),
        (
            "[qa_llm]\nQA_LLM_BASE_URL = http://llm/v1\nQA_LLM_MODEL = m\n",
            r"\[qa_llm\].*平台配置 → 通用大模型",
        ),
        (
            "[llm]\nBASE_URL = http://llm/v1\nMODEL = m\n",
            r"\[llm\].*平台配置 → 通用大模型",
        ),
        ("[jenkins_pde]\nBASE_URL = https://ci.example\n", r"\[jenkins_pde\].*\[jenkins:pde\]"),
        (
            "[cicd_agent]\nBASE_URL = http://agent\nTIMEOUT_SECONDS = 90\nJENKINS_BASE_URL = https://ci.example\n",
            r"\[cicd_agent\].*\[jenkins:pde\]",
        ),
        ("[dingtalk]\nACCESS_TOKEN = tok\n", r"\[dingtalk\]"),
    ],
)
def test_legacy_sections_and_keys_are_rejected_with_migration_hints(
    conf: Path, content: str, hint: str
) -> None:
    conf.write_text(content, encoding="utf-8")
    with pytest.raises(runtime_config.ConfigError, match=hint):
        runtime_config.section("jira")


def test_site_public_base_url_builds_comment_links(conf: Path) -> None:
    assert jira_agent_runner.conversation_url("c1") == ""

    conf.write_text("[site]\nPUBLIC_BASE_URL = http://site/\n", encoding="utf-8")
    assert jira_agent_runner.conversation_url("c1") == "http://site/jira-agent?conversation=c1"


def test_gerrit_section_requires_all_four_keys_when_present(conf: Path) -> None:
    assert runtime_config.gerrit_config() is None
    conf.write_text("[gerrit]\nSSH_BASE_URL = ssh://gerrit.example.com:29418\n", encoding="utf-8")
    with pytest.raises(runtime_config.ConfigError, match=r"\[gerrit\] 缺少 HPC_PROJECT"):
        runtime_config.gerrit_config()
