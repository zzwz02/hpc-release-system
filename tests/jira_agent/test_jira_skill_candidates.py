"""Candidate packages use real Git objects and isolated files, never deployed files."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.api.errors import ApiError
from app.core.db.sqlite import transaction
from app.modules.jira_agent.conversations.repo import (
    conversation_repo as _conv_repo,
)
from app.modules.jira_agent.conversations.repo import (
    turn_repo as _turn_repo,
)
from app.modules.jira_agent.learning import domain as jira_learning
from app.modules.jira_agent.learning import repo as learning
from app.modules.jira_agent.learning import (
    runner as _learning_runner,
)
from app.modules.jira_agent.learning import (
    service as jira_learning_service,
)
from app.modules.jira_agent.skills import candidates_service as candidates
from app.modules.jira_agent.skills import sources_service as sources
from app.modules.jira_agent.skills.knowledge import repository
from app.modules.jira_agent.skills.knowledge import runtime as knowledge_runtime
from app.modules.jira_agent.testing import execution as jira_testing_execution
from app.modules.jira_agent.testing import service as jira_testing_service
from app.modules.jira_agent.testing.domain import testing as jira_testing
from tests.jira_agent.learning_helpers import commit, git
from tests.jira_agent.test_jira_learning_workflow import (
    PREFIX,
    RM,
    stage,
)
from tests.jira_agent.test_jira_learning_workflow import (
    env as env,
)
from tests.jira_agent.test_opencode_executor import native as native

agent = SimpleNamespace(
    get_conversation=_conv_repo.get_conversation,
    latest_turn=_turn_repo.latest_turn,
)


def approved(conn, **kwargs):
    job, proposal = stage(conn, **kwargs)
    jira_learning_service.review(
        RM, proposal["id"], "approved", "", runner=_learning_runner.JiraLearningRunner()
    )
    return job, proposal


def test_candidate_uses_committed_baseline_and_does_not_change_source(env):
    root, _, conn = env
    commit(root, {PREFIX + "run.sh": "#!/bin/sh\nexit 0\n"})
    (root / PREFIX / "run.sh").chmod(0o755)
    git(root, "add", ".")
    git(root, "commit", "-qm", "executable")
    job, proposal = approved(conn)
    (root / "AGENTS.md").write_text("Uncommitted edits stay here")
    before = git(root, "status", "--porcelain")
    value = candidates.create(RM, job["id"], [proposal["id"]])
    pack = candidates.get(value["id"], include_pack=True)["pack"]
    assert pack["files"][PREFIX + "SKILL.md"] == proposal["files"][0]["updated_text"]
    assert pack["files"]["AGENTS.md"] != (root / "AGENTS.md").read_text()
    assert PREFIX + "run.sh" in pack["executable"]
    assert git(root, "status", "--porcelain") == before
    assert "pack" not in value
    candidates.check(conn, value, "HPC")
    with pytest.raises(ValueError, match="分析组"):
        candidates.check(conn, value, "OTHER")
    conn.execute(
        "UPDATE jira_learning_proposals SET status='rejected' WHERE id=?", (proposal["id"],)
    )
    conn.commit()
    with pytest.raises(ApiError, match="变化"):
        candidates.check(conn, value, "HPC")


@pytest.mark.parametrize("bad", [[], ["missing"], ["same", "same"]])
def test_candidate_requires_all_current_proposals(env, bad):
    _, _, conn = env
    job, proposal = stage(conn)
    with pytest.raises((ValueError, ApiError)):
        candidates.create(RM, job["id"], bad)


def test_legacy_repository_subdirectory_preserves_snapshot_and_patch_paths(env):
    root, _, conn = env
    source = {
        "url": "git@example.invalid:skills.git",
        "branch": "main",
        "directory": "packages/hpc",
        "scope": PREFIX.rstrip("/"),
        "name": "skills",
    }
    cache = repository.location(source)
    cache.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(root, cache)
    sha = commit(
        cache,
        {
            "packages/hpc/AGENTS.md": "Identity\n",
            "packages/hpc/" + PREFIX + "SKILL.md": "# Workflow\n",
        },
    )
    source["commit"] = sha
    with transaction(conn):
        job = learning.create_job(conn, "MC3-2", "HPC", "rm", repository_source=source)
    snapshot = repository.snapshot(sha, source=source, complete=True)
    assert set(repository.package(snapshot)["files"]) == {"AGENTS.md", PREFIX + "SKILL.md"}
    assert repository.allowed("packages/hpc/" + PREFIX + "SKILL.md", source=source, writable=True)
    assert not repository.allowed(PREFIX + "SKILL.md", source=source, writable=True)
    assert not repository.allowed("packages/hpc/AGENTS.md", source=source, writable=True)
    commit(cache, {"packages/hpc/" + PREFIX + "SKILL.md": "# Newer workflow\n"})
    (cache / "AGENTS.md").write_text("Uncommitted edits stay here")
    before = git(cache, "status", "--porcelain")
    frozen = sources.for_job(job["id"])
    assert frozen["commit"] == sha
    assert repository.snapshot(frozen["commit"], source=frozen, complete=True) == snapshot
    assert git(cache, "status", "--porcelain") == before
    patch = jira_learning.proposal_patch(
        "packages/hpc/" + PREFIX + "SKILL.md", "# Newer workflow\n", "# Edited\n"
    )
    subprocess.run(["git", "apply", "--check", "-"], cwd=cache, input=patch, text=True, check=True)


class LocalFiles:
    """Filesystem transport only: execute the real preparation/check scripts."""

    async def exec_command(self, command, timeout_ms):
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout_ms / 1000)
        return {"exitCode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}

    async def create_directory(self, path):
        Path(path).mkdir(parents=True, exist_ok=True)

    async def write_file(self, path, content):
        Path(path).write_bytes(content)

    async def request(self, method, params):
        assert method == "skills/list" and params["forceReload"]
        root = params["cwds"][0]
        path = Path(root) / PREFIX / "SKILL.md"
        assert path.is_file()
        return {"data": [{"cwd": root, "skills": [{"name": "hpc-jira-agent", "path": str(path)}]}]}


@pytest.mark.parametrize("uploaded", [False, True])
def test_candidate_preparation_runs_outside_formal_project_and_detects_changes(
    env, tmp_path, uploaded
):
    _, _, conn = env
    if uploaded:
        from app.modules.jira_agent.skills.knowledge import pack as knowledge_pack
        from tests.jira_agent.test_jira_skill_packages import bundle

        original = bundle()
        key = knowledge_pack.save(original)
        source = {
            "kind": "upload",
            "pack_id": key,
            "commit": "upload:" + key,
            "scope": PREFIX.rstrip("/"),
            "directory": "",
            "name": "Skill ZIP",
        }
        job, proposal = approved(conn, snapshot=knowledge_pack.snapshot(source))
    else:
        job, proposal = approved(conn)
    if uploaded:
        from app.modules.jira_agent.learning import handoff as jira_learning_handoff

        jira_learning_service.record_publication(RM, proposal["id"], "a" * 40, "Manually committed")
        assert jira_learning_handoff.export(job["id"], [proposal["id"]]).startswith(b"PK")
    candidate = candidates.create(RM, job["id"], [proposal["id"]])
    pack = candidates.get(candidate["id"], include_pack=True)["pack"]
    formal = tmp_path / "formal"
    formal.mkdir()
    (formal / "AGENTS.md").write_text("PRODUCTION")
    group = SimpleNamespace(
        name="HPC",
        display_name="HPC",
        workspace_root=str(formal / "workspaces"),
        executor_backend="codex",
        connection_id="",
        endpoint="ws://isolated",
        ssh_key_path="",
        model_catalogs=(),
        model="test",
        model_provider="",
        opencode_agent="hpc-jira",
        opencode_provider="",
    )
    data = {
        "issue": {
            "key": "MC3-1",
            "summary": "Regression",
            "description": "Input only",
            "comments": [],
            "attachments": [],
        },
        "note": "Investigate",
        "files": [],
    }
    case = jira_testing_service.save(RM, {"title": "Fixture", "input": data, "provenance": {}})
    with transaction(conn):
        version = case["versions"][0]
        _, cid = jira_testing_service.enqueue(
            conn,
            RM,
            version,
            group,
            pack,
            {
                "model": "test",
                "effort": "high",
                "machine": "",
                "machines": [],
                "executor_backend": "codex",
                "executor_binding": {"workspace_root": group.workspace_root},
            },
        )
    conversation = agent.get_conversation(conn, cid)
    assert not Path(conversation["workspace"]).is_relative_to(formal)
    turn = agent.latest_turn(conn, cid)
    asyncio.run(jira_testing_execution.prepare(conn, LocalFiles(), conversation, turn["id"]))
    assert (formal / "AGENTS.md").read_text() == "PRODUCTION"
    path = Path(conversation["workspace"]) / PREFIX / "SKILL.md"
    assert path.read_text() == proposal["files"][0]["updated_text"]
    if uploaded:
        assert (path.parent / "image.png").read_bytes() == knowledge_pack.content(original)[
            PREFIX + "image.png"
        ]
        assert (path.parent / "run.sh").stat().st_mode & 0o777 == 0o750
        assert knowledge_pack.load(key)["files"][PREFIX + "SKILL.md"] != path.read_text()
    asyncio.run(jira_testing_execution.check_workspace(conn, LocalFiles(), conversation))
    path.write_text("Changed after test")
    with pytest.raises(ValueError):
        asyncio.run(jira_testing_execution.check_workspace(conn, LocalFiles(), conversation))


def test_candidate_directory_cannot_resolve_to_formal_files(tmp_path):
    formal = tmp_path / "formal"
    formal.mkdir()
    link = tmp_path / "formal-skill-tests"
    link.symlink_to(formal, target_is_directory=True)
    target = candidates.workspace(str(formal / "workspaces"), "jtr_example")
    with pytest.raises(ValueError, match="重叠或存在软链接"):
        asyncio.run(
            knowledge_runtime.check_location(LocalFiles(), target, str(formal / "workspaces"))
        )


def test_unconfirmed_skill_loading_stops_before_execution():
    class WrongDirectory(LocalFiles):
        async def request(self, method, params):
            return {
                "data": [
                    {
                        "cwd": params["cwds"][0],
                        "skills": [
                            {"name": "hpc-jira-agent", "path": "/formal/" + PREFIX + "SKILL.md"}
                        ],
                    }
                ]
            }

    with pytest.raises(ValueError, match="未确认加载"):
        asyncio.run(knowledge_runtime.check_loaded(WrongDirectory(), "/candidate", "codex"))


def test_adapter_files_are_part_of_frozen_test_digest():
    pack = {
        "files": {"AGENTS.md": "base"},
        "adapter_files": knowledge_runtime.opencode_files("hpc-jira"),
    }
    before = jira_testing.pack_digest(pack)
    assert "hpc-jira" in json.loads(pack["adapter_files"]["opencode.json"])["agent"]
    pack["adapter_files"]["OPENCODE.md"] += "changed"
    assert jira_testing.pack_digest(pack) != before


def test_opencode_candidate_reloads_only_its_project_and_uses_local_entry(native):
    disposed = []

    @native.app.post("/instance/dispose")
    async def dispose(directory: str):
        disposed.append(directory)
        return True

    @native.app.get("/skill")
    async def skills(directory: str):
        path = Path(directory) / PREFIX / "SKILL.md"
        return (
            [{"name": "hpc-jira-agent", "location": str(path), "content": path.read_text()}]
            if path.exists()
            else []
        )

    formal = native.root
    (formal / "AGENTS.md").write_text("Production identity")
    workspace = candidates.workspace(str(formal / "workspaces"), "jtr_candidate")
    files = {"AGENTS.md": "Candidate identity", PREFIX + "SKILL.md": "# Candidate workflow"}
    files.update(knowledge_runtime.opencode_files())

    async def run():
        async with native.client() as client:
            await knowledge_runtime.check_location(client, workspace, str(formal / "workspaces"))
            await client.restore_snapshot(workspace, files, [])
            await knowledge_runtime.check_loaded(client, workspace, "opencode")
            thread = await client.start_thread(
                cwd=workspace, developer_instructions="Use this project", model="deepseek"
            )
            assert native.sessions[thread["id"]]["directory"] == workspace

    asyncio.run(run())
    assert disposed == [workspace]
    assert (formal / "AGENTS.md").read_text() == "Production identity"
    assert (Path(workspace) / PREFIX / "SKILL.md").read_text() == "# Candidate workflow"


def add_point(conn, job, proposal, path, *, previous_id="", kind="skill_update"):
    from app.modules.jira_agent.learning import domain as domain

    snapshot = repository.snapshot(
        proposal["base_commit"], complete=True, source=sources.frozen(job)
    )
    item = {
        key: proposal[key]
        for key in (
            "title",
            "summary",
            "proposed_text",
            "applicability",
            "evidence_ids",
            "limitations",
            "validation",
        )
    }
    item.update(
        kind=kind,
        previous_id=previous_id,
        dependencies=[PREFIX + "SKILL.md"],
        files=[]
        if kind == "do_not_publish"
        else [
            {
                "path": path,
                "updated_text": snapshot["files"][path] + "\nAnother verified condition.\n",
            }
        ],
    )
    source = json.loads(Path(job["source_path"]).read_text())
    checked = domain.validate_proposals(
        json.dumps({"proposals": [item]}), source, snapshot["files"]
    )
    with transaction(conn):
        learning.add_proposals(
            conn, job["id"], checked, turn_id=learning.list_turns(conn, job["id"])[0]["id"]
        )
    return learning.list_proposals(conn, job["id"])[-1]


def test_pending_complete_version_can_test_but_update_requires_one_review(env):
    from app.modules.jira_agent.learning import handoff as jira_learning_handoff
    from app.modules.jira_agent.skills import updates_service as jira_skill_updates

    root, _, conn = env
    paths = [PREFIX + "references/one.md", PREFIX + "references/two.md"]
    commit(root, {path: "# Evidence\n" for path in paths})
    job, first = stage(conn)
    second, third = [add_point(conn, job, first, path) for path in paths]
    view = candidates.describe(conn, job["id"])
    assert len(view["files"]) == 3 and not view["review"]
    with pytest.raises(ApiError, match="完整版本"):
        candidates.create(RM, job["id"], [first["id"]])
    candidate = candidates.create(RM, job["id"], view["proposal_ids"], view["revision"])
    candidates.check(conn, candidate, "HPC")
    with pytest.raises(ApiError, match="先审核"):
        jira_skill_updates.selected(RM, "HPC", candidate_id=candidate["id"])
    approved = candidates.approve(RM, candidate["id"], "核对合并后的修改")
    assert approved["review"]["reviewer"] == "rm"
    assert all(
        learning.get_proposal(conn, p["id"])["status"] == "approved" for p in (first, second, third)
    )
    assert (
        jira_skill_updates.selected(RM, "HPC", candidate_id=candidate["id"])["skill_sha256"]
        == candidate["skill_sha256"]
    )
    # Reviewing again is idempotent and all downloads/tests refer to the same files.
    candidates.approve(RM, candidate["id"])
    assert all(len(learning.list_reviews(conn, p["id"])) == 1 for p in (first, second, third))
    import io
    import zipfile

    data = jira_learning_handoff.export(job["id"], view["proposal_ids"])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        patch = archive.read("changes.patch").decode()
    assert patch == view["patch_text"]
    subprocess.run(["git", "apply", "--check", "-"], cwd=root, input=patch, text=True, check=True)
    subprocess.run(["git", "apply", "-"], cwd=root, input=patch, text=True, check=True)
    pack = candidates.get(candidate["id"], include_pack=True)["pack"]
    for path in [PREFIX + "SKILL.md", *paths]:
        assert (root / path).read_text() == pack["files"][path]


def test_new_point_invalidates_old_preview_test_and_review_without_partial_approval(env):
    root, _, conn = env
    path = PREFIX + "references/one.md"
    commit(root, {path: "# Conditions\n"})
    job, first = stage(conn)
    view = candidates.describe(conn, job["id"])
    candidate = candidates.create(RM, job["id"], view["proposal_ids"], view["revision"])
    second = add_point(conn, job, first, path)
    with pytest.raises(ApiError, match="变化"):
        candidates.create(RM, job["id"], [first["id"], second["id"]], view["revision"])
    with pytest.raises(ApiError, match="变化"):
        candidates.approve(RM, candidate["id"])
    with pytest.raises(ApiError, match="变化"):
        candidates.check(conn, candidate, "HPC")
    assert all(p["status"] == "pending" for p in learning.list_proposals(conn, job["id"]))
    assert not candidates.get(candidate["id"])["review"]


def test_withdrawn_point_is_removed_from_complete_package_and_review_does_not_carry_over(env):
    root, _, conn = env
    path = PREFIX + "references/one.md"
    commit(root, {path: "# Conditions\n"})
    job, first = stage(conn)
    second = add_point(conn, job, first, path)
    view = candidates.describe(conn, job["id"])
    old = candidates.create(RM, job["id"], view["proposal_ids"])
    candidates.approve(RM, old["id"])
    add_point(conn, job, second, path, previous_id=second["id"], kind="do_not_publish")
    revised = candidates.describe(conn, job["id"])
    assert revised["proposal_ids"] == [first["id"]] and not revised["review"]
    new = candidates.create(RM, job["id"], revised["proposal_ids"])
    assert candidates.get(new["id"], include_pack=True)["pack"]["files"][path] == "# Conditions\n"
    with pytest.raises(ApiError, match="变化"):
        candidates.check(conn, old, "HPC", approved=True)


def test_combined_file_conflict_is_visible_and_blocks_candidate(env):
    root, _, conn = env
    path = PREFIX + "references/one.md"
    commit(root, {path: "# Conditions\n"})
    job, first = stage(conn)
    second = add_point(conn, job, first, path)
    # An imported historical record can contain a duplicate file; never silently overwrite it.
    conflicting = [dict(first["files"][0], updated_text="Conflicting text\n")]
    with transaction(conn):
        conn.execute(
            "UPDATE jira_learning_proposals SET files_json=? WHERE id=?",
            (json.dumps(conflicting), second["id"]),
        )
    view = candidates.describe(conn, job["id"])
    assert "同一文件" in view["blocker"] and not view["files"]
    with pytest.raises(ApiError, match="同一文件"):
        candidates.create(RM, job["id"], view["proposal_ids"])


def test_learning_in_progress_blocks_review_and_candidate(env):
    _, _, conn = env
    job, proposal = stage(conn)
    candidate = candidates.create(RM, job["id"], [proposal["id"]])
    with transaction(conn):
        learning.update_job(conn, job["id"], status="running")
    with pytest.raises(ApiError, match="仍在整理"):
        candidates.approve(RM, candidate["id"])
    with pytest.raises(ApiError, match="仍在整理"):
        candidates.create(RM, job["id"], [proposal["id"]])


def test_old_candidate_table_preserves_snapshot_and_requires_whole_version_review(env):
    from app.db_registries import init_jira_agent_db

    _, _, conn = env
    job, proposal = stage(conn)
    candidate = candidates.create(RM, job["id"], [proposal["id"]])
    with transaction(conn):
        conn.execute("ALTER TABLE jira_skill_candidates DROP COLUMN review_json")
    init_jira_agent_db(conn)
    init_jira_agent_db(conn)
    restored = candidates.get(candidate["id"])
    assert restored["skill_sha256"] == candidate["skill_sha256"]
    assert restored["review"] == {}
    with pytest.raises(ApiError, match="先审核"):
        candidates.check(conn, restored, "HPC", approved=True)
