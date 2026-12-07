"""Per-comment domain identity and named Jira access through MCP."""

import json
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from app.integrations import jira
from app.integrations.jira import account_can_browse, visible_project_keys
from tests.ai_tools.test_mcp import (
    ISSUE,
    call,
    confirmable_call,
    connect_client,
    connect_confirming,
    rpc,
)
from tests.ai_tools.test_mcp import site as site
from tests.ai_tools.test_mcp_guest import download_path
from tests.ai_tools.test_mcp_jenkins_access import set_identity


@pytest.mark.parametrize("second_answer", [{}, {"username": "carol"}, {"username": "  ALICE  "}])
def test_each_comment_requires_matching_domain_username(site, second_answer):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)

    def comment(body, answer):
        ask, reply = confirmable_call(
            client,
            token,
            session,
            "jira_add_comment",
            {"issue_key": "MC3-1", "body": body, "username": "alice"},
            {"result": {"action": "accept", "content": {"confirm": True, **answer}}},
        )
        schema = ask["params"]["requestedSchema"]
        assert "username" in schema["required"]
        assert schema["properties"]["username"] == {"type": "string", "title": "本人域账号用户名"}
        return reply["result"]

    assert not comment("first", {"username": "alice"})["isError"]
    second = comment("second", second_answer)
    if second_answer.get("username", "").strip().casefold() == "alice":
        assert not second["isError"]
        assert len(calls["comments"]) == 2
    else:
        assert second["isError"] and second["structuredContent"]["reason"] == "username_mismatch"
        assert len(calls["comments"]) == 1

    assert not call(client, token, session, "jira_pull_issue", {"issue_key": "PHS-1"})["isError"]
    standalone = rpc(client, token, "tools/call", {"name": "mcp_verify_identity"}, session=session)
    assert standalone.headers["content-type"].startswith("application/json")
    assert standalone.json()["error"]["code"] == -32602


def test_local_account_cannot_trigger_comment_form_or_use_same_named_jira_account(
    site, monkeypatch
):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    set_identity("alice", "Owner", "local")
    session = connect_confirming(client, token)
    monkeypatch.setattr(
        jira,
        "account_can_browse",
        lambda *_a, **_kw: pytest.fail("local account has no Jira identity"),
    )
    comment = call(client, token, session, "jira_add_comment", {"issue_key": "MC3-1", "body": "hi"})
    assert (
        comment["isError"] and comment["structuredContent"]["reason"] == "domain_account_required"
    )
    assert call(client, token, session, "jira_pull_issue", {"issue_key": "MC3-1"})["isError"]
    assert not call(client, token, session, "skill_load", {"skill": "jira-format"})["isError"]
    assert not calls["comments"]


def test_search_without_elicitation_scopes_jql_to_projects_for_exact_jira_account(
    site, monkeypatch
):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    monkeypatch.setattr(jira, "account_can_browse", account_can_browse)
    monkeypatch.setattr(jira, "visible_project_keys", visible_project_keys)
    monkeypatch.setattr(
        jira,
        "_require_config",
        lambda: {"BASE_URL": "https://jira.example", "TOKEN": "service-token"},
    )
    checks = []
    searched = []

    def request(_base, token, method, path):
        assert token == "service-token" and method == "GET"
        url = urlsplit(path)
        if url.path == "/rest/api/2/project":
            return [{"key": key} for key in ("SECRET", "PHS", "MC3")]
        assert url.path == "/rest/api/2/user/viewissue/search"
        query = parse_qs(url.query)
        assert query["username"] == ["alice"]
        key = (query.get("projectKey") or query["issueKey"])[0]
        checks.append(key)
        if key in {"MC3", "SECRET"}:
            return [{"name": "alice-other", "active": True}, {"name": "alice", "active": False}]
        if key == "PHS-77":
            return []
        return [{"name": "ALICE", "active": True}]

    def search(jql, **page):
        searched.append((jql, page))
        return {"issues": [{**ISSUE, "key": "PHS-1"}], "total": 51}

    monkeypatch.setattr(jira, "_request", request)
    monkeypatch.setattr(jira, "search_issues", search)
    result = call(
        client,
        token,
        session,
        "jira_search",
        {
            "query": "status = Open OR project = SECRET ORDER BY key ASC",
            "start_at": 50,
        },
    )
    assert not result["isError"] and "共 51 条" in result["content"][0]["text"]
    assert set(checks) == {"MC3", "PHS", "SECRET"}
    assert searched == [
        (
            "project = PHS AND (status = Open OR project = SECRET) ORDER BY key ASC",
            {"max_results": 50, "start_at": 50},
        )
    ]

    monkeypatch.setattr(
        jira,
        "get_issue_snapshot",
        lambda *_a: pytest.fail("must check visibility before reading Jira"),
    )
    for key in ("MC3-1", "SECRET-1", "PHS-77"):
        result = call(client, token, session, "jira_pull_issue", {"issue_key": key})
        assert result["isError"] and "无权浏览" in result["content"][0]["text"]

    def forbidden(*_args):
        raise HTTPError("https://jira.example", 403, "Browse Users required", None, None)

    monkeypatch.setattr(jira, "_request", forbidden)
    result = call(client, token, session, "jira_pull_issue", {"issue_key": "PHS-1"})
    assert result["isError"] and "暂时无法核验" in result["content"][0]["text"]


def test_download_stops_when_session_ends(site):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    pull = call(
        client, token, session, "jira_pull_issue", {"issue_key": "PHS-1", "save_to_local": True}
    )
    path = download_path(pull)
    assert client.get(path).content == b"abc"
    assert (
        client.delete(
            "/mcp", headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": session}
        ).status_code
        == 204
    )
    assert client.get(path).status_code == 403


def test_jira_details_omit_restricted_comments_and_their_references(site, monkeypatch):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    restricted = {
        "id": "10",
        "author": "Owner",
        "created": "2026-11-02",
        "body": "Restricted https://jira.example/browse/SECRET-123",
        "visibility": {"type": "role", "value": "Developers"},
    }
    monkeypatch.setattr(
        jira,
        "get_issue_snapshot",
        lambda key: {
            **ISSUE,
            "key": key,
            "comments": [*ISSUE["comments"], restricted],
            "raw_fields": {"comment": {"comments": [restricted]}},
        },
    )
    result = call(client, token, session, "jira_pull_issue", {"issue_key": "PHS-1"})
    assert not result["isError"] and "log attached" in result["content"][1]["text"]
    assert "SECRET-123" not in json.dumps(result)
