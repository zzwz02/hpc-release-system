"""Authorized file downloads, artifact previews, and disk-backed ZIP archives."""

from __future__ import annotations

import codecs
from pathlib import Path, PurePosixPath
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from app.core.api.errors import ApiError
from app.core.db.registries import open_jira_agent_db
from app.modules.jira_agent.conversations import views
from app.modules.jira_agent.conversations.repo import machine_repo, turn_repo

PREVIEW_BYTES = 1024 * 1024
CODE_LANGUAGES = {
    "c": "c",
    "h": "c",
    "cc": "cpp",
    "c++": "cpp",
    "cpp": "cpp",
    "cxx": "cpp",
    "hpp": "cpp",
    "hh": "cpp",
    "cu": "cpp",
    "cuh": "cpp",
    "py": "python",
    "js": "javascript",
    "jsx": "javascript",
    "ts": "typescript",
    "tsx": "typescript",
    "sh": "bash",
    "bash": "bash",
    "json": "json",
    "yaml": "yaml",
    "yml": "yaml",
    "patch": "diff",
    "diff": "diff",
    "cmake": "cmake",
    "rs": "rust",
    "go": "go",
}


def file_for_download(user: dict, conversation_id: str, file_id: str) -> tuple[Path, str]:
    conn = open_jira_agent_db()
    try:
        views.get_visible(conn, user, conversation_id)
        record = machine_repo.get_file(conn, file_id)
    finally:
        conn.close()
    if record is None or record["conversation_id"] != conversation_id or not record["local_path"]:
        raise ApiError(404, "文件不存在或不可下载")
    path = Path(record["local_path"])
    if not path.is_file():
        raise ApiError(404, "文件已不存在")
    return path, record["name"]


def preview(user: dict, conversation_id: str, file_id: str) -> dict:
    path, name = file_for_download(user, conversation_id, file_id)
    with path.open("rb") as stream:
        raw = stream.read(PREVIEW_BYTES + 1)
    truncated = len(raw) > PREVIEW_BYTES
    raw = raw[:PREVIEW_BYTES]
    result = {
        "name": name,
        "kind": "binary",
        "language": "",
        "text": "",
        "truncated": truncated,
    }
    if b"\x00" in raw or any(b < 9 or 13 < b < 32 for b in raw):
        return result
    try:
        text = codecs.getincrementaldecoder("utf-8")("strict").decode(raw, final=not truncated)
    except UnicodeError:
        return result
    suffix = name.rsplit(".", 1)[-1].lower()
    language = CODE_LANGUAGES.get(suffix, "")
    kind = "markdown" if suffix in {"md", "markdown"} else "code" if language else "text"
    return {**result, "kind": kind, "text": text, "language": language}


def artifact_zip(user: dict, turn_id: str) -> tuple[SpooledTemporaryFile, str]:
    conn = open_jira_agent_db()
    archive = SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        turn = turn_repo.get_turn(conn, turn_id)
        if not turn:
            raise ApiError(404, "轮次不存在")
        conversation = views.get_visible(conn, user, turn["conversation_id"])
        files = [
            f
            for f in machine_repo.list_files(conn, conversation["id"])
            if f["turn_id"] == turn_id and f["source"] == "artifact"
        ]
        if not files:
            raise ApiError(404, "本轮没有产物")
        if turn["delivery_status"] not in ("", "complete"):
            raise ApiError(409, "产物尚未收齐，请先重试回收")
        names: set[str] = set()
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as zip_file:
            for file in files:
                path, name = file_for_download(user, conversation["id"], file["id"])
                relative = PurePosixPath(file["remote_path"] or name)
                if relative.is_absolute() or ".." in relative.parts:
                    relative = PurePosixPath(name)
                arcname = str(relative)
                if arcname in names:
                    arcname = file["id"] + "/" + arcname
                names.add(arcname)
                zip_file.write(path, arcname)
        archive.seek(0)
        return archive, f"{conversation['issue_key']}-round-{turn['seq']}-artifacts.zip"
    except BaseException:
        archive.close()
        raise
    finally:
        conn.close()
