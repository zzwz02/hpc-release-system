"""Wiki router — internal dev wiki CRUD."""

from __future__ import annotations

import base64
import sqlite3

from fastapi import APIRouter, Depends, Request, Response

from app.core.api.errors import NotFoundError
from app.modules.platform.deps import get_db, require_capability, require_tab_access
from app.modules.platform.wiki import service

router = APIRouter(prefix="/api/platform/wiki", tags=["wiki"])
require_wiki_access = require_tab_access("wiki", message="无权访问开发 WIKI")
require_wiki_edit = require_capability("wiki.edit", message="无权维护开发 WIKI")


def get_articles(
    user: dict = Depends(require_wiki_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    articles = service.list_articles(conn, role=user["role"])
    return {"articles": articles}


router.add_api_route("/articles", get_articles, methods=["GET"])


def get_article(
    article_id: str,
    user: dict = Depends(require_wiki_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    try:
        article = service.get_article(conn, article_id, role=user["role"])
    except KeyError as exc:
        raise NotFoundError("文章不存在") from exc
    return {"article": article}


router.add_api_route("/articles/{article_id}", get_article, methods=["GET"])


async def post_save_article(
    request: Request,
    user: dict = Depends(require_wiki_edit),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    body = await request.json()
    try:
        article = service.create_or_update_article(
            conn,
            article_id=body.get("id") or None,
            title=body.get("title", ""),
            body_md=body.get("body_md", ""),
            pinned=bool(body.get("pinned")),
            user=user["username"],
            role=user["role"],
        )
    except KeyError as exc:
        raise NotFoundError("文章不存在") from exc
    return {"ok": True, "article": article}


router.add_api_route("/articles/save", post_save_article, methods=["POST"])


async def post_pin_article(
    request: Request,
    user: dict = Depends(require_wiki_edit),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    body = await request.json()
    try:
        article = service.set_article_pinned(
            conn,
            body.get("id", ""),
            bool(body.get("pinned")),
            user=user["username"],
            role=user["role"],
        )
    except KeyError as exc:
        raise NotFoundError("文章不存在") from exc
    return {"ok": True, "article": article}


router.add_api_route("/articles/pin", post_pin_article, methods=["POST"])


async def post_delete_article(
    request: Request,
    user: dict = Depends(require_wiki_edit),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    body = await request.json()
    try:
        service.delete_article(
            conn,
            body.get("id", ""),
            user=user["username"],
            role=user["role"],
        )
    except KeyError as exc:
        raise NotFoundError("文章不存在") from exc
    return {"ok": True}


router.add_api_route("/articles/delete", post_delete_article, methods=["POST"])


async def post_upload_image(
    request: Request,
    user: dict = Depends(require_wiki_edit),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    body = await request.json()
    content_b64 = body.get("content_base64", "")
    if not content_b64:
        raise ValueError("content_base64 required")
    image = service.save_image(
        conn,
        content=base64.b64decode(content_b64),
        filename=body.get("filename", ""),
        content_type=body.get("content_type", ""),
        user=user["username"],
        role=user["role"],
    )
    return {"ok": True, "image": image}


router.add_api_route("/images/upload", post_upload_image, methods=["POST"])


def get_image(
    image_id: str,
    user: dict = Depends(require_wiki_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    try:
        image = service.get_image(conn, image_id, role=user["role"])
    except KeyError as exc:
        raise NotFoundError("图片不存在") from exc
    content: bytes = image["content"]
    headers = {
        "Content-Length": str(len(content)),
        "Cache-Control": "private, max-age=86400",
    }
    return Response(
        content=content,
        media_type=image["content_type"],
        headers=headers,
    )


router.add_api_route("/images/{image_id}", get_image, methods=["GET"])
