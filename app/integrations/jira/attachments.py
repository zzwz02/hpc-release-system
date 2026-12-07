"""Jira attachment download, upload, and SHA-256 reconciliation."""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
import uuid
from urllib.parse import quote

from .client import _require_config as _client_require_config
from .issues import get_issue as _issues_get_issue


def _require_config():
    pkg = sys.modules.get(__package__ or "")
    fn = (
        getattr(pkg, "_require_config", _client_require_config)
        if pkg is not None
        else _client_require_config
    )
    return fn()


def _pkg_get_issue():
    pkg = sys.modules.get(__package__ or "")
    return getattr(pkg, "get_issue", _issues_get_issue) if pkg is not None else _issues_get_issue


def _pkg_download():
    pkg = sys.modules.get(__package__ or "")
    return (
        getattr(pkg, "download_attachment", download_attachment)
        if pkg is not None
        else download_attachment
    )


def download_attachment(
    content_url: str,
    *,
    max_bytes: int = 50 * 1024 * 1024,
    timeout_seconds: float = 120,
) -> bytes:
    """Download attachment bytes; only URLs under the configured JIRA base."""
    cfg = _require_config()
    if not content_url.startswith(cfg["BASE_URL"] + "/"):
        raise ValueError("附件地址不属于配置的 JIRA")
    req = urllib.request.Request(content_url, method="GET")
    req.add_header("Authorization", f"Bearer {cfg['TOKEN']}")
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"附件超过 {max_bytes // (1024 * 1024)}MB，未下载")
    return data


def upload_agent_attachment(issue_key: str, filename: str, data: bytes) -> str:
    """Upload one reviewed artifact. A lost response must be reconciled before retry."""
    cfg = _require_config()
    boundary = "jira-" + uuid.uuid4().hex
    safe_name = filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
    prefix = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    payload = prefix + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        cfg["BASE_URL"] + f"/rest/api/2/issue/{quote(issue_key, safe='')}/attachments",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {cfg['TOKEN']}",
            "X-Atlassian-Token": "no-check",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as response:
        result = json.loads(response.read(1024 * 1024))
    if not isinstance(result, list) or len(result) != 1 or not result[0].get("id"):
        raise ValueError("JIRA 未返回附件 ID，上传结果待核对")
    return str(result[0]["id"])


def find_agent_attachment(issue_key: str, filename: str, sha256: str) -> str:
    matches = [a for a in _pkg_get_issue()(issue_key)["attachments"] if a["filename"] == filename]
    if len(matches) > 1:
        raise ValueError("发现同名附件，需要人工核对")
    if not matches:
        return ""
    attachment = matches[0]
    if hashlib.sha256(_pkg_download()(attachment["content_url"])).hexdigest() != sha256:
        raise ValueError("JIRA 同名附件内容不匹配，需要人工核对")
    return attachment["id"]
