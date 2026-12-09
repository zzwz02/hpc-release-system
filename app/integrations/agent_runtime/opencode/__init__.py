"""OpenCode native HTTP/PTY client, adapted to the website's execution events.

No model or filesystem proxy is installed on the execution host. Authentication
must be provisioned for this backend; browser cookies are never imported. The
native HTTP contract is pinned to the AI Factory 1.18.30 pilot. In particular,
result files, not assistant prose or /file/content, carry deliverable bytes.
"""

from __future__ import annotations

from .client import OpenCodeClient
from .files import _READ_FILE_HELPER, _SNAPSHOT_HELPER, OpenCodeFileError
from .pty import _COMMAND_HELPER, _MAX_BYTES
from .turns import _POLL_SECONDS, _default_effort, _variant_names

__all__ = [
    "OpenCodeClient",
    "OpenCodeFileError",
    "_COMMAND_HELPER",
    "_MAX_BYTES",
    "_POLL_SECONDS",
    "_READ_FILE_HELPER",
    "_SNAPSHOT_HELPER",
    "_default_effort",
    "_variant_names",
]
