"""Wiki API endpoints: CRUD, pin, soft-delete, images, and role gates."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.modules.platform.public import (
    ALL_ROLES,
    get_db,
    has_capability,
    require_login,
    roles_for_tab,
)


@pytest.fixture()
def api(temp_db):
    app = create_app()
    current = {"user": {"username": "rm", "role": "RM", "display_name": "RM"}}

    def override_db():
        yield temp_db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[require_login] = lambda: current["user"]
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, lambda user: current.update(user=user)


def test_wiki_articles_crud_pin_ordering_and_soft_delete(api) -> None:
    client, _ = api

    first = client.post(
        "/api/platform/wiki/articles/save",
        json={"title": "普通文章", "body_md": "hello **wiki**", "pinned": False},
    )
    assert first.status_code == 200
    first_art = first.json()["article"]
    assert first_art["pinned"] is False

    second = client.post(
        "/api/platform/wiki/articles/save",
        json={"title": "置顶文章", "body_md": "# pinned", "pinned": True},
    )
    assert second.status_code == 200
    second_art = second.json()["article"]

    listed = client.get("/api/platform/wiki/articles")
    assert listed.status_code == 200
    rows = listed.json()["articles"]
    assert [row["id"] for row in rows] == [second_art["id"], first_art["id"]]
    assert "body_md" not in rows[0]
    assert "excerpt" in rows[0]

    updated = client.post(
        "/api/platform/wiki/articles/save",
        json={
            "id": first_art["id"],
            "title": "普通文章 v2",
            "body_md": "updated body",
            "pinned": False,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["article"]["title"] == "普通文章 v2"

    toggled = client.post(
        "/api/platform/wiki/articles/pin",
        json={"id": first_art["id"], "pinned": True},
    )
    assert toggled.status_code == 200
    assert toggled.json()["article"]["pinned"] is True

    fetched = client.get(f"/api/platform/wiki/articles/{first_art['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["article"]["body_md"] == "updated body"

    deleted = client.post("/api/platform/wiki/articles/delete", json={"id": second_art["id"]})
    assert deleted.status_code == 200

    after_list = client.get("/api/platform/wiki/articles").json()["articles"]
    assert [row["id"] for row in after_list] == [first_art["id"]]
    assert client.get(f"/api/platform/wiki/articles/{second_art['id']}").status_code == 404
    assert (
        client.post(
            "/api/platform/wiki/articles/pin",
            json={"id": second_art["id"], "pinned": False},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/platform/wiki/articles/delete",
            json={"id": second_art["id"]},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/platform/wiki/articles/save",
            json={"id": "wiki_missing", "title": "t", "body_md": "b"},
        ).status_code
        == 404
    )


def test_wiki_article_validation(api) -> None:
    client, _ = api
    assert (
        client.post(
            "/api/platform/wiki/articles/save",
            json={"title": "  ", "body_md": "x"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/platform/wiki/articles/save",
            json={"title": "a" * 161, "body_md": "x"},
        ).status_code
        == 400
    )


def test_wiki_images_upload_retrieval_and_validation(api) -> None:
    client, _ = api
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    uploaded = client.post(
        "/api/platform/wiki/images/upload",
        json={
            "filename": "paste.png",
            "content_type": "image/png",
            "content_base64": base64.b64encode(png_bytes).decode("ascii"),
        },
    )
    assert uploaded.status_code == 200
    img = uploaded.json()["image"]
    assert img["url"] == f"/api/platform/wiki/images/{img['id']}"
    assert img["bytes"] == len(png_bytes)

    fetched = client.get(img["url"])
    assert fetched.status_code == 200
    assert fetched.content == png_bytes
    assert fetched.headers["content-type"] == "image/png"
    assert fetched.headers["cache-control"] == "private, max-age=86400"

    assert client.get("/api/platform/wiki/images/wiki_img_missing").status_code == 404

    bad_mime = client.post(
        "/api/platform/wiki/images/upload",
        json={
            "filename": "bad.svg",
            "content_type": "image/svg+xml",
            "content_base64": base64.b64encode(b"<svg></svg>").decode("ascii"),
        },
    )
    assert bad_mime.status_code == 400

    empty_b64 = client.post(
        "/api/platform/wiki/images/upload",
        json={"filename": "empty.png", "content_type": "image/png", "content_base64": ""},
    )
    assert empty_b64.status_code == 400

    oversized = client.post(
        "/api/platform/wiki/images/upload",
        json={
            "filename": "huge.png",
            "content_type": "image/png",
            "content_base64": base64.b64encode(b"x" * (5 * 1024 * 1024 + 1)).decode("ascii"),
        },
    )
    assert oversized.status_code == 400


@pytest.mark.parametrize("role", ALL_ROLES)
def test_wiki_role_gates_across_all_roles(api, role: str) -> None:
    client, set_user = api
    created = client.post(
        "/api/platform/wiki/articles/save",
        json={"title": "Seeded", "body_md": "body", "pinned": False},
    ).json()["article"]
    img = client.post(
        "/api/platform/wiki/images/upload",
        json={
            "filename": "dot.png",
            "content_type": "image/png",
            "content_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii"),
        },
    ).json()["image"]

    set_user({"username": role.lower(), "role": role, "display_name": role})
    can_read = role in roles_for_tab("wiki")
    can_write = has_capability(role, "wiki.edit")

    assert client.get("/api/platform/wiki/articles").status_code == (200 if can_read else 403)
    assert client.get(f"/api/platform/wiki/articles/{created['id']}").status_code == (
        200 if can_read else 403
    )
    assert client.get(img["url"]).status_code == (200 if can_read else 403)

    assert client.post(
        "/api/platform/wiki/articles/save",
        json={"title": "Attempt", "body_md": "body", "pinned": False},
    ).status_code == (200 if can_write else 403)
    assert client.post(
        "/api/platform/wiki/articles/pin",
        json={"id": created["id"], "pinned": True},
    ).status_code == (200 if can_write else 403)
    assert client.post(
        "/api/platform/wiki/images/upload",
        json={
            "filename": "role.png",
            "content_type": "image/png",
            "content_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii"),
        },
    ).status_code == (200 if can_write else 403)
    assert client.post(
        "/api/platform/wiki/articles/delete", json={"id": created["id"]}
    ).status_code == (200 if can_write else 403)
