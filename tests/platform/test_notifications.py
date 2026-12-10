from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import subprocess
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from app import main as app_main
from app.core.config import settings
from app.db_registries import (
    connect,
    connect_jira_agent,
    reset_init_state,
    reset_jira_agent_init_state,
)
from app.integrations import dingtalk
from app.modules.cicd_agent import public as cicd_agent_public
from app.modules.cicd_agent.failures import notifications as cicd_notifications
from app.modules.jira_agent.conversations.repo import turn_repo as jira_turn_repo
from app.modules.platform.notifications import poller as service
from app.modules.platform.notifications import service as notification_channels
from app.modules.release_lifecycle.cycles import crud_service as cycle_service
from app.modules.release_lifecycle.cycles import notifications as release_notifications
from app.modules.release_lifecycle.cycles import repo as releases_repo
from tests.conftest import seed_cycle


def _new_poller() -> service.NotificationPoller:
    poller = service.NotificationPoller()
    app_main.register_default_notification_jobs(poller)
    return poller


def _patch_clock(monkeypatch, fn) -> None:
    monkeypatch.setattr(service, "beijing_timestamp", fn)
    monkeypatch.setattr(release_notifications, "beijing_timestamp", fn)
    monkeypatch.setattr(cicd_notifications, "beijing_timestamp", fn)
    monkeypatch.setattr(jira_turn_repo, "beijing_timestamp", fn)


CHANNEL = {"access_token": "test-token", "secret": "test-secret", "at_user_ids": ["u1", "u2"]}


@pytest.fixture
def configured(tmp_path, monkeypatch):
    """Both polled robots configured in the DB, plus a [cicd_agent] section."""
    conf = tmp_path / "runtime.conf"
    conf.write_text("[cicd_agent]\nBASE_URL = http://agent\nTIMEOUT_SECONDS = 5\n")
    monkeypatch.setattr(settings, "runtime_conf_path", conf)
    monkeypatch.setattr(settings, "jira_agent_database_url", f"sqlite:///{tmp_path}/jira.db")
    monkeypatch.setattr(settings, "jira_agent_data_dir", tmp_path / "data")
    monkeypatch.setattr(settings, "db_path", tmp_path / "main.db")
    reset_init_state()
    reset_jira_agent_init_state()
    conn = connect(settings.db_path)
    try:
        for kind in ("jira_agent_turn", "jenkins_failures"):
            notification_channels.save_settings(
                conn,
                kind,
                enabled=True,
                access_token="test-token",
                secret="test-secret",
                at_user_ids=["u1", "u2"],
                user="rm",
                role="RM",
            )
        for username, display in [
            ("u", "Xiaoyue Zhao"),
            ("rm", "Release Manager"),
            ("owner", "Issue Owner"),
            ("blank", "  "),
            ("null-name", ""),
        ]:
            conn.execute(
                "INSERT INTO users(username, password_hash, role, display_name)"
                ' VALUES (?, "", "Owner", ?)'
                " ON CONFLICT(username) DO UPDATE SET display_name = excluded.display_name",
                (username, display),
            )
        conn.commit()
    finally:
        conn.close()
    reset_init_state()
    reset_jira_agent_init_state()
    return conf


def disable_channel(kind: str) -> None:
    conn = connect(settings.db_path)
    try:
        notification_channels.save_settings(
            conn,
            kind,
            enabled=False,
            access_token=None,
            secret=None,
            at_user_ids=[],
            user="rm",
            role="RM",
        )
    finally:
        conn.close()


def test_signed_request_and_business_failure(configured, monkeypatch, caplog):
    caplog.set_level("INFO", logger="httpx")
    real_client = httpx.AsyncClient
    monkeypatch.setattr(dingtalk.time, "time", lambda: 1700000000)
    seen = []

    def handle(request):
        import json

        seen.append(request)
        params = parse_qs(request.url.query.decode())
        expected = base64.b64encode(
            hmac.new(b"test-secret", b"1700000000000\ntest-secret", hashlib.sha256).digest()
        ).decode()
        assert params["sign"] == [expected]
        assert params["access_token"] == ["test-token"]
        body = json.loads(request.content)
        assert body["at"] == {"atUserIds": ["u1", "u2"], "isAtAll": False}
        assert body["text"]["content"] == "PHS-1 jira agent失败"
        return httpx.Response(200, json={"errcode": 0 if len(seen) == 1 else 310000})

    monkeypatch.setattr(
        dingtalk.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw),
    )
    asyncio.run(dingtalk.send_text(CHANNEL, "PHS-1 jira agent失败"))
    assert "test-token" not in caplog.text
    with pytest.raises(dingtalk.DingTalkError):
        asyncio.run(dingtalk.send_text(CHANNEL, "PHS-1 jira agent失败"))


def test_transport_error_is_sanitized(configured, monkeypatch):
    real_client = httpx.AsyncClient

    def handle(request):
        raise httpx.ConnectError(str(request.url), request=request)

    monkeypatch.setattr(
        dingtalk.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw),
    )
    with pytest.raises(dingtalk.DingTalkError) as error:
        asyncio.run(dingtalk.send_text(CHANNEL, "test"))
    assert "test-token" not in str(error.value)
    assert "test-secret" not in str(error.value)


def test_daily_thresholds_retry_restart_and_rollover(configured, monkeypatch):
    from app.integrations import cicd_agent_client

    counts = {"Code Owner": 20, "DevOps": 30}
    day = ["2026-10-27"]
    _patch_clock(monkeypatch, lambda: day[0] + " 12:00:00")

    def query(method, path, *, query):
        assert method == "GET" and path == "/api/v1/failures/summary"
        assert parse_qs(query) == {
            "date_from": [day[0]],
            "date_to": [day[0]],
            "group_by": ["owner_role"],
        }
        return 200, {
            "group_by": "owner_role",
            "groups": [{"group": k, "failure_count": v} for k, v in counts.items()],
        }

    monkeypatch.setattr(cicd_agent_client, "_request_agent_payload", query)
    sent = []
    failing = [False]

    async def send(_channel, message):
        if failing[0]:
            raise dingtalk.DingTalkError("测试失败")
        sent.append(message)

    monkeypatch.setattr(dingtalk, "send_text", send)

    async def scenario():
        poller = _new_poller()
        await poller.tick()
        assert sent == []
        counts.update({"Code Owner": 21, "DevOps": 31})
        failing[0] = True
        poller._next_jenkins = None
        await poller.tick()
        assert poller.status()["errors"]["jenkins"] == "测试失败"
        failing[0] = False
        poller._next_jenkins = None
        await poller.tick()
        assert len(sent) == 1
        restarted = _new_poller()
        await restarted.tick()
        assert len(sent) == 1
        day[0] = "2026-10-28"
        restarted._next_jenkins = None
        await restarted.tick()
        assert len(sent) == 2
        with closing(connect(settings.db_path)) as conn:
            keys = {
                r[0] for r in conn.execute("SELECT event_key FROM notification_receipts").fetchall()
            }
            assert {"jenkins:2026-10-27", "jenkins:2026-10-28"} <= keys
        with closing(connect_jira_agent(settings.jira_agent_database_url)) as jconn:
            jkeys = {
                r[0]
                for r in jconn.execute("SELECT event_key FROM notification_receipts").fetchall()
            }
            assert not any(k.startswith("jenkins:") for k in jkeys)

    asyncio.run(scenario())


def test_jenkins_notification_counts_aggregates_and_validates():
    counts = cicd_agent_public.jenkins_notification_counts(
        {
            "group_by": "owner_role",
            "groups": [
                {"group": "Code Owner", "failure_count": 7},
                {"group": "SPD", "failure_count": 3},
                {"group": "DevOps", "failure_count": 5},
                {"group": "Other", "failure_count": 99},
            ],
        }
    )
    assert counts == {"Code Owner": 7, "SPD": 8}

    with pytest.raises(ValueError, match="格式错误"):
        cicd_agent_public.jenkins_notification_counts({"group_by": "other", "groups": []})

    with pytest.raises(ValueError, match="无效"):
        cicd_agent_public.jenkins_notification_counts(
            {"group_by": "owner_role", "groups": [{"group": "SPD", "failure_count": True}]}
        )


@pytest.mark.parametrize(
    "conclusion,action,label",
    [
        ("root_cause_confirmed", "needs_review", "已找到原因 · 需要审核"),
        ("analysis_done", "none", "已完成分析"),
        ("fixed_pending_review", "needs_review", "修复已验证 · 需要审核"),
    ],
)
def test_jira_labels(conclusion, action, label):
    import json

    turn = {
        "issue_key": "PHS-1",
        "created_by": "m01021",
        "error": "",
        "status": "completed",
        "delivery_status": "complete",
        "result_json": json.dumps({"conclusion": conclusion, "action_required": action}),
    }
    assert (
        app_main.jira_notification_message(turn, "Xiaoyue Zhao")
        == "PHS-1（交单：Xiaoyue Zhao）jira agent " + label
    )
    turn["delivery_status"] = "incomplete"
    assert "交付不完整" in app_main.jira_notification_message(turn)
    turn["status"] = "failed"
    assert (
        app_main.jira_notification_message(turn)
        == "PHS-1（交单：m01021）jira agent失败：未返回失败原因，请查看对话详情"
    )


def test_channel_settings_are_read_from_the_database_on_every_check(configured):
    poller = service.NotificationPoller()
    assert poller.status()["enabled"]
    disable_channel("jira_agent_turn")
    assert poller.status()["enabled"]  # the Jenkins robot is still on
    disable_channel("jenkins_failures")
    assert not poller.status()["enabled"]


@pytest.fixture
def release_reminders(configured):
    disable_channel("jira_agent_turn")
    disable_channel("jenkins_failures")
    with closing(connect(settings.db_path)) as conn:
        notification_channels.save_settings(
            conn,
            "release_deadlines",
            enabled=True,
            access_token="release-token",
            secret="release-secret",
            at_user_ids=["release-rm"],
            user="rm",
            role="RM",
        )


def test_release_reminders_at_10_beijing_for_all_three_milestones(release_reminders, monkeypatch):
    dates = dict(
        signup_deadline="2026-12-01 23:59", qa_deadline="2026-12-26", release_date="2026-12-31"
    )
    with closing(connect(settings.db_path)) as conn:
        seed_cycle(conn, name="3.10.2", **dates)
        published = seed_cycle(conn, name="已发布版本", **dates)
        with conn:
            releases_repo.lock_release(
                conn, published, locked_at="2026-11-01 12:00:00", locked_by="rm"
            )
    clock = ["2026-11-26 09:59:59"]
    _patch_clock(monkeypatch, lambda: clock[0])
    sent = []

    async def send(channel, message):
        assert channel["access_token"] == "release-token"
        assert channel["at_user_ids"] == ["release-rm"]
        sent.append(message)

    monkeypatch.setattr(dingtalk, "send_text", send)

    async def scenario():
        jira_db_file = Path(settings.jira_agent_database_url.removeprefix("sqlite:///"))
        poller = _new_poller()
        assert poller.status()["enabled"]
        await poller.tick()
        assert not sent
        assert not jira_db_file.exists()
        for day, label, days, target in (
            ("2026-11-26", "报名截止", 5, "2026-12-01"),
            ("2026-11-30", "报名截止", 1, "2026-12-01"),
            ("2026-12-21", "QA 截止", 5, "2026-12-26"),
            ("2026-12-25", "QA 截止", 1, "2026-12-26"),
            ("2026-12-26", "发布日", 5, "2026-12-31"),
            ("2026-12-30", "发布日", 1, "2026-12-31"),
        ):
            clock[0] = day + " 10:00:00"
            await poller.tick()
            assert sent == [
                f"【版本截止日期提醒】3.10.2 版本距离 {label}还有 {days} 天（{target}）"
            ]
            await _new_poller().tick()
            assert len(sent) == 1
            sent.clear()
        clock[0] = "2026-12-31 10:00:00"
        await poller.tick()
        assert not sent
        assert not jira_db_file.exists()
        with closing(connect(settings.db_path)) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM notification_receipts WHERE event_key LIKE "
                "'release_deadlines:%'"
            ).fetchone()[0]
            assert count == 6

    asyncio.run(scenario())


def test_release_reminders_retry_and_follow_current_dates(release_reminders, monkeypatch):
    dates = dict(signup_deadline="2026-12-01", qa_deadline="2026-12-01", release_date="2026-12-31")
    with closing(connect(settings.db_path)) as conn:
        release_id = seed_cycle(conn, name="3.10.2", **dates)
    clock = ["2026-11-26 10:00:00"]
    _patch_clock(monkeypatch, lambda: clock[0])
    sent = []
    fail_signup = True

    async def send(_channel, message):
        if fail_signup and "报名截止" in message:
            raise dingtalk.DingTalkError("钉钉请求失败")
        sent.append(message)

    monkeypatch.setattr(dingtalk, "send_text", send)

    async def scenario():
        nonlocal fail_signup
        poller = _new_poller()
        await poller.tick()
        assert poller.status()["errors"] == {"release_deadlines": "钉钉请求失败"}
        assert sent == ["【版本截止日期提醒】3.10.2 版本距离 QA 截止还有 5 天（2026-12-01）"]

        clock[0] = "2026-11-26 10:01:00"
        fail_signup = False
        await poller.tick()
        assert not poller.status()["errors"]
        assert sent[-1] == "【版本截止日期提醒】3.10.2 版本距离 报名截止还有 5 天（2026-12-01）"

        with closing(connect(settings.db_path)) as conn:
            cycle_service.update_cycle(
                conn,
                release_id,
                name="3.10.2",
                **(dates | {"qa_deadline": "2026-12-02"}),
                user="rm",
                role="RM",
            )
        clock[0] = "2026-11-27 10:30:00"
        await _new_poller().tick()
        assert sent[-1] == "【版本截止日期提醒】3.10.2 版本距离 QA 截止还有 5 天（2026-12-02）"

        clock[0] = "2026-11-30 10:00:00"
        await poller.tick()
        assert sent[-1] == "【版本截止日期提醒】3.10.2 版本距离 报名截止还有 1 天（2026-12-01）"
        assert len(sent) == 4

        disable_channel("release_deadlines")
        clock[0] = "2026-12-01 10:00:00"
        await poller.tick()
        assert len(sent) == 4

    asyncio.run(scenario())


def test_enabling_a_robot_requires_a_token_and_a_secret(configured):
    conn = connect(settings.db_path)
    try:
        with pytest.raises(ValueError, match="ACCESS_TOKEN"):
            notification_channels.save_settings(
                conn,
                "scope_request",
                enabled=True,
                access_token="tok",
                secret="",
                at_user_ids=[],
                user="rm",
                role="RM",
            )
    finally:
        conn.close()


def test_jira_activation_delivery_and_durable_replay(configured, monkeypatch):
    _patch_clock(monkeypatch, lambda: "2026-10-27 12:00:00")
    from app.integrations import cicd_agent_client

    monkeypatch.setattr(
        cicd_agent_client,
        "_request_agent_payload",
        lambda *a, **k: (200, {"group_by": "owner_role", "groups": []}),
    )
    sent = []

    async def send(_channel, message):
        sent.append(message)

    monkeypatch.setattr(dingtalk, "send_text", send)

    async def scenario():
        poller = _new_poller()
        await poller.tick()
        conn = connect_jira_agent(settings.jira_agent_database_url)
        with conn:
            conn.execute(
                "INSERT INTO jira_agent_conversations (id, issue_key, agent_group, owner, "
                "created_by, workspace, created_at, updated_at) VALUES ('c', 'PHS-1', "
                "'HPC', 'u', 'u', '/w', '', '')"
            )
            for seq, (status, delivery, finished) in enumerate(
                [
                    ("completed", "collecting", "2026-10-27 12:01:00"),
                    ("failed", "", "2026-10-27 11:00:00"),
                    ("cancelled", "", "2026-10-27 12:01:00"),
                    ("failed", "", "2026-10-27 12:01:00"),
                ]
            ):
                conn.execute(
                    "INSERT INTO jira_agent_turns (id, conversation_id, seq, trigger, "
                    "created_by, created_at, status, delivery_status, finished_at, "
                    "result_json) VALUES (?, 'c', ?, 'handover', 'u', '', ?, ?, ?, ?)",
                    (
                        str(seq),
                        seq,
                        status,
                        delivery,
                        finished,
                        '{"conclusion":"analysis_done","action_required":"none"}',
                    ),
                )
        with conn:
            conn.execute(
                "INSERT INTO jira_agent_conversations (id, issue_key, agent_group, owner, "
                "created_by, workspace, created_at, updated_at, source_kind) VALUES "
                "('test', 'TEST-1', 'HPC', 'u', 'u', '/test', '', '', 'test')"
            )
            conn.execute(
                "INSERT INTO jira_agent_turns (id, conversation_id, seq, trigger, "
                "created_by, created_at, status, delivery_status, finished_at, "
                "result_json) VALUES ('test-turn', 'test', 1, 'handover', 'u', '', "
                "'completed', 'complete', '2026-10-27 12:01:00', '{\"conclusion\":"
                '"analysis_done","action_required":"none"}\')'
            )
        await poller.tick()
        assert sent == ["PHS-1（交单：Xiaoyue Zhao）jira agent失败：未返回失败原因，请查看对话详情"]
        with conn:
            conn.execute("UPDATE jira_agent_turns SET delivery_status='complete' WHERE id='0'")
        await _new_poller().tick()
        assert sent == [
            "PHS-1（交单：Xiaoyue Zhao）jira agent失败：未返回失败原因，请查看对话详情",
            "PHS-1（交单：Xiaoyue Zhao）jira agent 已完成分析",
        ]
        await _new_poller().tick()
        assert len(sent) == 2
        conn.close()

    asyncio.run(scenario())


def test_jenkins_only_runs_at_hour_boundaries(configured, monkeypatch):
    clock = ["2026-10-27 12:34:10"]
    _patch_clock(monkeypatch, lambda: clock[0])
    checks = []
    poller = service.NotificationPoller()

    async def check(_channel, _send):
        checks.append(clock[0])

    poller.register_job("jenkins_failures", check, error_key="jenkins", hourly_range=(10, 20))

    async def scenario():
        await poller.tick()
        clock[0] = "2026-10-27 12:59:59"
        await poller.tick()
        assert checks == []
        clock[0] = "2026-10-27 13:00:00"
        await poller.tick()
        await poller.tick()
        clock[0] = "2026-10-27 14:00:01"
        await poller.tick()
        assert checks == ["2026-10-27 13:00:00", "2026-10-27 14:00:01"]

    asyncio.run(scenario())


def test_diagnostics_require_rm(configured):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.modules.platform.public import require_login

    app = create_app()
    app.dependency_overrides[require_login] = lambda: {"username": "u", "role": "Owner"}
    client = TestClient(app)
    assert client.get("/api/platform/notifications/status").status_code == 403
    app.dependency_overrides[require_login] = lambda: {"username": "u", "role": "RM"}
    response = client.get("/api/platform/notifications/status")
    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert "test-token" not in response.text and "test-secret" not in response.text


def test_jenkins_daily_hours_include_both_boundaries(configured, monkeypatch):
    clock = ["2026-10-27 09:00:00"]
    _patch_clock(monkeypatch, lambda: clock[0])
    checks, jira_checks = [], []
    poller = service.NotificationPoller()

    async def check(_channel, _send):
        checks.append(clock[0])

    async def check_jira(_channel, _send):
        jira_checks.append(clock[0])

    poller.register_job("jenkins_failures", check, error_key="jenkins", hourly_range=(10, 20))
    poller.register_job("jira_agent_turn", check_jira, error_key="jira")

    async def scenario():
        for timestamp in [
            "2026-10-27 09:00:00",
            "2026-10-27 10:00:00",
            "2026-10-27 20:00:00",
            "2026-10-27 21:00:00",
            "2026-10-28 00:00:00",
            "2026-10-28 09:00:00",
            "2026-10-28 10:00:00",
        ]:
            clock[0] = timestamp
            await poller.tick()
        assert checks == ["2026-10-27 10:00:00", "2026-10-27 20:00:00", "2026-10-28 10:00:00"]
        assert len(jira_checks) == 7

    asyncio.run(scenario())


def test_shared_proxy_is_opt_in_and_hot_reloaded(configured, monkeypatch):
    real_client = httpx.AsyncClient
    options = []
    monkeypatch.setenv("HTTPS_PROXY", "http://unrelated-proxy.invalid:8888")

    def client(**kwargs):
        options.append(dict(kwargs))
        # Substitute only the network transport; inspect the explicit routing.
        kwargs.pop("proxy", None)
        return real_client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"errcode": 0})),
            **kwargs,
        )

    monkeypatch.setattr(dingtalk.httpx, "AsyncClient", client)
    original = configured.read_text()
    for value in (None, "http://proxy.sha-dc01.metax-tech.com:1080", ""):
        configured.write_text(
            original + (f"\n[proxy]\nURL = {value}\n" if value is not None else "")
        )
        asyncio.run(dingtalk.send_text(CHANNEL, "test"))
        assert options[-1]["proxy"] == (value or None)
        assert options[-1]["trust_env"] is False
    assert __import__("os").environ["HTTPS_PROXY"] == "http://unrelated-proxy.invalid:8888"


def test_invalid_proxy_is_reported_without_credentials(configured):
    from app.core import runtime_config
    from app.core.runtime_config import ConfigError

    configured.write_text(
        configured.read_text() + "\n[proxy]\nURL = http://user:private-password@host:bad-port\n"
    )
    with pytest.raises(ConfigError, match=r"\[proxy\] URL") as error:
        runtime_config.proxy_url()
    assert "private-password" not in str(error.value)


@pytest.mark.parametrize(
    "error,reason",
    [
        ("Your request was flagged for potential cybersecurity risk", "cybersecurity"),
        ("CYBERSECURITY_RISK", "cybersecurity"),
        ("The model is at capacity", "model capacity"),
        ("Model overloaded", "model capacity"),
        ("Codex app-server 连接已断开", "codex disconnected"),
        (
            "网站重启后未能重新接管本轮（无法连接 Codex app-server：connection refused）",
            "codex disconnected",
        ),
        ("Codex disconnected", "codex disconnected"),
        ("stream disconnected before completion", "codex disconnected"),
        ("无法连接 Codex app-server：HTTP 401", "认证或权限错误"),
        ("Codex RPC turn/start 超时", "执行超时"),
        ("429 Too Many Requests", "请求限流"),
        ("401 Unauthorized token=private-token", "认证或权限错误"),
        ("Unexpected failure secret=private-token", "原因未分类，请查看对话详情"),
        ("", "未返回失败原因，请查看对话详情"),
    ],
)
@pytest.mark.parametrize("status,label", [("failed", "失败"), ("interrupted", "已中断")])
def test_jira_failure_reason(error, reason, status, label):
    turn = {"issue_key": "PHS-1", "created_by": "m01021", "status": status, "error": error}
    assert (
        app_main.jira_notification_message(turn, "Xiaoyue Zhao")
        == f"PHS-1（交单：Xiaoyue Zhao）jira agent{label}：{reason}"
    )


def test_jira_notices_use_each_turn_submitter_and_fallback_account(configured, monkeypatch):
    _patch_clock(monkeypatch, lambda: "2026-10-27 12:00:00")
    # This test exercises the real two-database lookup and delivery receipts.
    sent = []

    async def send(_channel, message):
        sent.append(message)

    monkeypatch.setattr(dingtalk, "send_text", send)
    configured.write_text(configured.read_text().split("[cicd_agent]")[0])

    async def scenario():
        poller = _new_poller()
        await poller.tick()
        conn = connect_jira_agent(settings.jira_agent_database_url)
        with conn:
            conn.execute(
                "INSERT INTO jira_agent_conversations (id, issue_key, agent_group, owner, "
                "created_by, workspace, created_at, updated_at) VALUES ('c', 'PHS-1', "
                "'HPC', 'owner', 'u', '/w', '', '')"
            )
            for seq, author in enumerate(["u", "rm", "m01021", "blank", "null-name"]):
                conn.execute(
                    "INSERT INTO jira_agent_turns (id, conversation_id, seq, trigger, "
                    "created_by, created_at, status, finished_at, error) VALUES (?, 'c', ?,"
                    " 'followup', ?, '', 'failed', '2026-10-27 12:01:00', 'The model is at "
                    "capacity')",
                    (str(seq), seq, author),
                )
        await poller.tick()
        assert sent == [
            f"PHS-1（交单：{name}）jira agent失败：model capacity"
            for name in ["Xiaoyue Zhao", "Release Manager", "m01021", "blank", "null-name"]
        ]
        await _new_poller().tick()
        assert len(sent) == 5
        conn.close()

    asyncio.run(scenario())


@pytest.fixture
def replacer_monitor(configured, tmp_path, monkeypatch):
    disable_channel("jira_agent_turn")
    disable_channel("jenkins_failures")
    with closing(connect(settings.db_path)) as conn:
        notification_channels.save_settings(
            conn,
            service.REPLACER_NOTIFICATION_KIND,
            enabled=True,
            access_token="replacer-token",
            secret="replacer-secret",
            at_user_ids=["replacer-rm"],
            user="rm",
            role="RM",
        )

    bare = tmp_path / "gerrit" / "PDE" / "HPC" / "hpc_jenkinslib"
    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "--bare", "-b", "master", str(bare)], check=True, capture_output=True
    )

    work = tmp_path / "work"
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=work, check=True)
    subprocess.run(["git", "checkout", "-B", "master"], cwd=work, check=True, capture_output=True)
    (work / "replacer").mkdir()
    (work / "other").mkdir()
    (work / "replacer" / "rules.txt").write_text("v1\n", encoding="utf-8")
    (work / "other" / "file.txt").write_text("o1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "master"], cwd=work, check=True, capture_output=True)

    monkeypatch.setattr(settings, "gerrit_ssh_base_url", f"file://{tmp_path / 'gerrit'}")

    def commit_and_push(rel_path: str, content: str, message: str) -> None:
        target = work / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", rel_path], cwd=work, check=True)
        subprocess.run(["git", "commit", "-m", message], cwd=work, check=True, capture_output=True)
        subprocess.run(
            ["git", "push", "origin", "master"], cwd=work, check=True, capture_output=True
        )

    return work, commit_and_push


def test_replacer_monitor_baseline_non_replacer_change_and_three_day_window(
    replacer_monitor, monkeypatch
):
    _work, commit_and_push = replacer_monitor
    clock = ["2026-12-01 08:59:59"]
    _patch_clock(monkeypatch, lambda: clock[0])
    sent = []

    async def send(channel, message):
        assert channel["access_token"] == "replacer-token"
        assert channel["at_user_ids"] == ["replacer-rm"]
        sent.append(message)

    monkeypatch.setattr(dingtalk, "send_text", send)

    async def scenario():
        jira_db_file = Path(settings.jira_agent_database_url.removeprefix("sqlite:///"))
        poller = service.NotificationPoller()
        await poller.tick()
        assert not jira_db_file.exists()
        with closing(connect(settings.db_path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM notification_repo_watches").fetchone()[0] == 0

        clock[0] = "2026-12-01 09:00:00"
        await poller.tick()
        assert not jira_db_file.exists()
        with closing(connect(settings.db_path)) as conn:
            row = conn.execute(
                "SELECT path_commit, alert_start_date, last_notified_date "
                "FROM notification_repo_watches WHERE watch_key=?",
                (service.REPLACER_NOTIFICATION_KIND,),
            ).fetchone()
            assert row is not None and row["path_commit"]
            assert row["alert_start_date"] == "" and row["last_notified_date"] == ""

        clock[0] = "2026-12-01 10:00:00"
        await poller.tick()
        assert sent == []

        # Non-replacer commit must not trigger reminders.
        commit_and_push("other/file.txt", "o2\n", "touch other")
        clock[0] = "2026-12-02 09:00:00"
        await poller.tick()
        clock[0] = "2026-12-02 10:00:00"
        await poller.tick()
        assert sent == []

        # Replacer commit triggers 3 daily reminders at 10:00 (day 0, +1, +2).
        commit_and_push("replacer/rules.txt", "v2\n", "update replacer")
        clock[0] = "2026-12-03 09:00:00"
        await poller.tick()
        clock[0] = "2026-12-03 09:59:59"
        await poller.tick()
        assert sent == []

        for day in ("2026-12-03", "2026-12-04", "2026-12-05"):
            clock[0] = f"{day} 10:00:00"
            await poller.tick()
            assert len(sent) == 1
            assert sent[0] == service.REPLACER_REMINDER_MESSAGE
            with closing(connect(settings.db_path)) as conn:
                notified = conn.execute(
                    "SELECT last_notified_date FROM notification_repo_watches WHERE watch_key=?",
                    (service.REPLACER_NOTIFICATION_KIND,),
                ).fetchone()[0]
                assert notified == day
            clock[0] = f"{day} 10:05:00"
            await service.NotificationPoller().tick()
            assert len(sent) == 1
            sent.clear()

        clock[0] = "2026-12-06 10:00:00"
        await poller.tick()
        assert sent == []
        assert not jira_db_file.exists()

    asyncio.run(scenario())


def test_replacer_monitor_merge_commit_and_overlapping_window_reset(replacer_monitor, monkeypatch):
    work, commit_and_push = replacer_monitor
    clock = ["2026-12-01 09:00:00"]
    _patch_clock(monkeypatch, lambda: clock[0])
    sent = []

    async def send(_channel, message):
        sent.append((clock[0][:10], message))

    monkeypatch.setattr(dingtalk, "send_text", send)

    async def scenario():
        poller = service.NotificationPoller()
        await poller.tick()

        # Simulate merging a branch whose commit has an older timestamp than master HEAD.
        subprocess.run(["git", "checkout", "-b", "feat"], cwd=work, check=True, capture_output=True)
        (work / "replacer" / "rules.txt").write_text("v2-branch\n", encoding="utf-8")
        subprocess.run(["git", "add", "replacer/rules.txt"], cwd=work, check=True)
        old_env = {
            **os.environ,
            "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z",
        }
        subprocess.run(
            ["git", "commit", "-m", "old branch change"],
            cwd=work,
            env=old_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(["git", "checkout", "master"], cwd=work, check=True, capture_output=True)
        subprocess.run(
            ["git", "merge", "--no-ff", "feat", "-m", "merge feat"],
            cwd=work,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "push", "origin", "master"], cwd=work, check=True, capture_output=True
        )

        clock[0] = "2026-12-02 09:00:00"
        await poller.tick()
        clock[0] = "2026-12-02 10:00:00"
        await poller.tick()
        assert sent == [("2026-12-02", service.REPLACER_REMINDER_MESSAGE)]

        # Second change on Day 2 resets the 3-day window to 2026-12-03..2026-12-05 without
        # double-sending.
        commit_and_push("replacer/rules.txt", "v3\n", "second change")
        clock[0] = "2026-12-03 09:00:00"
        await poller.tick()
        clock[0] = "2026-12-03 10:00:00"
        await poller.tick()
        clock[0] = "2026-12-04 10:00:00"
        await poller.tick()
        clock[0] = "2026-12-05 10:00:00"
        await poller.tick()
        clock[0] = "2026-12-06 10:00:00"
        await poller.tick()

        assert [day for day, _msg in sent] == [
            "2026-12-02",
            "2026-12-03",
            "2026-12-04",
            "2026-12-05",
        ]

    asyncio.run(scenario())


def test_replacer_monitor_resilience_retry_and_disable(replacer_monitor, monkeypatch):
    _work, commit_and_push = replacer_monitor
    clock = ["2026-12-01 09:00:00"]
    _patch_clock(monkeypatch, lambda: clock[0])
    sent = []
    fail_dingtalk = [False]

    async def send(_channel, message):
        if fail_dingtalk[0]:
            raise dingtalk.DingTalkError("钉钉请求失败")
        sent.append((clock[0][:10], message))

    monkeypatch.setattr(dingtalk, "send_text", send)

    async def scenario():
        poller = service.NotificationPoller()
        await poller.tick()

        commit_and_push("replacer/rules.txt", "v2\n", "update replacer")
        clock[0] = "2026-12-02 09:00:00"
        await poller.tick()

        fail_dingtalk[0] = True
        clock[0] = "2026-12-02 10:00:00"
        await poller.tick()
        assert poller.status()["errors"] == {service.REPLACER_NOTIFICATION_KIND: "钉钉请求失败"}
        assert sent == []

        fail_dingtalk[0] = False
        clock[0] = "2026-12-02 10:01:00"
        await poller.tick()
        assert not poller.status()["errors"]
        assert sent == [("2026-12-02", service.REPLACER_REMINDER_MESSAGE)]

        # Gerrit failure on Day 2 must not block Day 2's 10:00 reminder.
        real_latest = service.gerrit.latest_path_commit

        def broken_gerrit(*_args, **_kwargs):
            raise RuntimeError("Gerrit 不可达")

        monkeypatch.setattr(service.gerrit, "latest_path_commit", broken_gerrit)
        clock[0] = "2026-12-03 10:00:00"
        await poller.tick()
        assert sent == [
            ("2026-12-02", service.REPLACER_REMINDER_MESSAGE),
            ("2026-12-03", service.REPLACER_REMINDER_MESSAGE),
        ]
        assert service.REPLACER_NOTIFICATION_KIND in poller.status()["errors"]

        monkeypatch.setattr(service.gerrit, "latest_path_commit", real_latest)
        clock[0] = "2026-12-03 10:01:00"
        await poller.tick()
        assert not poller.status()["errors"]
        assert len(sent) == 2

        disable_channel(service.REPLACER_NOTIFICATION_KIND)
        clock[0] = "2026-12-04 10:00:00"
        await poller.tick()
        assert len(sent) == 2

    asyncio.run(scenario())
