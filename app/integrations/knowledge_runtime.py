"""Compatibility re-export — canonical implementation lives in ``app.modules.jira_agent``.

Retained permanently for ``deploy/jira-agent/build_opencode_pack.py``.
"""

from __future__ import annotations

from app.modules.jira_agent.public import opencode_files  # noqa: F401

__all__ = ["opencode_files"]
