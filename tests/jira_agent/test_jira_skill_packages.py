"""Upload and deploy real ZIP bytes through local execution services."""

import base64
import io
import json
import stat
import zipfile

import pytest

from app.core.config import settings
from app.modules.jira_agent.skills import sources_service as jira_skill_sources
from app.modules.jira_agent.skills.knowledge import pack as packs
from app.modules.jira_agent.skills.knowledge.repository import PREFIX
from tests.jira_agent.test_jira_agent import env as env
from tests.jira_agent.test_jira_executor_switch import configure
from tests.jira_agent.test_opencode_executor import native as native


def bundle(title="Current", binary=True):
    files = {
        "AGENTS.md": b"# Identity\n",
        PREFIX + "SKILL.md": (
            f"---\nname: hpc-jira-agent\ndescription: HPC diagnostics\n---\n# {title}\n".encode()
        ),
        PREFIX + "run.sh": b"#!/bin/sh\nexit 0\n",
    }
    if binary:
        files[PREFIX + "image.png"] = b"\x89PNG\xff\x00"
    return packs.from_bytes(files, {p: 0o750 if p.endswith(".sh") else 0o644 for p in files})


def deployed(env, native, monkeypatch, backend):
    configure(env, native, monkeypatch)
    env.conf.write_text(
        env.conf.read_text().replace(
            f"WORKSPACE_ROOT = {native.root}\n", f"WORKSPACE_ROOT = {native.root}/workspaces\n"
        )
    )
    root = native.root if backend == "opencode" else env.tmp / "actual-codex"
    root.mkdir(exist_ok=True)
    if backend == "opencode":

        @native.app.post("/instance/dispose")
        async def dispose(directory: str):
            return True

        @native.app.get("/skill")
        async def skills(directory: str):
            from pathlib import Path

            paths = (Path(directory) / ".agents/skills").glob("*/SKILL.md")
            return [
                {"name": path.parent.name, "location": str(path)}
                for path in paths
                if path.parent.name != getattr(native, "omit_skill", "")
                and not (
                    getattr(native, "reject_updated_skill", False)
                    and "# Updated" in path.read_text()
                )
            ]

    if backend == "codex":
        env.fake.pack_root = root
        env.conf.write_text(
            env.conf.read_text().replace(
                "WORKSPACE_ROOT = /b/workspaces", f"WORKSPACE_ROOT = {root}/workspaces"
            )
        )
    pack = bundle()
    pack["files"][PREFIX + "obsolete.md"] = "Old rule\n"
    pack["modes"][PREFIX + "obsolete.md"] = 0o644
    for p, data in packs.content(pack).items():
        path = root / p
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(pack["modes"][p])
    for p in ["auth.json", "opencode.json", "workspaces/issue.json"]:
        path = root / p
        path.parent.mkdir(exist_ok=True)
        path.write_text("UNCHANGED")
    env.as_user("carol")
    return root


def upload(env, pack):
    response = env.client.post(
        "/api/jira-agent/skills/uploads",
        json={
            "agent_group": "HPC",
            "filename": "skill.zip",
            "content_base64": base64.b64encode(packs.download(pack)).decode(),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.mark.parametrize("backend", ["codex", "opencode"])
def test_update_reads_exact_target_checks_idle_and_preview_then_restores(
    env, native, monkeypatch, backend
):
    root = deployed(env, native, monkeypatch, backend)
    before = {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in [
            root / "AGENTS.md",
            root / "auth.json",
            root / "opencode.json",
            root / "workspaces/issue.json",
            *list((root / ".agents/skills").rglob("*")),
        ]
        if p.is_file()
    }
    target = {"agent_group": "HPC", "executor_backend": backend, "connection_id": ""}
    request = {**target, "upload_id": upload(env, bundle("Updated"))}
    response = env.client.post("/api/jira-agent/skills/preview", json=request)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert any(c["status"] == "deleted" for c in preview["changes"])
    assert {p for p, v in before.items() if (root / p).read_bytes() != v} == set()
    # Reject a changed destination after preview, without replacing anything.
    (root / "AGENTS.md").write_text("# Concurrent modification\n")
    stale = env.client.post("/api/jira-agent/skills/apply", json={**request, **preview})
    assert stale.status_code == 409, stale.text
    assert (root / "AGENTS.md").read_text() == "# Concurrent modification\n"
    preview = env.client.post("/api/jira-agent/skills/preview", json=request).json()
    response = env.client.post("/api/jira-agent/skills/apply", json={**request, **preview})
    assert response.status_code == 200, response.text
    assert (root / PREFIX / "SKILL.md").read_text().endswith("# Updated\n")
    assert not (root / PREFIX / "obsolete.md").exists()
    assert (root / PREFIX / "image.png").read_bytes() == b"\x89PNG\xff\x00"
    assert (root / PREFIX / "run.sh").stat().st_mode & 0o777 == 0o750
    for p in ("auth.json", "opencode.json", "workspaces/issue.json"):
        assert (root / p).read_text() == "UNCHANGED"
    backup = env.client.get("/api/jira-agent/skills/updates/" + response.json()["id"] + "/backup")
    assert backup.status_code == 200
    restored = packs.read_zip(backup.content)
    assert restored["files"]["AGENTS.md"] == "# Concurrent modification\n"
    # Backup restoration follows the same preview/confirmation path.
    restore = {**target, "upload_id": upload(env, restored)}
    preview = env.client.post("/api/jira-agent/skills/preview", json=restore).json()
    response = env.client.post("/api/jira-agent/skills/apply", json={**restore, **preview})
    assert response.status_code == 200, response.text
    assert (root / PREFIX / "obsolete.md").read_text() == "Old rule\n"
    assert not native.prompts and env.fake.turns == 0
    env.as_user("alice")
    assert env.client.post("/api/jira-agent/skills/preview", json=request).status_code == 403


def test_learning_requires_new_upload_and_freezes_actual_snapshot(env, native, monkeypatch):
    root = deployed(env, native, monkeypatch, "opencode")
    with env.conf.open("a") as stream:
        stream.write(
            "\n[jira_learning:HPC]\nCODEX_WS_URL=ws://unused:4520\nCODEX_WS_TOKEN=test\nWORKSPACE_ROOT=/learning/workspaces\nTURN_TIMEOUT_SECONDS=120\n"
        )
    monkeypatch.setattr(settings, "jira_learning_runner_enabled", True)
    uid = upload(env, bundle("Local draft"))
    comparison = env.client.post(
        "/api/jira-agent/skills/uploads/" + uid + "/compare", json={"executor_backend": "opencode"}
    ).json()
    assert comparison["changes"] and not comparison["matched"]
    body = {
        "issue_keys": ["MC3-1"],
        "upload_id": uid,
        "comparison_id": comparison["comparison_id"],
        "request_id": "same",
    }
    assert (
        env.client.post("/api/jira-agent/learning/jobs", json={"issue_keys": ["MC3-1"]}).status_code
        == 409
    )
    assert env.client.post("/api/jira-agent/learning/jobs", json=body).status_code == 409
    body["baseline_choice"] = "uploaded"
    result = env.client.post("/api/jira-agent/learning/jobs", json=body)
    assert result.status_code == 200, result.text
    job = result.json()["job"]
    assert job["baseline_kind"] == "upload"
    assert env.client.post("/api/jira-agent/learning/jobs", json=body).json()["reused"]
    assert (
        env.client.post(
            "/api/jira-agent/learning/jobs", json={**body, "request_id": "another"}
        ).status_code
        == 409
    )
    from app.modules.jira_agent.skills import packages_service as jira_skill_packages

    saved = jira_skill_sources.for_job(job["id"])
    (root / PREFIX / "SKILL.md").write_text("Changed after learning start")
    knowledge = jira_skill_packages.learning(saved)
    assert "# Current" in knowledge["analysis"]["files"][PREFIX + "SKILL.md"]
    assert "# Local draft" in knowledge["repository"]["files"][PREFIX + "SKILL.md"]
    assert knowledge["repository"]["commit"].startswith("upload:")
    data = env.client.get("/api/jira-agent/skills/jobs/" + job["id"] + "/download")
    assert packs.read_zip(data.content)["binary"] == bundle()["binary"]


@pytest.mark.parametrize(
    "name",
    [
        "../escape",
        "/absolute",
        ".agents/skills/../auth.json",
        ".agents/skills/a\\b",
        "auth.json",
        ".agents/skills/auth.json",
    ],
)
def test_zip_rejects_unsafe_paths_and_private_files(name):
    data = io.BytesIO(packs.download(bundle()))
    with zipfile.ZipFile(data, "a") as archive:
        archive.writestr(name, "invalid")
    with pytest.raises(ValueError):
        packs.read_zip(data.getvalue())


def test_zip_rejects_links_and_preserves_binary_modes_and_wrapper():
    original = bundle()
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for p, v in packs.content(original).items():
            info = zipfile.ZipInfo("hpc/" + p)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | original["modes"][p]) << 16
            archive.writestr(info, v)
    assert packs.read_zip(data.getvalue()) == original
    with zipfile.ZipFile(data, "a") as archive:
        info = zipfile.ZipInfo("hpc/" + PREFIX + "link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "/secret")
    with pytest.raises(ValueError, match="软链接"):
        packs.read_zip(data.getvalue())


def test_busy_service_rejects_update_and_failed_load_rolls_back(env, native, monkeypatch):
    root = deployed(env, native, monkeypatch, "opencode")
    original = (root / PREFIX / "SKILL.md").read_bytes()
    request = {
        "agent_group": "HPC",
        "executor_backend": "opencode",
        "upload_id": upload(env, bundle("Updated")),
    }
    preview = env.client.post("/api/jira-agent/skills/preview", json=request).json()
    native.busy["other-site-session"] = {"type": "busy"}
    blocked = env.client.post("/api/jira-agent/skills/apply", json={**request, **preview})
    assert blocked.status_code == 400 and "运行" in blocked.json()["error"]
    assert (root / PREFIX / "SKILL.md").read_bytes() == original
    native.busy.clear()
    native.reject_updated_skill = True
    failed = env.client.post("/api/jira-agent/skills/apply", json={**request, **preview})
    assert failed.status_code == 400, failed.text
    assert (root / PREFIX / "SKILL.md").read_bytes() == original
    assert not (root / ".skill-version.json").exists()
    rows = env.client.post("/api/jira-agent/skills/history", json=request).json()["updates"]
    assert rows[0]["status"] == "failed"
    # The failure does not wedge future dispatch/update operations.
    native.reject_updated_skill = False
    assert (
        env.client.post("/api/jira-agent/skills/apply", json={**request, **preview}).status_code
        == 200
    )
    metadata = json.loads((root / ".skill-version.json").read_text())
    assert metadata["commit"] == "" and metadata["sha256"] == preview["after_id"]


def test_zip_rejects_file_as_parent():
    data = io.BytesIO(packs.download(bundle()))
    with zipfile.ZipFile(data, "a") as archive:
        archive.writestr(PREFIX + "collision", "file")
        archive.writestr(PREFIX + "collision/rule.md", "rule")
    with pytest.raises(ValueError, match="重名"):
        packs.read_zip(data.getvalue())


def test_uncertain_update_is_reconciled_without_reapplying(env, native, monkeypatch):
    import asyncio

    from app.core.db.registries import open_jira_agent_db
    from app.core.db.sqlite import new_id, transaction
    from app.integrations import jira_executor
    from app.modules.jira_agent.skills import packages_service as packages
    from app.modules.jira_agent.skills import updates_service as updates
    from app.modules.jira_agent.skills.knowledge import update as knowledge_update

    root = deployed(env, native, monkeypatch, "opencode")
    user = {"username": "carol", "role": "RM"}
    request = {
        "agent_group": "HPC",
        "executor_backend": "opencode",
        "upload_id": upload(env, bundle("Updated")),
    }
    preview = env.client.post("/api/jira-agent/skills/preview", json=request).json()
    config = packages.profile(user, "HPC", "opencode")
    uid = new_id("jsd")

    # Model a response lost after the real remote replacement has succeeded.
    async def remote():
        async with jira_executor.create_client(config) as client:
            await knowledge_update.stage(
                client,
                str(root),
                uid,
                packs.load(preview["before_id"]),
                packs.load(preview["after_id"]),
            )
            await knowledge_update.run_operation(client, str(root), uid, "apply")

    asyncio.run(remote())
    with open_jira_agent_db() as conn, transaction(conn):
        conn.execute(
            "INSERT INTO jira_skill_updates (id,target,agent_group,backend,connection_id,"
            "before_id,after_id,status,created_by,created_at,error) VALUES (?,?,?,?,?,?,?,"
            "?,?,?,?)",
            (
                uid,
                updates.identity(config.endpoint),
                "HPC",
                "opencode",
                "",
                preview["before_id"],
                preview["after_id"],
                "uncertain",
                "carol",
                "now",
                "lost response",
            ),
        )
    assert (root / ".skill-updates/active").read_text() == uid
    assert (
        env.client.post("/api/jira-agent/skills/apply", json={**request, **preview}).status_code
        == 409
    )
    result = env.client.post("/api/jira-agent/skills/updates/" + uid + "/reconcile", json=request)
    assert result.status_code == 200, result.text
    assert result.json()["updates"][0]["status"] == "succeeded"
    assert not (root / ".skill-updates/active").exists()
    assert (root / PREFIX / "SKILL.md").read_text().endswith("# Updated\n")
    assert len(list((root / ".skill-updates").glob("jsd_*"))) == 1


@pytest.mark.parametrize("backend", ["codex", "opencode"])
@pytest.mark.parametrize("loaded", [True, False])
def test_all_standalone_skills_must_load_but_nested_modules_need_not(
    env, native, monkeypatch, backend, loaded
):
    root = deployed(env, native, monkeypatch, backend)
    original = (root / PREFIX / "SKILL.md").read_bytes()
    pack = bundle("Updated")
    pack["files"].update(
        {
            ".agents/skills/extra/SKILL.md": (
                "---\nname: extra\ndescription: Extra workflow\n---\n# Extra\n"
            ),
            ".agents/skills/extra/scripts/run.sh": "#!/bin/sh\nexit 0\n",
            PREFIX + "modules/nested/SKILL.md": "# Read this module by path\n",
        }
    )
    pack["modes"][".agents/skills/extra/scripts/run.sh"] = 0o750
    (native if backend == "opencode" else env.fake).omit_skill = "" if loaded else "extra"
    request = {"agent_group": "HPC", "executor_backend": backend, "upload_id": upload(env, pack)}
    preview = env.client.post("/api/jira-agent/skills/preview", json=request).json()
    result = env.client.post("/api/jira-agent/skills/apply", json={**request, **preview})
    if loaded:
        assert result.status_code == 200, result.text
        assert (root / ".agents/skills/extra/scripts/run.sh").stat().st_mode & 0o777 == 0o750
        assert (root / PREFIX / "modules/nested/SKILL.md").read_text() == pack["files"][
            PREFIX + "modules/nested/SKILL.md"
        ]
    else:
        assert result.status_code == 400, result.text
        assert ".agents/skills/extra/SKILL.md" in result.json()["error"]
        assert (root / PREFIX / "SKILL.md").read_bytes() == original
        assert not (root / ".agents/skills/extra").exists()
        rows = env.client.post("/api/jira-agent/skills/history", json=request).json()["updates"]
        assert rows[0]["status"] == "failed"
    assert not native.prompts and env.fake.turns == 0


@pytest.mark.parametrize("change", ["unrelated", "target", "dependency", "mode"])
def test_candidate_update_tracks_proposal_files_and_dependencies(env, native, monkeypatch, change):
    from app.core.db.registries import open_jira_agent_db
    from app.modules.jira_agent.learning import (
        repo as jira_learning_repo,
    )
    from app.modules.jira_agent.learning import (
        runner as _learning_runner,
    )
    from app.modules.jira_agent.learning import (
        service as jira_learning_service,
    )
    from app.modules.jira_agent.skills import candidates_service as jira_skill_candidates
    from app.modules.jira_agent.skills import updates_service as jira_skill_updates
    from tests.jira_agent.test_jira_learning_workflow import stage

    deployed(env, native, monkeypatch, "opencode")
    with env.conf.open("a") as stream:
        stream.write(
            "\n[jira_learning:HPC]\nCODEX_WS_URL=ws://unused:4520\nCODEX_WS_TOKEN=test\nWORKSPACE_ROOT=/learning/workspaces\nTURN_TIMEOUT_SECONDS=120\n"
        )
    user = {"username": "carol", "role": "RM"}
    pack = bundle()
    key = packs.save(pack)
    source = {
        "kind": "upload",
        "pack_id": key,
        "commit": "upload:" + key,
        "scope": PREFIX.rstrip("/"),
        "directory": "",
        "name": "Skill ZIP",
    }
    with open_jira_agent_db() as conn:
        job, proposal = stage(
            conn, snapshot=packs.snapshot(source), dependencies=[PREFIX + "run.sh"]
        )

    def check(current):
        saved = jira_learning_service.get_job(job["id"])["proposals"][0]
        assert saved["service_updates"][0]["current"] is current
        assert jira_learning_service.list_jobs()[0]["update_count"] == int(not current)
        with open_jira_agent_db() as conn:
            updates = jira_skill_updates.proposal_updates(conn, group="HPC")
            ids = [pid for pid, rows in updates.items() if any(r["current"] for r in rows)]
            assert jira_learning_repo.issue_overview(conn, "HPC", updated=ids)[0][
                "update_count"
            ] == int(not current)

    jira_learning_service.review(
        user, proposal["id"], "approved", "", runner=_learning_runner.JiraLearningRunner()
    )
    candidate = jira_skill_candidates.create(user, job["id"], [proposal["id"]])
    jira_skill_candidates.approve(user, candidate["id"])
    request = {
        "agent_group": "HPC",
        "executor_backend": "opencode",
        "candidate_id": candidate["id"],
    }
    preview = env.client.post("/api/jira-agent/skills/preview", json=request).json()
    result = env.client.post("/api/jira-agent/skills/apply", json={**request, **preview})
    assert result.status_code == 200, result.text
    saved = jira_learning_service.get_job(job["id"])["proposals"][0]
    assert saved["status"] == "approved"  # Deployment never changes the review decision.
    update = saved["service_updates"][0]
    assert update["id"] == result.json()["id"] and update["current"] and update["target_name"]
    check(True)
    # A later full-package update must only invalidate affected proposals.
    later = jira_skill_candidates.get(candidate["id"], include_pack=True)["pack"]
    if change == "unrelated":
        later["files"][PREFIX + "unrelated.md"] = "An independent note\n"
    elif change == "target":
        later["files"][PREFIX + "SKILL.md"] += "Changed rule\n"
    elif change == "dependency":
        later["files"][PREFIX + "run.sh"] += "# Changed dependency\n"
    else:
        later["modes"][PREFIX + "run.sh"] = 0o644
    request = {
        "agent_group": "HPC",
        "executor_backend": "opencode",
        "upload_id": upload(env, later),
    }
    preview = env.client.post("/api/jira-agent/skills/preview", json=request).json()
    assert (
        env.client.post("/api/jira-agent/skills/apply", json={**request, **preview}).status_code
        == 200
    )
    check(change == "unrelated")
    backup = env.client.get("/api/jira-agent/skills/updates/" + update["id"] + "/backup")
    restore = {
        "agent_group": "HPC",
        "executor_backend": "opencode",
        "upload_id": upload(env, packs.read_zip(backup.content)),
    }
    preview = env.client.post("/api/jira-agent/skills/preview", json=restore).json()
    assert (
        env.client.post("/api/jira-agent/skills/apply", json={**restore, **preview}).status_code
        == 200
    )
    check(False)


def test_repository_configuration_routes_are_removed(env):
    env.as_user("carol")
    path = "/api/jira-agent/learning/repositories/HPC"
    assert env.client.get(path).status_code == 404
    assert env.client.put(path, json={}).status_code == 405
