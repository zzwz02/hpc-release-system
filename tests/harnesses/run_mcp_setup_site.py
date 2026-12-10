"""Isolated website for the MCP console browser tests; no external integrations."""

import argparse
import os
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mcp-setup-site-") as temporary:
        folder = Path(temporary)
        os.environ.update(
            DB_PATH=str(folder / "main.db"),
            ADMIN_PASSWORD_FILE=str(folder / "admin"),
            RUNTIME_CONF_PATH=str(folder / "site.conf"),
            ASSISTANT_DATABASE_URL=f"sqlite:///{folder}/assistant.db",
            JIRA_AGENT_DATABASE_URL=f"sqlite:///{folder}/agent.db",
            JIRA_AGENT_DATA_DIR=str(folder / "data"),
            JIRA_AGENT_RUNNER_ENABLED="false",
            JIRA_LEARNING_RUNNER_ENABLED="false",
            JIRA_TESTING_RUNNER_ENABLED="false",
        )
        (folder / "site.conf").write_text("[site]\nPUBLIC_BASE_URL = https://different.example\n")
        import datetime as dt

        import uvicorn

        from app.core.config import settings
        from app.core.security.passwords import hash_password
        from app.core.timeutil import beijing_now, beijing_timestamp
        from app.db_registries import connect
        from app.main import create_app
        from app.modules.ai_tools.mcp import repo as mcp_repo
        from app.modules.ai_tools.mcp import service as mcp_service

        conn = connect(settings.db_path)
        conn.execute(
            "INSERT INTO users(username,password_hash,role,display_name) VALUES (?,?,?,?)",
            ("mcp_setup_test", hash_password("test-password"), "Owner", "MCP setup test"),
        )
        conn.execute(
            "INSERT INTO users(username,password_hash,role,display_name) VALUES (?,?,?,?)",
            ("mcp_guest_test", hash_password("test-password"), "Guest", "MCP Guest test"),
        )
        conn.execute(
            "INSERT INTO users(username,password_hash,role,display_name) VALUES (?,?,?,?)",
            ("mcp_rm_test", hash_password("test-password"), "RM", "MCP RM test"),
        )
        conn.execute(
            "INSERT INTO users(username,password_hash,role,display_name) VALUES (?,?,?,?)",
            ("zhawu", hash_password("test-password"), "Owner", "Zhawu usage test"),
        )
        conn.commit()
        now = beijing_now()
        rm_token = mcp_service.create_token(
            conn, {"username": "mcp_rm_test"}, "mcp_rm_test-browser-usage"
        )
        for offset in (4, 2, 0):
            ts = (now - dt.timedelta(days=offset)).strftime("%Y-%m-%d 10:00:00")
            entry = {
                "created_at": ts,
                "username": "mcp_rm_test",
                "token_id": rm_token["id"],
                "kind": "tool",
                "category": "jira",
                "tool": "jira_search",
                "status": "ok",
            }
            for _ in range(17):
                mcp_repo.insert_log(conn, entry)
        zhawu_token = mcp_service.create_token(conn, {"username": "zhawu"}, "zhawu-browser-usage")
        zhawu_entry = {
            "created_at": beijing_timestamp(),
            "username": "zhawu",
            "token_id": zhawu_token["id"],
            "kind": "tool",
            "category": "jira",
            "tool": "jira_search",
            "status": "error",
        }
        for _ in range(2):
            mcp_repo.insert_log(conn, zhawu_entry)
        conn.commit()
        conn.close()
        uvicorn.run(create_app(), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
