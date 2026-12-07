import hashlib
import importlib.util
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "skillhub_pack", ROOT / "deploy/jira-agent/build_skillhub_pack.py"
)
pack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pack)
PREFIX = "deploy/jira-agent/hpc"
SKILL = ".agents/skills/hpc-jira-agent/"


def commit(repo):
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    return pack.git(repo, "rev-parse", "HEAD").decode().strip()


@pytest.fixture
def knowledge(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    files = {
        "AGENTS.md": "[entry](.agents/skills/hpc-jira-agent/SKILL.md)\n",
        SKILL + "SKILL.md": (
            "---\nname: hpc-jira-agent\ndescription: Fixture\n---\n"
            "[boundary](../../../AGENTS.md)\nDo the same task.\n"
        ),
        SKILL + "modules/jira-issue-manager/SKILL.md": (
            "---\nname: jira-issue-manager\ndescription: Jira tools\n---\nPreserve this skill.\n"
        ),
        SKILL + "scripts/client.py": "def publish(client, body):\n    return client.post(body)\n",
        SKILL + "tests/test_client.py": "def test_client():\n    assert True\n",
        SKILL + "README.md": "Keep the source documentation.\n",
        SKILL + "modules/jira-evidence/scripts/comment.py": "def comment(): pass\n",
        SKILL + "modules/jira-evidence/tests/test_comment_offline.py": "def test_comment(): pass\n",
        SKILL + "modules/jira-evidence/scripts/load_issue.py": "def load_local(): pass\n",
        SKILL + "modules/problem-analysis/skills/trace-report/scripts/check_reference_routing.py": (
            "def check_docs(): pass\n"
        ),
        SKILL + "modules/problem-analysis/skills/trace-report/scripts/trace_report_env.py": (
            "def collect(): pass\n"
        ),
    }
    for name, text in files.items():
        path = repo / PREFIX / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return repo, commit(repo), files


def build(repo, revision, out, baseline=None):
    return pack.build(
        repo, out, commit=revision, baseline=baseline or revision, prefix=PREFIX, version="1.0.2"
    )


def test_complete_source_including_jira_tools_tests_and_docs_is_preserved(knowledge, tmp_path):
    repo, revision, files = knowledge
    result = build(repo, revision, tmp_path / "bundle")
    manifest = json.loads(Path(result["manifest"]).read_text())
    assert manifest["omitted_source_files"] == []
    assert manifest["source_changes"] == []
    assert manifest["file_count"] == len(files)
    with zipfile.ZipFile(result["archive"]) as archive:
        assert set(archive.namelist()) == set(manifest["file_mapping"].values())
        for old, new in manifest["file_mapping"].items():
            if old.endswith(".py"):
                assert archive.read(new) == files[old].encode()
        assert b"[boundary](AGENTS.md)" in archive.read("SKILL.md")
        assert b"Do the same task." in archive.read("SKILL.md")
        assert b"version: 1.0.2" in archive.read("SKILL.md")
        assert b"[entry](SKILL.md)" in archive.read("AGENTS.md")


def test_dirty_worktree_cannot_change_a_pinned_release(knowledge, tmp_path):
    repo, revision, files = knowledge
    (repo / PREFIX / (SKILL + "scripts/client.py")).write_text(
        'raise RuntimeError("uncommitted")\n'
    )
    a = build(repo, revision, tmp_path / "a")
    b = build(repo, revision, tmp_path / "b")
    assert a["archive_sha256"] == b["archive_sha256"]
    assert (tmp_path / "a/scripts/client.py").read_text() == files[SKILL + "scripts/client.py"]


def test_source_fix_is_reported_and_not_reapplied_during_packaging(knowledge, tmp_path):
    repo, baseline, _ = knowledge
    name = SKILL + "scripts/client.py"
    changed = b"def publish(client, body):\n    return client.post(body, timeout=30)\n"
    (repo / PREFIX / name).write_bytes(changed)
    revision = commit(repo)
    result = build(repo, revision, tmp_path / "bundle", baseline)
    manifest = json.loads(Path(result["manifest"]).read_text())
    assert [change["path"] for change in manifest["source_changes"]] == [name]
    assert manifest["source_changes"][0]["after_sha256"] == hashlib.sha256(changed).hexdigest()
    assert (tmp_path / "bundle/scripts/client.py").read_bytes() == changed


def test_removing_a_source_tool_is_rejected(knowledge, tmp_path):
    repo, baseline, _ = knowledge
    (repo / PREFIX / (SKILL + "scripts/client.py")).unlink()
    revision = commit(repo)
    with pytest.raises(ValueError, match="file set differs"):
        build(repo, revision, tmp_path / "bundle", baseline)
    assert not (tmp_path / "bundle").exists()


def test_symlinks_are_not_packaged(knowledge, tmp_path):
    repo, baseline, _ = knowledge
    path = repo / PREFIX / (SKILL + "scripts/client.py")
    path.unlink()
    path.symlink_to(tmp_path / "outside")
    revision = commit(repo)
    with pytest.raises(ValueError, match="non-regular knowledge file"):
        build(repo, revision, tmp_path / "bundle", baseline)


def test_existing_output_is_preserved(knowledge, tmp_path):
    repo, baseline, _ = knowledge
    (tmp_path / "bundle.zip").write_bytes(b"preserve")
    with pytest.raises(ValueError, match="output already exists"):
        build(repo, baseline, tmp_path / "bundle")
    assert (tmp_path / "bundle.zip").read_bytes() == b"preserve"


def test_broken_links_and_credentials_are_rejected():
    with pytest.raises(ValueError, match="broken package reference"):
        pack.validate_content({"SKILL.md": b"[missing](missing.md)"})
    with pytest.raises(ValueError, match="credential"):
        pack.validate_content({"id_ed25519": b"private data"})


def test_website_package_omits_only_reviewed_files_and_preserves_runtime_bytes(knowledge, tmp_path):
    repo, revision, files = knowledge
    result = pack.build(
        repo,
        tmp_path / "website",
        commit=revision,
        baseline=revision,
        prefix=PREFIX,
        version="1.0.5",
        profile="website",
    )
    manifest = json.loads(Path(result["manifest"]).read_text())
    omitted = {item["path"]: item for item in manifest["omitted_source_files"]}
    expected = {name for name in files if name.removeprefix(SKILL) in pack.WEBSITE_EXCLUSIONS}
    assert set(omitted) == expected
    assert manifest["package_profile"] == "website"
    assert set(manifest["source_files"]) == set(files)
    with zipfile.ZipFile(result["archive"]) as archive:
        for name, blob in files.items():
            assert (repo / PREFIX / name).read_text() == blob
            target = name.removeprefix(SKILL)
            if name in omitted:
                assert target not in archive.namelist()
                assert omitted[name]["sha256"] == hashlib.sha256(blob.encode()).hexdigest()
                assert omitted[name]["reason"]
            elif name.endswith(".py"):
                assert archive.read(target) == blob.encode()


def test_website_exclusions_do_not_hide_new_python_files(knowledge, tmp_path):
    repo, baseline, _ = knowledge
    relative = SKILL + "modules/jira-evidence/scripts/new_client.py"
    (repo / PREFIX / relative).write_text("def new_client(): pass\n")
    revision = commit(repo)
    # A changed source file set still requires a deliberate new baseline.
    with pytest.raises(ValueError, match="file set differs"):
        pack.build(
            repo,
            tmp_path / "rejected",
            commit=revision,
            baseline=baseline,
            prefix=PREFIX,
            version="1.0.5",
            profile="website",
        )
    result = pack.build(
        repo,
        tmp_path / "reviewed",
        commit=revision,
        baseline=revision,
        prefix=PREFIX,
        version="1.0.5",
        profile="website",
    )
    with zipfile.ZipFile(result["archive"]) as archive:
        assert "modules/jira-evidence/scripts/new_client.py" in archive.namelist()


def test_unknown_profile_cannot_write_a_package(knowledge, tmp_path):
    repo, revision, _ = knowledge
    with pytest.raises(ValueError, match="unknown package profile"):
        pack.build(
            repo,
            tmp_path / "invalid",
            commit=revision,
            baseline=revision,
            prefix=PREFIX,
            version="1.0.5",
            profile="unknown",
        )
    assert not (tmp_path / "invalid").exists()
