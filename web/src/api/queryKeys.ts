/**
 * Centralized, account-scoped TanStack Query key registry.
 *
 * Every authenticated query key starts with:
 *   [scope, auth?.username ?? "", auth?.role ?? "", ...]
 * so cached responses from one user/role can never be served to another.
 * `/api/state` is explicitly split into `summary` and `withActions` so
 * callers omitting `include_allowed_actions=1` never overwrite or read
 * action-enriched workbench snapshots.
 */

export interface AuthScope {
  username?: string | null;
  role?: string | null;
}

function scopeTuple(auth?: AuthScope | null): readonly [string, string] {
  return [auth?.username ?? "", auth?.role ?? ""] as const;
}

export const queryKeys = {
  coverage: {
    prefix: () => ["coverage-board"] as const,
    root: (auth?: AuthScope | null) => ["coverage-board", ...scopeTuple(auth)] as const,
  },

  state: {
    prefix: () => ["state"] as const,
    root: (auth?: AuthScope | null) => ["state", ...scopeTuple(auth)] as const,
    summary: (auth?: AuthScope | null, releaseId?: string) =>
      ["state", ...scopeTuple(auth), "summary", releaseId ?? ""] as const,
    withActions: (auth?: AuthScope | null, releaseId?: string) =>
      ["state", ...scopeTuple(auth), "with-actions", releaseId ?? ""] as const,
  },

  artifacts: {
    prefix: () => ["artifacts"] as const,
    root: (auth?: AuthScope | null, releaseId?: string) =>
      releaseId !== undefined
        ? (["artifacts", ...scopeTuple(auth), releaseId] as const)
        : (["artifacts", ...scopeTuple(auth)] as const),
    byKind: (auth: AuthScope | null | undefined, releaseId: string, kind: string) =>
      ["artifacts", ...scopeTuple(auth), releaseId, kind] as const,
    none: (auth?: AuthScope | null) =>
      ["artifacts", ...scopeTuple(auth), "none"] as const,
    testScope: (auth: AuthScope | null | undefined, releaseId: string) =>
      ["artifacts", ...scopeTuple(auth), releaseId, "test-scope"] as const,
  },

  appWorkbench: {
    detailRoot: (auth: AuthScope | null | undefined, appId: string) =>
      ["app-detail", ...scopeTuple(auth), appId] as const,
    detail: (auth: AuthScope | null | undefined, appId: string, infoId = 0) =>
      ["app-detail", ...scopeTuple(auth), appId, infoId] as const,
    history: (auth: AuthScope | null | undefined, appId: string) =>
      ["cicd", ...scopeTuple(auth), "requests", "app-workbench", "history", appId] as const,
    openSummary: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth), "requests", "app-workbench", "open-summary"] as const,
    signupRoot: (auth?: AuthScope | null) =>
      ["app-signup", ...scopeTuple(auth)] as const,
    signup: (auth: AuthScope | null | undefined, releaseId: string) =>
      ["app-signup", ...scopeTuple(auth), releaseId] as const,
    syncStatus: (auth?: AuthScope | null) =>
      ["app-info-sync-status", ...scopeTuple(auth)] as const,
  },

  qaReport: {
    root: (auth?: AuthScope | null) =>
      ["qa-report", ...scopeTuple(auth)] as const,
    detail: (auth: AuthScope | null | undefined, releaseId: string) =>
      ["qa-report", ...scopeTuple(auth), releaseId] as const,
    environmentPreview: (
      auth: AuthScope | null | undefined,
      reportId: number | string,
      environment: string,
    ) => ["qa-report", ...scopeTuple(auth), "environment-preview", reportId, environment] as const,
  },

  qaReports: {
    root: (auth?: AuthScope | null) =>
      ["qa-reports", ...scopeTuple(auth)] as const,
    list: (auth: AuthScope | null | undefined, releaseId: string, compareId = "") =>
      ["qa-reports", ...scopeTuple(auth), releaseId, compareId] as const,
  },

  qaTestCommands: {
    root: (auth?: AuthScope | null) =>
      ["qa-test-commands", ...scopeTuple(auth)] as const,
    byQuery: (auth: AuthScope | null | undefined, releaseId: string, hpcVersion: string) =>
      ["qa-test-commands", ...scopeTuple(auth), releaseId, hpcVersion] as const,
  },

  qaTestResults: {
    root: (auth: AuthScope | null | undefined, releaseId?: string) =>
      releaseId !== undefined
        ? (["qa-test-results", ...scopeTuple(auth), releaseId] as const)
        : (["qa-test-results", ...scopeTuple(auth)] as const),
    list: (
      auth: AuthScope | null | undefined,
      releaseId: string,
      search: string,
      appliedFilters: unknown,
      scope = "all",
    ) => ["qa-test-results", ...scopeTuple(auth), releaseId, search, appliedFilters, scope] as const,
  },

  dependencies: {
    root: (auth?: AuthScope | null) =>
      ["dependencies", ...scopeTuple(auth)] as const,
    development: (auth?: AuthScope | null) =>
      ["dependencies", ...scopeTuple(auth), "development"] as const,
    components: (auth?: AuthScope | null) =>
      ["dependencies", ...scopeTuple(auth), "components"] as const,
    conclusionsList: (auth?: AuthScope | null) =>
      ["dependencies", ...scopeTuple(auth), "conclusions", "list"] as const,
    conclusionsDetail: (auth: AuthScope | null | undefined, id: number) =>
      ["dependencies", ...scopeTuple(auth), "conclusions", "detail", id] as const,
  },

  lookup: {
    root: (auth?: AuthScope | null) =>
      ["lookup", ...scopeTuple(auth)] as const,
    releases: (auth?: AuthScope | null) =>
      ["lookup", ...scopeTuple(auth), "releases"] as const,
    release: (auth: AuthScope | null | undefined, releaseId: string) =>
      ["lookup", ...scopeTuple(auth), "release", releaseId] as const,
    latestRunning: (auth?: AuthScope | null) =>
      ["lookup", ...scopeTuple(auth), "latest-running"] as const,
  },

  cicd: {
    root: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth)] as const,
    config: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth), "config"] as const,
    tasks: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth), "tasks"] as const,
    history: (auth: AuthScope | null | undefined, taskId: number | string) =>
      ["cicd", ...scopeTuple(auth), "history", taskId] as const,
    requestsRoot: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth), "requests"] as const,
    pendingRequests: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth), "requests", "pending"] as const,
    pendingRequestsCount: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth), "requests", "pending", "count"] as const,
    recentRequests: (auth: AuthScope | null | undefined, sinceDays: number, onlyMine: boolean) =>
      ["cicd", ...scopeTuple(auth), "requests", "recent", sinceDays, onlyMine] as const,
    deliveriesRoot: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth), "deliveries"] as const,
    deliveries: (auth: AuthScope | null | undefined, status: string) =>
      ["cicd", ...scopeTuple(auth), "deliveries", status] as const,
    deliveriesPendingCount: (auth?: AuthScope | null) =>
      ["cicd", ...scopeTuple(auth), "deliveries", "pending-count"] as const,
  },

  releaseGate: {
    root: (auth?: AuthScope | null) =>
      ["release-gate", ...scopeTuple(auth)] as const,
  },

  cicdAgent: {
    root: (auth?: AuthScope | null) =>
      ["cicd-agent", ...scopeTuple(auth)] as const,
    failuresRoot: (auth?: AuthScope | null) =>
      ["cicd-agent", ...scopeTuple(auth), "failures"] as const,
    failures: (auth: AuthScope | null | undefined, filters: unknown, page: number) =>
      ["cicd-agent", ...scopeTuple(auth), "failures", filters, page] as const,
    filterOptionsRoot: (auth?: AuthScope | null) =>
      ["cicd-agent", ...scopeTuple(auth), "filter-options"] as const,
    filterOptions: (
      auth: AuthScope | null | undefined,
      recordState: string,
      dateFrom: string,
      dateTo: string,
    ) => ["cicd-agent", ...scopeTuple(auth), "filter-options", recordState, dateFrom, dateTo] as const,
    summaryRoot: (auth?: AuthScope | null) =>
      ["cicd-agent", ...scopeTuple(auth), "summary"] as const,
    summary: (auth: AuthScope | null | undefined, filters: unknown, group: string) =>
      ["cicd-agent", ...scopeTuple(auth), "summary", filters, group] as const,
    failureDetailRoot: (auth?: AuthScope | null, id?: number | string) =>
      id !== undefined
        ? (["cicd-agent", ...scopeTuple(auth), "failure-detail", id] as const)
        : (["cicd-agent", ...scopeTuple(auth), "failure-detail"] as const),
    failureDetail: (auth: AuthScope | null | undefined, id: number | string, recordState: string) =>
      ["cicd-agent", ...scopeTuple(auth), "failure-detail", id, recordState] as const,
    reproTasks: (auth: AuthScope | null | undefined, recordId: number | string) =>
      ["cicd-agent", ...scopeTuple(auth), "repro-tasks", recordId] as const,
    reproLogsRoot: (auth?: AuthScope | null) =>
      ["cicd-agent", ...scopeTuple(auth), "repro-logs"] as const,
    reproLogs: (auth: AuthScope | null | undefined, taskId: string) =>
      ["cicd-agent", ...scopeTuple(auth), "repro-logs", taskId] as const,
    reproLogRoot: (auth?: AuthScope | null) =>
      ["cicd-agent", ...scopeTuple(auth), "repro-log"] as const,
    reproLog: (auth: AuthScope | null | undefined, taskId: string, name: string, before: number) =>
      ["cicd-agent", ...scopeTuple(auth), "repro-log", taskId, name, before] as const,
    knownFaultRulesRoot: (auth?: AuthScope | null) =>
      ["cicd-agent", ...scopeTuple(auth), "known-fault-rules"] as const,
    knownFaultRules: (
      auth: AuthScope | null | undefined,
      scope: string,
      manager: boolean,
      includeDeleted: boolean,
    ) => ["cicd-agent", ...scopeTuple(auth), "known-fault-rules", scope, manager, includeDeleted] as const,
  },

  jiraAgent: {
    root: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth)] as const,
    conversations: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth), "conversations"] as const,
    conversation: (auth: AuthScope | null | undefined, id: string) =>
      ["jira-agent", ...scopeTuple(auth), "conversation", id] as const,
    issueSearchRoot: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth), "issue-search"] as const,
    issueSearch: (auth: AuthScope | null | undefined, query: string) =>
      ["jira-agent", ...scopeTuple(auth), "issue-search", query] as const,
    issue: (auth: AuthScope | null | undefined, issueKey: string) =>
      ["jira-agent", ...scopeTuple(auth), "issue", issueKey] as const,
    handledIssues: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth), "handled-issues"] as const,
    machines: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth), "machines"] as const,
    sshKeyInfo: (auth: AuthScope | null | undefined, agentGroup: string, executorBackend: string) =>
      ["jira-agent", ...scopeTuple(auth), "ssh-key-info", agentGroup, executorBackend] as const,
    modelDefaultsRoot: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth), "model-defaults"] as const,
    reviewDefaults: (auth: AuthScope | null | undefined, group: string, purpose: string) =>
      ["jira-agent", ...scopeTuple(auth), "review-defaults", group, purpose] as const,
    connectionsRoot: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth), "connections"] as const,
    connections: (auth: AuthScope | null | undefined, group: string, purpose = "") =>
      ["jira-agent", ...scopeTuple(auth), "connections", group, purpose] as const,
    executorsRoot: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth), "executors"] as const,
    executors: (auth: AuthScope | null | undefined, group: string) =>
      ["jira-agent", ...scopeTuple(auth), "executors", group] as const,
    modelsRoot: (auth?: AuthScope | null, group?: string) =>
      group !== undefined
        ? (["jira-agent", ...scopeTuple(auth), "models", group] as const)
        : (["jira-agent", ...scopeTuple(auth), "models"] as const),
    models: (
      auth: AuthScope | null | undefined,
      group: string,
      backend: string,
      conversationId: string,
      connectionId: string,
      review: boolean,
    ) => ["jira-agent", ...scopeTuple(auth), "models", group, backend, conversationId, connectionId, review] as const,
    defaultModelRoot: (auth?: AuthScope | null) =>
      ["jira-agent", ...scopeTuple(auth), "default-model"] as const,
    defaultModel: (auth: AuthScope | null | undefined, group: string) =>
      ["jira-agent", ...scopeTuple(auth), "default-model", group] as const,
  },

  jiraLearning: {
    root: (auth?: AuthScope | null) =>
      ["jira-learning", ...scopeTuple(auth)] as const,
    jobs: (auth: AuthScope | null | undefined, focusedIssueKey: string) =>
      ["jira-learning", ...scopeTuple(auth), "jobs", focusedIssueKey] as const,
    job: (auth: AuthScope | null | undefined, id: string) =>
      ["jira-learning", ...scopeTuple(auth), "job", id] as const,
    evidence: (auth: AuthScope | null | undefined, jobId: string, refs: unknown) =>
      ["jira-learning", ...scopeTuple(auth), "evidence", jobId, refs] as const,
    body: (auth: AuthScope | null | undefined, jobId: string, sourceId: string, offset: number) =>
      ["jira-learning", ...scopeTuple(auth), "body", jobId, sourceId, offset] as const,
    issues: (auth?: AuthScope | null) =>
      ["jira-learning", ...scopeTuple(auth), "issues"] as const,
    compare: (auth: AuthScope | null | undefined, proposalId: string, other: string) =>
      ["jira-learning", ...scopeTuple(auth), "compare", proposalId, other] as const,
    validations: (auth: AuthScope | null | undefined, jobId: string, revision: string | number) =>
      ["jira-learning", ...scopeTuple(auth), "validations", jobId, revision] as const,
    validationSuites: (auth?: AuthScope | null) =>
      ["jira-learning", ...scopeTuple(auth), "validation-suites"] as const,
  },

  jiraTesting: {
    root: (auth?: AuthScope | null) =>
      ["jira-testing", ...scopeTuple(auth)] as const,
    cases: (auth?: AuthScope | null) =>
      ["jira-testing", ...scopeTuple(auth), "cases"] as const,
    caseDetail: (auth: AuthScope | null | undefined, id: string) =>
      ["jira-testing", ...scopeTuple(auth), "case", id] as const,
    suites: (auth?: AuthScope | null) =>
      ["jira-testing", ...scopeTuple(auth), "suites"] as const,
    importSource: (auth: AuthScope | null | undefined, conversationId: string) =>
      ["jira-testing", ...scopeTuple(auth), "import", conversationId] as const,
    evidence: (
      auth: AuthScope | null | undefined,
      conversationId: string,
      evaluationId?: string,
    ) => ["jira-testing", ...scopeTuple(auth), "evidence", conversationId, evaluationId ?? ""] as const,
    evaluations: (
      auth: AuthScope | null | undefined,
      conversationId: string,
      evaluationId?: string,
    ) => ["jira-testing", ...scopeTuple(auth), "evaluations", conversationId, evaluationId ?? ""] as const,
    skillCandidate: (auth: AuthScope | null | undefined, candidateId: string) =>
      ["jira-testing", ...scopeTuple(auth), "skill-candidate", candidateId] as const,
  },

  mcp: {
    root: (auth?: AuthScope | null) =>
      ["mcp", ...scopeTuple(auth)] as const,
    info: (auth?: AuthScope | null) =>
      ["mcp", ...scopeTuple(auth), "info"] as const,
    tokens: (auth?: AuthScope | null) =>
      ["mcp", ...scopeTuple(auth), "tokens"] as const,
    stats: (
      auth: AuthScope | null | undefined,
      days: number,
      username: string,
      tokenId: string,
      includeZhawu: boolean,
    ) => ["mcp", ...scopeTuple(auth), "stats", days, username, tokenId, includeZhawu] as const,
    logs: (auth: AuthScope | null | undefined, filters: unknown) =>
      ["mcp", ...scopeTuple(auth), "logs", filters] as const,
    permissions: (auth?: AuthScope | null) =>
      ["mcp", ...scopeTuple(auth), "permissions"] as const,
  },

  weeklyReport: {
    root: (auth?: AuthScope | null) =>
      ["weekly-report", ...scopeTuple(auth)] as const,
    weeks: (auth?: AuthScope | null) =>
      ["weekly-report", ...scopeTuple(auth), "weeks"] as const,
    week: (auth: AuthScope | null | undefined, weekKey: string) =>
      ["weekly-report", ...scopeTuple(auth), "week", weekKey] as const,
    jobs: (auth?: AuthScope | null) =>
      ["weekly-report", ...scopeTuple(auth), "jobs"] as const,
    job: (auth: AuthScope | null | undefined, jobId: string) =>
      ["weekly-report", ...scopeTuple(auth), "job", jobId] as const,
    members: (auth?: AuthScope | null) =>
      ["weekly-report", ...scopeTuple(auth), "members"] as const,
  },

  autoWeeklyReport: {
    root: (auth?: AuthScope | null) =>
      ["auto-weekly", ...scopeTuple(auth)] as const,
    defaults: (auth?: AuthScope | null) =>
      ["auto-weekly", ...scopeTuple(auth), "defaults"] as const,
    reports: (auth?: AuthScope | null) =>
      ["auto-weekly", ...scopeTuple(auth), "reports"] as const,
    jobs: (auth?: AuthScope | null) =>
      ["auto-weekly", ...scopeTuple(auth), "jobs"] as const,
    checkpoints: (auth?: AuthScope | null) =>
      ["auto-weekly", ...scopeTuple(auth), "checkpoints"] as const,
    schedule: (auth?: AuthScope | null) =>
      ["auto-weekly", ...scopeTuple(auth), "schedule"] as const,
    report: (auth: AuthScope | null | undefined, selected: string) =>
      ["auto-weekly", ...scopeTuple(auth), "report", selected] as const,
    memberReport: (auth: AuthScope | null | undefined, reportId: string, username: string) =>
      ["auto-weekly", ...scopeTuple(auth), "report", reportId, "member", username.toLowerCase()] as const,
  },

  wiki: {
    root: (auth?: AuthScope | null) =>
      ["wiki", ...scopeTuple(auth)] as const,
    articles: (auth?: AuthScope | null) =>
      ["wiki", ...scopeTuple(auth), "articles"] as const,
    article: (auth: AuthScope | null | undefined, id: string) =>
      ["wiki", ...scopeTuple(auth), "article", id] as const,
  },

  admin: {
    root: (auth?: AuthScope | null) =>
      ["admin", ...scopeTuple(auth)] as const,
    users: (auth?: AuthScope | null) =>
      ["admin", ...scopeTuple(auth), "users"] as const,
    apiTokens: (auth?: AuthScope | null) =>
      ["admin", ...scopeTuple(auth), "account-api-tokens"] as const,
  },

  notifications: {
    root: (auth?: AuthScope | null) =>
      ["notifications", ...scopeTuple(auth)] as const,
    cicd: (auth?: AuthScope | null) =>
      ["notifications", ...scopeTuple(auth), "cicd"] as const,
    dingtalkBinding: (auth?: AuthScope | null) =>
      ["notifications", ...scopeTuple(auth), "dingtalk-binding"] as const,
    failurePreference: (auth?: AuthScope | null) =>
      ["notifications", ...scopeTuple(auth), "failure-preference"] as const,
  },
} as const;
