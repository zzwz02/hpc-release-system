"""Local browser-test site with temporary data and an app-server protocol peer.

Run: .venv/bin/python -m tests.harnesses.run_jira_testing_site --port 18781
No Jira/GPU/real Codex credentials or services are used.
"""

import argparse
import os
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18781)
    parser.add_argument("--builtin-cases", action="store_true")
    parser.add_argument("--evaluation", action="store_true")
    parser.add_argument("--learning", action="store_true")
    parser.add_argument("--providers", action="store_true")
    parser.add_argument("--executors", action="store_true")
    parser.add_argument("--antigravity", action="store_true")
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="jira-testing-browser-"))
    for key, value in {
        "DB_PATH": str(folder / "main.db"),
        "ADMIN_PASSWORD_FILE": str(folder / "admin"),
        "ASSISTANT_DATABASE_URL": f"sqlite:///{folder}/assistant.db",
        "JIRA_AGENT_DATABASE_URL": f"sqlite:///{folder}/agent.db",
        "JIRA_AGENT_DATA_DIR": str(folder / "data"),
        "RUNTIME_CONF_PATH": str(folder / "runtime.conf"),
        "JIRA_AGENT_RUNNER_ENABLED": "true",
        "JIRA_LEARNING_RUNNER_ENABLED": "false",
        "HPC_ADMIN_PASSWORD": "local-test-only",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }.items():
        os.environ[key] = value

    import pytest
    import uvicorn

    from app.core.config import settings
    from app.core.db.sqlite import transaction
    from app.db_registries import connect_jira_agent
    from app.integrations import jira
    from app.main import create_app
    from app.modules.jira_agent.conversations.repo import machine_repo as repo
    from tests.jira_agent.learning_helpers import knowledge_repo
    from tests.jira_agent.test_jira_agent import (
        KEY_PATH,
        PUBKEY,
        SYSTEM_MACHINE,
        FakeCodex,
        FakeJira,
        _write_conf,
    )

    if not args.builtin_cases:
        settings.jira_testing_cases_dir = folder / "builtin-cases"
        settings.jira_testing_cases_dir.mkdir()

    fake = FakeCodex().start()
    fake.usage_updates = True
    fake.files[f"{KEY_PATH}.pub"] = PUBKEY
    _write_conf(folder / "runtime.conf", fake.url)
    with (folder / "runtime.conf").open("a") as config:
        config.write("MODEL = test-default\n")
    if args.providers:
        from types import SimpleNamespace

        from tests.jira_agent.test_jira_agent import _enable_deepseek

        catalog = _enable_deepseek(SimpleNamespace(conf=folder / "runtime.conf", fake=fake))
        catalog_data = fake.files[catalog]
    evaluator = None
    if args.evaluation:
        from tests.jira_agent.test_jira_testing_batch import Evaluator

        evaluator = Evaluator().start()
        with (folder / "runtime.conf").open("a") as config:
            config.write(
                f"\n[jira_evaluation:HPC]\nCODEX_WS_URL = {evaluator.url}\nCODEX_WS_TOKEN "
                f"= {evaluator.token}\nWORKSPACE_ROOT = /evaluation\nMODEL = judge-"
                "model\nREASONING_EFFORT = high\nTURN_TIMEOUT_SECONDS = 120\n"
            )
    patch = pytest.MonkeyPatch()
    fake.pack_root = knowledge_repo(folder, patch)
    if args.learning:
        conf = folder / "runtime.conf"
        conf.write_text(
            conf.read_text().replace(
                "WORKSPACE_ROOT = /b/workspaces", f"WORKSPACE_ROOT = {fake.pack_root}/workspaces"
            )
        )
    with connect_jira_agent(settings.jira_agent_database_url) as conn, transaction(conn):
        repo.create_machine(
            conn,
            agent_group="HPC",
            ssh_target=SYSTEM_MACHINE,
            description="Local protocol test; no GPU execution",
            created_by="rm",
        )
    learner = None
    if args.learning:
        from app.modules.jira_agent.learning import repo as jira_learning_repo
        from tests.jira_agent.test_jira_learning_joint import Learner

        learner = Learner().start()
        settings.jira_learning_runner_enabled = True
        with (folder / "runtime.conf").open("a") as config:
            config.write(
                f"\n[jira_learning:HPC]\nCODEX_WS_URL={learner.url}\nCODEX_WS_TOKEN={learner.token}\nWORKSPACE_ROOT=/learning/workspaces\nREPOSITORY_REF=refs/heads/main\nMODEL=test-model\nTURN_TIMEOUT_SECONDS=120\n"
            )
    source = FakeJira()
    if args.learning:
        with connect_jira_agent(settings.jira_agent_database_url) as conn, transaction(conn):
            for key, summary in [
                ("MC3-1", "运行时版本差异的定位"),
                ("MC3-2", "正常条件下的对照验证"),
            ]:
                source.issue_overrides[key] = {
                    "summary": summary,
                    "description": summary + "，保留可核对的现象和条件。",
                    "attachments": [],
                }
                jira_learning_repo.add_issue(conn, source.get_issue(key), "HPC", "rm")
    for name in (
        "get_issue",
        "get_issue_snapshot",
        "download_attachment",
        "search_issues",
        "add_comment",
        "find_agent_comment",
    ):
        setattr(jira, name, getattr(source, name))
    with (folder / "runtime.conf").open("a") as config:
        config.write("\n[jira]\nBASE_URL = https://jira.example.test\n")
    native = None
    if args.executors:
        from types import SimpleNamespace

        from tests.jira_agent.test_jira_executor_switch import configure, switch_default
        from tests.jira_agent.test_opencode_executor import NativeServer

        native_root = folder / "native"
        native_root.mkdir()
        import shutil

        shutil.copy2(fake.pack_root / "AGENTS.md", folder / "AGENTS.md")
        shutil.copytree(fake.pack_root / ".agents", folder / ".agents")
        native = NativeServer(native_root)
        local = SimpleNamespace(conf=folder / "runtime.conf", fake=fake)
        configure(local, native, patch)
        local.conf.write_text(
            local.conf.read_text().replace(
                "WORKSPACE_ROOT = /b/workspaces", f"WORKSPACE_ROOT = {fake.pack_root}/workspaces"
            )
        )
    app = create_app()

    @app.post("/api/_testing/clear-usage/{cid}")
    def clear_usage(cid: str):
        with connect_jira_agent(settings.jira_agent_database_url) as conn, transaction(conn):
            conn.execute("DELETE FROM jira_agent_usage WHERE conversation_id=?", (cid,))
        return {"ok": True}

    app.router.routes.insert(0, app.router.routes.pop())
    if args.executors:

        @app.post("/api/_testing/executor-default")
        def executor_default(backend: str):
            assert backend in ("codex", "opencode")
            switch_default(local, backend)
            return {"ok": True}

        app.router.routes.insert(0, app.router.routes.pop())
    faults = {"missing_artifacts": False, "missing_inputs": False, "startup_failure": False}
    from app.integrations import jira_executor
    from app.integrations.agent_runtime.codex_app_server import CodexTransportError

    original_client = jira_executor.create_client

    def create_client(group, *, workspace="", **kwargs):
        client = original_client(group, workspace=workspace, **kwargs)
        if workspace and faults["startup_failure"]:

            async def unavailable():
                raise CodexTransportError("Local test: connection failed before session creation")

            client.connect = unavailable
        return client

    patch.setattr(jira_executor, "create_client", create_client)
    publication = {"accepted_timeout": False, "post_calls": 0}

    def post_comment(key, body):
        publication["post_calls"] += 1
        comment_id = source.add_comment(key, body)
        if publication["accepted_timeout"]:
            raise TimeoutError("Local test: JIRA accepted the comment, response lost")
        return comment_id

    jira.add_comment = post_comment
    uploaded = {}

    def upload_attachment(key, name, data):
        uploaded[(key, name)] = (str(len(uploaded) + 1), data)
        return uploaded[(key, name)][0]

    jira.upload_agent_attachment = upload_attachment
    jira.find_agent_attachment = lambda key, name, digest: uploaded.get((key, name), ("", b""))[0]
    original = fake._result

    def result(ws, method, params):
        if (
            faults["missing_inputs"]
            and method == "fs/readFile"
            and "/attachments/" in params.get("path", "")
        ):
            return None, {"code": -32000, "message": "Test input unavailable"}
        if (
            faults["missing_artifacts"]
            and method == "fs/readFile"
            and params.get("path", "").endswith("/artifacts/fix.patch")
        ):
            return None, {"code": -32000, "message": "Test artifact unavailable"}
        return original(ws, method, params)

    fake._result = result

    @app.post("/api/_testing/plan")
    def prepare(
        plan: str = "complete",
        read_delay: float = 0,
        missing_artifacts: bool = False,
        missing_inputs: bool = False,
        startup_failure: bool = False,
        evaluation_plan: str = "complete",
    ):
        # Local fixture only; production create_app() has no such route.
        assert plan in (
            "complete",
            "hold",
            "capacity_after_tool",
            "stream_error",
            "auth_error",
            "invalid_result",
        )
        assert 0 <= read_delay <= 5
        assert evaluation_plan in ("complete", "partial", "invalid_partial", "scored_blocked")
        if evaluator:
            evaluator.plans = [evaluation_plan]
        faults["missing_artifacts"] = missing_artifacts
        faults["missing_inputs"] = missing_inputs
        faults["startup_failure"] = startup_failure
        fake.plans = [plan]
        fake.read_delay = read_delay
        return {"ok": True}

    app.router.routes.insert(0, app.router.routes.pop())

    @app.post("/api/_testing/import-materials")
    def import_materials(body: dict):
        source.issue_overrides[body["key"]] = body["issue"]
        return {"ok": True}

    app.router.routes.insert(0, app.router.routes.pop())

    if args.providers:

        @app.post("/api/_testing/model-catalog")
        def model_catalog(available: bool = True):
            if available:
                fake.files[catalog] = catalog_data
            else:
                fake.files.pop(catalog, None)
            return {"ok": True}

        app.router.routes.insert(0, app.router.routes.pop())

    @app.post("/api/_testing/publication")
    def publication_fault(accepted_timeout: bool = False):
        publication["accepted_timeout"] = accepted_timeout
        return {**publication, "comments": len(source.comments)}

    app.router.routes.insert(0, app.router.routes.pop())

    if args.learning:

        @app.post("/api/_testing/learning-commit")
        def commit_learning(job_id: str):
            # Only the temporary Git repository created above is writable here.
            from tests.jira_agent.learning_helpers import commit

            with connect_jira_agent(settings.jira_agent_database_url) as conn:
                proposals = jira_learning_repo.list_proposals(conn, job_id)
            files = {
                file["path"]: file["updated_text"]
                for proposal in proposals
                if proposal["status"] == "approved" and not proposal["superseded_by"]
                for file in proposal["files"]
            }
            assert files and settings.jira_learning_repo_root.is_relative_to(folder)
            return {"commit_sha": commit(settings.jira_learning_repo_root, files)}

        app.router.routes.insert(0, app.router.routes.pop())

    @app.post("/api/_testing/execution")
    def execution_fault(body: dict):
        fake.probe_results.clear()
        fake.execution_targets = body.get("targets") or [SYSTEM_MACHINE]
        for target in body.get("unreadable", []):
            fake.probe_results[target] = {
                "dataset": {
                    "status": "fail",
                    "code": "permission",
                    "message": "执行账号无法读取共享数据",
                }
            }
        return {"ok": True}

    app.router.routes.insert(0, app.router.routes.pop())

    print(f"Isolated test data: {folder}", flush=True)
    try:
        from contextlib import ExitStack
        with ExitStack() as stack:
            if args.antigravity:
                from tests.jira_agent.test_antigravity_executor import install_test_pack, local_peer
                acp = stack.enter_context(local_peer(folder, folder / "runtime.conf"))
                install_test_pack(fake.pack_root, acp)
            uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        fake.stop()
        if native:
            native.close()
        if evaluator:
            evaluator.stop()
        if learner:
            learner.stop()
        patch.undo()


if __name__ == "__main__":
    main()
