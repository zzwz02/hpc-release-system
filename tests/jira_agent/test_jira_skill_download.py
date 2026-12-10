"""Download deployed bytes through the real API and local execution transports."""

import io
import zipfile

import pytest

from tests.jira_agent.test_jira_agent import env as env
from tests.jira_agent.test_jira_executor_switch import configure
from tests.jira_agent.test_opencode_executor import native as native


@pytest.mark.parametrize("backend", ["codex", "opencode"])
def test_download_reads_selected_service_and_preserves_binary_and_permissions(
    env, native, monkeypatch, backend
):
    configure(env, native, monkeypatch)
    env.conf.write_text(
        env.conf.read_text().replace(
            f"WORKSPACE_ROOT = {native.root}\n", f"WORKSPACE_ROOT = {native.root}/workspaces\n"
        )
    )
    codex = env.tmp / "codex-pack"
    codex.mkdir()
    env.fake.pack_root = codex
    contents = {}
    for kind, root in [("codex", codex), ("opencode", native.root)]:
        files = {
            "AGENTS.md": f"# {kind} current, uncommitted identity\n".encode(),
            ".agents/skills/hpc-jira-agent/SKILL.md": b"# Current skill\n",
            ".agents/skills/hpc-jira-agent/run.sh": b"#!/bin/sh\nexit 0\n",
            ".agents/skills/hpc-jira-agent/figure.png": b"\x89PNG\x00\xff\xfe",
        }
        for path, data in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o750 if path.endswith(".sh") else 0o640)
        for path in (
            "auth.json",
            "opencode.json",
            "workspaces/issue.json",
            ".agents/skills/hpc-jira-agent/.git/config",
            ".agents/skills/hpc-jira-agent/__pycache__/example.pyc",
            ".agents/skills/hpc-jira-agent/.env",
            ".agents/skills/hpc-jira-agent/auth.json",
        ):
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("PRIVATE NOT EXPORTED")
        contents[kind] = files
    endpoint = f"/api/jira-agent/connections/HPC/skill.zip?executor_backend={backend}"
    env.as_user("alice")
    assert env.client.get(endpoint).status_code == 403
    env.as_user("carol")
    response = env.client.get(endpoint)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == contents[backend]
        assert (
            archive.getinfo(".agents/skills/hpc-jira-agent/run.sh").external_attr >> 16 & 0o777
            == 0o750
        )
        assert archive.getinfo("AGENTS.md").external_attr >> 16 & 0o777 == 0o640
    assert env.client.get(endpoint + "&connection_id=missing").status_code == 400
    assert env.client.get(endpoint.replace("/HPC/", "/missing/")).status_code == 404
    assert not native.sessions and not native.prompts and env.fake.turns == 0
    for kind, root in [("codex", codex), ("opencode", native.root)]:
        assert all((root / path).read_bytes() == data for path, data in contents[kind].items())
    # Never substitute a previous snapshot or silently omit an unsupported link.
    root = native.root if backend == "opencode" else codex
    (root / ".agents/skills/hpc-jira-agent/secret.md").symlink_to(root / "auth.json")
    failed = env.client.get(endpoint)
    assert failed.status_code == 400 and "采集失败" in failed.json()["error"]
