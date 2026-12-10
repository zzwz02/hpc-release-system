-- AI Tools subsystem baseline schema (10 tables in release_system.db).

CREATE TABLE IF NOT EXISTS weekly_report_weeks (
    week_key TEXT PRIMARY KEY,
    week_start TEXT NOT NULL,
    week_end TEXT NOT NULL,
    report_date TEXT NOT NULL,
    xlsx_name TEXT NOT NULL DEFAULT '',
    xlsx_size INTEGER NOT NULL DEFAULT 0,
    uploaded_by TEXT NOT NULL DEFAULT '',
    uploaded_at TEXT NOT NULL DEFAULT '',
    analyzed_by TEXT NOT NULL DEFAULT '',
    analyzed_at TEXT NOT NULL DEFAULT '',
    active_hours INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS weekly_report_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    week_key TEXT NOT NULL REFERENCES weekly_report_weeks(week_key) ON DELETE CASCADE,
    person TEXT NOT NULL,
    sheet_date TEXT NOT NULL DEFAULT '',
    problem TEXT NOT NULL,
    item TEXT NOT NULL DEFAULT '',
    jira_key TEXT NOT NULL DEFAULT '',
    jira_status TEXT NOT NULL DEFAULT '',
    assignee TEXT NOT NULL DEFAULT '',
    last_updated TEXT NOT NULL DEFAULT '',
    last_updater TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_weekly_report_findings_week
    ON weekly_report_findings(week_key, person);

CREATE TABLE IF NOT EXISTS weekly_report_members (
    sheet TEXT PRIMARY KEY,
    jira_username TEXT NOT NULL DEFAULT '',
    skip INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS weekly_report_items (
    sheet TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    items_json TEXT NOT NULL,
    PRIMARY KEY (sheet, text_sha256)
);

CREATE TABLE IF NOT EXISTS auto_weekly_reports (
    id TEXT PRIMARY KEY,
    jira_group TEXT NOT NULL,
    since TEXT NOT NULL,
    until TEXT NOT NULL,
    report_date TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    markdown TEXT NOT NULL,
    notes TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    llm_json TEXT NOT NULL DEFAULT '{}',
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_auto_weekly_reports_date
    ON auto_weekly_reports(jira_group, report_date);

-- report_date is always Friday, so it identifies one ISO week across groups.
-- Upgrade earlier per-run records, retaining the newest result of each week
-- before enforcing the one-report-per-week invariant.
DELETE FROM auto_weekly_reports AS older
WHERE EXISTS (
    SELECT 1 FROM auto_weekly_reports AS newer
    WHERE newer.report_date = older.report_date
      AND (newer.created_at > older.created_at
           OR (newer.created_at = older.created_at AND newer.rowid > older.rowid))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_auto_weekly_reports_week
    ON auto_weekly_reports(report_date);

-- MCP server (AI助手 → MCP): personal access tokens, client sessions
-- and one log row per connection / tool call / attachment download.
CREATE TABLE IF NOT EXISTS mcp_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL DEFAULT '',
    revoked_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_mcp_tokens_user ON mcp_tokens(username);

CREATE TABLE IF NOT EXISTS mcp_tool_permissions (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    revision INTEGER NOT NULL,
    grants_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_guest_jira_writers (
    username TEXT NOT NULL PRIMARY KEY REFERENCES users(username) ON DELETE CASCADE,
    jira_write_all INTEGER NOT NULL DEFAULT 0 CHECK (jira_write_all IN (0, 1))
);

CREATE TRIGGER IF NOT EXISTS mcp_guest_jira_write_role_change
AFTER UPDATE OF role ON users
WHEN OLD.role = 'Guest' AND NEW.role <> 'Guest'
BEGIN
    DELETE FROM mcp_guest_jira_writers WHERE username = OLD.username;
END;

CREATE TABLE IF NOT EXISTS mcp_sessions (
    id TEXT PRIMARY KEY,
    token_id INTEGER NOT NULL,
    username TEXT NOT NULL,
    client_name TEXT NOT NULL DEFAULT '',
    client_version TEXT NOT NULL DEFAULT '',
    protocol_version TEXT NOT NULL DEFAULT '',
    -- The client's declared capabilities (JSON); "elicitation" means the
    -- client can show a server-requested confirmation to the user.
    client_capabilities TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    verified_at TEXT NOT NULL DEFAULT '',
    ended_at TEXT NOT NULL DEFAULT ''
);

-- Generic on purpose so new tools need no schema change:
--   kind      connection | tool | download | <future kinds>
--   category  the tool's feature area (jira, ...), declared by the tool
--   target_type / target  the object acted on (jira_issue / MC3-1)
--   extra_json  tool-specific fields (counts, ids) that stats may group on later
CREATE TABLE IF NOT EXISTS mcp_call_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    username TEXT NOT NULL,
    token_id INTEGER,
    session_id TEXT NOT NULL DEFAULT '',
    client_name TEXT NOT NULL DEFAULT '',
    client_version TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    tool TEXT NOT NULL DEFAULT '',
    target_type TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    args_json TEXT NOT NULL DEFAULT '',
    extra_json TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    result_summary TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_mcp_call_logs_created ON mcp_call_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_mcp_call_logs_user ON mcp_call_logs(username, created_at);
CREATE INDEX IF NOT EXISTS idx_mcp_call_logs_tool ON mcp_call_logs(category, tool, created_at);
