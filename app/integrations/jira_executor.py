"""Compatibility shim — canonical module lives in ``app.integrations.agent_runtime.jira_executor``.

Retained permanently for ``deploy/jira-agent/bind_legacy_executors.py``.
"""

from __future__ import annotations

import sys as _sys
import types as _types

from app.integrations.agent_runtime import jira_executor as _impl


class _ModuleAlias(_types.ModuleType):
    def __getattr__(self, name: str):
        return getattr(_impl, name)

    def __setattr__(self, name: str, value) -> None:
        setattr(_impl, name, value)

    def __delattr__(self, name: str) -> None:
        delattr(_impl, name)

    def __dir__(self):
        return dir(_impl)


__all__ = [name for name in dir(_impl) if not name.startswith("__")]
_sys.modules[__name__].__class__ = _ModuleAlias
