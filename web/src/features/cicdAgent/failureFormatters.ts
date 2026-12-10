import {
  todayString,
  type FailureRecordDetail,
  type FailureRecordFilters,
  type FailureRecordListItem,
  type FailureResponsibilityEvent,
  type FailureResponsibilityResolutionPayload,
} from "./cicdAgentApi";

export const SUMMARY_GROUP_OPTIONS = [
  { value: "normalized_stage", label: "Stage", filterKey: "normalized_stage" },
  { value: "job_type", label: "Job Type", filterKey: "job_type" },
  { value: "owner_role", label: "责任组", filterKey: "owner_role" },
  { value: "responsibility_status", label: "认定状态", filterKey: "responsibility_status" },
  { value: "code_owner", label: "Code Owner", filterKey: "code_owner" },
  { value: "official_name", label: "Official Name", filterKey: "official_name" },
  { value: "maca_project", label: "Project", filterKey: "maca_project" },
  { value: "chip", label: "Chip", filterKey: "chip" },
  { value: "matched_rule_id", label: "Rule", filterKey: "matched_rule_id" },
] as const;

export const SUMMARY_COLLAPSED_LIMIT = 12;

export const RESPONSIBILITY_STATUS_LABELS: Record<string, string> = {
  known_fault_temporary: "临时故障挂靠",
  known_fault_assigned: "已知故障规则分配",
  ai_suggested: "AI建议",
  disputed: "有争议",
  confirmed: "已确认",
  corrected: "已修正",
  unresolved: "无法判定",
};

export const FEEDBACK_TYPE_OPTIONS = [
  { value: "owner_wrong", label: "责任人不对" },
  { value: "reason_wrong", label: "原因判断不对" },
  { value: "scope_unclear", label: "影响范围不清楚" },
  { value: "other", label: "其他" },
] as const;

export const DEVOPS_OWNER_ACCOUNT = "m00930";
export const RESPONSIBILITY_OWNER_ROLES = ["Code Owner", "DevOps"] as const;

const URL_FILTER_KEYS = [
  "date_from",
  "date_to",
  "job_type",
  "normalized_stage",
  "code_owner",
  "owner_account",
  "owner_role",
  "maca_project",
  "maca_version",
  "chip",
  "responsibility_status",
  "keyword",
] as const satisfies ReadonlyArray<keyof FailureRecordFilters>;
const DATE_PARAM_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

export type SummaryGroupKey = (typeof SUMMARY_GROUP_OPTIONS)[number]["value"];
export type ResponsibilityOwnerRole = (typeof RESPONSIBILITY_OWNER_ROLES)[number];

export function emptyFilters(username: string, role: string | undefined): FailureRecordFilters {
  const today = todayString();
  return {
    date_from: todayString(-6),
    date_to: today,
    job_type: "",
    normalized_stage: "",
    code_owner: role === "RM" || role === "SPD" ? "" : username,
    owner_account: "",
    maca_project: "",
    maca_version: "",
    chip: "",
  };
}

export function linkedFailureId(search: string): number | null {
  const value = new URLSearchParams(search).get("failure_id") ?? "";
  const id = Number(value);
  return /^[1-9]\d*$/.test(value) && Number.isSafeInteger(id) ? id : null;
}

export function filtersFromSearch(search: string, username: string, role: string | undefined): FailureRecordFilters {
  const filters = emptyFilters(username, role);
  const params = new URLSearchParams(search);
  if (params.has("code_owner") || params.has("owner_account")) filters.code_owner = "";
  for (const key of URL_FILTER_KEYS) {
    const value = params.get(key)?.trim() ?? "";
    if (!value) continue;
    if ((key === "date_from" || key === "date_to") && !DATE_PARAM_PATTERN.test(value)) {
      continue;
    }
    filters[key] = value;
  }
  if (params.get("pending_rm_review") === "true") {
    filters.pending_rm_review = true;
    if (!params.has("code_owner")) filters.code_owner = "";
  }
  if (params.get("has_repro") === "true") filters.has_repro = true;
  return filters;
}

export function summaryFilterKey(groupBy: SummaryGroupKey): keyof FailureRecordFilters {
  return SUMMARY_GROUP_OPTIONS.find((option) => option.value === groupBy)?.filterKey ?? "normalized_stage";
}

export function summaryGroupLabel(groupBy: SummaryGroupKey): string {
  return SUMMARY_GROUP_OPTIONS.find((option) => option.value === groupBy)?.label ?? groupBy;
}

export function fmt(value: string | null | undefined): string {
  return value || "N/A";
}

function normalizeDisplayName(displayName: string | null | undefined, account: string): string {
  const value = String(displayName ?? "").trim();
  if (!value || value === account) return "";
  const accountPattern = account.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const accountSuffix = new RegExp(`\\s*[（(]\\s*${accountPattern}\\s*[）)]\\s*$`, "i");
  return value.replace(accountSuffix, "").replace(/\s+-\s+.*$/, "").replace(accountSuffix, "").trim();
}

export function userDisplayLabel(username: string | null | undefined, displayNames: Record<string, string>): string {
  const account = String(username ?? "").trim();
  if (!account) return "N/A";
  const displayName = normalizeDisplayName(displayNames[account], account);
  return displayName ? `${displayName} (${account})` : account;
}

export function summaryDisplayValue(
  groupBy: SummaryGroupKey,
  value: string,
  displayNames: Record<string, string>,
): string {
  if (groupBy === "responsibility_status") return responsibilityStatusLabel(value);
  return groupBy === "code_owner" ? userDisplayLabel(value, displayNames) : value;
}

export function uniqueOptions(options: Array<string | null | undefined>): string[] {
  return Array.from(new Set(options.filter(Boolean) as string[]));
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "N/A";
  return value.replace("T", " ").slice(0, 19);
}

export function responsibilityStatusLabel(value: string | null | undefined): string {
  const status = value || "ai_suggested";
  return RESPONSIBILITY_STATUS_LABELS[status] ?? status;
}

export function responsibilityStatusClass(value: string | null | undefined): string {
  switch (value || "ai_suggested") {
    case "disputed":
      return "responsibility-disputed";
    case "confirmed":
      return "responsibility-confirmed";
    case "corrected":
      return "responsibility-corrected";
    case "unresolved":
      return "responsibility-unresolved";
    default:
      return "responsibility-ai";
  }
}

export function ownerRoleClass(value: string | null | undefined): string {
  if (value === "DevOps") return "accent";
  if (value === "Unresolved") return "bad";
  return "warnp";
}

export function effectiveOwnerAccount(record: FailureRecordDetail): string | null | undefined {
  return record.effective_owner_account ?? record.owner_account;
}

export function effectiveOwnerRole(record: FailureRecordDetail): string | null | undefined {
  return record.effective_owner_role ?? record.owner_role;
}

export function effectiveReason(record: FailureRecordDetail): string | null | undefined {
  return record.effective_reason_summary ?? record.reason_summary;
}

export function effectiveAction(record: FailureRecordDetail): string | null | undefined {
  return record.effective_action_suggestion ?? record.action_suggestion;
}

export function ownerLabel(record: FailureRecordDetail, displayNames: Record<string, string>): string {
  if ((record.responsibility_status || "") === "unresolved") return "无法判定";
  return userDisplayLabel(effectiveOwnerAccount(record), displayNames);
}

export function normalizeResponsibilityRole(value: string | null | undefined): ResponsibilityOwnerRole {
  return value === "DevOps" ? "DevOps" : "Code Owner";
}

export function responsibilityOwnerAccount(record: FailureRecordDetail, role: ResponsibilityOwnerRole): string {
  if (role === "DevOps") return DEVOPS_OWNER_ACCOUNT;
  return String(record.code_owner || record.owner_account || "").trim();
}

export function responsibilityChoiceLabel(
  record: FailureRecordDetail,
  role: ResponsibilityOwnerRole,
  displayNames: Record<string, string>,
): string {
  return `${role}：${userDisplayLabel(responsibilityOwnerAccount(record, role), displayNames)}`;
}

function inferResponsibilityRole(
  record: FailureRecordDetail,
  role: string | null | undefined,
  account: string | null | undefined,
): ResponsibilityOwnerRole {
  if (role) return normalizeResponsibilityRole(role);
  if (account === DEVOPS_OWNER_ACCOUNT) return "DevOps";
  if (account && account === record.code_owner) return "Code Owner";
  return normalizeResponsibilityRole(effectiveOwnerRole(record));
}

export function latestFeedbackSuggestion(record: FailureRecordDetail): {
  account: string;
  role: ResponsibilityOwnerRole;
} | null {
  for (const event of record.responsibility_events ?? []) {
    const account = String(event.suggested_owner_account || event.new_owner_account || "").trim();
    const rawRole = event.suggested_owner_role || event.new_owner_role;
    if (!account && !rawRole) continue;
    const role = inferResponsibilityRole(record, rawRole, account);
    return {
      account: account || responsibilityOwnerAccount(record, role),
      role,
    };
  }
  return null;
}

export function feedbackSuggestionLabel(
  record: FailureRecordDetail,
  event: FailureResponsibilityEvent,
  displayNames: Record<string, string>,
): string {
  const rawRole = event.suggested_owner_role || event.new_owner_role;
  const rawAccount = String(event.suggested_owner_account || event.new_owner_account || "").trim();
  if (!rawRole && !rawAccount) return "";
  const role = inferResponsibilityRole(record, rawRole, rawAccount);
  const account = rawAccount || responsibilityOwnerAccount(record, role);
  return `${role} / ${userDisplayLabel(account, displayNames)}`;
}

export function rolePayload(
  record: FailureRecordDetail,
  role: ResponsibilityOwnerRole,
): Pick<FailureResponsibilityResolutionPayload, "final_owner_account" | "final_owner_role"> {
  return {
    final_owner_account: responsibilityOwnerAccount(record, role),
    final_owner_role: role,
  };
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function supportsRepro(record: FailureRecordListItem): boolean {
  return !["test_case_result", "release_gate"].includes(record.record_source || "")
    && (record.record_state || "active") === "active"
    && (record.normalized_stage || record.failed_stage)?.replace(/_/g, " ") === "build image";
}

export function canParticipate(record: FailureRecordListItem, username: string, role?: string): boolean {
  const account = username.trim().toLowerCase();
  if (!account) return false;
  if (role === "RM") return true;
  const owner = record.responsibility_status === "unresolved"
    ? ""
    : record.effective_owner_account || record.final_owner_account || record.owner_account;
  return [record.code_owner, owner].some((value) => value?.trim().toLowerCase() === account);
}
