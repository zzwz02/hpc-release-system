"""Platform LLM settings service — UI configuration, connectivity test, and runtime provider."""

from __future__ import annotations

import sqlite3
from typing import Any
from urllib.parse import urlsplit

from app.core import runtime_config
from app.core.api.errors import DomainValidationError
from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.db.sqlite import transaction
from app.core.timeutil import beijing_timestamp
from app.integrations import llm
from app.modules.platform.admin.audit_repo import log_audit
from app.modules.platform.llm import repo


def _mask(value: str) -> str:
    value = value or ""
    if not value:
        return ""
    if len(value) <= 4:
        return "*" * len(value)
    return ("*" * max(4, len(value) - 4))[:12] + value[-4:]


def _validate_base_url(base_url: str) -> str:
    cleaned = (base_url or "").strip()
    if not cleaned:
        raise DomainValidationError("请填写 BASE_URL")
    try:
        parsed = urlsplit(cleaned)
        valid = (
            parsed.scheme in ("http", "https")
            and bool(parsed.netloc)
            and bool(parsed.hostname)
            and not any(ch.isspace() for ch in cleaned)
        )
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise DomainValidationError("BASE_URL 必须是有效的 HTTP/HTTPS 地址")
    return cleaned.rstrip("/")


def _validate_model(model: str) -> str:
    cleaned = (model or "").strip()
    if not cleaned:
        raise DomainValidationError("请填写 MODEL")
    return cleaned


def _stored_state(conn: sqlite3.Connection) -> dict[str, str]:
    row = repo.get_llm_settings(conn)
    if row is None:
        return {
            "base_url": "",
            "model": "",
            "api_key": "",
            "updated_at": "",
            "updated_by": "",
        }
    return {
        "base_url": str(row.get("base_url") or ""),
        "model": str(row.get("model") or ""),
        "api_key": str(row.get("api_key") or ""),
        "updated_at": str(row.get("updated_at") or ""),
        "updated_by": str(row.get("updated_by") or ""),
    }


def _resolve_api_key(
    conn: sqlite3.Connection,
    *,
    base_url: str,
    api_key: str | None,
    clear_api_key: bool,
) -> tuple[str, bool]:
    current = _stored_state(conn)
    current_key = current["api_key"]
    if clear_api_key:
        return "", bool(current_key)
    if api_key is not None and api_key.strip():
        new_key = api_key.strip()
        return new_key, new_key != current_key
    # Reuse stored key only when keeping the same endpoint base URL.
    if current["base_url"] and base_url.rstrip("/") == current["base_url"].rstrip("/"):
        return current_key, False
    return "", bool(current_key)


def get_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return the saved shared LLM settings for the Platform Config UI."""
    state = _stored_state(conn)
    base_url = state["base_url"]
    model = state["model"]
    api_key = state["api_key"]
    via_proxy = False
    if base_url:
        try:
            via_proxy = llm.proxy_for(base_url) is not None
        except runtime_config.ConfigError:
            via_proxy = False
    return {
        "configured": bool(base_url and model),
        "base_url": base_url,
        "model": model,
        "has_api_key": bool(api_key),
        "api_key_mask": _mask(api_key),
        "via_proxy": via_proxy,
        "updated_at": state["updated_at"],
        "updated_by": state["updated_by"],
    }


def save_settings(
    conn: sqlite3.Connection,
    *,
    base_url: str,
    model: str,
    api_key: str | None,
    clear_api_key: bool,
    user: str,
    role: str,
) -> dict[str, Any]:
    """Save shared LLM settings into SQLite (plaintext) and record an audit entry."""
    clean_url = _validate_base_url(base_url)
    clean_model = _validate_model(model)
    effective_key, key_changed = _resolve_api_key(
        conn,
        base_url=clean_url,
        api_key=api_key,
        clear_api_key=clear_api_key,
    )
    ts = beijing_timestamp()
    with transaction(conn):
        repo.save_llm_settings(
            conn,
            base_url=clean_url,
            model=clean_model,
            api_key=effective_key,
            updated_at=ts,
            updated_by=user,
        )
        log_audit(
            conn,
            f"更新通用大模型配置：{clean_model}",
            ts=ts,
            user=user,
            role=role,
            event="llm_settings",
            detail={
                "base_url": clean_url,
                "model": clean_model,
                "has_api_key": bool(effective_key),
                "api_key_changed": key_changed,
            },
        )
    return get_settings(conn)


def test_settings(
    conn: sqlite3.Connection,
    *,
    base_url: str,
    model: str,
    api_key: str | None,
    clear_api_key: bool,
) -> dict[str, Any]:
    """Test connectivity against a draft or saved LLM configuration outside DB transactions."""
    clean_url = _validate_base_url(base_url)
    clean_model = _validate_model(model)
    effective_key, _ = _resolve_api_key(
        conn,
        base_url=clean_url,
        api_key=api_key,
        clear_api_key=clear_api_key,
    )
    try:
        result = llm.test_connection(
            base_url=clean_url,
            model=clean_model,
            api_key=effective_key,
        )
    except (
        llm.LLMConfigError,
        llm.LLMCallError,
        llm.LLMTimeoutError,
        runtime_config.ConfigError,
    ) as exc:
        return {
            "ok": False,
            "error": str(exc),
            "message": str(exc),
            "latency_ms": None,
            "model": clean_model,
            "via_proxy": False,
        }
    route = "代理" if result["via_proxy"] else "直连"
    return {
        "ok": True,
        "message": f"连接测试通过（{result['latency_ms']} ms · {route}）",
        "latency_ms": result["latency_ms"],
        "model": result["model"],
        "via_proxy": result["via_proxy"],
    }


def load_runtime_config() -> dict[str, str] | None:
    """Runtime config provider registered into app.integrations.llm."""
    if not settings.db_path.exists():
        return None
    conn = open_main_db(settings.db_path)
    try:
        row = repo.get_llm_settings(conn)
    finally:
        conn.close()
    if row is None or not (row.get("base_url") or row.get("model")):
        return None
    return {
        "BASE_URL": str(row.get("base_url") or ""),
        "MODEL": str(row.get("model") or ""),
        "API_KEY": str(row.get("api_key") or ""),
    }
