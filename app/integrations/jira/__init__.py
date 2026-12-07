"""Jira integration package — re-exports client, issue, comment, attachment, and dispatch APIs."""

from __future__ import annotations

from .attachments import (  # noqa: F401
    download_attachment,
    find_agent_attachment,
    upload_agent_attachment,
)
from .client import (  # noqa: F401
    DISPATCH_COMPONENT,
    DISPATCH_ISSUE_TYPE,
    DISPATCH_PROJECT,
    DISPATCH_SUBTASK_TYPE,
    ESTIMATED_ETA_FIELD,
    EXPECTED_ETA_FIELD,
    _person,
    _read_config,
    _request,
    _require_config,
    agent_username,
    browse_url,
    load_config,
    owner_qa_reporter_group,
)
from .comments import (  # noqa: F401
    add_comment,
    find_agent_comment,
)
from .dispatch import (  # noqa: F401
    build_description,
    compute_title,
    create_issue,
    register_legacy_db_lookup,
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
    get_issue,
    get_issue_activity,
    get_issue_snapshot,
    normalize_issue_key,
    search_issues,
    visible_project_keys,
)
