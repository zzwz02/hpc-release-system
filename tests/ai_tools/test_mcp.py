"""MCP server: token auth, JSON-RPC protocol, JIRA tools and usage logging."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db_registries import connect
from app.integrations import jira, ldap
from app.main import create_app
from app.modules.ai_tools.mcp import protocol as mcp_protocol
from app.modules.ai_tools.mcp.tools import registry as mcp_tools
from app.modules.ai_tools.mcp.tools.registry import Tool, ToolLog, ToolResult
from app.modules.platform.public import require_login

ISSUE = {
    "key": "MC3-1",
    "url": "https://jira.example/browse/MC3-1",
    "summary": "GPU hang",
    "issue_type": "Bug",
    "status": "Open",
    "priority": "P1",
    "project": "MC3",
    "assignee": {"name": "alice", "display_name": "Alice"},
    "reporter": {"name": "bob", "display_name": "Bob"},
    "components": ["HPC"],
    "labels": [],
    "description": "steps",
    "created": "2026-11-01",
    "updated": "2026-11-02",
    "comments": [{"id": "9", "author": "Bob", "created": "2026-11-02", "body": "log attached"}],
    "attachments": [
        {
            "id": "77",
            "filename": "run/../x.log",
            "size": 3,
            "mime_type": "text/plain",
            "content_url": "https://jira.example/secure/attachment/77/x.log",
        }
    ],
    "custom_fields": {"customfield_1": {"name": "Chip", "value": {"value": "C500"}}},
    "acquisition": {"status": "complete"},
}


@pytest.fixture()
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "main.db")
    conn = connect(settings.db_path)
    for username, role in (
        ("alice", "Owner"),
        ("carol", "Owner"),
        ("zhawu", "Owner"),
        ("rm", "RM"),
        ("guest", "Guest"),
    ):
        conn.execute(
            "INSERT OR REPLACE INTO users(username, password_hash, role, display_name, "
            "auth_source) "
            "VALUES (?, '', ?, ?, 'ldap')",
            (username, role, username.title()),
        )
    conn.commit()
    conn.close()
    current = {"username": "alice", "role": "Owner"}
    app = create_app()
    app.dependency_overrides[require_login] = lambda: {
        **current,
        "display_name": current["username"].title(),
    }
    client = TestClient(app, raise_server_exceptions=False)
    calls: dict[str, list] = {"comments": []}
    monkeypatch.setattr(ldap, "groups_for_user", lambda *_a, **_kw: ())
    monkeypatch.setattr(jira, "visible_project_keys", lambda: ("MC3", "PHS"))
    monkeypatch.setattr(
        jira,
        "account_can_browse",
        lambda username, project_key="", issue_key="": (
            username != "guest" or (project_key or issue_key.split("-")[0]) == "MC3"
        ),
    )
    monkeypatch.setattr(jira, "get_issue_snapshot", lambda key, **_: {**ISSUE, "key": key})
    monkeypatch.setattr(jira, "get_issue", lambda key: {**ISSUE, "key": key})
    monkeypatch.setattr(jira, "download_attachment", lambda url, **_: b"abc")

    def add_comment(key, body):
        calls["comments"].append((key, body))
        return "1001"

    monkeypatch.setattr(jira, "add_comment", add_comment)

    def token_for(username: str, role: str) -> str:
        current.update(username=username, role=role)
        return client.post("/api/mcp/tokens", json={"name": "t"}).json()["token"]["token"]

    return client, current, token_for, calls


def rpc(client, token, method, params=None, *, msg_id=1, session=""):
    headers = {"Authorization": f"Bearer {token}"}
    if session:
        headers["Mcp-Session-Id"] = session
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if msg_id is not None:
        body["id"] = msg_id
    return client.post("/mcp", json=body, headers=headers)


def connect_client(client, token, name="claude-code"):
    response = rpc(
        client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": name, "version": "2.0"},
        },
    )
    assert response.status_code == 200
    return response.headers["mcp-session-id"], response.json()["result"]


def call(client, token, session, name, arguments):
    response = rpc(
        client, token, "tools/call", {"name": name, "arguments": arguments}, session=session
    )
    assert response.status_code == 200
    return response.json()["result"]


def logs(client, **params):
    return client.get("/api/mcp/logs", params=params).json()["items"]


def initialization_log(session):
    conn = connect(settings.db_path)
    try:
        return dict(
            conn.execute(
                "SELECT kind, tool, client_name, extra_json FROM mcp_call_logs WHERE "
                "session_id = ? AND tool = 'initialize'",
                (session,),
            ).fetchone()
        )
    finally:
        conn.close()


def test_requires_valid_token_and_role(site):
    client, current, token_for, _ = site
    assert (
        client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    )
    assert rpc(client, "rsmcp_wrong", "ping").status_code == 401

    token = token_for("alice", "Owner")
    assert rpc(client, token, "ping").json()["result"] == {}

    # A role change applies to existing tokens immediately.
    conn = connect(settings.db_path)
    conn.execute("UPDATE users SET role = 'Admin' WHERE username = 'alice'")
    conn.commit()
    conn.close()
    assert rpc(client, token, "ping").status_code == 403

    # Guests may create a token, with tool and project limits checked later.
    current.update(username="guest", role="Guest")
    assert client.post("/api/mcp/tokens", json={"name": "x"}).status_code == 200


def test_revoked_token_and_foreign_revoke(site):
    client, current, token_for, _ = site
    token = token_for("alice", "Owner")
    token_id = client.get("/api/mcp/tokens").json()["tokens"][0]["id"]
    assert "token" not in client.get("/api/mcp/tokens").json()["tokens"][0]

    current.update(username="carol", role="Owner")
    assert client.post(f"/api/mcp/tokens/{token_id}/revoke").status_code == 404

    current.update(username="alice", role="Owner")
    assert client.post(f"/api/mcp/tokens/{token_id}/revoke").json()["token"]["revoked_at"]
    assert rpc(client, token, "ping").status_code == 401


def test_initialize_session_and_tool_list(site):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, result = connect_client(client, token)
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert (
        rpc(client, token, "notifications/initialized", msg_id=None, session=session).status_code
        == 202
    )

    tools = rpc(client, token, "tools/list", session=session).json()["result"]["tools"]
    assert {tool["name"] for tool in tools} == {
        "jira_search",
        "jira_pull_issue",
        "jira_add_comment",
        "jira_upload_attachment",
        "skill_load",
        "jenkins_search_failures",
        "jenkins_get_failure",
        "jenkins_get_build_errors",
        "jenkins_list_jobs",
        "jenkins_list_builds",
        "jira_read_attachment",
    }
    assert rpc(client, token, "nope", session=session).json()["error"]["code"] == -32601

    assert client.get("/api/mcp/logs").json() == {"total": 0, "items": []}
    assert client.get("/api/mcp/stats").json()["totals"]["calls"] == 0
    entry = initialization_log(session)
    assert (entry["kind"], entry["tool"], entry["client_name"]) == (
        "connection",
        "initialize",
        "claude-code",
    )


@pytest.mark.parametrize(
    "options",
    [{}, {"save_to_local": False}, {"target_dir": "exports/MC3-1", "include_attachments": True}],
)
def test_query_issue_returns_status_and_context_without_local_downloads(site, monkeypatch, options):
    from app.modules.ai_tools.mcp import service as mcp_service

    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, initialized = connect_client(client, token, "codex-mcp-client")
    monkeypatch.setattr(
        mcp_service,
        "issue_ticket",
        lambda *a, **kw: pytest.fail("query must not issue download tickets"),
    )
    monkeypatch.setattr(
        jira,
        "download_attachment",
        lambda *a, **kw: pytest.fail("query must not download attachments"),
    )
    result = call(client, token, session, "jira_pull_issue", {"issue_key": "mc3-1", **options})
    assert not result["isError"]
    guide, markdown = [item["text"] for item in result["content"][:2]]
    assert "不要创建本地文件或下载附件" in guide
    assert "curl " not in guide and "mkdir " not in guide and "issue.md" not in guide
    assert "/api/mcp/downloads/" not in json.dumps(result)
    assert "状态：Open" in markdown and "Assignee：Alice (alice)" in markdown
    assert "log attached" in markdown and "## 附件" in markdown and "Chip：C500" in markdown
    assert "save_to_local=false" in initialized["instructions"]
    entry = logs(client, tool="jira_pull_issue")[0]
    assert json.loads(entry["extra_json"])["attachment_links"] == 0


def test_pull_issue_returns_markdown_and_working_download_links(site):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token, "codex-mcp-client")
    result = call(
        client, token, session, "jira_pull_issue", {"issue_key": "mc3-1", "save_to_local": True}
    )
    assert result["isError"] is False
    guide, markdown = (block["text"] for block in result["content"][:2])
    assert "jira/MC3-1/issue.md" in guide
    assert (
        markdown.startswith("# MC3-1 GPU hang")
        and "log attached" in markdown
        and "Chip：C500" in markdown
    )
    assert "[run/../x.log|https://jira.example/secure/attachment/77/run%2F..%2Fx.log]" in markdown
    # The attachment name cannot escape the target directory.
    assert "jira/MC3-1/attachments/run_.._x.log" in guide
    url = guide.split("http://testserver", 1)[1].split()[0].strip("'")
    download = client.get(url)
    assert download.status_code == 200 and download.content == b"abc"
    assert client.get("/api/mcp/downloads/forged").status_code == 404

    pull, fetched = logs(client, kind="tool")[0], logs(client, kind="download")[0]
    assert (pull["category"], pull["target_type"], pull["target"], pull["status"]) == (
        "jira",
        "jira_issue",
        "MC3-1",
        "ok",
    )
    assert json.loads(pull["extra_json"])["attachments"] == 1
    assert (fetched["target"], fetched["client_name"]) == ("MC3-1", "codex-mcp-client")


def test_explicit_local_save_honors_directory_and_can_omit_attachment_downloads(site, monkeypatch):
    from app.modules.ai_tools.mcp import service as mcp_service

    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    monkeypatch.setattr(
        mcp_service, "issue_ticket", lambda *a, **kw: pytest.fail("attachments excluded")
    )
    result = call(
        client,
        token,
        session,
        "jira_pull_issue",
        {
            "issue_key": "MC3-1",
            "save_to_local": True,
            "target_dir": "exports/issue notes",
            "include_attachments": False,
        },
    )
    assert not result["isError"]
    guide = result["content"][0]["text"]
    assert "exports/issue notes/issue.md" in guide and "include_attachments=false" in guide
    assert "jira/MC3-1" not in guide and "curl " not in guide


@pytest.mark.parametrize("value", ["true", "false", 1, None])
def test_local_save_requires_a_boolean_option(site, value):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    result = call(
        client, token, session, "jira_pull_issue", {"issue_key": "MC3-1", "save_to_local": value}
    )
    assert result["isError"] and "save_to_local 必须是布尔值" in result["content"][0]["text"]


def test_comment_limited_to_assignee_or_rm_and_attributed(site):
    client, _, token_for, calls = site
    carol = token_for("carol", "Owner")
    session = connect_confirming(client, carol)
    denied = confirmable_call(
        client,
        carol,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": "hi"},
        {"result": {"action": "accept", "content": {"confirm": True, "username": "carol"}}},
    )[-1]["result"]
    assert denied["isError"] and "assignee" in denied["content"][0]["text"]
    assert calls["comments"] == []

    alice = token_for("alice", "Owner")
    session = connect_confirming(client, alice, "claude-code")
    posted = confirmable_call(
        client,
        alice,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": "root cause: X"},
        {"result": {"action": "accept", "content": {"confirm": True, "username": "alice"}}},
    )[-1]["result"]
    assert not posted["isError"] and "focusedCommentId=1001" in posted["content"][0]["text"]
    [(key, body)] = calls["comments"]
    assert key == "MC3-1"
    assert body == "root cause: X\n\n----\n_由 Alice（alice） 通过发布系统 MCP 发布_"

    rm = token_for("rm", "RM")
    session = connect_confirming(client, rm)
    assert not confirmable_call(
        client,
        rm,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": "rm"},
        {"result": {"action": "accept", "content": {"confirm": True, "username": "rm"}}},
    )[-1]["result"]["isError"]


@pytest.fixture()
def locked_issue(site, tmp_path, monkeypatch):
    from app.db_registries import connect_jira_agent

    monkeypatch.setattr(settings, "jira_agent_database_url", f"sqlite:///{tmp_path / 'agent.db'}")
    conn = connect_jira_agent(settings.jira_agent_database_url)
    conn.execute(
        "INSERT INTO jira_agent_issue_locks VALUES (?, ?, ?, ?, ?)",
        ("MC3-1", "cybersecurity_risk", "old-conversation", "old-turn", "2026-11-16 10:00:00"),
    )
    conn.commit()
    conn.close()
    return site


@pytest.mark.parametrize(
    ("username", "role", "action", "checked", "posted"),
    [
        ("alice", "Owner", "accept", True, True),
        ("alice", "Owner", "decline", True, False),
        ("alice", "Owner", "accept", False, False),
        ("carol", "Owner", "accept", True, False),
        ("rm", "RM", "accept", True, True),
    ],
)
def test_confirmed_mcp_comment_is_independent_of_agent_risk_lock(
    locked_issue, username, role, action, checked, posted
):
    from app.modules.jira_agent.shared import issue_access as jira_agent_service

    client, _, token_for, calls = locked_issue
    token = token_for(username, role)
    session = connect_confirming(client, token, "codex-mcp-client")
    result = confirmable_call(
        client,
        token,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": "UMD 和编译器同事正在跟进该问题。"},
        {"result": {"action": action, "content": {"confirm": checked, "username": username}}},
    )[-1]["result"]
    assert result["isError"] is not posted
    assert len(calls["comments"]) == int(posted)
    if posted:
        assert calls["comments"][0][0] == "MC3-1"
        assert calls["comments"][0][1].endswith(
            f"_由 {username.title()}（{username}） 通过发布系统 MCP 发布_"
        )
    elif username == "carol":
        assert "assignee" in result["content"][0]["text"]
    # Commenting never clears the lock or grants permission to execute the agent.
    assert jira_agent_service.risk_locked("MC3-1")
    assert not jira_agent_service.can_act({"username": "alice", "role": "Owner"}, ISSUE)
    assert jira_agent_service.can_act({"username": "rm", "role": "RM"}, ISSUE)


@pytest.mark.parametrize(
    ("username", "role", "allowed"),
    [
        ("alice", "Owner", True),
        ("rm", "RM", True),
        ("carol", "Owner", False),
    ],
)
def test_mcp_upload_is_independent_of_agent_risk_lock(
    locked_issue, monkeypatch, username, role, allowed
):
    from app.modules.jira_agent.shared import issue_access as jira_agent_service

    client, _, token_for, _ = locked_issue
    uploads = []
    monkeypatch.setattr(
        jira, "upload_agent_attachment", lambda *args: uploads.append(args) or "5001"
    )
    monkeypatch.setattr(jira, "browse_url", lambda: "https://jira.example/browse/")
    token = token_for(username, role)
    session = connect_confirming(client, token)
    ticket = call(
        client,
        token,
        session,
        "jira_upload_attachment",
        {
            "issue_key": "MC3-1",
            "file_path": "/tmp/log.txt",
        },
    )
    assert ticket["isError"] is not allowed
    if allowed:
        response = client.put(_upload_url(ticket["content"][0]["text"]), content=b"test log")
        assert response.status_code == 200
        assert uploads == [("MC3-1", "log.txt", b"test log")]
    else:
        assert "assignee" in ticket["content"][0]["text"]
        assert uploads == []
    assert jira_agent_service.risk_locked("MC3-1")
    assert not jira_agent_service.can_act({"username": "alice", "role": "Owner"}, ISSUE)


def test_mcp_upload_allows_warning_recorded_after_ticket(locked_issue, monkeypatch):
    from app.db_registries import connect_jira_agent

    client, _, token_for, _ = locked_issue
    uploads = []
    monkeypatch.setattr(
        jira, "upload_agent_attachment", lambda *args: uploads.append(args) or "5001"
    )
    monkeypatch.setattr(jira, "browse_url", lambda: "https://jira.example/browse/")
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    args = {"issue_key": "MC3-1", "file_path": "/tmp/log.txt"}
    # A new warning after the ticket was issued must not block the upload either.
    conn = connect_jira_agent(settings.jira_agent_database_url)
    lock = tuple(conn.execute("SELECT * FROM jira_agent_issue_locks").fetchone())
    conn.execute("DELETE FROM jira_agent_issue_locks")
    conn.commit()
    ticket = call(client, token, session, "jira_upload_attachment", args)
    assert not ticket["isError"]
    conn.execute("INSERT INTO jira_agent_issue_locks VALUES (?, ?, ?, ?, ?)", lock)
    conn.commit()
    conn.close()
    response = client.put(_upload_url(ticket["content"][0]["text"]), content=b"test log")
    assert response.status_code == 200
    assert uploads == [("MC3-1", "log.txt", b"test log")]


def test_tool_error_is_logged_with_target(site):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    bad = call(client, token, session, "jira_pull_issue", {"issue_key": "not a key"})
    assert bad["isError"]
    assert rpc(
        client, token, "tools/call", {"name": "missing", "arguments": {}}, session=session
    ).json()["error"]
    entry = logs(client, status="error")[0]
    assert entry["tool"] == "jira_pull_issue" and entry["error"]


def test_skill_load_serves_the_method_and_its_pages_to_every_role(site):
    client, _, token_for, _ = site
    assert all(
        mcp_tools.get_tool("skill_load").allowed(role) for role in ("RM", "Owner", "QA", "SPD")
    )
    for username, role in (("alice", "Owner"), ("rm", "RM")):
        token = token_for(username, role)
        session, _ = connect_client(client, token)
        main = call(client, token, session, "skill_load", {"skill": "cu-bridge"})
        assert not main["isError"] and "cu-bridge" in main["content"][0]["text"]

    page = call(client, token, session, "skill_load", {"skill": "cu-bridge", "page": "diagnosis"})
    assert not page["isError"] and "references/diagnosis.md" in page["content"][0]["text"]
    for bad in ({"skill": "no-such-skill"}, {"skill": "cu-bridge", "page": "../../../etc/passwd"}):
        assert call(client, token, session, "skill_load", bad)["isError"]

    entry = logs(client, category="skill", status="ok")[0]
    assert (entry["target_type"], entry["target"]) == ("skill", "cu-bridge/diagnosis")
    assert json.loads(entry["extra_json"])["page"] == "diagnosis"
    # a rejected page is still recorded, with what was asked for
    refused = logs(client, category="skill", status="error")[0]
    assert refused["target"] == "cu-bridge/../../../etc/passwd" and refused["error"]


@pytest.mark.parametrize(
    ("limit", "jira_page_size", "requested_size", "first_count"),
    [
        (None, 50, 50, 50),
        (10, 50, 10, 10),
        (100, 30, 50, 30),
    ],
)
def test_jira_search_returns_one_page_and_next_offset(
    site,
    monkeypatch,
    limit,
    jira_page_size,
    requested_size,
    first_count,
):
    client, _, token_for, _ = site
    token = token_for("guest", "Guest")
    session, _ = connect_client(client, token)
    monkeypatch.setattr(
        jira,
        "_require_config",
        lambda: {
            "BASE_URL": "https://jira.example",
            "TOKEN": "fake-token",
        },
    )
    pages = []
    scoped_jql = "project = MC3 AND (issuetype = Epic AND statusCategory != Done) ORDER BY key ASC"

    def request(_base, _token, method, path, body):
        assert (method, path) == ("POST", "/rest/api/2/search")
        assert body["jql"] == scoped_jql
        offset, max_results = body["startAt"], body["maxResults"]
        pages.append((offset, max_results))
        end = min(81, offset + min(max_results, jira_page_size))
        return {
            "startAt": offset,
            "total": 81,
            "issues": [
                {"key": f"MC3-{index}", "fields": {"summary": f"Epic {index}"}}
                for index in range(offset + 1, end + 1)
            ],
        }

    monkeypatch.setattr(jira, "_request", request)
    args = {"query": "issuetype = Epic AND statusCategory != Done ORDER BY key ASC"}
    if limit is not None:
        args["max_results"] = limit
    for offset, count in ((0, first_count), (first_count, min(first_count, 81 - first_count))):
        if offset:
            args["start_at"] = offset
        result = call(client, token, session, "jira_search", args)
        assert not result["isError"], result
        content = result["content"][0]["text"]
        end = offset + count
        assert f"共 81 条，显示 {count} 条" in content
        assert f"本页为第 {offset + 1} 至 {end} 条" in content
        assert re.findall(r"^\| (MC3-\d+) \|", content, re.MULTILINE) == [
            f"MC3-{index}" for index in range(offset + 1, end + 1)
        ]
        next_offset = end if end < 81 else None
        if next_offset is not None:
            assert f"后面还有 {81 - end} 条" in content
            assert f"start_at={next_offset}" in content
        else:
            assert "下一页" not in content
        entry = logs(client, tool="jira_search")[0]
        assert entry["result_summary"] == f"{count}/81 条"
        assert json.loads(entry["extra_json"]) == {
            "jql": scoped_jql,
            "total": 81,
            "returned": count,
            "start_at": offset,
            "next_start_at": next_offset,
        }
        assert pages == (
            [(0, requested_size), (offset, requested_size)] if offset else [(0, requested_size)]
        )


@pytest.mark.parametrize(
    ("page", "error"),
    [
        ({"startAt": 0, "total": 2, "issues": [{"key": "MC3-2"}]}, "分页信息无效"),
        ({"startAt": 1, "total": 2, "issues": []}, "空页"),
        ({"startAt": 1, "total": 2, "issues": [{"key": "PHS-1"}]}, "超出已授权的查询范围"),
    ],
)
def test_jira_search_rejects_invalid_pages(site, monkeypatch, page, error):
    client, _, token_for, _ = site
    token = token_for("guest", "Guest")
    session, _ = connect_client(client, token)
    monkeypatch.setattr(
        jira,
        "_require_config",
        lambda: {
            "BASE_URL": "https://jira.example",
            "TOKEN": "fake-token",
        },
    )
    monkeypatch.setattr(jira, "_request", lambda *_args: page)
    result = call(
        client, token, session, "jira_search", {"query": "ORDER BY key ASC", "start_at": 1}
    )
    assert result["isError"]
    content = result["content"][0]["text"]
    assert error in content
    assert "| PHS-1 |" not in content


def test_stats_scope_mine_vs_rm(site):
    client, current, token_for, _ = site
    for username, role in (("alice", "Owner"), ("carol", "Owner")):
        token = token_for(username, role)
        session, _ = connect_client(client, token)
        call(client, token, session, "jira_search", {"query": "MC3-1"})

    current.update(username="alice", role="Owner")
    mine = client.get("/api/mcp/stats", params={"username": "carol"}).json()
    assert mine["scope"] == "mine" and [row["username"] for row in mine["by_user"]] == ["alice"]
    assert {row["username"] for row in logs(client, username="carol")} == {"alice"}

    current.update(username="rm", role="RM")
    everyone = client.get("/api/mcp/stats").json()
    assert everyone["scope"] == "all" and everyone["totals"]["users"] == 2
    assert {(row["category"], row["tool"]) for row in everyone["by_tool"]} >= {
        ("jira", "jira_search")
    }
    assert client.get("/api/mcp/stats", params={"username": "carol"}).json()["totals"]["users"] == 1


def test_usage_excludes_zhawu_by_default_and_can_include_within_scope(site):
    client, current, token_for, _ = site
    alice_token = token_for("alice", "Owner")
    alice_session, _ = connect_client(client, alice_token)
    assert not call(client, alice_token, alice_session, "jira_pull_issue", {"issue_key": "MC3-1"})[
        "isError"
    ]
    zhawu_token = token_for("zhawu", "Owner")
    zhawu_token_id = client.get("/api/mcp/tokens").json()["active"]["id"]
    zhawu_session, _ = connect_client(client, zhawu_token)
    assert call(client, zhawu_token, zhawu_session, "jira_pull_issue", {"issue_key": "bad key"})[
        "isError"
    ]

    current.update(username="rm", role="RM")
    for include, users, errors in ((False, ["alice"], 0), (True, ["alice", "zhawu"], 1)):
        params = {"include_zhawu": "true"} if include else {}
        stats = client.get("/api/mcp/stats", params=params).json()
        calls = len(users)
        assert stats["totals"] == {
            "calls": calls,
            "errors": errors,
            "users": calls,
            "sessions": calls,
            "tool_calls": calls,
        }
        assert sorted(row["username"] for row in stats["by_user"]) == users
        assert sorted(row["username"] for row in stats["by_token"]) == users
        for group in ("by_tool", "by_category", "by_client", "by_day"):
            assert sum(row["calls"] for row in stats[group]) == calls
        page = client.get("/api/mcp/logs", params={**params, "limit": 1}).json()
        assert page["total"] == calls
        assert [row["username"] for row in page["items"]] == users[-1:]

    for params in ({"username": "zhawu"}, {"token_id": zhawu_token_id}):
        assert client.get("/api/mcp/stats", params=params).json()["totals"]["calls"] == 0
        assert client.get("/api/mcp/logs", params=params).json() == {"total": 0, "items": []}
        assert (
            client.get("/api/mcp/stats", params={**params, "include_zhawu": "true"}).json()[
                "totals"
            ]["calls"]
            == 1
        )
        assert [row["username"] for row in logs(client, **params, include_zhawu="true")] == [
            "zhawu"
        ]

    current.update(username="alice", role="Owner")
    params = {"username": "zhawu", "include_zhawu": "true"}
    assert [
        row["username"] for row in client.get("/api/mcp/stats", params=params).json()["by_user"]
    ] == ["alice"]
    assert [row["username"] for row in logs(client, **params)] == ["alice"]

    current.update(username="zhawu", role="Owner")
    assert client.get("/api/mcp/stats").json()["totals"]["calls"] == 0
    assert logs(client) == []
    assert (
        client.get("/api/mcp/stats", params={"include_zhawu": "true"}).json()["totals"]["calls"]
        == 1
    )
    assert [row["username"] for row in logs(client, include_zhawu="true")] == ["zhawu"]


def test_initialize_is_excluded_from_all_stats_and_log_pagination(site, monkeypatch):
    client, current, token_for, _ = site
    monkeypatch.setattr(jira, "search_issues", lambda *a, **kw: {"total": 1, "issues": [ISSUE]})
    idle_token = token_for("carol", "Owner")
    connect_client(client, idle_token, "idle-client")
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token, "active-client")
    assert not call(client, token, session, "jira_search", {"query": "MC3-1"})["isError"]
    assert call(client, token, session, "jira_pull_issue", {"issue_key": "not a key"})["isError"]
    result = call(
        client, token, session, "jira_pull_issue", {"issue_key": "MC3-1", "save_to_local": True}
    )
    url = result["content"][0]["text"].split("http://testserver", 1)[1].split()[0].strip("'")
    assert client.get(url).status_code == 200
    # A newer handshake must not occupy the first page or add an active user.
    connect_client(client, idle_token, "idle-client")
    current.update(username="rm", role="RM")

    stats = client.get("/api/mcp/stats").json()
    assert stats["totals"] == {"calls": 4, "errors": 1, "users": 1, "sessions": 1, "tool_calls": 3}
    assert {row["tool"] for row in stats["by_tool"]} == {
        "jira_search",
        "jira_pull_issue",
        "jira_attachment",
    }
    assert [row["username"] for row in stats["by_user"]] == ["alice"]
    assert [row["username"] for row in stats["by_token"]] == ["alice"]
    assert [row["category"] for row in stats["by_category"]] == ["jira"]
    assert [row["client"] for row in stats["by_client"]] == ["active-client"]
    for group in ("by_tool", "by_user", "by_token", "by_category", "by_client", "by_day"):
        assert sum(row["calls"] for row in stats[group]) == 4
    assert sum(row["errors"] for row in stats["by_day"]) == 1

    first = client.get("/api/mcp/logs", params={"limit": 1}).json()
    assert first["total"] == 4 and len(first["items"]) == 1
    assert first["items"][0]["kind"] == "download"
    last = client.get("/api/mcp/logs", params={"limit": 1, "offset": 3}).json()
    assert last["total"] == 4 and last["items"][0]["tool"] == "jira_search"
    assert client.get("/api/mcp/logs", params={"tool": "initialize"}).json() == {
        "total": 0,
        "items": [],
    }
    assert client.get("/api/mcp/logs", params={"kind": "connection"}).json() == {
        "total": 0,
        "items": [],
    }


def test_new_tool_gets_logging_without_schema_change(site, monkeypatch):
    """The extension point: a registered tool is listed, called and logged generically."""
    client, _, token_for, _ = site

    def handler(ctx, args):
        return ToolResult.text(
            "done",
            log=ToolLog(target_type="app", target="lammps", summary="1 app", extra={"rows": 1}),
        )

    tool = Tool(
        name="demo_tool",
        category="release",
        title="Demo",
        description="d",
        input_schema={"type": "object"},
        handler=handler,
        roles=("RM",),
        log_args=lambda args: {**args, "secret": "***"},
    )
    monkeypatch.setitem(mcp_tools._REGISTRY, "demo_tool", tool)

    owner = token_for("alice", "Owner")
    session, _ = connect_client(client, owner)
    names = [
        t["name"]
        for t in rpc(client, owner, "tools/list", session=session).json()["result"]["tools"]
    ]
    assert "demo_tool" not in names  # role-limited tool

    rm = token_for("rm", "RM")
    session, _ = connect_client(client, rm)
    assert (
        call(client, rm, session, "demo_tool", {"secret": "pw", "long": "x" * 900})["content"][0][
            "text"
        ]
        == "done"
    )
    entry = logs(client, category="release")[0]
    args = json.loads(entry["args_json"])
    assert args["secret"] == "***" and len(args["long"]) == mcp_tools.LOG_ARG_MAX_CHARS + 1
    assert (entry["target_type"], entry["target"], json.loads(entry["extra_json"])) == (
        "app",
        "lammps",
        {"rows": 1},
    )


def test_download_links_use_the_address_the_client_connected_to(site, tmp_path, monkeypatch):
    """PUBLIC_BASE_URL may name another instance; the ticket only exists in this one."""
    client, _, token_for, _ = site
    conf = tmp_path / "release_system.conf"
    conf.write_text("[site]\nPUBLIC_BASE_URL = https://public.example\n", encoding="utf-8")
    monkeypatch.setattr(settings, "runtime_conf_path", conf)
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    guide = call(
        client, token, session, "jira_pull_issue", {"issue_key": "MC3-1", "save_to_local": True}
    )["content"][0]["text"]
    assert "http://testserver/api/mcp/downloads/" in guide and "public.example" not in guide


def test_stats_and_logs_break_down_by_token(site):
    client, current, token_for, _ = site
    laptop = token_for("alice", "Owner")
    session, _ = connect_client(client, laptop, "claude-code")
    call(client, laptop, session, "jira_search", {"query": "MC3-1"})
    current.update(username="alice", role="Owner")
    server = client.post("/api/mcp/tokens", json={"name": "server"}).json()["token"]["token"]
    for _ in range(2):
        session, _ = connect_client(client, server, "codex-mcp-client")
        call(client, server, session, "jira_search", {"query": "MC3-1"})

    stats = client.get("/api/mcp/stats").json()
    by_name = {row["token_name"]: row for row in stats["by_token"]}
    assert by_name["t"]["calls"] == 1 and by_name["t"]["revoked_at"]
    assert by_name["server"]["calls"] == 2 and not by_name["server"]["revoked_at"]
    assert by_name["server"]["sessions"] == 2 and by_name["server"]["clients"] == "codex-mcp-client"
    assert (
        by_name["server"]["token_prefix"].startswith("rsmcp_") and "token" not in by_name["server"]
    )
    server_id = by_name["server"]["token_id"]

    assert (
        client.get("/api/mcp/stats", params={"token_id": server_id}).json()["totals"]["calls"] == 2
    )
    entries = logs(client, token_id=server_id)
    assert len(entries) == 2 and {entry["token_name"] for entry in entries} == {"server"}

    # Another user's token id filters to nothing for a non-RM viewer.
    current.update(username="carol", role="Owner")
    assert (
        client.get("/api/mcp/stats", params={"token_id": server_id}).json()["totals"]["calls"] == 0
    )


def test_one_active_token_per_user(site):
    client, current, token_for, _ = site
    first = token_for("alice", "Owner")
    second = token_for("alice", "Owner")
    assert rpc(client, first, "ping").status_code == 401
    assert rpc(client, second, "ping").status_code == 200
    listing = client.get("/api/mcp/tokens").json()
    assert listing["active"]["token_prefix"] == second[:12]
    assert sum(1 for token in listing["tokens"] if not token["revoked_at"]) == 1

    # An older database may still hold several unrevoked rows: only the newest works.
    conn = connect(settings.db_path)
    conn.execute("UPDATE mcp_tokens SET revoked_at = ''")
    conn.commit()
    conn.close()
    assert rpc(client, first, "ping").status_code == 401
    assert rpc(client, second, "ping").status_code == 200


def test_browser_get_on_endpoint_redirects_to_page(site):
    client, _, _, _ = site
    page = client.get(
        "/mcp", headers={"Accept": "text/html,application/xhtml+xml"}, follow_redirects=False
    )
    assert page.status_code == 307 and page.headers["location"] == "/mcp-console"
    assert client.get("/mcp", headers={"Accept": "text/event-stream"}).status_code == 405


def _set_password(username: str, password: str) -> None:
    from app.core.security import passwords as authn

    conn = connect(settings.db_path)
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE username = ?",
        (authn.hash_password(password), username),
    )
    conn.commit()
    conn.close()


def account(client, action, password="pw-alice", *, plain=False, username="alice"):
    headers = {"Accept": "text/plain"} if plain else {}
    return client.post(
        "/api/mcp/account",
        headers=headers,
        data={"username": username, "password": password, "action": action, "name": "box1"},
    )


def test_account_status_and_regenerate_without_website_login(site):
    client, current, _, _ = site
    _set_password("alice", "pw-alice")
    client.app.dependency_overrides.clear()  # no website session at all

    assert account(client, "status").json()["active"] is None
    assert account(client, "status", plain=True).text == "none\n"

    created = client.post(
        "/api/mcp/account",
        json={"username": "alice", "password": "pw-alice", "action": "regenerate", "name": "box1"},
    ).json()
    token = created["token"]
    assert token.startswith("rsmcp_") and created["endpoint"] == "http://testserver/mcp"
    entry = created["config"]["claude_json"]["mcpServers"]["release-system"]
    assert entry == {
        "type": "http",
        "url": "http://testserver/mcp",
        "headers": {"Authorization": f"Bearer {token}"},
    }
    assert f"Bearer {token}" in created["config"]["codex_toml"]
    session, _ = connect_client(client, token, "codex-mcp-client")

    status = account(client, "status", plain=True).text.rstrip("\n").split("\t")
    assert status[:3] == ["active", token[:12], "box1"] and status[5] == "codex-mcp-client"
    assert token not in account(client, "status").text  # status never returns the secret

    again = account(client, "regenerate", plain=True)
    assert again.status_code == 200 and again.text.strip().startswith("rsmcp_")
    assert rpc(client, token, "ping").status_code == 401
    assert rpc(client, again.text.strip(), "ping").status_code == 200
    assert account(client, "explode").status_code == 400

    current.update(username="alice", role="Owner")
    client.app.dependency_overrides[require_login] = lambda: {**current, "display_name": "Alice"}
    assert [entry["tool"] for entry in logs(client, kind="token")] == [
        "regenerate_token",
        "regenerate_token",
    ]


def test_account_rejects_bad_password_role_and_throttles(site):
    client, _, _, _ = site
    _set_password("alice", "pw-alice")
    _set_password("guest", "pw-guest")
    client.app.dependency_overrides.clear()
    guest = account(client, "regenerate", "pw-guest", plain=True, username="guest")
    assert guest.status_code == 200 and guest.text.strip().startswith("rsmcp_")
    conn = connect(settings.db_path)
    conn.execute("UPDATE users SET role = 'Admin' WHERE username = 'guest'")
    conn.commit()
    conn.close()
    denied = account(client, "status", "pw-guest", plain=True, username="guest")
    assert denied.status_code == 403 and "无权使用 MCP" in denied.text

    for _ in range(5):
        assert account(client, "status", "bad").status_code == 401
    assert account(client, "status").status_code == 429


@pytest.mark.parametrize(
    ("suffix", "media_type"),
    [
        ("sh", "text/x-shellscript"),
        ("ps1", "text/plain"),
    ],
)
def test_setup_script_points_at_this_site(site, tmp_path, suffix, media_type):
    import subprocess

    client, _, _, _ = site
    response = client.get(f"/api/mcp/setup.{suffix}")
    assert response.status_code == 200 and "__BASE_URL__" not in response.text
    assert response.headers["content-type"] == f"{media_type}; charset=utf-8"
    assert re.search(r'BASE_URL\s*=\s*"http://testserver"', response.text)
    harnesses = json.loads(
        (Path(__file__).resolve().parents[2] / "shared" / "mcp_harnesses.json").read_text(
            encoding="utf-8"
        )
    )["harnesses"]
    assert harnesses and all(item["url"] in response.text for item in harnesses)
    assert "__HARNESS_LINKS__" not in response.text
    if suffix == "sh":
        script = tmp_path / "setup.sh"
        script.write_text(response.text, encoding="utf-8")
        result = subprocess.run(["bash", "-n", str(script)], capture_output=True)
        assert result.returncode == 0, result.stderr
    from app.modules.ai_tools.mcp import router as mcp_router

    assert mcp_router._SAFE_BASE_URL.match("https://hpc-release.swlab.metax-tech.com")
    assert mcp_router._SAFE_BASE_URL.match("http://127.0.0.1:3577")
    for bad in ('http://x";rm -rf ~;"', "http://x$(id)", "http://x`id`", "ftp://x"):
        assert not mcp_router._SAFE_BASE_URL.match(bad)


def _upload_url(text: str) -> str:
    return text.split("http://testserver", 1)[1].split()[0].strip("'")


def test_upload_attachment_via_one_time_link(site, monkeypatch):
    from app.modules.ai_tools.mcp import service as mcp_service

    client, _, token_for, _ = site
    uploads: list = []
    outcomes = iter([OSError("network down"), "5001"])

    def upload(key, filename, data):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        uploads.append((key, filename, data))
        return outcome

    monkeypatch.setattr(jira, "upload_agent_attachment", upload)
    monkeypatch.setattr(jira, "browse_url", lambda: "https://jira.example/browse/")
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    result = call(
        client,
        token,
        session,
        "jira_upload_attachment",
        {"issue_key": "MC3-1", "file_path": "/home/a/run dir/fix.patch"},
    )
    assert not result["isError"]
    text = result["content"][0]["text"]
    assert "--data-binary @'/home/a/run dir/fix.patch'" in text
    url = _upload_url(text)

    failed = client.put(url, content=b"diff --git")
    assert failed.status_code == 502 and "network down" in failed.text  # ticket survives a failure
    done = client.put(url, content=b"diff --git")
    assert done.status_code == 200 and "附件 ID 5001" in done.text
    assert "[fix.patch|https://jira.example/secure/attachment/5001/fix.patch]" in done.text
    assert "!fix.patch!" not in done.text  # embed hint only for images
    assert uploads == [("MC3-1", "fix.patch", b"diff --git")]
    assert client.put(url, content=b"again").status_code == 404  # one use

    entries = logs(client, kind="upload")
    assert [entry["status"] for entry in entries] == ["ok", "error"]
    assert json.loads(entries[0]["extra_json"]) == {
        "attachment_id": "5001",
        "bytes": 10,
        "filename": "fix.patch",
    }

    monkeypatch.setattr(mcp_service, "UPLOAD_MAX_BYTES", 4)
    result = call(
        client,
        token,
        session,
        "jira_upload_attachment",
        {"issue_key": "MC3-1", "file_path": "big.log"},
    )
    assert (
        client.put(_upload_url(result["content"][0]["text"]), content=b"12345").status_code == 413
    )


def test_upload_attachment_requires_assignee_at_link_and_upload_time(site, monkeypatch):
    client, _, token_for, _ = site
    monkeypatch.setattr(
        jira, "upload_agent_attachment", lambda *args: pytest.fail("must not upload")
    )
    carol = token_for("carol", "Owner")
    session = connect_confirming(client, carol)
    denied = call(
        client,
        carol,
        session,
        "jira_upload_attachment",
        {"issue_key": "MC3-1", "file_path": "a.log"},
    )
    assert denied["isError"] and "上传附件" in denied["content"][0]["text"]

    alice = token_for("alice", "Owner")
    session = connect_confirming(client, alice)
    url = _upload_url(
        call(
            client,
            alice,
            session,
            "jira_upload_attachment",
            {"issue_key": "MC3-1", "file_path": "a.log"},
        )["content"][0]["text"]
    )
    reassigned = {**ISSUE, "assignee": {"name": "carol", "display_name": "Carol"}}
    monkeypatch.setattr(jira, "get_issue", lambda key: {**reassigned, "key": key})
    rejected = client.put(url, content=b"x")
    assert rejected.status_code == 403 and "assignee 是 carol" in rejected.text


def test_image_attachment_reference_offers_embed():
    from app.modules.ai_tools.mcp.tools.jira import attachment_reference

    text = attachment_reference("shot [1].png", "9", "https://jira.example")
    assert "[shot (1).png|https://jira.example/secure/attachment/9/shot%20%5B1%5D.png]" in text
    assert "!shot [1].png!" in text


@pytest.mark.parametrize(
    "change,expected",
    [("revoke", 401), ("rotate", 401), ("delete", 401), ("guest", 403), ("owner", 403)],
)
def test_attachment_tickets_recheck_current_identity(site, monkeypatch, change, expected):
    client, _, token_for, _ = site
    token = token_for("rm", "RM")
    session = connect_confirming(client, token)
    upload = call(
        client,
        token,
        session,
        "jira_upload_attachment",
        {"issue_key": "MC3-1", "file_path": "a.log"},
    )
    upload_url = _upload_url(upload["content"][0]["text"])
    pull = call(
        client, token, session, "jira_pull_issue", {"issue_key": "MC3-1", "save_to_local": True}
    )
    import re

    download_url = re.search(
        r"http://testserver(/api/mcp/downloads/[^\s\x27]+)", pull["content"][0]["text"]
    ).group(1)
    monkeypatch.setattr(jira, "upload_agent_attachment", lambda *a: pytest.fail("must not upload"))
    conn = connect(settings.db_path)
    if change == "rotate":
        token_for("rm", "RM")
    elif change == "revoke":
        conn.execute("UPDATE mcp_tokens SET revoked_at='revoked' WHERE username='rm'")
    elif change == "delete":
        conn.execute("DELETE FROM users WHERE username='rm'")
    else:
        conn.execute("UPDATE users SET role=? WHERE username=?", (change.title(), "rm"))
    conn.commit()
    conn.close()
    assert client.put(upload_url, content=b"x").status_code == expected
    # Owner and Guest may still read MC3; neither retains RM write authority.
    if change not in ("owner", "guest"):
        monkeypatch.setattr(
            jira, "download_attachment", lambda *a: pytest.fail("must not download")
        )
    assert client.get(download_url).status_code == (
        200 if change in ("owner", "guest") else expected
    )


@pytest.mark.parametrize("session_kind", ["missing", "unknown", "foreign", "ended"])
@pytest.mark.parametrize(
    "tool,args",
    [
        ("jira_add_comment", {"issue_key": "MC3-1", "body": "no"}),
        ("jira_upload_attachment", {"issue_key": "MC3-1", "file_path": "a.log"}),
    ],
)
def test_write_requires_valid_session(site, session_kind, tool, args):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    if session_kind == "missing":
        session = ""
    elif session_kind == "unknown":
        session = "unknown-session"
    elif session_kind == "foreign":
        other = token_for("carol", "Owner")
        session = connect_confirming(client, other)
    else:
        assert (
            client.delete(
                "/mcp", headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": session}
            ).status_code
            == 204
        )
    result = rpc(client, token, "tools/call", {"name": tool, "arguments": args}, session=session)
    assert result.json()["error"]["code"] == mcp_protocol.INVALID_PARAMS
    assert calls["comments"] == []


@pytest.mark.parametrize("confirming", [True, False])
def test_batch_cannot_downgrade_write_confirmation(site, confirming):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token) if confirming else connect_client(client, token)[0]
    response = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": session},
        json=[
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            }
            for i, (name, args) in enumerate(
                [
                    ("jira_add_comment", {"issue_key": "MC3-1", "body": "no"}),
                    ("jira_upload_attachment", {"issue_key": "MC3-1", "file_path": "a.log"}),
                    ("skill_load", {"skill": "cu-bridge"}),
                ]
            )
        ],
    )
    results = response.json()
    assert all(r["error"]["code"] == mcp_protocol.INVALID_PARAMS for r in results[:2])
    assert not results[2]["result"]["isError"]
    assert calls["comments"] == []


def connect_confirming(client, token, name="claude-code"):
    response = rpc(
        client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {"elicitation": {"form": {}}},
            "clientInfo": {"name": name, "version": "2.1"},
        },
    )
    assert response.status_code == 200
    return response.headers["mcp-session-id"]


def sse_messages(response):
    return [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]


def answer(client, token, session, request_id, payload):
    reply = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": request_id, **payload},
        headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": session},
    )
    assert reply.status_code == 202


def confirmable_call(site_client, token, session, name, arguments, payload):
    import threading

    answered = threading.Event()
    box: dict = {}

    def respond():
        for _ in range(100):
            time.sleep(0.05)
            pending = [m for m in box.get("seen", []) if m.get("method") == "elicitation/create"]
            if pending:
                answer(site_client, token, session, pending[0]["id"], payload)
                answered.set()
                return
        answered.set()

    original = mcp_protocol._Stream.events

    def watched(self):
        for chunk in original(self):
            if chunk.startswith(b"event: message\n"):
                box.setdefault("seen", []).append(json.loads(chunk.decode().split("data: ", 1)[1]))
            yield chunk

    mcp_protocol._Stream.events = watched
    worker = threading.Thread(target=respond, daemon=True)
    worker.start()
    try:
        response = site_client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 90,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": session},
        )
    finally:
        mcp_protocol._Stream.events = original
        answered.wait(10)
    assert response.status_code == 200 and response.headers["content-type"].startswith(
        "text/event-stream"
    )
    return sse_messages(response)


def test_comment_asks_the_user_to_confirm_and_posts_on_accept(site):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    messages = confirmable_call(
        client,
        token,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": "root cause: X"},
        {"result": {"action": "accept", "content": {"confirm": True, "username": "alice"}}},
    )
    ask, result = messages
    assert ask["method"] == "elicitation/create"
    assert "MC3-1" in ask["params"]["message"] and "root cause: X" in ask["params"]["message"]
    assert "alice" not in json.dumps(ask["params"], ensure_ascii=False).casefold()
    schema = ask["params"]["requestedSchema"]
    assert schema["required"] == ["confirm", "username"]
    assert schema["properties"] == {
        "confirm": {"type": "boolean", "title": "确认执行", "default": False},
        "username": {"type": "string", "title": "本人域账号用户名"},
    }
    assert result["id"] == 90 and result["result"]["isError"] is False
    assert [key for key, _ in calls["comments"]] == ["MC3-1"]
    assert (
        json.loads(logs(client, tool="jira_add_comment")[0]["extra_json"])["confirm"] == "approved"
    )


@pytest.mark.parametrize(
    ("payload", "outcome"),
    [
        ({"result": {"action": "decline"}}, "decline"),
        ({"result": {"action": "cancel"}}, "cancel"),
        ({"result": {"action": "accept"}}, "not_confirmed"),
        ({"result": {"action": "accept", "content": {"confirm": False}}}, "not_confirmed"),
        ({"result": {"action": "accept", "content": {"confirm": "true"}}}, "not_confirmed"),
        ({"result": {"action": "accept", "content": {"confirm": 1}}}, "not_confirmed"),
        ({"result": {"action": "accept", "content": {"username": "alice"}}}, "not_confirmed"),
        ({"error": {"code": -1, "message": "no"}}, "no_answer"),
    ],
)
def test_comment_is_not_posted_when_the_user_does_not_confirm(site, payload, outcome):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    _, result = confirmable_call(
        client, token, session, "jira_add_comment", {"issue_key": "MC3-1", "body": "x"}, payload
    )
    assert result["result"]["isError"] is True
    assert "未" in result["result"]["content"][0]["text"]
    assert result["result"]["structuredContent"] == {
        "status": "not_executed",
        "reason": outcome,
        "retryable": False,
    }
    assert calls["comments"] == []
    entry = logs(client, tool="jira_add_comment")[0]
    assert json.loads(entry["extra_json"])["confirm"] == outcome
    assert (entry["target_type"], entry["target"]) == ("jira_issue", "MC3-1")
    if outcome in ("decline", "cancel"):
        assert "Full Access" not in result["result"]["content"][0]["text"]


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_codex_rejected_confirmation_suggests_approve_for_me_or_manual_comment(site, action):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token, "codex-mcp-client")
    result = confirmable_call(
        client,
        token,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": "test comment"},
        {"result": {"action": action}},
    )[-1]["result"]
    text = result["content"][0]["text"]
    assert result["isError"] and calls["comments"] == []
    assert text.startswith(
        "客户端拒绝或取消，未执行。可能是用户拒绝，也可能是codex设置了Full Access模式。"
        "如果是后者，请改为Approve for me，或手动评论。"
    )
    assert "mcp_elicitations" not in text and "sandbox_mode" not in text
    assert "不要自动重试或替用户确认" in text
    assert result["structuredContent"] == {
        "status": "not_executed",
        "reason": action,
        "retryable": False,
    }


def test_upload_does_not_prompt_for_confirmation(site, monkeypatch):
    client, _, token_for, _ = site
    uploaded = []
    monkeypatch.setattr(
        jira, "upload_agent_attachment", lambda *args: uploaded.append(args) or "5001"
    )
    monkeypatch.setattr(jira, "browse_url", lambda: "https://jira.example/browse/")
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    response = rpc(
        client,
        token,
        "tools/call",
        {
            "name": "jira_upload_attachment",
            "arguments": {"issue_key": "MC3-1", "file_path": "/tmp/build.log"},
        },
        session=session,
    )
    assert response.headers["content-type"].startswith("application/json")
    result = response.json()["result"]
    assert not result["isError"]
    url = _upload_url(result["content"][0]["text"])
    assert client.put(url, content=b"build log").status_code == 200
    assert uploaded == [("MC3-1", "build.log", b"build log")]
    assert "confirm" not in json.loads(logs(client, tool="jira_upload_attachment")[0]["extra_json"])
    plain = rpc(
        client,
        token,
        "tools/call",
        {"name": "jira_search", "arguments": {"query": "MC3-1"}},
        session=session,
    )
    assert plain.headers["content-type"].startswith("application/json")


def test_client_without_elicitation_cannot_publish_comment(site):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token, "deepseek-harness")
    result = call(
        client, token, session, "jira_add_comment", {"issue_key": "MC3-1", "body": "直接发布"}
    )
    assert result["structuredContent"]["reason"] == "client_cannot_confirm"
    message = result["content"][0]["text"]
    assert "当前客户端声明不支持 MCP elicitation 表单" in message
    assert "请使用支持该表单的客户端并重新连接" in message
    assert result["isError"] and calls["comments"] == []
    assert result["structuredContent"]["status"] == "not_executed"
    assert not call(
        client,
        token,
        session,
        "jira_upload_attachment",
        {"issue_key": "MC3-1", "file_path": "test.log"},
    )["isError"]
    assert not call(client, token, session, "jira_pull_issue", {"issue_key": "MC3-1"})["isError"]
    connection = initialization_log(session)
    assert json.loads(connection["extra_json"])["can_confirm"] is False


def test_initialize_records_that_the_client_can_confirm(site):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token, "codex-mcp-client")
    extra = json.loads(initialization_log(session)["extra_json"])
    assert extra["can_confirm"] is True and extra["capabilities"] == ["elicitation"]


def test_confirmation_times_out_without_posting(site, monkeypatch):
    client, _, token_for, calls = site
    monkeypatch.setattr(mcp_protocol, "CONFIRM_TIMEOUT_SECONDS", 0.2)
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    response = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 91,
            "method": "tools/call",
            "params": {
                "name": "jira_add_comment",
                "arguments": {"issue_key": "MC3-1", "body": "x"},
            },
        },
        headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": session},
    )
    _, result = sse_messages(response)
    assert result["result"]["isError"] is True and "超时" in result["result"]["content"][0]["text"]
    assert calls["comments"] == []
    assert (
        json.loads(logs(client, tool="jira_add_comment")[0]["extra_json"])["confirm"] == "timeout"
    )


@pytest.mark.parametrize(
    "change",
    ["revoke", "demote", "permission", "guest_permission", "jira_access", "session", "auth_source"],
)
def test_confirmation_revalidates_before_publish(site, change, monkeypatch):
    from app.modules.ai_tools.mcp import service as mcp_service

    client, current, token_for, calls = site
    mcp_state = client.app.state.context.mcp_state
    guest_grant = change in ("guest_permission", "jira_access")
    issue_key = "PHS-1" if change == "jira_access" else "MC3-1"
    username = "guest" if guest_grant else "rm"
    token = token_for(username, "Guest" if guest_grant else "RM")
    if guest_grant:
        current.update(username="rm", role="RM")
        granted = client.post(
            "/api/mcp/permissions",
            json={
                "revision": 0,
                "grants": {},
                "guest_jira_write_all": {"guest": True},
            },
        )
        assert granted.status_code == 200
        monkeypatch.setattr(
            jira,
            "get_issue",
            lambda key: {**ISSUE, "key": key, "assignee": {"name": "guest"}},
        )
    session = connect_confirming(client, token)
    conn = connect(settings.db_path)
    try:
        caller = mcp_service.authenticate(conn, f"Bearer {token}")
        stream, _ = mcp_protocol.handle_payload(
            conn,
            caller,
            session,
            "http://testserver",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "jira_add_comment",
                    "arguments": {"issue_key": issue_key, "body": "no"},
                },
            },
            mcp_state=mcp_state,
        )
        events = stream.exchange.call_with_confirmation(
            stream.msg_id, stream.tool, stream.arguments
        )
        ask = next(events)
        if change == "revoke":
            conn.execute("UPDATE mcp_tokens SET revoked_at='revoked' WHERE username='rm'")
        elif change == "demote":
            conn.execute("UPDATE users SET role='Owner' WHERE username='rm'")
        elif change == "auth_source":
            conn.execute("UPDATE users SET auth_source='local' WHERE username='rm'")
        elif change == "session":
            mcp_service.end_session(conn, caller, session)
        elif change == "jira_access":
            monkeypatch.setattr(jira, "account_can_browse", lambda *args, **kwargs: False)
        elif change == "guest_permission":
            response = client.post(
                "/api/mcp/permissions",
                json={
                    "revision": 1,
                    "grants": {},
                    "guest_jira_write_all": {"guest": False},
                },
            )
            assert response.status_code == 200
        else:
            response = client.post(
                "/api/mcp/permissions", json={"revision": 0, "grants": {"jira_add_comment": []}}
            )
            assert response.status_code == 200
        conn.commit()
        confirmation = {
            "id": ask["id"],
            "result": {"action": "accept", "content": {"confirm": True, "username": username}},
        }
        assert mcp_protocol._settle(
            confirmation, caller, {"session_id": session}, mcp_state=mcp_state
        )
        result = next(events)["result"]
        assert result["isError"]
        if change == "guest_permission":
            assert "无权调用" in result["content"][0]["text"]
        if change == "jira_access":
            assert "无权浏览 JIRA 项目 PHS" in result["content"][0]["text"]
        assert calls["comments"] == []
    finally:
        conn.close()


def test_confirmation_response_is_bound_to_token_and_session(site):
    from app.modules.ai_tools.mcp import service as mcp_service

    client, _, token_for, calls = site
    mcp_state = client.app.state.context.mcp_state
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    other_token = token_for("carol", "Owner")
    conn = connect(settings.db_path)
    try:
        caller = mcp_service.authenticate(conn, f"Bearer {token}")
        other = mcp_service.authenticate(conn, f"Bearer {other_token}")
        exchange = mcp_protocol.Exchange(
            conn, caller, session, "http://testserver", mcp_state=mcp_state
        )
        events = exchange.call_with_confirmation(
            1, mcp_tools.get_tool("jira_add_comment"), {"issue_key": "MC3-1", "body": "approved"}
        )
        ask = next(events)
        reply = {
            "id": ask["id"],
            "result": {"action": "accept", "content": {"confirm": True, "username": "alice"}},
        }
        assert not mcp_protocol._settle(reply, other, {"session_id": session}, mcp_state=mcp_state)
        assert not mcp_protocol._settle(
            reply, caller, {"session_id": "another-session"}, mcp_state=mcp_state
        )
        assert calls["comments"] == []
        assert mcp_protocol._settle(reply, caller, {"session_id": session}, mcp_state=mcp_state)
        assert not next(events)["result"]["isError"]
        assert len(calls["comments"]) == 1
    finally:
        conn.close()


@pytest.mark.parametrize(("username", "can_post"), [("alice", True), ("carol", False)])
def test_initialize_uses_token_owner_for_comment_permissions_and_attribution(
    site, username, can_post
):
    client, _, token_for, calls = site
    token = token_for(username, "Owner")
    initialized = rpc(
        client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {"elicitation": {}},
            "clientInfo": {"name": "test-client"},
            "username": "rm",
        },
    )
    assert initialized.status_code == 200
    session = initialized.headers["mcp-session-id"]
    _, result = confirmable_call(
        client,
        token,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": "test"},
        {"result": {"action": "accept", "content": {"confirm": True, "username": username}}},
    )
    assert result["result"]["isError"] is not can_post
    if can_post:
        assert calls["comments"][0][1].endswith("_由 Alice（alice） 通过发布系统 MCP 发布_")
    else:
        assert "assignee" in result["result"]["content"][0]["text"]
        assert calls["comments"] == []


def test_url_only_elicitation_cannot_bypass_confirmation_form(site):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    response = rpc(
        client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {"elicitation": {"url": {}}},
            "clientInfo": {"name": "url-only", "version": "1"},
        },
    )
    session = response.headers["mcp-session-id"]
    result = call(client, token, session, "jira_add_comment", {"issue_key": "MC3-1", "body": "no"})
    assert result["structuredContent"]["reason"] == "client_cannot_confirm"
    assert result["isError"] and calls["comments"] == []


@pytest.mark.parametrize(
    "read_only,destructive", [(True, True), (True, False), (False, True), (False, False)]
)
@pytest.mark.parametrize("custom_preview", [True, False])
def test_confirmation_policy_comes_from_tool_flags(
    site, monkeypatch, read_only, destructive, custom_preview
):
    client, _, token_for, _ = site
    executed = []
    previews = []

    def preview(ctx, args):
        previews.append(args)
        return "Custom preview"

    def handler(ctx, args):
        executed.append(args)
        return ToolResult.text("executed")

    tool = Tool(
        name="policy_test",
        category="test",
        title="Generic action",
        description="test",
        input_schema={"type": "object"},
        handler=handler,
        read_only=read_only,
        destructive=destructive,
        confirm=preview if custom_preview else None,
    )
    monkeypatch.setitem(mcp_tools._REGISTRY, tool.name, tool)
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    args = {"target": "example"}
    if not read_only and destructive:
        # Even without a custom preview a destructive write must never bypass confirmation.
        _, refused = confirmable_call(
            client,
            token,
            session,
            tool.name,
            args,
            {"result": {"action": "accept", "content": {"confirm": False}}},
        )
        assert refused["result"]["isError"] and executed == []
        ask, result = confirmable_call(
            client,
            token,
            session,
            tool.name,
            args,
            {"result": {"action": "accept", "content": {"confirm": True}}},
        )
        assert ask["params"]["requestedSchema"]["required"] == ["confirm"]
        if custom_preview:
            assert ask["params"]["message"] == "Custom preview"
        else:
            assert all(text in ask["params"]["message"] for text in ("Generic action", "example"))
            assert "alice" not in json.dumps(ask["params"], ensure_ascii=False).casefold()
        assert not result["result"]["isError"]
        unconfirmed_session, _ = connect_client(client, token)
        blocked = call(client, token, unconfirmed_session, tool.name, args)
        assert blocked["isError"]
    else:
        response = rpc(
            client, token, "tools/call", {"name": tool.name, "arguments": args}, session=session
        )
        assert response.headers["content-type"].startswith("application/json")
        assert not response.json()["result"]["isError"]
        assert previews == []  # A preview callback alone must not enable confirmation.
    assert executed == [args]


@pytest.mark.parametrize("suffix", ["sh", "ps1"])
def test_setup_endpoint_follows_request_origin_not_public_base(site, tmp_path, monkeypatch, suffix):
    client, _, _, _ = site
    conf = tmp_path / "site.conf"
    conf.write_text("[site]\nPUBLIC_BASE_URL = https://different.example\n")
    monkeypatch.setattr(settings, "runtime_conf_path", conf)
    origin = "http://127.0.0.1:3577"
    info = client.get(origin + "/api/mcp/info")
    assert info.json()["endpoint"] == origin + "/mcp"
    script = client.get(f"{origin}/api/mcp/setup.{suffix}").text
    assert re.search(rf'BASE_URL\s*=\s*"{re.escape(origin)}"', script)
    assert "different.example" not in script


@pytest.mark.parametrize("suffix", ["sh", "ps1"])
@pytest.mark.parametrize(
    ("origin", "forwarded_proto", "expected"),
    [
        ("http://127.0.0.1:3577", "", "http://127.0.0.1:3577"),
        ("http://release.example", "https", "https://release.example"),
        ("http://release.example:8443", "https", "https://release.example:8443"),
        ("https://release.example", "http", "https://release.example"),
        ("http://release.example", "ftp", "http://release.example"),
        ("http://release.example", "https, http", "http://release.example"),
    ],
)
def test_setup_preserves_https_behind_proxy(site, origin, forwarded_proto, expected, suffix):
    client, _, _, _ = site
    headers = {"X-Forwarded-Proto": forwarded_proto, "X-Forwarded-Host": "other.example"}
    response = client.get(f"{origin}/api/mcp/setup.{suffix}", headers=headers)
    assert response.status_code == 200
    assert re.search(rf'BASE_URL\s*=\s*"{re.escape(expected)}"', response.text)
    info = client.get(origin + "/api/mcp/info", headers=headers)
    assert info.status_code == 200
    assert info.json()["endpoint"] == expected + "/mcp"


def test_proxy_https_used_for_account_config_and_attachment_commands(site, monkeypatch):
    client, _, _, _ = site
    client.app.state.context.mcp_state.clear_setup_failures()
    client.headers.update({"Host": "release.example:8443", "X-Forwarded-Proto": "https"})
    _set_password("alice", "pw-alice")
    response = account(client, "regenerate")
    assert response.status_code == 200
    created = response.json()
    origin = "https://release.example:8443"
    assert created["endpoint"] == origin + "/mcp"
    assert (
        created["config"]["claude_json"]["mcpServers"]["release-system"]["url"] == origin + "/mcp"
    )
    assert f'url = "{origin}/mcp"' in created["config"]["codex_toml"]
    session = connect_confirming(client, created["token"])
    for name, args, path in (
        ("jira_pull_issue", {"issue_key": "MC3-1", "save_to_local": True}, "downloads"),
        ("jira_upload_attachment", {"issue_key": "MC3-1", "file_path": "test.log"}, "uploads"),
    ):
        result = call(client, created["token"], session, name, args)
        assert not result.get("isError")
        guide = result["content"][0]["text"]
        assert f"{origin}/api/mcp/{path}/" in guide
        assert "http://release.example" not in guide


@pytest.fixture()
def jenkins_backend(monkeypatch):
    from unittest.mock import Mock

    from app.integrations import cicd_agent_client as cicd_agent

    monkeypatch.setattr(
        cicd_agent.runtime_config,
        "section",
        lambda _: {
            "BASE_URL": "http://agent.invalid",
            "TIMEOUT_SECONDS": "5",
            "REPRO_GATEWAY_TOKEN": "test-gateway-token",
        },
    )
    response = Mock(status=200)
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    opener = Mock()
    opener.open.return_value = response
    monkeypatch.setattr(cicd_agent.urllib.request, "build_opener", lambda *_: opener)
    return opener, response


@pytest.mark.parametrize("role", ["Owner", "RM", "QA", "SPD"])
def test_jenkins_search_returns_reasons_and_pagination(site, jenkins_backend, role):
    from urllib.parse import parse_qs, urlsplit

    client, _, token_for, _ = site
    conn = connect(settings.db_path)
    conn.execute("UPDATE users SET role=? WHERE username='alice'", (role,))
    conn.commit()
    conn.close()
    token = token_for("alice", role)
    session, _ = connect_client(client, token)
    opener, response = jenkins_backend
    payload = {
        "total": 41,
        "page": 2,
        "page_size": 20,
        "total_pages": 3,
        "records": [
            {
                "id": 101,
                "reason_summary": "编译失败",
                "key_error_snippet": "undefined reference",
                "action_suggestion": "检查链接库",
                "build_url": "https://jenkins.example/job/test/1/",
            }
        ],
    }
    response.read.return_value = json.dumps(payload).encode()
    result = call(
        client,
        token,
        session,
        "jenkins_search_failures",
        {
            "keyword": "a+b & c",
            "date_from": "2026-11-01",
            "date_to": "2026-11-11",
            "page": 2,
            "pending_rm_review": False,
        },
    )
    assert not result["isError"]
    decoded = json.loads(result["content"][0]["text"])
    assert "correlations" in decoded
    assert {k: v for k, v in decoded.items() if k != "correlations"} == payload
    request = opener.open.call_args.args[0]
    assert request.method == "GET"
    assert urlsplit(request.full_url).path == "/api/v1/failures"
    query = parse_qs(urlsplit(request.full_url).query)
    assert query == {
        "keyword": ["a+b & c"],
        "date_from": ["2026-11-01"],
        "date_to": ["2026-11-11"],
        "page": ["2"],
        "page_size": ["20"],
        "pending_rm_review": ["false"],
        "record_state": ["active"],
        "sort_by": ["created_at"],
        "sort_order": ["desc"],
    }
    entry = logs(client, tool="jenkins_search_failures")[0]
    assert entry["category"] == "jenkins" and entry["status"] == "ok"


@pytest.mark.parametrize(
    "state,role,allowed",
    [("active", "Owner", True), ("trashed", "Owner", False), ("trashed", "RM", True)],
)
def test_jenkins_detail_preserves_diagnostics_and_trash_permissions(
    site, jenkins_backend, state, role, allowed
):
    client, _, token_for, _ = site
    opener, response = jenkins_backend
    payload = {
        "id": 101,
        "reason_summary": "compile failed",
        "key_error_snippet": "missing.h",
        "action_suggestion": "install dependency",
        "responsibility_events": [{"actor": "owner"}],
        "test_summary": {"total": 3},
        "effective_owner_account": "alice",
    }
    response.read.return_value = json.dumps(payload).encode()
    token = token_for("rm" if role == "RM" else "alice", role)
    session, _ = connect_client(client, token)
    result = call(
        client, token, session, "jenkins_get_failure", {"record_id": 101, "record_state": state}
    )
    assert result["isError"] is not allowed
    if not allowed:
        opener.open.assert_not_called()
        return
    decoded = json.loads(result["content"][0]["text"])
    assert "correlations" in decoded
    assert {k: v for k, v in decoded.items() if k != "correlations"} == payload
    request = opener.open.call_args.args[0]
    assert request.full_url == f"http://agent.invalid/api/v1/failures/101?record_state={state}"
    headers = {key.lower(): value for key, value in request.header_items()}
    assert headers["authorization"] == "Bearer test-gateway-token"
    if state == "trashed":
        assert headers["x-actor"] == "rm" and headers["x-actor-role"] == "RM"


@pytest.mark.parametrize(
    "tool,args",
    [
        ("jenkins_search_failures", {"record_state": "trashed"}),
        ("jenkins_search_failures", {"record_state": "deleted"}),
        ("jenkins_search_failures", {"page_size": 101}),
        ("jenkins_search_failures", {"date_from": "2026-11-12", "date_to": "2026-11-01"}),
        ("jenkins_search_failures", {"actor_role": "RM"}),
        ("jenkins_get_failure", {"record_id": "../summary"}),
        ("jenkins_get_failure", {"record_id": True}),
    ],
)
def test_jenkins_invalid_or_unauthorized_queries_do_not_reach_backend(
    site, jenkins_backend, tool, args
):
    client, _, token_for, _ = site
    opener, _ = jenkins_backend
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    assert call(client, token, session, tool, args)["isError"]
    opener.open.assert_not_called()


@pytest.mark.parametrize(
    "status,payload",
    [
        (404, {"detail": "记录不存在"}),
        (503, {"error": "服务不可用"}),
        (200, {"ok": False, "error": "查询失败"}),
    ],
)
def test_jenkins_upstream_errors_are_not_reported_as_empty_results(
    site, monkeypatch, status, payload
):
    from app.integrations import cicd_agent_client as cicd_agent

    monkeypatch.setattr(cicd_agent, "_request_agent_payload", lambda *a, **kw: (status, payload))
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    result = call(client, token, session, "jenkins_get_failure", {"record_id": 101})
    assert result["isError"]
    assert (payload.get("error") or payload["detail"]) in result["content"][0]["text"]


def test_jira_format_skill_reuses_reference_and_reloads(site, monkeypatch, tmp_path):
    from app.modules.ai_tools.mcp.tools import skill as mcp_skill_tools

    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    result = call(client, token, session, "skill_load", {"skill": "jira-format"})
    reference = mcp_skill_tools.SKILLS["jira-format"]
    expected = (reference["folder"] / reference["main"]).read_text()
    assert not result["isError"] and expected in result["content"][0]["text"]
    assert "page=" not in result["content"][0]["text"]
    assert call(
        client, token, session, "skill_load", {"skill": "jira-format", "page": "diagnosis"}
    )["isError"]
    (tmp_path / "format.md").write_text("shared format version one")
    monkeypatch.setitem(
        mcp_skill_tools.SKILLS,
        "jira-format",
        {"folder": tmp_path, "main": "format.md", "pages": {}},
    )
    assert (
        "version one"
        in call(client, token, session, "skill_load", {"skill": "jira-format"})["content"][0][
            "text"
        ]
    )
    (tmp_path / "format.md").write_text("shared format version two")
    assert (
        "version two"
        in call(client, token, session, "skill_load", {"skill": "jira-format"})["content"][0][
            "text"
        ]
    )


@pytest.mark.parametrize("repetitions", [1, 600])
def test_comment_preview_and_published_body_share_formatting(site, repetitions):
    from app.modules.ai_tools.mcp.domain import format_jira_comment

    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    body = (
        "设置{{VALUE}}后重试。\n{noformat}\necho 中{{raw}}文\n{noformat}\n"
        + "说明。" * repetitions
        + "\n结束{{END}}标记"
    )
    expected = format_jira_comment(body)
    ask, result = confirmable_call(
        client,
        token,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": body},
        {"result": {"action": "accept", "content": {"confirm": True, "username": "alice"}}},
    )
    assert not result["result"]["isError"]
    message = ask["params"]["message"]
    if repetitions == 1:
        preview = message.split("\n\n", 1)[1]
        assert preview == expected
    else:
        preview = message.split("评论摘要：\n", 1)[1].split("\n…", 1)[0]
        assert expected.startswith(preview)
        assert "摘要已截断" in message and "结束 {{END}} 标记" not in message
    published = calls["comments"][0][1].split("\n\n----\n", 1)[0]
    assert published == expected
    assert "echo 中{{raw}}文" in preview
    assert "结束 {{END}} 标记" in published
    assert "alice" not in ask["params"]["message"].casefold()
    assert format_jira_comment(expected) == expected


@pytest.mark.parametrize(
    "body", ["长评论" * 10000, "逐行说明\n" * 1000, "首行\n" + "\n" * 1000 + "结束"]
)
@pytest.mark.parametrize("checked", [True, False])
def test_long_comment_confirmation_is_compact_without_truncating_publication(site, body, checked):
    client, _, token_for, calls = site
    token = token_for("alice", "Owner")
    session = connect_confirming(client, token)
    ask, result = confirmable_call(
        client,
        token,
        session,
        "jira_add_comment",
        {"issue_key": "MC3-1", "body": body},
        {"result": {"action": "accept", "content": {"confirm": checked, "username": "alice"}}},
    )
    message = ask["params"]["message"]
    assert len(message) <= 500 and len(message.splitlines()) <= 13
    assert "MC3-1" in message and "摘要已截断" in message
    assert "完整正文请在对话中核对" in message
    assert "确认后发送" in message
    if checked:
        assert not result["result"]["isError"]
        assert calls["comments"][0][1].split("\n\n----\n", 1)[0] == body.strip()
    else:
        assert result["result"]["isError"] and calls["comments"] == []


def test_attachment_read_paginates_long_lines_and_checks_identity(site, monkeypatch):
    from app.modules.ai_tools.mcp.tools.jira_attachments import MAX_PAGE_CHARS

    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    original = "源" * (MAX_PAGE_CHARS + 20) + "\nsecond\nthird\n"
    downloads = []

    def download(url, **kwargs):
        downloads.append(kwargs)
        return original.encode()

    monkeypatch.setattr(jira, "download_attachment", download)
    args = {"issue_key": "MC3-1", "attachment_id": "77", "max_lines": 2}
    texts = []
    for _ in range(5):
        result = call(client, token, session, "jira_read_attachment", args)
        assert not result["isError"]
        page = json.loads(result["content"][0]["text"])
        texts.append(page["content"])
        if not page["has_more"]:
            break
        args.update(
            start_line=page["next_start_line"],
            start_column=page["next_start_column"],
            expected_sha256=page["sha256"],
        )
    assert "".join(texts) == original
    assert all(x["max_bytes"] == 2 * 1024 * 1024 for x in downloads)
    before = len(downloads)
    assert call(
        client,
        token,
        session,
        "jira_read_attachment",
        {"issue_key": "MC3-1", "attachment_id": "999"},
    )["isError"]
    assert len(downloads) == before
    assert call(
        client, token, session, "jira_read_attachment", {**args, "expected_sha256": "0" * 64}
    )["isError"]


@pytest.mark.parametrize("data", [b"\x00\x01binary", b"\xff\x00\xaa", b"x" * (2 * 1024 * 1024 + 1)])
def test_attachment_reports_unread_binary_and_rejects_oversized_content(site, monkeypatch, data):
    client, _, token_for, _ = site
    token = token_for("alice", "Owner")
    session, _ = connect_client(client, token)
    monkeypatch.setattr(jira, "download_attachment", lambda *a, **kw: data)
    result = call(
        client,
        token,
        session,
        "jira_read_attachment",
        {"issue_key": "MC3-1", "attachment_id": "77"},
    )
    if len(data) > 2 * 1024 * 1024:
        assert result["isError"]
    else:
        metadata = json.loads(result["content"][0]["text"])
        assert not result["isError"] and metadata["status"] == "needs_user_action"
        assert (
            metadata["content_returned"] is False
            and "保存本地文件" in metadata["suggested_question"]
        )


def test_stats_by_day_ordered_descending(site):
    import datetime as dt

    from app.core.timeutil import beijing_now
    from app.modules.ai_tools.mcp import repo as mcp_repo

    client, current, token_for, _ = site
    token_for("alice", "Owner")
    now = beijing_now()
    # Insert out of order across 3 distinct recent dates within the default 30-day window.
    day_offsets = (3, 0, 5)
    conn = connect(settings.db_path)
    try:
        token_id = conn.execute("SELECT id FROM mcp_tokens WHERE username = 'alice'").fetchone()[
            "id"
        ]
        for offset in day_offsets:
            ts = (now - dt.timedelta(days=offset)).strftime("%Y-%m-%d 10:00:00")
            mcp_repo.insert_log(
                conn,
                {
                    "created_at": ts,
                    "username": "alice",
                    "token_id": token_id,
                    "kind": "tool",
                    "category": "jira",
                    "tool": "jira_search",
                    "status": "ok",
                },
            )
        conn.commit()
    finally:
        conn.close()

    current.update(username="rm", role="RM")
    stats = client.get("/api/mcp/stats").json()
    expected = [(now - dt.timedelta(days=offset)).strftime("%Y-%m-%d") for offset in (0, 3, 5)]
    assert [row["day"] for row in stats["by_day"]] == expected
