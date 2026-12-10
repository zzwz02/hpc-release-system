"""Pure token generation, hashing, and display prefix/hint helpers."""

from __future__ import annotations

import hashlib
import secrets


def generate_token(prefix: str = "", nbytes: int = 32) -> str:
    """Generate a URL-safe random token with an optional prefix."""
    return f"{prefix}{secrets.token_urlsafe(nbytes)}"


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest of a raw bearer/API/MCP token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_prefix(token: str, prefix: str = "", visible: int = 6) -> str:
    """Return a non-secret leading prefix for token display (e.g. MCP tokens)."""
    return token[: len(prefix) + max(visible, 0)]


def token_hint(token: str, prefix: str = "", tail: int = 6) -> str:
    """Return a non-secret masked hint like ``rsapi_...abc123``."""
    suffix = token[-tail:] if tail > 0 else ""
    return f"{prefix}...{suffix}"
