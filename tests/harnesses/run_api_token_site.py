"""Isolated account-token UI/HTTP fixture; no real accounts or background jobs."""

import argparse
import os
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="api-token-preview-") as directory:
        root = Path(directory)
        os.environ.update(
            DB_PATH=str(root / "release.db"),
            RUNTIME_CONF_PATH=str(root / "missing.conf"),
            ADMIN_PASSWORD_FILE=str(root / "admin"),
            APP_INFO_SYNC_ENABLED="false",
        )
        import uvicorn
        from fastapi import FastAPI

        from app.core.api.errors import register_error_handlers
        from app.core.security.passwords import hash_password
        from app.db_registries import connect
        from app.main import _mount_static
        from app.modules.platform.auth import router as auth
        from app.modules.platform.auth import tokens_router as api_tokens
        from app.modules.release_lifecycle.apps import router as apps
        from app.modules.release_lifecycle.apps import router as state
        from app.modules.release_lifecycle.cicd import gate_router as release_gate
        from app.modules.release_lifecycle.cicd import gate_service as release_gate_service
        from app.modules.release_lifecycle.cicd import router as cicd
        from tests.conftest import seed_app, seed_cycle, seed_signup

        conn = connect(root / "release.db")
        for name, role in (
            ("token_owner", "Owner"),
            ("token_spd", "SPD"),
            ("token_guest", "Guest"),
        ):
            conn.execute(
                "INSERT INTO users(username,password_hash,role,display_name) VALUES (?,?,?,?)",
                (name, hash_password("test-password"), role, name),
            )
        conn.commit()
        release = seed_cycle(conn, name="3.10.2")
        app_id = seed_app(
            conn, git_url="hpc_token_fixture", commit_id="a" * 40, owners=["actual-app-owner"]
        )
        seed_signup(conn, release, app_id)
        release_gate_service.save_version(
            conn,
            release_gate.VersionWrite(maca_version="3.10.2.11", release_id=release),
            {"username": "rm", "role": "RM"},
        )
        conn.close()
        app = FastAPI()
        register_error_handlers(app)
        for router in (
            auth.router,
            api_tokens.router,
            apps.router,
            cicd.router,
            release_gate.router,
            state.router,
        ):
            app.include_router(router)
        _mount_static(app)
        uvicorn.run(app, host="0.0.0.0", port=args.port)


if __name__ == "__main__":
    main()
