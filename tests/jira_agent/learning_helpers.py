"""Small real Git fixtures shared by knowledge workflow tests."""

import subprocess
from pathlib import Path

from app.core.config import settings


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def commit(root: Path, files: dict[str, str], message: str = "test") -> str:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(root, "add", ".")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def knowledge_repo(tmp_path, monkeypatch):
    root = tmp_path / "knowledge"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Learning Test")
    git(root, "config", "user.email", "learning@example.invalid")
    commit(
        root,
        {
            "AGENTS.md": "# Identity\n",
            ".gitignore": "workspaces/\n",
            ".agents/skills/hpc-jira-agent/SKILL.md": "# HPC\n\n[Reference](references/rule.md)\n",
            ".agents/skills/hpc-jira-agent/references/rule.md": "# Rule\n",
        },
    )
    monkeypatch.setattr(settings, "jira_learning_repo_root", root)
    return root


def uploaded_baseline():
    """Seed a real uploaded package and an explicit upload-only comparison.

    Unit workflow fixtures have no analysis server. HTTP tests separately cover
    collecting the deployed pack and producing the comparison through the API.
    """
    import json

    from app.core.db.sqlite import transaction
    from app.core.timeutil import beijing_timestamp
    from app.db_registries import connect_jira_agent
    from app.modules.jira_agent.skills import packages_service as jira_skill_packages
    from app.modules.jira_agent.skills.knowledge import pack as knowledge_pack
    from app.modules.jira_agent.skills.knowledge import repository as knowledge_repository

    root = settings.jira_learning_repo_root
    assert root.is_relative_to(settings.runtime_conf_path.parent)
    assert settings.jira_agent_data_dir.is_relative_to(settings.runtime_conf_path.parent)
    if not (root / "AGENTS.md").exists():
        root.mkdir(parents=True, exist_ok=True)
        (root / "AGENTS.md").write_text("# Identity\n")
        (root / ".agents/skills/hpc-jira-agent").mkdir(parents=True, exist_ok=True)
        (root / ".agents/skills/hpc-jira-agent/SKILL.md").write_text("# HPC\n")
    conf = settings.runtime_conf_path
    if "[jira_agent:HPC]" not in conf.read_text():
        with conf.open("a") as stream:
            stream.write(
                "\n[jira_agent:HPC]\nDISPLAY_NAME=HPC\nCODEX_WS_URL=ws://unused:4510\nCODEX_WS_TOKEN=test\nWORKSPACE_ROOT=/analysis/workspaces\nMAX_CONCURRENT=1\nTURN_TIMEOUT_SECONDS=120\n"
            )
    files = {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
        and knowledge_repository.allowed(p.relative_to(root).as_posix(), complete=True)
    }
    pack = knowledge_pack.from_bytes(files, {p: 0o644 for p in files})
    user = {"username": "rm", "role": "RM"}
    row = jira_skill_packages.upload(user, "HPC", "skill.zip", knowledge_pack.download(pack))
    config = jira_skill_packages.profile(user, "HPC")
    record = {
        "target": jira_skill_packages.target(config),
        "captured_at": beijing_timestamp(),
        "actual_id": "",
        "error": "No analysis server in this fixture",
        "changes": [],
    }
    with connect_jira_agent(settings.jira_agent_database_url) as conn, transaction(conn):
        conn.execute(
            "UPDATE jira_skill_uploads SET comparison_json=? WHERE id=?",
            (json.dumps(record), row["id"]),
        )
    return {
        "upload_id": row["id"],
        "comparison_id": jira_skill_packages.fingerprint(record),
        "baseline_choice": "upload_only",
    }
