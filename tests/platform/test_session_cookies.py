from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core import runtime_config
from app.core.api.errors import register_error_handlers
from app.core.config import settings
from app.modules.platform.auth import repo as sessions_repo
from app.modules.platform.auth import router as auth
from app.modules.platform.auth import service as auth_service
from app.modules.platform.public import get_db, require_login


@pytest.fixture()
def cookie_site(tmp_path, temp_db, monkeypatch):
    conf = tmp_path / "cookies.conf"
    monkeypatch.setattr(settings, "runtime_conf_path", conf)
    auth_service.ensure_default_users(temp_db)
    temp_db.commit()
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(auth.router)
    app.dependency_overrides[get_db] = lambda: temp_db

    @app.get("/protected")
    def protected(user=Depends(require_login)):
        return {"username": user["username"]}

    with TestClient(app, base_url="http://same-host.test:8013") as client:
        yield client, conf, temp_db


def configure(path, name):
    path.write_text(f"[auth]\nSESSION_COOKIE_NAME = {name}\n")


@pytest.mark.parametrize("name", ["hpc_session", "hpc_session_8013"])
@pytest.mark.parametrize("ldap", [False, True])
def test_local_and_ldap_login_read_and_logout_use_one_cookie(cookie_site, monkeypatch, name, ldap):
    client, conf, conn = cookie_site
    if name != "hpc_session":
        configure(conf, name)
    if ldap:
        monkeypatch.setattr(auth_service.ldap_integration, "current_ldap_config", lambda: {})
        monkeypatch.setattr(
            auth_service.ldap_integration, "authenticate", lambda *a, **k: ("rm", "RM", [])
        )
    response = client.post(
        "/api/login/ldap" if ldap else "/api/login", json={"username": "rm", "password": "rm"}
    )
    assert response.status_code == 200
    assert set(response.cookies.keys()) == {name}
    token = response.cookies[name]
    header = response.headers["set-cookie"]
    assert "HttpOnly" in header and "Path=/" in header and "SameSite=strict" in header
    assert client.get("/api/platform/auth/me").json()["user"]["username"] == "rm"
    assert client.get("/protected").json() == {"username": "rm"}
    response = client.post("/api/platform/auth/logout")
    assert response.status_code == 200
    assert response.headers["set-cookie"].startswith(name + "=")
    assert "Max-Age=0" in response.headers["set-cookie"]
    assert sessions_repo.get_session(conn, token) is None
    assert client.get("/api/platform/auth/me").json() == {"user": None}
    assert client.get("/protected").status_code == 401


def test_configured_site_never_accepts_or_deletes_other_cookie_names(cookie_site):
    client, conf, conn = cookie_site
    configure(conf, "hpc_session_8013")
    own = client.post("/api/login", json={"username": "rm", "password": "rm"}).cookies[
        "hpc_session_8013"
    ]
    other = auth_service.login(conn, "qa", "qa")["token"]
    client.cookies.clear()
    foreign = f"hpc_session_8011={other}; hpc_session={other}"
    assert client.get("/api/platform/auth/me", headers={"Cookie": foreign}).json() == {"user": None}
    assert client.get("/protected", headers={"Cookie": foreign}).status_code == 401
    logout = client.post("/api/platform/auth/logout", headers={"Cookie": foreign})
    assert logout.headers["set-cookie"].startswith("hpc_session_8013=")
    assert sessions_repo.get_session(conn, other) is not None
    assert sessions_repo.get_session(conn, own) is not None

    mixed = {"Cookie": foreign + f"; hpc_session_8013={own}"}
    assert client.get("/api/platform/auth/me", headers=mixed).json()["user"]["username"] == "rm"
    assert client.get("/protected", headers=mixed).json() == {"username": "rm"}
    assert client.post("/api/platform/auth/logout", headers=mixed).status_code == 200
    assert sessions_repo.get_session(conn, own) is None
    assert sessions_repo.get_session(conn, other) is not None


def test_cookie_name_edits_apply_without_rebuilding_routes(cookie_site):
    client, conf, _ = cookie_site
    configure(conf, "hpc_session_8013")
    assert client.post("/api/login", json={"username": "rm", "password": "rm"}).status_code == 200
    configure(conf, "hpc_session_8011")
    assert client.get("/api/platform/auth/me").json() == {"user": None}
    response = client.post("/api/login", json={"username": "qa", "password": "qa"})
    assert set(response.cookies.keys()) == {"hpc_session_8011"}
    assert client.get("/protected").json() == {"username": "qa"}
    configure(conf, "hpc_session_8013")
    assert client.get("/protected").json() == {"username": "rm"}


def test_failed_login_does_not_replace_an_existing_cookie(cookie_site):
    client, conf, _ = cookie_site
    configure(conf, "hpc_session_8013")
    client.post("/api/login", json={"username": "rm", "password": "rm"})
    response = client.post("/api/login", json={"username": "rm", "password": "wrong"})
    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert client.get("/protected").json() == {"username": "rm"}


@pytest.mark.parametrize(
    "text",
    [
        "[auth]\n",
        "[auth]\nSESSION_COOKIE_NAME=\n",
        "[auth]\nCOOKIE_NAME=wrong-key\n",
        "[auth]\nSESSION_COOKIE_NAME=bad name\n",
        "[auth]\nSESSION_COOKIE_NAME=bad;name\n",
        "[auth]\nSESSION_COOKIE_NAME=bad/name\n",
        "[auth]\nSESSION_COOKIE_NAME=中文\n",
        "[auth]\nSESSION_COOKIE_NAME=__Host-session\n",
    ],
)
def test_explicit_invalid_cookie_config_fails_before_creating_a_session(cookie_site, text):
    client, conf, conn = cookie_site
    conf.write_text(text)
    with pytest.raises(runtime_config.ConfigError, match=r"\[auth\].*SESSION_COOKIE_NAME"):
        runtime_config.session_cookie_name()
    count = conn.execute("SELECT count(*) FROM sessions").fetchone()[0]
    response = client.post("/api/login", json={"username": "rm", "password": "rm"})
    assert response.status_code == 400
    assert "SESSION_COOKIE_NAME" in response.json()["error"]
    assert "set-cookie" not in response.headers
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == count
