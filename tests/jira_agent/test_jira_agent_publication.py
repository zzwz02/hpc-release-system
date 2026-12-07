"""Reviewed publication through real HTTP and the fake Codex WebSocket server."""

import io
from zipfile import ZipFile

from app.core.config import settings
from app.core.db.registries import open_jira_agent_db
from app.core.db.sqlite import transaction
from app.integrations import jira
from app.modules.jira_agent.conversations.repo import machine_repo, turn_repo
from tests.jira_agent.test_jira_agent import (
    _detail,
    _done,
    _handover,
    _latest,
    _wait,
)
from tests.jira_agent.test_jira_agent import (
    env as env,
)


def _draft_body(env, turn):
    return env.client.get(f"/api/jira-agent/turns/{turn['id']}/comment").json()["body"]


def _send_comment(env, turn, body=None, file_ids=None):
    url = f"/api/jira-agent/turns/{turn['id']}/comment"
    current = env.client.get(url).json()
    response = env.client.post(
        url + "/send",
        json={
            "body": body or current["body"],
            "file_ids": file_ids or [],
            "revision": current["revision"],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["turn"]


def completed(env, **kwargs):
    cid = _handover(env, **kwargs)["conversation"]["id"]
    detail = _wait(env, cid, _done)
    return detail, _latest(detail)


def test_edited_comment_and_only_selected_artifacts_are_sent_once(env, monkeypatch):
    detail, turn = completed(env)
    artifact = next(f for f in detail["files"] if f["source"] == "artifact")
    calls = []
    monkeypatch.setattr(
        jira,
        "upload_agent_attachment",
        lambda key, name, data: calls.append((key, name, data)) or "att-1",
    )
    _draft_body(env, turn)
    sent = _send_comment(env, turn, "人工修改后的结论。", [artifact["id"]])
    assert sent["comment_status"] == "posted"
    assert env.jira.comments[0][1].startswith("人工修改后的结论。")
    assert len(calls) == 1 and calls[0][1] == f"fix-{turn['id']}-{artifact['id']}.patch"
    assert f"附件：[fix.patch|^fix-{turn['id']}-{artifact['id']}.patch]" in env.jira.comments[0][1]
    url = f"/api/jira-agent/turns/{turn['id']}/comment"
    state = env.client.get(url).json()
    assert state["frozen"] and state["uploads"][0]["state"] == "posted"
    for _ in range(2):
        result = env.client.post(
            url + "/send",
            json={
                "body": state["body"],
                "file_ids": [artifact["id"]],
                "revision": state["revision"],
            },
        )
        assert result.status_code == 409
    assert len(calls) == len(env.jira.comments) == 1
    assert (
        env.client.post(
            url + "/send", json={"body": "different", "file_ids": [], "revision": 1}
        ).status_code
        == 409
    )
    env.as_user("carol")
    assert (
        env.client.delete(f"/api/jira-agent/conversations/{turn['conversation_id']}").status_code
        == 200
    )
    with open_jira_agent_db() as conn:
        for table in (
            "jira_agent_comment_drafts",
            "jira_agent_comment_revisions",
            "jira_agent_comment_uploads",
        ):
            assert (
                conn.execute(
                    f"SELECT count(*) FROM {table} WHERE turn_id=?", (turn["id"],)
                ).fetchone()[0]
                == 0
            )


def test_mentioned_artifacts_link_to_uploads_and_code_is_spaced(env, monkeypatch):
    detail, turn = completed(env)
    artifact = next(f for f in detail["files"] if f["source"] == "artifact")
    monkeypatch.setattr(jira, "upload_agent_attachment", lambda *args: "att-1")
    reviewed = "设置{{MCCL_MAX_NCHANNELS=16}}后，{{fix.patch}}修复尾部；{{missing.md}}未上传。"
    sent = _send_comment(env, turn, reviewed, [artifact["id"]])
    assert sent["comment_status"] == "posted"
    posted = env.jira.comments[0][1]
    assert posted.startswith(
        f"设置 {{{{MCCL_MAX_NCHANNELS=16}}}} 后，[fix.patch|^fix-{turn['id']}-"
        f"{artifact['id']}.patch] 修复尾部；"
        "{{missing.md}} 未上传。"
    )
    assert "附件：" not in posted
    history = env.client.get(f"/api/jira-agent/turns/{turn['id']}/comment/history").json()["items"]
    assert history[0]["source"] == "sent" and history[0]["body"] == reviewed


def test_forgotten_artifacts_can_be_uploaded_after_publication_only(env, monkeypatch):
    detail, turn = completed(env)
    artifact = next(f for f in detail["files"] if f["source"] == "artifact")
    url = f"/api/jira-agent/turns/{turn['id']}/comment"
    uploads = []
    monkeypatch.setattr(
        jira, "upload_agent_attachment", lambda key, name, data: uploads.append(name) or "att-1"
    )
    env.client.get(url)
    assert (
        env.client.post(url + "/attachments", json={"file_ids": [artifact["id"]]}).status_code
        == 409
    )
    assert not uploads
    _send_comment(env, turn, "已发送的评论")
    posted = env.jira.comments[0][1]

    def fail(key, name, data):
        uploads.append(name)
        raise TimeoutError("lost response")

    monkeypatch.setattr(jira, "upload_agent_attachment", fail)
    monkeypatch.setattr(jira, "find_agent_attachment", lambda *args: "")
    result = env.client.post(url + "/attachments", json={"file_ids": [artifact["id"]]}).json()
    assert (
        "lost response" in result["upload_error"] and result["uploads"][0]["state"] == "uncertain"
    )
    assert result["turn"]["comment_status"] == "posted"
    monkeypatch.setattr(jira, "find_agent_attachment", lambda *args: "att-found")
    result = env.client.post(url + "/attachments", json={"file_ids": []}).json()
    assert result["upload_error"] == "" and result["uploads"][0]["state"] == "posted"
    assert result["selected_file_ids"] == [artifact["id"]]
    assert uploads == [f"fix-{turn['id']}-{artifact['id']}.patch"]
    assert (
        env.client.post(url + "/attachments", json={"file_ids": [artifact["id"]]}).status_code
        == 400
    )
    assert env.jira.comments == [env.jira.comments[0]] and env.jira.comments[0][1] == posted
    env.jira.assignee = "bob"
    assert env.client.post(url + "/attachments", json={"file_ids": []}).status_code == 403


def test_upload_lost_response_reconciles_before_comment(env, monkeypatch):
    detail, turn = completed(env)
    artifact = next(f for f in detail["files"] if f["source"] == "artifact")
    uploads = []

    def lost(key, name, data):
        uploads.append(name)
        raise TimeoutError("lost response")

    monkeypatch.setattr(jira, "upload_agent_attachment", lost)
    monkeypatch.setattr(jira, "find_agent_attachment", lambda *args: "")
    sent = _send_comment(env, turn, file_ids=[artifact["id"]])
    assert sent["comment_status"] == "failed" and not env.jira.comments
    retry = f"/api/jira-agent/turns/{turn['id']}/comment/retry"
    assert env.client.post(retry).json()["turn"]["comment_status"] == "failed"
    assert len(uploads) == 1 and not env.jira.comments
    env.stop_site()
    env.start_site()
    assert not env.jira.comments
    monkeypatch.setattr(jira, "find_agent_attachment", lambda *args: "att-found")
    assert env.client.post(retry).json()["turn"]["comment_status"] == "posted"
    assert len(uploads) == len(env.jira.comments) == 1


def test_permissions_current_assignee_and_foreign_files(env):
    detail, turn = completed(env)
    _draft_body(env, turn)
    url = f"/api/jira-agent/turns/{turn['id']}/comment"
    foreign = next(f for f in detail["files"] if f["source"] == "jira")
    assert (
        env.client.post(
            url + "/send", json={"body": "text", "file_ids": [foreign["id"]], "revision": 1}
        ).status_code
        == 400
    )
    env.jira.assignee = "bob"
    assert env.client.post(url + "/generate").status_code == 405
    assert (
        env.client.post(
            url + "/send", json={"body": "text", "file_ids": [], "revision": 1}
        ).status_code
        == 403
    )
    env.as_user("carol")
    assert (
        env.client.post(
            url + "/send", json={"body": "RM reviewed", "file_ids": [], "revision": 0}
        ).status_code
        == 200
    )
    assert len(env.jira.comments) == 1


def test_historical_posted_turn_cannot_generate_or_send_again(env):
    _, turn = completed(env)
    with open_jira_agent_db() as conn, transaction(conn):
        turn_repo.update_turn(
            conn,
            turn["id"],
            comment_status="posted",
            comment_id="old-1",
            comment_body="历史已发布正文",
            post_comment=0,
        )
    url = f"/api/jira-agent/turns/{turn['id']}/comment"
    current = env.client.get(url).json()
    assert current["frozen"] and current["body"] == "历史已发布正文"
    assert env.client.post(url + "/generate").status_code == 405
    response = env.client.post(url + "/send", json={"body": "new", "file_ids": [], "revision": 1})
    assert response.status_code == 409 and "不能再次发送" in response.text
    assert not env.jira.comments and env.fake.turns == 1


def test_only_send_saves_history_and_attribution_survives_reload(env):
    _, turn = completed(env)
    url = f"/api/jira-agent/turns/{turn['id']}/comment"
    first = env.client.get(url).json()
    assert env.client.get(url + "/history").json()["items"] == []
    assert (
        env.client.post(
            url + "/draft", json={"body": "未发送修改", "file_ids": [], "revision": 0}
        ).status_code
        == 405
    )
    assert env.client.get(url).json()["body"] == first["body"]
    assert env.client.get(url + "/history").json()["items"] == []
    assert (
        env.client.post(
            url + "/send", json={"body": "过期请求", "file_ids": [], "revision": 99}
        ).status_code
        == 409
    )
    assert env.client.get(url + "/history").json()["items"] == []
    sent = _send_comment(env, turn, "审核后的评论")
    assert sent["comment_edited_by"] == "alice"
    history = env.client.get(url + "/history").json()["items"]
    assert [(r["revision"], r["source"]) for r in history] == [(1, "sent"), (0, "generated")]
    assert history[0]["body"] == "审核后的评论" and history[0]["editor"] == "alice"
    env.stop_site()
    env.start_site()
    assert _latest(_detail(env, turn["conversation_id"]))["comment_edited_by"] == "alice"
    env.as_user("bob")
    assert env.client.get(url + "/history").status_code == 404


def test_unchanged_comment_with_attachment_does_not_claim_text_edit(env, monkeypatch):
    detail, turn = completed(env)
    artifact = next(f for f in detail["files"] if f["source"] == "artifact")
    monkeypatch.setattr(jira, "upload_agent_attachment", lambda *args: "att-1")
    assert _send_comment(env, turn, file_ids=[artifact["id"]])["comment_edited_by"] == ""


def test_artifact_preview_zip_and_access_control(env):
    detail, turn = completed(env)
    cid = turn["conversation_id"]
    samples = {
        "report.md": b"# Result\nPASS",
        "kernel.cu": b"__global__ void kernel() {}",
        "test.cpp": b"int main() {}",
        "log.txt": b"PASS\n",
        "data.bin": b"\x00\x01\xff",
    }
    records = []
    with open_jira_agent_db() as conn, transaction(conn):
        for name, data in samples.items():
            path = settings.jira_agent_data_dir / cid / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            records.append(
                machine_repo.add_file(
                    conn,
                    conversation_id=cid,
                    turn_id=turn["id"],
                    direction="output",
                    source="artifact",
                    name=name,
                    local_path=str(path),
                    remote_path="artifacts/" + name,
                    size=len(data),
                )
            )
    for file, kind in zip(records, ["markdown", "code", "code", "text", "binary"], strict=False):
        url = f"/api/jira-agent/conversations/{cid}/files/{file['id']}/preview"
        response = env.client.get(url)
        assert response.status_code == 200 and response.json()["kind"] == kind
    zip_url = f"/api/jira-agent/turns/{turn['id']}/artifacts.zip"
    response = env.client.get(zip_url)
    assert response.status_code == 200
    with ZipFile(io.BytesIO(response.content)) as archive:
        for name, data in samples.items():
            assert archive.read("artifacts/" + name) == data
    env.as_user("bob")
    assert env.client.get(zip_url).status_code == 404
    assert env.client.get(url).status_code == 404


def test_old_round_and_input_attachments_cannot_be_selected(env, monkeypatch):
    detail, turn = completed(env, post_comment=True)
    assert not env.jira.comments and turn["post_comment"] is False
    old_file = next(f for f in detail["files"] if f["source"] == "artifact")
    response = env.client.post(
        f"/api/jira-agent/conversations/{turn['conversation_id']}/messages",
        json={"text": "继续分析", "post_comment": True},
    )
    assert response.status_code == 200
    latest = _latest(_wait(env, turn["conversation_id"], _done))
    assert latest["id"] != turn["id"] and not env.jira.comments
    uploads = []
    monkeypatch.setattr(
        jira, "upload_agent_attachment", lambda *args: uploads.append(args) or "unexpected"
    )
    url = f"/api/jira-agent/turns/{latest['id']}/comment"
    for endpoint in ("/send",):
        response = env.client.post(
            url + endpoint, json={"body": "本轮评论", "file_ids": [old_file["id"]], "revision": 0}
        )
        assert response.status_code == 400
    assert not uploads and not env.jira.comments
    assert (
        env.client.post(url + "/send", json={"body": "", "file_ids": [], "revision": 0}).status_code
        == 400
    )
    assert env.client.get(url + "/history").json()["items"] == []
