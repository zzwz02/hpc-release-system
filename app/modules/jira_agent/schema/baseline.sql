-- Baseline DDL for jira_agent_tasks.db (40 tables: 39 jira_agent + notification_receipts)

CREATE TABLE IF NOT EXISTS jira_agent_model_defaults (
    agent_group TEXT PRIMARY KEY,
    executor_backend TEXT NOT NULL,
    model_provider TEXT NOT NULL,
    model TEXT NOT NULL,
    effort TEXT NOT NULL,
    connection_id TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_agent_issue_locks (
    issue_key TEXT PRIMARY KEY COLLATE NOCASE,
    reason TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    turn_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_agent_connections (
    id TEXT NOT NULL,
    agent_group TEXT NOT NULL,
    name TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    config_json TEXT NOT NULL,
    token_ciphertext TEXT NOT NULL,
    revision INTEGER NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (agent_group, id),
    UNIQUE (agent_group, endpoint)
);

CREATE TABLE IF NOT EXISTS jira_agent_conversations (
    id TEXT PRIMARY KEY,
    issue_key TEXT NOT NULL,
    issue_summary TEXT NOT NULL DEFAULT '',
    agent_group TEXT NOT NULL,
    owner TEXT NOT NULL,
    created_by TEXT NOT NULL,
    thread_id TEXT NOT NULL DEFAULT '',
    workspace TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    close_reason TEXT NOT NULL DEFAULT ''
        CHECK (close_reason IN ('', 'superseded', 'new_conversation')),
    thread_archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT NOT NULL DEFAULT '',
    executor_binding_json TEXT NOT NULL DEFAULT '',
    execution_config_json TEXT NOT NULL DEFAULT '',
    execution_snapshot_json TEXT NOT NULL DEFAULT '',
    machine TEXT NOT NULL DEFAULT '',
    model_provider TEXT NOT NULL DEFAULT '',
    machine_used TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL DEFAULT 'jira'
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_agent_conversations_open_issue
    ON jira_agent_conversations(issue_key) WHERE status = 'open';

CREATE INDEX IF NOT EXISTS idx_jira_agent_conversations_owner
    ON jira_agent_conversations(owner, updated_at DESC);

CREATE TABLE IF NOT EXISTS jira_agent_turns (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL
        REFERENCES jira_agent_conversations(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    trigger TEXT NOT NULL CHECK (trigger IN ('handover', 'followup')),
    created_by TEXT NOT NULL,
    input_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued' CHECK (
        status IN ('queued', 'running', 'completed', 'failed', 'cancelled', 'interrupted')
    ),
    codex_turn_id TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '',
    conclusion TEXT NOT NULL DEFAULT '',
    comment_status TEXT NOT NULL DEFAULT ''
        CHECK (comment_status IN ('', 'pending', 'posted', 'failed')),
    comment_id TEXT NOT NULL DEFAULT '',
    comment_body TEXT NOT NULL DEFAULT '',
    comment_error TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    execution_snapshot_json TEXT NOT NULL DEFAULT '',
    machines_used_json TEXT NOT NULL DEFAULT '[]',
    post_comment INTEGER NOT NULL DEFAULT 1,
    model TEXT NOT NULL DEFAULT '',
    effort TEXT NOT NULL DEFAULT '',
    recovery_attempts INTEGER NOT NULL DEFAULT 0,
    retry_pending INTEGER NOT NULL DEFAULT 0,
    failure_kind TEXT NOT NULL DEFAULT '',
    resume_from TEXT NOT NULL DEFAULT '',
    delivery_status TEXT NOT NULL DEFAULT ''
        CHECK (delivery_status IN ('', 'collecting', 'incomplete', 'complete')),
    delivery_errors_json TEXT NOT NULL DEFAULT '[]',
    UNIQUE (conversation_id, seq)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_agent_turns_active
    ON jira_agent_turns(conversation_id) WHERE status IN ('queued', 'running');

CREATE INDEX IF NOT EXISTS idx_jira_agent_turns_status_created
    ON jira_agent_turns(status, created_at);

CREATE TABLE IF NOT EXISTS jira_agent_comment_publications (
    turn_id TEXT PRIMARY KEY REFERENCES jira_agent_turns(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('ready', 'sending', 'uncertain', 'rejected', 'posted')),
    comment_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    manual INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS jira_agent_comment_drafts (
    turn_id TEXT PRIMARY KEY REFERENCES jira_agent_turns(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready',
    error TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    selected_files_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS jira_agent_comment_revisions (
    turn_id TEXT NOT NULL REFERENCES jira_agent_turns(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    source TEXT NOT NULL,
    body TEXT NOT NULL,
    file_ids_json TEXT NOT NULL,
    editor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (turn_id, revision)
);

CREATE TABLE IF NOT EXISTS jira_agent_events (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL
        REFERENCES jira_agent_conversations(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL DEFAULT '',
    seq INTEGER NOT NULL,
    rev INTEGER NOT NULL,
    item_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (conversation_id, seq)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_agent_events_item
    ON jira_agent_events(conversation_id, item_id) WHERE item_id != '';

CREATE INDEX IF NOT EXISTS idx_jira_agent_events_rev
    ON jira_agent_events(conversation_id, rev);

CREATE TABLE IF NOT EXISTS jira_agent_files (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL
        REFERENCES jira_agent_conversations(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL CHECK (direction IN ('input', 'output')),
    source TEXT NOT NULL CHECK (source IN ('jira', 'upload', 'artifact')),
    source_ref TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    local_path TEXT NOT NULL DEFAULT '',
    remote_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jira_agent_files_conversation
    ON jira_agent_files(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS jira_agent_comment_uploads (
    turn_id TEXT NOT NULL REFERENCES jira_agent_turns(id) ON DELETE CASCADE,
    file_id TEXT NOT NULL REFERENCES jira_agent_files(id),
    name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'ready',
    attachment_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (turn_id, file_id)
);

CREATE TABLE IF NOT EXISTS jira_agent_machines (
    id TEXT PRIMARY KEY,
    agent_group TEXT NOT NULL,
    ssh_target TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (agent_group, ssh_target)
);

CREATE TABLE IF NOT EXISTS jira_agent_preflights (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    agent_group TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    execution_json TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    key_sessions_json TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    expires_at REAL NOT NULL,
    created_at TEXT NOT NULL,
    request_id TEXT NOT NULL DEFAULT '',
    submission_hash TEXT NOT NULL DEFAULT '',
    consumed_by TEXT NOT NULL DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_preflight_submission
    ON jira_agent_preflights(username, request_id) WHERE request_id != '';

CREATE TABLE IF NOT EXISTS jira_agent_key_claims (
    session_id TEXT PRIMARY KEY,
    preflight_id TEXT NOT NULL REFERENCES jira_agent_preflights(id)
);

CREATE TABLE IF NOT EXISTS jira_agent_usage (
    conversation_id TEXT NOT NULL REFERENCES jira_agent_conversations(id) ON DELETE CASCADE,
    thread_id TEXT NOT NULL,
    remote_turn_id TEXT NOT NULL,
    usage_json TEXT NOT NULL,
    finalized INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (conversation_id, thread_id)
);

CREATE TABLE IF NOT EXISTS jira_learning_jobs (
    id TEXT PRIMARY KEY,
    issue_key TEXT NOT NULL,
    agent_group TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    parent_job_id TEXT NOT NULL DEFAULT '',
    revision_of_proposal_id TEXT NOT NULL DEFAULT '',
    revision_feedback_json TEXT NOT NULL DEFAULT '[]',
    knowledge_sha256 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'collecting', 'running', 'completed', 'failed')),
    source_path TEXT NOT NULL DEFAULT '',
    source_sha256 TEXT NOT NULL DEFAULT '',
    acquisition_status TEXT NOT NULL DEFAULT '',
    thread_id TEXT NOT NULL DEFAULT '',
    codex_turn_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    repository_json TEXT NOT NULL DEFAULT '{}',
    executor_binding_json TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    request_id TEXT NOT NULL DEFAULT '',
    request_hash TEXT NOT NULL DEFAULT '',
    repository_only INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    cancelled_at TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_jira_learning_jobs_status
    ON jira_learning_jobs(status, created_at);

CREATE TABLE IF NOT EXISTS jira_learning_turns (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jira_learning_jobs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    trigger TEXT NOT NULL CHECK (trigger IN ('initial', 'followup')),
    created_by TEXT NOT NULL,
    input_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    codex_turn_id TEXT NOT NULL DEFAULT '',
    response_text TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    revision_ids_json TEXT NOT NULL DEFAULT '[]',
    cancelled_at TEXT NOT NULL DEFAULT '',
    UNIQUE (job_id, seq)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_learning_turn_queued
    ON jira_learning_turns(job_id) WHERE status = 'queued';

CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_learning_turn_running
    ON jira_learning_turns(job_id) WHERE status = 'running';

CREATE INDEX IF NOT EXISTS idx_jira_learning_turns_queue
    ON jira_learning_turns(status, created_at);

CREATE TABLE IF NOT EXISTS jira_learning_events (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jira_learning_jobs(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL REFERENCES jira_learning_turns(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jira_learning_events_job
    ON jira_learning_events(job_id, seq);

CREATE UNIQUE INDEX IF NOT EXISTS uq_jira_learning_event_item
    ON jira_learning_events(job_id, item_id) WHERE item_id != '';

CREATE TABLE IF NOT EXISTS jira_learning_proposals (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jira_learning_jobs(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    target_path TEXT NOT NULL,
    proposed_text TEXT NOT NULL,
    patch_text TEXT NOT NULL DEFAULT '',
    applicability TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    limitations TEXT NOT NULL,
    validation TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'needs_revision', 'published')),
    published_commit TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    material_gaps_json TEXT NOT NULL DEFAULT '[]',
    evidence_notes_json TEXT NOT NULL DEFAULT '[]',
    files_json TEXT NOT NULL DEFAULT '[]',
    dependencies_json TEXT NOT NULL DEFAULT '{}',
    base_commit TEXT NOT NULL DEFAULT '',
    repository_ref TEXT NOT NULL DEFAULT '',
    previous_id TEXT NOT NULL DEFAULT '',
    superseded_by TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    warnings_json TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_jira_learning_proposals_job
    ON jira_learning_proposals(job_id);

CREATE TABLE IF NOT EXISTS jira_learning_reviews (
    id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL REFERENCES jira_learning_proposals(id) ON DELETE CASCADE,
    reviewer TEXT NOT NULL,
    decision TEXT NOT NULL
        CHECK (decision IN ('approved', 'rejected', 'needs_revision', 'published')),
    note TEXT NOT NULL DEFAULT '',
    commit_sha TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_learning_members (
    job_id TEXT NOT NULL REFERENCES jira_learning_jobs(id) ON DELETE CASCADE,
    issue_key TEXT NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY (job_id, issue_key)
);

CREATE INDEX IF NOT EXISTS idx_learning_member_issue
    ON jira_learning_members(issue_key, job_id);

CREATE TABLE IF NOT EXISTS jira_learning_validations (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jira_learning_jobs(id) ON DELETE CASCADE,
    suite_id TEXT NOT NULL,
    proposal_ids_json TEXT NOT NULL,
    purpose TEXT NOT NULL,
    note TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_learning_issues (
    issue_key TEXT NOT NULL,
    agent_group TEXT NOT NULL,
    issue_json TEXT NOT NULL,
    added_by TEXT NOT NULL,
    added_at TEXT NOT NULL,
    PRIMARY KEY (issue_key, agent_group)
);

CREATE TABLE IF NOT EXISTS jira_learning_deployments (
    id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL REFERENCES jira_learning_proposals(id),
    target TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('succeeded', 'failed')),
    note TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_learning_deployment_events (
    id TEXT PRIMARY KEY,
    agent_group TEXT NOT NULL,
    target TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('succeeded', 'failed')),
    note TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_learning_deployment_commit
    ON jira_learning_deployment_events(agent_group, commit_sha);

CREATE TABLE IF NOT EXISTS jira_skill_uploads (
    id TEXT PRIMARY KEY,
    agent_group TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    filename TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    comparison_json TEXT NOT NULL DEFAULT '{}',
    job_id TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS jira_skill_updates (
    id TEXT PRIMARY KEY,
    target TEXT NOT NULL,
    agent_group TEXT NOT NULL,
    backend TEXT NOT NULL,
    connection_id TEXT NOT NULL,
    before_id TEXT NOT NULL,
    after_id TEXT NOT NULL,
    status TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    candidate_id TEXT NOT NULL DEFAULT '',
    target_name TEXT NOT NULL DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_skill_update_active
    ON jira_skill_updates(target) WHERE status = 'updating';

CREATE TABLE IF NOT EXISTS jira_skill_candidates (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    agent_group TEXT NOT NULL,
    proposals_json TEXT NOT NULL,
    pack_json TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    review_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS jira_review_defaults (
    agent_group TEXT NOT NULL,
    purpose TEXT NOT NULL,
    config_json TEXT NOT NULL,
    revision INTEGER NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (agent_group, purpose)
);

CREATE TABLE IF NOT EXISTS jira_test_cases (
    id TEXT PRIMARY KEY,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_test_versions (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES jira_test_cases(id),
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    input_json TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    criteria TEXT NOT NULL,
    reference TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (case_id, version)
);

CREATE TABLE IF NOT EXISTS jira_test_batches (
    id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES jira_test_versions(id),
    config_json TEXT NOT NULL,
    pack_json TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_test_runs (
    conversation_id TEXT PRIMARY KEY REFERENCES jira_agent_conversations(id),
    batch_id TEXT NOT NULL REFERENCES jira_test_batches(id),
    ordinal INTEGER NOT NULL,
    UNIQUE (batch_id, ordinal)
);

CREATE TABLE IF NOT EXISTS jira_test_reviews (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES jira_test_runs(conversation_id),
    decision TEXT NOT NULL CHECK (
        decision IN ('pass', 'partial', 'fail', 'environment', 'platform', 'cancelled', 'unknown')
    ),
    note TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_test_builtins (
    key TEXT PRIMARY KEY,
    case_id TEXT NOT NULL UNIQUE REFERENCES jira_test_cases(id),
    applied_hash TEXT NOT NULL,
    available_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_test_suites (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    config_json TEXT NOT NULL,
    user_json TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jira_test_suite_items (
    suite_id TEXT NOT NULL REFERENCES jira_test_suites(id),
    case_id TEXT NOT NULL REFERENCES jira_test_cases(id),
    version_id TEXT NOT NULL REFERENCES jira_test_versions(id),
    batch_id TEXT NOT NULL DEFAULT '',
    ordinal INTEGER NOT NULL,
    PRIMARY KEY (suite_id, case_id)
);

CREATE TABLE IF NOT EXISTS jira_test_evaluations (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES jira_test_runs(conversation_id),
    status TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    material_json TEXT NOT NULL DEFAULT '{}',
    material_hash TEXT NOT NULL DEFAULT '',
    evidence_key TEXT NOT NULL DEFAULT '',
    config_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    thread_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    retry_count INTEGER NOT NULL DEFAULT 0,
    retry_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS jira_test_evaluation_run
    ON jira_test_evaluations(conversation_id);

CREATE TABLE IF NOT EXISTS jira_test_review_links (
    review_id TEXT PRIMARY KEY REFERENCES jira_test_reviews(id),
    evaluation_id TEXT NOT NULL,
    evidence_key TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_receipts (
    event_key TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL
);
