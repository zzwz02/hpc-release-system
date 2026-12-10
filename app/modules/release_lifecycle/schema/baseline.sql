-- Release lifecycle schema baseline (21 tables in release_system.db).
-- Post-ALTER indexes/triggers (idx_qa_test_reports_release, qa_test_reports_delete_results,
-- idx_cicd_tasks_app_id_unique, idx_official_versions_app_release) are ensured by
-- reconcile_baseline() after tolerant column migrations on legacy databases.

CREATE TABLE IF NOT EXISTS release_build_versions (
    maca_version TEXT PRIMARY KEY,
    release_id TEXT NOT NULL REFERENCES releases(id),
    enabled INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS apps (
    id TEXT PRIMARY KEY,
    git_url TEXT NOT NULL DEFAULT '',
    git_branch TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL DEFAULT 'import',
    created_at TEXT NOT NULL DEFAULT '',
    cicd_repo_type TEXT NOT NULL DEFAULT '',
    cicd_community_artifact TEXT NOT NULL DEFAULT '',
    cicd_build_image TEXT NOT NULL DEFAULT '',
    cicd_test_timeout TEXT NOT NULL DEFAULT '',
    cicd_notes TEXT NOT NULL DEFAULT '',
    -- running | stopped; changed only when a CICD status request takes effect
    cicd_status TEXT NOT NULL DEFAULT 'running',
    -- Optional Owner profile (not a release prerequisite)
    official_name TEXT NOT NULL DEFAULT '',
    app_type TEXT NOT NULL DEFAULT '',
    official_url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    doc_target TEXT NOT NULL DEFAULT 'manual',
    owners_json TEXT NOT NULL DEFAULT '[]',
    doc_json TEXT NOT NULL DEFAULT '{}',
    community_json TEXT NOT NULL DEFAULT '{}',
    sanity_json TEXT NOT NULL DEFAULT '{}',
    test_docs_json TEXT NOT NULL DEFAULT '[]',
    -- app_info auto-sync state
    sync_head_commit TEXT NOT NULL DEFAULT '',
    sync_checked_at TEXT NOT NULL DEFAULT '',
    sync_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS releases (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    signup_deadline TEXT NOT NULL DEFAULT '',
    qa_deadline TEXT NOT NULL DEFAULT '',
    release_date TEXT NOT NULL DEFAULT '',
    released_locked INTEGER NOT NULL DEFAULT 0,
    released_locked_at TEXT NOT NULL DEFAULT '',
    released_locked_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT ''
);

-- Every app_info.json content seen for an App (deduplicated by hash).
CREATE TABLE IF NOT EXISTS app_info_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id TEXT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    commit_id TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL,
    fetched_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_app_info_versions_app
    ON app_info_versions(app_id, id);

-- Components an App declares in app_info ``app_dependency``.
-- ``apps`` without any row and without a declaration are "未声明".
CREATE TABLE IF NOT EXISTS app_dependencies (
    app_id TEXT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    component TEXT NOT NULL,
    PRIMARY KEY (app_id, component)
);

-- Monthly environment entered by RM (component/version rows).
CREATE TABLE IF NOT EXISTS cycle_environment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id TEXT NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    component TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    sort INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS base_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id TEXT NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    image TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);

-- One signup per (release, app). Withdrawn rows are reused on re-signup.
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id TEXT NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    app_id TEXT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'active',
    base_image_id INTEGER REFERENCES base_images(id) ON DELETE SET NULL,
    target_version TEXT NOT NULL DEFAULT '',
    planned_features TEXT NOT NULL DEFAULT '',
    actual_delivery TEXT NOT NULL DEFAULT '',
    known_issues TEXT NOT NULL DEFAULT '',
    locked_version_id INTEGER REFERENCES app_info_versions(id),
    excluded_tests_json TEXT NOT NULL DEFAULT '[]',
    qa_status TEXT NOT NULL DEFAULT 'not_checked',
    qa_note TEXT NOT NULL DEFAULT '',
    build_locked INTEGER NOT NULL DEFAULT 0 CHECK (build_locked IN (0, 1)),
    build_lock_revision INTEGER NOT NULL DEFAULT 0,
    build_lock_updated_at TEXT NOT NULL DEFAULT '',
    build_lock_updated_by TEXT NOT NULL DEFAULT '',
    deliverable_image TEXT NOT NULL DEFAULT '',
    deliverable_digest TEXT NOT NULL DEFAULT '',
    deliverable_commit TEXT NOT NULL DEFAULT '',
    deliverable_images_json TEXT NOT NULL DEFAULT '[]',
    result TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT '',
    UNIQUE (release_id, app_id)
);
CREATE INDEX IF NOT EXISTS idx_entries_app ON entries(app_id);
CREATE INDEX IF NOT EXISTS idx_entries_digest ON entries(deliverable_digest);

-- QA approval for app_info changes that widen a signed-up entry's scope
-- after the signup deadline.
CREATE TABLE IF NOT EXISTS scope_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
    base_version_id INTEGER NOT NULL REFERENCES app_info_versions(id),
    target_version_id INTEGER NOT NULL REFERENCES app_info_versions(id),
    additions_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    decided_by TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL DEFAULT '',
    decision_note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_scope_requests_entry
    ON scope_requests(entry_id, status);

-- One final publication per App/cycle. Current official is selected by cycle date.
CREATE TABLE IF NOT EXISTS official_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id TEXT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    release_id TEXT NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    entry_id INTEGER REFERENCES entries(id) ON DELETE SET NULL,
    version TEXT NOT NULL DEFAULT '',
    app_info_version_id INTEGER REFERENCES app_info_versions(id),
    image TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL DEFAULT '',
    released_at TEXT NOT NULL,
    images_json TEXT NOT NULL DEFAULT '[]',
    test_manifest_json TEXT
);

CREATE TABLE IF NOT EXISTS artifacts (
    release_id TEXT NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    content TEXT NOT NULL,
    final INTEGER NOT NULL DEFAULT 0,
    generated_at TEXT NOT NULL,
    PRIMARY KEY (release_id, kind)
);

CREATE TABLE IF NOT EXISTS qa_logs (
    release_id TEXT PRIMARY KEY REFERENCES releases(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    content BLOB,
    storage_path TEXT NOT NULL DEFAULT '',
    uploaded_at TEXT NOT NULL,
    uploaded_by TEXT NOT NULL
);

-- One current QA workbook per cycle (environment sheets untouched),
-- and its test configurations. Old unassigned files are read until replaced.
CREATE TABLE IF NOT EXISTS qa_test_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id TEXT REFERENCES releases(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    content BLOB NOT NULL,
    environments_json TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    uploaded_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS qa_test_results (
    result_key TEXT PRIMARY KEY,
    report_id INTEGER NOT NULL REFERENCES qa_test_reports(id),
    data_json TEXT NOT NULL,
    image_reference TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_qa_test_results_report ON qa_test_results(report_id);
CREATE INDEX IF NOT EXISTS idx_qa_test_results_history_key
ON qa_test_results(json_extract(data_json, '$.historical_result_key'));

-- Component validations are independent of monthly release QA results.
CREATE TABLE IF NOT EXISTS component_compatibility_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    component TEXT NOT NULL,
    component_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    UNIQUE(component, component_version)
);
CREATE TABLE IF NOT EXISTS component_compatibility_apps (
    report_id INTEGER NOT NULL REFERENCES component_compatibility_reports(id) ON DELETE CASCADE,
    app_id TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    qa_status TEXT NOT NULL DEFAULT '' CHECK(qa_status IN ('', 'pass', 'fail')),
    qa_comment TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(report_id, app_id)
);

-- The latest AI analysis of a release's QA log, kept until it is
-- reviewed (QA statuses saved), discarded, or the log is replaced.
CREATE TABLE IF NOT EXISTS qa_ai_suggestions (
    release_id TEXT PRIMARY KEY REFERENCES releases(id) ON DELETE CASCADE,
    log_filename TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL,
    analyzed_by TEXT NOT NULL DEFAULT '',
    analyzed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS release_schedule (
    id TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    branch_cut_at TEXT NOT NULL DEFAULT '',
    release_at TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS cicd_tasks (
    id TEXT PRIMARY KEY,
    app_name TEXT NOT NULL,
    app_id TEXT REFERENCES apps(id) ON DELETE SET NULL,
    app_version TEXT NOT NULL DEFAULT '',
    repo_type TEXT NOT NULL DEFAULT 'git',
    repo_name TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    build_product TEXT NOT NULL DEFAULT '[]',
    community_artifact TEXT NOT NULL DEFAULT '[]',
    build_image TEXT NOT NULL DEFAULT '',
    test_timeout INTEGER NOT NULL DEFAULT 40,
    owner_username TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Running',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Legacy lookup index; current runtime derives task-shaped rows from apps.
CREATE INDEX IF NOT EXISTS idx_cicd_tasks_repo
    ON cicd_tasks(repo_name, branch);

CREATE TABLE IF NOT EXISTS cicd_task_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    app_id TEXT REFERENCES apps(id) ON DELETE CASCADE,
    request_type TEXT NOT NULL DEFAULT 'create',
    payload TEXT NOT NULL DEFAULT '{}',
    submitter TEXT NOT NULL,
    submitter_display TEXT NOT NULL DEFAULT '',
    submitted_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewer TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL DEFAULT '',
    review_note TEXT NOT NULL DEFAULT '',
    is_self_approved INTEGER NOT NULL DEFAULT 0,
    approval_mode TEXT NOT NULL DEFAULT 'immediate',
    delivery_status TEXT NOT NULL DEFAULT '',
    jira_id TEXT NOT NULL DEFAULT '',
    jira_auto_created INTEGER NOT NULL DEFAULT 0,
    delivered_by TEXT NOT NULL DEFAULT '',
    delivered_at TEXT NOT NULL DEFAULT '',
    returned_reason TEXT NOT NULL DEFAULT '',
    returned_at TEXT NOT NULL DEFAULT '',
    -- Historical rows may say 'release_decision_sync' (removed workflow)
    origin TEXT NOT NULL DEFAULT 'cicd_workbench'
);

CREATE INDEX IF NOT EXISTS idx_cicd_task_requests_task_id
    ON cicd_task_requests(task_id);

CREATE TABLE IF NOT EXISTS cicd_notifications (
    username TEXT NOT NULL,
    last_visited_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (username)
);
