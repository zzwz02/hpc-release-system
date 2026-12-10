"""Jira integration package — re-exports client, issue, comment, attachment, and formatting APIs."""

from __future__ import annotations

from .attachments import (  # noqa: F401
    download_attachment,
    find_agent_attachment,
    upload_agent_attachment,
)
from .client import (  # noqa: F401
    _person,
    _read_config,
    _request,
    _require_config,
    browse_url,
    load_config,
    request_json,
)
from .comments import (  # noqa: F401
    add_comment,
    find_agent_comment,
)
from .formatting import (  # noqa: F401
    _MONOSPACE,
    _outside_macros,
    format_jira_comment,
    jira_monospace_spacing,
)
from .issues import (  # noqa: F401
    JiraQueryError,
    _issue_data,
    account_can_browse,
    assignee_name,
    create_issue,
    get_issue,
    get_issue_snapshot,
    normalize_issue_key,
    search_issues,
    visible_project_keys,
)
