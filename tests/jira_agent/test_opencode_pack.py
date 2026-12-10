import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from app.modules.jira_agent.conversations.domain.schema import parse_result

ROOT = Path(__file__).resolve().parents[2]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack = load(ROOT / "deploy/jira-agent/build_opencode_pack.py", "opencode_pack")
validator = load(ROOT / "deploy/jira-agent/opencode/tools/validate_result.py", "opencode_result")


@pytest.fixture
def knowledge(tmp_path):
    source = tmp_path / "knowledge"
    skill = source / ".agents/skills/hpc-jira-agent"
    skill.mkdir(parents=True)
    (source / "AGENTS.md").write_text("Business boundaries\n")
    (skill / "SKILL.md").write_text("---\nname: hpc-jira-agent\ndescription: Test\n---\n")
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "Fixture",
        ],
        check=True,
    )
    return source


def test_worktree_snapshot_preserves_uncommitted_content_and_hashes(knowledge, tmp_path):
    (knowledge / "AGENTS.md").write_text("Uncommitted boundary\n")
    extra = knowledge / ".agents/skills/hpc-jira-agent/current.txt"
    extra.write_text("untracked reference\n")
    before = pack.git(knowledge, "status", "--porcelain")
    first = pack.build(knowledge, tmp_path / "first", commit=None)
    second = pack.build(knowledge, tmp_path / "second", commit=None)
    assert first["archive_sha256"] == second["archive_sha256"]
    assert pack.git(knowledge, "status", "--porcelain") == before
    assert (tmp_path / "first/AGENTS.md").read_text() == "Uncommitted boundary\n"
    manifest = json.loads((tmp_path / "first/manifest.json").read_text())
    assert manifest["knowledge_source"]["dirty"] is True
    with zipfile.ZipFile(first["archive"]) as archive:
        assert ".git/config" not in archive.namelist()
        for name, item in manifest["files"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == item["sha256"]


def test_exact_commit_excludes_worktree_changes(knowledge, tmp_path):
    commit = pack.git(knowledge, "rev-parse", "HEAD").decode().strip()
    (knowledge / "AGENTS.md").write_text("Not committed\n")
    pack.build(knowledge, tmp_path / "pinned", commit=commit)
    assert (tmp_path / "pinned/AGENTS.md").read_text() == "Business boundaries\n"


def test_symlink_and_secret_files_rejected_before_output(knowledge, tmp_path):
    link = knowledge / ".agents/skills/hpc-jira-agent/leak"
    link.symlink_to(tmp_path / "unavailable")
    with pytest.raises(ValueError, match="symlink"):
        pack.build(knowledge, tmp_path / "rejected-link", commit=None)
    assert not (tmp_path / "rejected-link").exists()
    link.unlink()
    (knowledge / ".agents/skills/hpc-jira-agent/id_ed25519").write_text("test secret")
    with pytest.raises(ValueError, match="unsafe knowledge path"):
        pack.build(knowledge, tmp_path / "rejected-secret", commit=None)
    assert not (tmp_path / "rejected-secret").exists()


def test_existing_archive_is_not_overwritten(knowledge, tmp_path):
    archive = tmp_path / "existing.zip"
    archive.write_bytes(b"preserve me")
    with pytest.raises(ValueError, match="archive already exists"):
        pack.build(knowledge, tmp_path / "existing", commit=None)
    assert archive.read_bytes() == b"preserve me"
    assert not (tmp_path / "existing").exists()


@pytest.fixture
def result_workspace(knowledge, tmp_path, monkeypatch):
    project = tmp_path / "project"
    pack.build(knowledge, project, commit=None)
    workspace = project / "workspaces/TEST-1"
    (workspace / "artifacts").mkdir(parents=True)
    (workspace / "artifacts/report.txt").write_text("Actual evidence\n")
    result = {
        "conclusion": "analysis_done",
        "action_required": "none",
        "assistance": {"current_issue": "", "owner": "", "request": ""},
        "issue_category": "synthetic",
        "ownership": {"belongs_to_us": "unclear", "target_group": "", "reasoning": "fixture"},
        "summary": "Test",
        "root_cause": "",
        "machine": "",
        "machines_used": [],
        "reproduction": {"reproduced": False, "environment": "isolated", "steps": []},
        "evidence": [],
        "fix": {"description": ""},
        "artifacts": ["artifacts/report.txt"],
        "next_steps": [],
        "skills_used": [],
        "comment": {
            "kind": "analysis",
            "outcome": "Test",
            "body": "Test",
            "evidence_indices": [],
            "commands": [],
            "link_text": "",
        },
    }
    monkeypatch.setattr(validator, "ROOT", project)
    return workspace, result


def write_result(workspace, value):
    (workspace / "artifacts/result.json").write_text(json.dumps(value))


def test_result_validation_reads_actual_artifact_bytes(result_workspace):
    workspace, result = result_workspace
    write_result(workspace, result)
    checked = validator.validate(workspace)
    assert checked["valid"]
    assert checked["artifacts"][0]["sha256"] == hashlib.sha256(b"Actual evidence\n").hexdigest()
    (workspace / "artifacts/report.txt").unlink()
    with pytest.raises(ValueError, match="missing or escaping artifact"):
        validator.validate(workspace)


@pytest.mark.parametrize(
    "change,error",
    [
        ({"conclusion": "fixed_pending_review", "action_required": "none"}, "invalid conclusion"),
        ({"artifacts": ["../outside.txt"]}, "invalid artifact path"),
        ({"unexpected": True}, "extra="),
        (
            {
                "comment": {
                    "kind": "analysis",
                    "outcome": "",
                    "body": "",
                    "evidence_indices": [True],
                    "commands": [],
                    "link_text": "",
                }
            },
            "expected integer",
        ),
        (
            {
                "comment": {
                    "kind": "analysis",
                    "outcome": "",
                    "body": "",
                    "evidence_indices": [0],
                    "commands": [],
                    "link_text": "",
                }
            },
            "missing evidence",
        ),
    ],
)
def test_invalid_result_is_not_accepted(result_workspace, change, error):
    workspace, result = result_workspace
    result.update(copy.deepcopy(change))
    write_result(workspace, result)
    with pytest.raises(ValueError, match=error):
        validator.validate(workspace)


def test_artifact_symlink_is_not_accepted(result_workspace, tmp_path):
    workspace, result = result_workspace
    outside = tmp_path / "outside.txt"
    outside.write_text("outside data")
    target = workspace / "artifacts/report.txt"
    target.unlink()
    target.symlink_to(outside)
    write_result(workspace, result)
    with pytest.raises(ValueError, match="symlink artifact"):
        validator.validate(workspace)


@pytest.mark.parametrize(
    "action,details,error",
    [
        ("none", ("", "", ""), ""),
        (
            "none",
            ("采样噪声覆盖差异", "RM", "请在受控环境复核"),
            "只有需要补充或协助时才填写 assistance",
        ),
        ("needs_info", ("缺少输入", "提单人", "提供输入"), ""),
        ("needs_help", ("采样噪声覆盖差异", "RM", "请在受控环境复核"), ""),
        ("needs_info", ("缺少输入", "", "提供输入"), "assistance 必须写清"),
        ("needs_help", ("采样噪声覆盖差异", "RM", "  "), "assistance 必须写清"),
        ("needs_review", ("", "", ""), ""),
        ("needs_review", ("存在差异", "RM", "请复核"), "只有需要补充或协助时才填写 assistance"),
        ("needs_handoff", ("范围已缩小", "SDK 组", "继续定位"), ""),
    ],
)
def test_exported_validator_and_website_share_assistance_rules(
    result_workspace, tmp_path, action, details, error
):
    workspace, result = result_workspace
    result.update(
        conclusion={"needs_review": "analysis_done", "needs_handoff": "scope_narrowed"}.get(
            action, "cannot_reproduce"
        ),
        action_required=action,
        assistance=dict(zip(("current_issue", "owner", "request"), details, strict=False)),
    )
    result["ownership"]["target_group"] = "SDK 组"
    write_result(workspace, result)
    original = (workspace / "artifacts/result.json").read_bytes()
    # Run the exported CLI outside the repository, without app/ on PYTHONPATH.
    project = workspace.parents[1]
    checked = subprocess.run(
        [sys.executable, str(project / "tools/validate_result.py"), "--workspace", str(workspace)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": ""},
        capture_output=True,
        text=True,
        timeout=10,
    )
    if error:
        assert checked.returncode == 1 and error in checked.stderr, checked.stderr
        with pytest.raises(ValueError, match=error):
            parse_result(json.dumps(result))
    else:
        assert checked.returncode == 0, checked.stderr
        assert json.loads(checked.stdout)["valid"]
        parsed = parse_result(json.dumps(result))
        if action == "needs_handoff":
            assert parsed["assistance"] == {"current_issue": "", "owner": "", "request": ""}
            assert parsed["ownership"] == result["ownership"]
        else:
            assert parsed == result
    # Validation never rewrites the model's evidence or hides a contradictory request.
    assert (workspace / "artifacts/result.json").read_bytes() == original
    assert (workspace / "artifacts/report.txt").read_bytes() == b"Actual evidence\n"
