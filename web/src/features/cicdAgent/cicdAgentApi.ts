import { apiFetch, apiGet, apiPost, apiPostNdjson } from "../../api/http";

export const CICD_AGENT_FAILURES_KEY = ["cicd-agent", "failures"] as const;
export const CICD_AGENT_FILTER_OPTIONS_KEY = ["cicd-agent", "filter-options"] as const;
export const CICD_AGENT_SUMMARY_KEY = ["cicd-agent", "summary"] as const;

export type FailureRecordState = "active" | "trashed" | "deleted";
export type FailureRecordView = Exclude<FailureRecordState, "deleted">;
export type FailureLifecycleAction = "trash" | "restore" | "purge";

export function jiraReportRestriction(record: FailureRecordListItem, username: string): string {
  if (record.record_state && record.record_state !== "active") return "回收站记录不能上报 JIRA 故障";
  if (record.record_source === "release_gate") return "Release 准入记录不支持上报 JIRA 故障";
  if (!username || record.code_owner?.toLowerCase() !== username.toLowerCase()) return "仅当前记录的 Code Owner 可上报 JIRA 故障";
  if (!record.official_name) return "记录缺少 APP 名称，请联系 RM 核实";
  if (record.record_source !== "test_case_result" && !record.normalized_stage && !record.failed_stage) return "记录缺少失败阶段，请联系 RM 核实";
  return "";
}

export interface FailureBatchLifecycleResponse {
  results: { id: number; success: boolean; status_code: number; error?: string | null }[];
  succeeded: number;
  failed: number;
}

export interface FailureLifecycleResponse {
  id: number;
  record_state: FailureRecordState;
  record_state_updated_by: string | null;
  record_state_updated_at: string | null;
  record_state_reason: string | null;
}

export interface FailureRecordFilters {
  record_state?: FailureRecordView;
  date_from?: string;
  date_to?: string;
  job_name?: string;
  job_type?: string;
  normalized_stage?: string;
  owner_role?: string;
  code_owner?: string;
  owner_account?: string;
  official_name?: string;
  app_version?: string;
  git_url?: string;
  git_branch?: string;
  maca_project?: string;
  maca_version?: string;
  arch?: string;
  chip?: string;
  failure_category?: string;
  matched_rule_id?: string;
  confidence?: string;
  need_human_review?: boolean;
  responsibility_status?: string;
  pending_rm_review?: boolean;
  has_repro?: boolean;
  notification_status?: string;
  keyword?: string;
}

export interface FailureRecordListItem {
  id: number;
  record_source?: "pipeline_diagnosis" | "test_case_result" | "release_gate";
  record_state?: FailureRecordState;
  record_state_updated_by?: string | null;
  record_state_updated_at?: string | null;
  record_state_reason?: string | null;
  job_name: string;
  build_number: number;
  build_url?: string | null;
  result?: string | null;
  failed_stage?: string | null;
  normalized_stage?: string | null;
  job_type?: string | null;
  build_type?: string | null;
  arch?: string | null;
  maca_project?: string | null;
  maca_version?: string | null;
  chip?: string | null;
  owner_role?: string | null;
  code_owner?: string | null;
  owner_account?: string | null;
  official_name?: string | null;
  app_version?: string | null;
  git_url?: string | null;
  git_branch?: string | null;
  failure_category?: string | null;
  matched_rule_id?: string | null;
  confidence?: string | null;
  need_human_review?: boolean;
  reason_summary?: string | null;
  key_error_snippet?: string | null;
  action_suggestion?: string | null;
  final_owner_account?: string | null;
  final_owner_role?: string | null;
  final_reason_summary?: string | null;
  final_action_suggestion?: string | null;
  responsibility_status?: string | null;
  responsibility_status_label?: string | null;
  responsibility_updated_by?: string | null;
  responsibility_updated_at?: string | null;
  responsibility_note?: string | null;
  known_fault?: { state: string; name?: string; rule_id?: number; revision?: number; applied_at?: string;
    config?: { root_team?: string; provisional?: boolean; jira_id?: string; summary?: string };
    evidence?: { source: string; quotes: string[]; coverage?: string; matched_count?: number; total_abnormal?: number; unmatched_quotes?: string[] }; rules?: { id: number; revision: number; name: string }[] } | null;
  pending_rm_review?: boolean;
  review_sources?: string[];
  repro_review_state?: "none" | "running" | "pending_review" | "reviewed" | "exception" | "stale" | "cancelled";
  repro_manual_review?: boolean;
  latest_repro_task_id?: string | null;
  effective_owner_account?: string | null;
  effective_owner_role?: string | null;
  effective_reason_summary?: string | null;
  effective_action_suggestion?: string | null;
  notification_status?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface FailureResponsibilityEvent {
  id: number;
  failure_id: number;
  event_type: string;
  actor: string;
  actor_role?: string | null;
  from_status?: string | null;
  to_status?: string | null;
  previous_owner_account?: string | null;
  previous_owner_role?: string | null;
  new_owner_account?: string | null;
  new_owner_role?: string | null;
  feedback_type?: string | null;
  suggested_owner_account?: string | null;
  suggested_owner_role?: string | null;
  reason?: string | null;
  evidence?: string | null;
  created_at: string;
}

export interface TestCaseAnalysisRequest {
  ecc_state: string;
  chip: string;
  arch: string;
  platform: string;
  image_alias: string;
  name: string;
  image: string;
  reanalyze?: boolean;
}

interface CaseLogLine {
  line: number;
  text: string;
}

export interface TestCaseAnalysis {
  status: "analyzed" | "analyzing" | "evidence_only" | "insufficient_evidence";
  binding: {
    platform: string;
    ecc_state: string;
    agent_host: string | null;
    step_id: string | null;
    step_log_url: string | null;
    console_url: string;
  };
  summary: string;
  uncertainty: string;
  evidence: CaseLogLine[];
  log_excerpt: CaseLogLine[];
  truncated: boolean;
  archive_status?: "not_archived" | "pending" | "capturing" | "retry" | "complete" | "partial" | "unavailable" | "expired";
  archived_at?: string | null;
  evidence_source?: "archive" | "jenkins";
  capture_note?: string | null;
  analyzed_at?: string;
  has_new_evidence?: boolean;
  analysis_in_progress?: boolean;
  refresh_error?: string | null;
  timeout_events?: Array<{ step_id: string; timestamp_ms: number; text: string }>;
  image_pull_timing?: {
    total_ms: number;
    longest_ms: number;
    budget_percent: number | null;
    severity: "noticeable" | "high" | null;
  } | null;
}

export function analyzeFailureTestCase(recordId: number, payload: TestCaseAnalysisRequest) {
  return apiPost<TestCaseAnalysis>(`/api/cicd-agent/failures/${recordId}/test-case-analysis`, payload);
}

export interface FailureRecordDetail extends FailureRecordListItem {
  test_summary?: {
    total: number;
    counts: Record<string, number>;
    expected_ecc_states: string[];
    reported_ecc_states: string[];
    pending_groups?: Array<{ ecc_state: string; chip: string; arch: string; platform: string; image_alias: string }>;
    groups: Array<{
      ecc_state: string; chip: string; arch: string; platform: string; image_alias: string;
      maca_version: string; total: number; counts: Record<string, number>;
      cases: Array<{ name: string; status: string; image: string; image_digest: string; duration: string; analyzed_at?: string }>;
    }>;
  } | null;
  status?: string | null;
  node_id?: string | null;
  node_result?: string | null;
  log_source?: string | null;
  owner_reason?: string | null;
  route_reason?: string | null;
  rag_used?: boolean;
  rag_source?: string | null;
  rag_query?: string | null;
  rag_error?: string | null;
  provider?: string | null;
  model?: string | null;
  llm_error?: string | null;
  notification_mode?: string | null;
  notification_channels?: string[];
  notification_errors?: string[];
  notified_at?: string | null;
  daily_reported_at?: string | null;
  responsibility_events?: FailureResponsibilityEvent[];
}

export interface FailureRecordListResponse {
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
  pending_rm_review_count?: number;
  pending_repro_update_count?: number;
  records: FailureRecordListItem[];
}

export interface FailureFilterOptionsResponse {
  job_types: string[];
  stages: string[];
  owner_roles: string[];
  owners: Array<{ code_owner: string }>;
  owner_accounts: string[];
  git_urls: string[];
  git_branches: string[];
  maca_projects: string[];
  maca_versions: string[];
  arches: string[];
  chips: string[];
  failure_categories: string[];
  matched_rule_ids: string[];
  notification_statuses: string[];
  confidences: string[];
  responsibility_statuses: string[];
  job_names: string[];
}

export interface FailureResponsibilityFeedbackPayload {
  feedback_type: string;
  reason: string;
  suggested_owner_account?: string | null;
  suggested_owner_role?: string | null;
  evidence?: string | null;
}

export interface FailureResponsibilityResolutionPayload {
  source_repro_task_id?: string;
  action: "confirm" | "correct" | "unresolved";
  final_owner_account?: string | null;
  final_owner_role?: string | null;
  final_reason_summary?: string | null;
  final_action_suggestion?: string | null;
  note?: string | null;
}

export interface FailureResponsibilityResponse {
  record: FailureRecordDetail;
}

export interface FailureSummaryGroup {
  group: string;
  failure_count: number;
  job_count: number;
  project_count: number;
  human_review_count: number;
  latest_created_at?: string | null;
}

export interface FailureSummaryResponse {
  group_by: string;
  total_records: number;
  groups: FailureSummaryGroup[];
}

export interface FailureChatResponse {
  answer: string;
  query: Record<string, unknown>;
  records: FailureRecordListItem[];
  summary: Record<string, unknown>;
  need_clarification?: boolean;
  provider?: string | null;
  model?: string | null;
  error?: string | null;
}

export interface CicdAssistantMessage {
  id?: string;
  conversation_id?: string;
  sequence?: number;
  role: "user" | "assistant";
  content: string;
  metadata?: Record<string, unknown>;
  created_at?: string;
}

export interface CicdAssistantResponse {
  answer: string;
  conversation_id: string;
  provider: string;
  model: string;
  tools: string[];
  available_tools: string[];
  route?: string;
  timings?: Record<string, number>;
  publish_skill_included?: boolean | null;
  publish_tool_enabled?: boolean | null;
  query_tools_enabled?: boolean | null;
  error?: string | null;
  tool_error?: string | null;
  state_delta?: Record<string, unknown>;
}

export interface AssistantConversation {
  id: string;
  user_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  deleted_at: string;
  message_count: number;
}

export interface AssistantConversationListResponse {
  conversations: AssistantConversation[];
}

export interface AssistantConversationResponse {
  conversation: AssistantConversation;
}

export interface AssistantConversationDetailResponse {
  conversation: AssistantConversation;
  messages: CicdAssistantMessage[];
  state: AssistantConversationState;
}

export interface AssistantMessageSendResponse {
  conversation: AssistantConversation;
  messages: CicdAssistantMessage[];
  assistant: Omit<CicdAssistantResponse, "error"> & {
    agent_error?: string | null;
    agent_status_code?: number;
  };
  state: AssistantConversationState;
}

export type AssistantStreamEvent =
  | {
      type: "start";
      conversation: AssistantConversation;
      user_message?: CicdAssistantMessage;
      source_user_message?: CicdAssistantMessage;
      regenerated_from_message_id?: string;
    }
  | {
      type: "metadata";
      conversation_id?: string;
      provider?: string;
      model?: string;
      tools?: string[];
      available_tools?: string[];
      route?: string;
      timings?: Record<string, number>;
      publish_skill_included?: boolean | null;
      publish_tool_enabled?: boolean | null;
      query_tools_enabled?: boolean | null;
      tool_error?: string | null;
      event?: unknown;
    }
  | {
      type: "status";
      stage: string;
      message: string;
      route?: string;
      timings?: Record<string, number>;
    }
  | {
      type: "token";
      content: string;
    }
  | {
      type: "tool";
      name: string;
    }
  | {
      type: "done";
      conversation: AssistantConversation;
      assistant_message: CicdAssistantMessage;
      assistant: AssistantMessageSendResponse["assistant"];
      state: AssistantConversationState;
    }
  | {
      type: "error";
      error?: string;
      conversation?: AssistantConversation;
      assistant_message?: CicdAssistantMessage;
      assistant?: AssistantMessageSendResponse["assistant"];
      state?: AssistantConversationState;
    };

export interface AssistantConversationState {
  conversation_id: string;
  rolling_summary: string;
  slots: Record<string, unknown>;
  summarized_until_sequence: number;
  updated_at: string;
}

function compactParams(values: Record<string, unknown>): Record<string, string> {
  return Object.fromEntries(
    Object.entries(values)
      .filter(([, value]) => value !== undefined && value !== null && value !== "")
      .map(([key, value]) => [key, String(value)]),
  );
}

export function todayString(offsetDays = 0): string {
  const now = new Date();
  now.setDate(now.getDate() + offsetDays);
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function buildQuery(values: Record<string, unknown>): string {
  const params = new URLSearchParams(compactParams(values));
  const query = params.toString();
  return query ? `?${query}` : "";
}

export function fetchFailureRecords(
  filters: FailureRecordFilters,
  page: number,
): Promise<FailureRecordListResponse> {
  return apiGet<FailureRecordListResponse>(
    `/api/cicd-agent/failures${buildQuery({
      ...filters,
      page,
      page_size: 20,
      sort_by: filters.record_state === "trashed" ? "record_state_updated_at" : "created_at",
      sort_order: "desc",
    })}`,
  );
}

export function fetchFailureDetail(recordId: number, recordState: FailureRecordView = "active"): Promise<FailureRecordDetail> {
  return apiGet<FailureRecordDetail>(`/api/cicd-agent/failures/${recordId}${recordState === "trashed" ? "?record_state=trashed" : ""}`);
}

export function changeFailureState(
  recordId: number, action: FailureLifecycleAction, reason: string,
): Promise<FailureLifecycleResponse> {
  return apiPost<FailureLifecycleResponse>(`/api/cicd-agent/failures/${recordId}/${action}`, { reason });
}

export function changeFailureStates(
  recordIds: number[], action: FailureLifecycleAction, reason: string,
): Promise<FailureBatchLifecycleResponse> {
  return apiPost<FailureBatchLifecycleResponse>("/api/cicd-agent/failures/batch/record-state", {
    record_ids: recordIds, action, reason,
  });
}

export function fetchFailureFilterOptions(
  filters: Pick<FailureRecordFilters, "date_from" | "date_to" | "record_state">,
): Promise<FailureFilterOptionsResponse> {
  return apiGet<FailureFilterOptionsResponse>(
    `/api/cicd-agent/failures/filter-options${buildQuery(filters)}`,
  );
}

export function fetchFailureSummary(
  filters: FailureRecordFilters,
  groupBy = "normalized_stage",
): Promise<FailureSummaryResponse> {
  return apiGet<FailureSummaryResponse>(
    `/api/cicd-agent/failures/summary${buildQuery({ ...filters, group_by: groupBy })}`,
  );
}

export function submitFailureResponsibilityFeedback(
  recordId: number,
  payload: FailureResponsibilityFeedbackPayload,
): Promise<FailureResponsibilityResponse> {
  return apiPost<FailureResponsibilityResponse>(
    `/api/cicd-agent/failures/${recordId}/responsibility-feedback`,
    payload,
  );
}

export function resolveFailureResponsibility(
  recordId: number,
  payload: FailureResponsibilityResolutionPayload,
): Promise<FailureResponsibilityResponse> {
  return apiPost<FailureResponsibilityResponse>(
    `/api/cicd-agent/failures/${recordId}/responsibility-resolution`,
    payload,
  );
}

export function sendFailureChat(
  message: string,
  filters: FailureRecordFilters,
): Promise<FailureChatResponse> {
  return apiPost<FailureChatResponse>("/api/cicd-agent/failure-chat", {
    message,
    filters,
    limit: 50,
  });
}

export function fetchAssistantConversations(
  query = "",
): Promise<AssistantConversationListResponse> {
  return apiGet<AssistantConversationListResponse>(
    `/api/cicd-agent/assistant/conversations${buildQuery({ q: query.trim() })}`,
  );
}

export function createAssistantConversation(
  title?: string,
): Promise<AssistantConversationResponse> {
  return apiPost<AssistantConversationResponse>("/api/cicd-agent/assistant/conversations", {
    title,
  });
}

export function fetchAssistantConversation(
  conversationId: string,
): Promise<AssistantConversationDetailResponse> {
  return apiGet<AssistantConversationDetailResponse>(
    `/api/cicd-agent/assistant/conversations/${encodeURIComponent(conversationId)}`,
  );
}

export function updateAssistantConversation(
  conversationId: string,
  title: string,
): Promise<AssistantConversationResponse> {
  return apiFetch<AssistantConversationResponse>(
    `/api/cicd-agent/assistant/conversations/${encodeURIComponent(conversationId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    },
  );
}

export function sendAssistantConversationMessage(
  conversationId: string,
  message: string,
): Promise<AssistantMessageSendResponse> {
  return apiPost<AssistantMessageSendResponse>(
    `/api/cicd-agent/assistant/conversations/${encodeURIComponent(conversationId)}/messages`,
    { message },
  );
}

export function sendAssistantConversationMessageStream(
  conversationId: string,
  message: string,
  onEvent: (event: AssistantStreamEvent) => void,
  options: { signal?: AbortSignal } = {},
): Promise<void> {
  return apiPostNdjson<AssistantStreamEvent>(
    `/api/cicd-agent/assistant/conversations/${encodeURIComponent(conversationId)}/messages/stream`,
    { message },
    onEvent,
    options,
  );
}

export function regenerateAssistantConversationMessageStream(
  conversationId: string,
  messageId: string,
  onEvent: (event: AssistantStreamEvent) => void,
  options: { signal?: AbortSignal } = {},
): Promise<void> {
  return apiPostNdjson<AssistantStreamEvent>(
    `/api/cicd-agent/assistant/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/regenerate/stream`,
    {},
    onEvent,
    options,
  );
}

export function deleteAssistantConversation(conversationId: string): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(
    `/api/cicd-agent/assistant/conversations/${encodeURIComponent(conversationId)}`,
    { method: "DELETE" },
  );
}
