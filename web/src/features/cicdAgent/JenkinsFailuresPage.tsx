import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation } from "react-router-dom";
import { Check, CircleAlert, Clock3, FileSearch, History, MessageSquareWarning, RotateCcw, Trash2, X } from "lucide-react";
import { useAuth } from "../../api/AuthContext";
import { apiGet } from "../../api/http";
import type { StatePayload } from "../../types";
import { FailureReproPanel, type ReproTask } from "./FailureReproPanel";
import { FailureNotificationToggle } from "./FailureNotificationToggle";
import { DingTalkNotificationSetting } from "./DingTalkNotificationSetting";
import { FailureLifecycleDialog } from "./FailureLifecycleDialog";
import { KnownFaultDialog, JiraPill } from "./KnownFaultRules";
import {
  CICD_AGENT_FAILURES_KEY,
  CICD_AGENT_FILTER_OPTIONS_KEY,
  CICD_AGENT_SUMMARY_KEY,
  changeFailureState,
  changeFailureStates,
  fetchFailureDetail,
  fetchFailureFilterOptions,
  fetchFailureRecords,
  fetchFailureSummary,
  resolveFailureResponsibility,
  submitFailureResponsibilityFeedback,
  todayString,
  type FailureLifecycleAction,
  type FailureBatchLifecycleResponse,
  type FailureRecordDetail,
  type FailureRecordFilters,
  type FailureRecordListItem,
  type FailureRecordView,
  type FailureResponsibilityEvent,
  type FailureResponsibilityFeedbackPayload,
  type FailureResponsibilityResolutionPayload,
} from "./cicdAgentApi";

const SUMMARY_GROUP_OPTIONS = [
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

const SUMMARY_COLLAPSED_LIMIT = 12;

const RESPONSIBILITY_STATUS_LABELS: Record<string, string> = {
  known_fault_temporary: "临时故障挂靠",
  known_fault_assigned: "已知故障规则分配",
  ai_suggested: "AI建议",
  disputed: "有争议",
  confirmed: "已确认",
  corrected: "已修正",
  unresolved: "无法判定",
};

const FEEDBACK_TYPE_OPTIONS = [
  { value: "owner_wrong", label: "责任人不对" },
  { value: "reason_wrong", label: "原因判断不对" },
  { value: "scope_unclear", label: "影响范围不清楚" },
  { value: "other", label: "其他" },
] as const;

const DEVOPS_OWNER_ACCOUNT = "m00930";
const RESPONSIBILITY_OWNER_ROLES = ["Code Owner", "DevOps"] as const;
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

type SummaryGroupKey = (typeof SUMMARY_GROUP_OPTIONS)[number]["value"];
type ResponsibilityOwnerRole = (typeof RESPONSIBILITY_OWNER_ROLES)[number];

function emptyFilters(username: string, role: string | undefined): FailureRecordFilters {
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

function linkedFailureId(search: string): number | null {
  const value = new URLSearchParams(search).get("failure_id") ?? "";
  const id = Number(value);
  return /^[1-9]\d*$/.test(value) && Number.isSafeInteger(id) ? id : null;
}

function filtersFromSearch(search: string, username: string, role: string | undefined): FailureRecordFilters {
  const filters = emptyFilters(username, role);
  const params = new URLSearchParams(search);
  // Explicit owner links take precedence over the personal default.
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

function summaryFilterKey(groupBy: SummaryGroupKey): keyof FailureRecordFilters {
  return SUMMARY_GROUP_OPTIONS.find((option) => option.value === groupBy)?.filterKey
    ?? "normalized_stage";
}

function summaryGroupLabel(groupBy: SummaryGroupKey): string {
  return SUMMARY_GROUP_OPTIONS.find((option) => option.value === groupBy)?.label ?? groupBy;
}

function fmt(value: string | null | undefined): string {
  return value || "N/A";
}

function normalizeDisplayName(displayName: string | null | undefined, account: string): string {
  const value = String(displayName ?? "").trim();
  if (!value || value === account) return "";
  const accountPattern = account.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const accountSuffix = new RegExp(`\\s*[（(]\\s*${accountPattern}\\s*[）)]\\s*$`, "i");
  return value
    .replace(accountSuffix, "")
    .replace(/\s+-\s+.*$/, "")
    .replace(accountSuffix, "")
    .trim();
}

function userDisplayLabel(
  username: string | null | undefined,
  displayNames: Record<string, string>,
): string {
  const account = String(username ?? "").trim();
  if (!account) return "N/A";
  const displayName = normalizeDisplayName(displayNames[account], account);
  return displayName ? `${displayName} (${account})` : account;
}

function summaryDisplayValue(
  groupBy: SummaryGroupKey,
  value: string,
  displayNames: Record<string, string>,
): string {
  if (groupBy === "responsibility_status") return responsibilityStatusLabel(value);
  return groupBy === "code_owner" ? userDisplayLabel(value, displayNames) : value;
}

function uniqueOptions(options: Array<string | null | undefined>): string[] {
  return Array.from(new Set(options.filter(Boolean) as string[]));
}

function formatDateTime(value: string | null | undefined): string {
  if (!value) return "N/A";
  return value.replace("T", " ").slice(0, 19);
}

function responsibilityStatusLabel(value: string | null | undefined): string {
  const status = value || "ai_suggested";
  return RESPONSIBILITY_STATUS_LABELS[status] ?? status;
}

function responsibilityStatusClass(value: string | null | undefined): string {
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

function ownerRoleClass(value: string | null | undefined): string {
  if (value === "DevOps") return "accent";
  if (value === "Unresolved") return "bad";
  return "warnp";
}

function effectiveOwnerAccount(record: FailureRecordDetail): string | null | undefined {
  return record.effective_owner_account ?? record.owner_account;
}

function effectiveOwnerRole(record: FailureRecordDetail): string | null | undefined {
  return record.effective_owner_role ?? record.owner_role;
}

function effectiveReason(record: FailureRecordDetail): string | null | undefined {
  return record.effective_reason_summary ?? record.reason_summary;
}

function effectiveAction(record: FailureRecordDetail): string | null | undefined {
  return record.effective_action_suggestion ?? record.action_suggestion;
}

function ownerLabel(
  record: FailureRecordDetail,
  displayNames: Record<string, string>,
): string {
  if ((record.responsibility_status || "") === "unresolved") return "无法判定";
  return userDisplayLabel(effectiveOwnerAccount(record), displayNames);
}

function normalizeResponsibilityRole(value: string | null | undefined): ResponsibilityOwnerRole {
  return value === "DevOps" ? "DevOps" : "Code Owner";
}

function responsibilityOwnerAccount(
  record: FailureRecordDetail,
  role: ResponsibilityOwnerRole,
): string {
  if (role === "DevOps") return DEVOPS_OWNER_ACCOUNT;
  return String(record.code_owner || record.owner_account || "").trim();
}

function responsibilityChoiceLabel(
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

function latestFeedbackSuggestion(record: FailureRecordDetail): {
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

function feedbackSuggestionLabel(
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

function rolePayload(
  record: FailureRecordDetail,
  role: ResponsibilityOwnerRole,
): Pick<FailureResponsibilityResolutionPayload, "final_owner_account" | "final_owner_role"> {
  return {
    final_owner_account: responsibilityOwnerAccount(record, role),
    final_owner_role: role,
  };
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function supportsRepro(record: FailureRecordListItem): boolean {
  return !["test_case_result", "release_gate"].includes(record.record_source || "") && (record.record_state || "active") === "active"
    && (record.normalized_stage || record.failed_stage)?.replace(/_/g, " ") === "build image";
}

function canParticipate(record: FailureRecordListItem, username: string, role?: string): boolean {
  const account = username.trim().toLowerCase();
  if (!account) return false;
  if (role === "RM") return true;
  const owner = record.responsibility_status === "unresolved" ? ""
    : record.effective_owner_account || record.final_owner_account || record.owner_account;
  return [record.code_owner, owner].some((value) => value?.trim().toLowerCase() === account);
}

function ReproEntry({ record, onClick }: { record: FailureRecordDetail; onClick: () => void }) {
  const state = record.repro_review_state || "none";
  const choices = {
    none: { label: "复议诊断", icon: FileSearch, title: "发起复议诊断" },
    running: { label: "复议中", icon: Clock3, title: "查看最新复议进度" },
    pending_review: { label: record.repro_manual_review ? "需人工复核" : "复议待更新", icon: CircleAlert,
      title: record.repro_manual_review ? "需要人工复核诊断证据" : "待发起人确认并更新责任认定" },
    reviewed: { label: "复议已处理", icon: Check, title: "查看报告与实际处理人；不代表补丁构建通过" },
    exception: { label: "复议异常", icon: CircleAlert, title: "查看执行失败或环境阻塞原因" },
    stale: { label: "历史复议", icon: History, title: "责任认定已变化，旧报告仅供参考" },
    cancelled: { label: "复议已取消", icon: History, title: "查看已取消的复议，可重新发起" },
  };
  const { label, icon: Icon, title } = choices[state] || choices.none;
  return <button type="button" className={`btn sm cicd-repro-row-trigger review-${state}`}
    title={title} onClick={(event) => { event.stopPropagation(); onClick(); }}>
    <Icon size={14} aria-hidden="true" /><span>{label}</span>
  </button>;
}

export function JenkinsFailuresPage() {
  const { user } = useAuth();
  const currentUsername = user?.username ?? "";
  const currentRole = user?.role;
  const isRm = currentRole === "RM";
  const { search } = useLocation();
  const queryClient = useQueryClient();
  const [view, setView] = useState<FailureRecordView>("active");
  const recordState = isRm ? view : "active";
  const isTrashed = recordState === "trashed";
  const [normalFilters, setNormalFilters] = useState<FailureRecordFilters>(() => filtersFromSearch(search, currentUsername, currentRole));
  const [trashFilters, setTrashFilters] = useState<FailureRecordFilters>({});
  const filters = isTrashed ? trashFilters : normalFilters;
  const setFilters = isTrashed ? setTrashFilters : setNormalFilters;
  const [normalPage, setNormalPage] = useState(1);
  const [trashPage, setTrashPage] = useState(1);
  const page = isTrashed ? trashPage : normalPage;
  const setPage = isTrashed ? setTrashPage : setNormalPage;
  const [lifecycle, setLifecycle] = useState<{
    records: FailureRecordListItem[]; action: FailureLifecycleAction; batch: boolean;
  } | null>(null);
  const [checkedIds, setCheckedIds] = useState<number[]>([]);
  const [ruleRecords, setRuleRecords] = useState<FailureRecordListItem[] | null>(null);
  const [batchResult, setBatchResult] = useState<(FailureBatchLifecycleResponse & { action: FailureLifecycleAction }) | null>(null);
  const [selectedId, setSelectedId] = useState<number | null>(() => linkedFailureId(search));
  const [initialRepro, setInitialRepro] = useState(false);
  const [initialResponsibility, setInitialResponsibility] = useState(false);
  const [summaryGroup, setSummaryGroup] = useState<SummaryGroupKey>("owner_role");
  const [summaryExpanded, setSummaryExpanded] = useState(false);

  useEffect(() => {
    setView("active");
    setNormalPage(1);
    setTrashPage(1);
    setTrashFilters({});
    setLifecycle(null);
    setBatchResult(null);
    setSelectedId(linkedFailureId(search));
    setInitialRepro(false);
    setInitialResponsibility(false);
    setSummaryExpanded(false);
    setNormalFilters(filtersFromSearch(search, currentUsername, currentRole));
  }, [search, currentUsername, currentRole]);

  const activeFilters = useMemo<FailureRecordFilters>(
    () => ({
      ...Object.fromEntries(Object.entries(filters).filter(([key, value]) => value && (!isTrashed || !["pending_rm_review", "has_repro"].includes(key)))),
      ...(isTrashed ? { record_state: "trashed" as const } : {}),
    }),
    [filters, isTrashed],
  );

  useEffect(() => {
    setCheckedIds([]);
  }, [activeFilters, page, currentUsername, user?.role]);

  const recordsQuery = useQuery({
    queryKey: [...CICD_AGENT_FAILURES_KEY, activeFilters, page, currentUsername, user?.role],
    queryFn: () => fetchFailureRecords(activeFilters, page),
    refetchInterval: 15000,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const optionsQuery = useQuery({
    queryKey: [...CICD_AGENT_FILTER_OPTIONS_KEY, recordState, filters.date_from, filters.date_to, currentUsername, user?.role],
    queryFn: () => fetchFailureFilterOptions({
      date_from: filters.date_from,
      date_to: filters.date_to,
      ...(isTrashed ? { record_state: "trashed" } : {}),
    }),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const summaryQuery = useQuery({
    queryKey: [...CICD_AGENT_SUMMARY_KEY, activeFilters, summaryGroup, currentUsername, user?.role],
    queryFn: () => fetchFailureSummary(activeFilters, summaryGroup),
    refetchInterval: 15000,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const stateQuery = useQuery({
    queryKey: ["state"],
    queryFn: () => apiGet<StatePayload>("/api/state"),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const detailQuery = useQuery({
    queryKey: ["cicd-agent", "failure-detail", selectedId, recordState, currentUsername, user?.role],
    queryFn: () => fetchFailureDetail(selectedId as number, recordState),
    enabled: selectedId != null,
    staleTime: 0,
    refetchOnWindowFocus: false,
  });

  const filterOptions = optionsQuery.data;
  const displayNames = stateQuery.data?.user_display_names ?? {};
  const records = recordsQuery.data?.records ?? [];
  const selectable = (record: FailureRecordListItem) => isRm || (record.record_source === "test_case_result" && record.code_owner?.toLowerCase() === currentUsername.toLowerCase());
  const selectableRecords = records.filter(selectable);
  const checkedRecords = records.filter(record => checkedIds.includes(record.id));
  useEffect(() => {
    if (!recordsQuery.data) return;
    const visible = new Set(recordsQuery.data.records.map(record => record.id));
    setCheckedIds(ids => ids.filter(id => visible.has(id)));
  }, [recordsQuery.data]);
  const pageInfo = recordsQuery.data;
  const allSummaryGroups = summaryQuery.data?.groups ?? [];
  const summaryGroups = summaryExpanded
    ? allSummaryGroups
    : allSummaryGroups.slice(0, SUMMARY_COLLAPSED_LIMIT);
  const onlyMine = Boolean(currentUsername && filters.code_owner === currentUsername);
  const currentSummaryFilterKey = summaryFilterKey(summaryGroup);
  const currentSummaryFilterValue = String(filters[currentSummaryFilterKey] ?? "");
  const codeOwnerOptions = useMemo(
    () => uniqueOptions([
      ...(filterOptions?.owners ?? []).map((o) => o.code_owner),
      filters.code_owner,
    ]),
    [filterOptions?.owners, filters.code_owner],
  );

  function updateFilter(key: keyof FailureRecordFilters, value: string | boolean) {
    setPage(1);
    setSelectedId(null);
    setFilters((current) => ({ ...current, [key]: value }));
  }

  function toggleOnlyMine(checked: boolean) {
    if (!currentUsername) return;
    updateFilter("code_owner", checked ? currentUsername : "");
  }

  function applySummaryFilter(groupValue: string) {
    updateFilter(summaryFilterKey(summaryGroup), groupValue === "N/A" ? "" : groupValue);
  }

  function clearSummaryFilter() {
    updateFilter(currentSummaryFilterKey, "");
  }

  function changeSummaryGroup(value: SummaryGroupKey) {
    setSummaryGroup(value);
    setSummaryExpanded(false);
  }

  function resetFilters() {
    setPage(1);
    setSelectedId(null);
    setSummaryExpanded(false);
    setFilters(isTrashed ? {} : emptyFilters(currentUsername, currentRole));
  }

  function refresh() {
    void queryClient.invalidateQueries({ queryKey: ["cicd-agent"] });
  }

  async function submitResponsibilityFeedback(
    recordId: number,
    payload: FailureResponsibilityFeedbackPayload,
  ) {
    const result = await submitFailureResponsibilityFeedback(recordId, payload);
    queryClient.setQueryData(["cicd-agent", "failure-detail", recordId, "active", currentUsername, user?.role], result.record);
    await queryClient.invalidateQueries({ queryKey: ["cicd-agent"] });
  }

  async function resolveResponsibility(
    recordId: number,
    payload: FailureResponsibilityResolutionPayload,
  ) {
    const result = await resolveFailureResponsibility(recordId, payload);
    queryClient.setQueryData(["cicd-agent", "failure-detail", recordId, "active", currentUsername, user?.role], result.record);
    await queryClient.invalidateQueries({ queryKey: ["cicd-agent"] });
  }

  function openDetail(id: number, view: "record" | "repro" | "responsibility" = "record") {
    setInitialRepro(view === "repro");
    setInitialResponsibility(view === "responsibility");
    setSelectedId(id);
  }

  const closeDetail = useCallback(() => {
    setSelectedId(null);
    setInitialRepro(false);
    setInitialResponsibility(false);
  }, []);

  function switchView(next: FailureRecordView) {
    setView(next);
    closeDetail();
    setSummaryExpanded(false);
    setBatchResult(null);
  }

  function openLifecycle(action: FailureLifecycleAction, selected: FailureRecordListItem[], batch = false) {
    if (!isRm || !selected.length) return;
    setBatchResult(null);
    // Freeze the explicit selection; later polling must not expand the operation's scope.
    setLifecycle({ action, records: [...selected], batch });
  }

  async function submitLifecycle(reason: string) {
    if (!isRm || !lifecycle) return;
    let successfulIds: number[];
    if (lifecycle.batch) {
      const result = await changeFailureStates(lifecycle.records.map(record => record.id), lifecycle.action, reason);
      setBatchResult({ ...result, action: lifecycle.action });
      successfulIds = result.results.filter(item => item.success).map(item => item.id);
      setCheckedIds(result.results.filter(item => !item.success).map(item => item.id));
    } else {
      await changeFailureState(lifecycle.records[0].id, lifecycle.action, reason);
      successfulIds = [lifecycle.records[0].id];
      setCheckedIds(ids => ids.filter(id => !successfulIds.includes(id)));
    }
    closeDetail();
    if (records.length && records.every(record => successfulIds.includes(record.id)) && page > 1) {
      setPage((value) => value - 1);
    }
    await refreshLifecycle();
  }

  async function refreshLifecycle() {
    closeDetail();
    await queryClient.cancelQueries({ queryKey: ["cicd-agent"] });
    queryClient.removeQueries({ queryKey: ["cicd-agent", "failure-detail"] });
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["cicd-agent"] }),
      queryClient.invalidateQueries({ queryKey: ["repro-logs"] }),
      queryClient.invalidateQueries({ queryKey: ["repro-log"] }),
    ]);
  }

  useEffect(() => {
    if (pageInfo && !recordsQuery.isFetching && page > Math.max(1, pageInfo.total_pages)) {
      setPage(Math.max(1, pageInfo.total_pages));
    }
  }, [page, pageInfo, recordsQuery.isFetching, setPage]);

  useEffect(() => {
    if (selectedId == null || lifecycle || ruleRecords) return undefined;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") closeDetail();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [closeDetail, selectedId, lifecycle, ruleRecords]);

  return (
    <section className="view active cicd-agent-view">
      {isRm && <div className="subtabs" role="tablist" aria-label="失败记录状态">
        <button className={`subtab${!isTrashed ? " active" : ""}`} type="button" role="tab"
          aria-selected={!isTrashed} onClick={() => switchView("active")}>正常失败</button>
        <button className={`subtab${isTrashed ? " active" : ""}`} type="button" role="tab"
          aria-selected={isTrashed} onClick={() => switchView("trashed")}>回收站</button>
      </div>}
      <div className="page-toolbar">
        <h2>Jenkins失败查询</h2>
        <span className="muted small">匹配记录：{pageInfo?.total ?? summaryQuery.data?.total_records ?? 0}</span>
        <label className="check cicd-agent-own-toggle">
          <input
            type="checkbox"
            checked={onlyMine}
            disabled={!currentUsername}
            onChange={(event) => toggleOnlyMine(event.target.checked)}
          />
          只看我的
        </label>
        {!isTrashed && <label className="check cicd-agent-review-toggle">
          <input type="checkbox" checked={Boolean(filters.has_repro)}
            onChange={(event) => updateFilter("has_repro", event.target.checked)} />
          只看复议（待更新 {pageInfo?.pending_repro_update_count ?? 0}）
        </label>}
        {!isTrashed && filters.pending_rm_review && <button className="btn ghost sm" type="button"
          onClick={() => updateFilter("pending_rm_review", false)} title="取消旧链接带入的待更新筛选">
          取消待更新筛选
        </button>}
        <div className="spacer" />
        {!isTrashed && <FailureNotificationToggle key={currentUsername} username={currentUsername} />}
        {!isTrashed && <DingTalkNotificationSetting key={`dingtalk:${currentUsername}`} username={currentUsername} />}
        <button className="btn sm" type="button" onClick={refresh}>刷新</button>
        <button className="btn ghost sm" type="button" onClick={resetFilters}>重置</button>
      </div>

      <section className="panel cicd-agent-filter-panel">
        <div className="cicd-agent-filters">
          <FilterInput
            label="开始时间"
            type="date"
            value={filters.date_from}
            onChange={(v) => updateFilter("date_from", v)}
          />
          <FilterInput
            label="结束时间"
            type="date"
            value={filters.date_to}
            onChange={(v) => updateFilter("date_to", v)}
          />
          <FilterSelect
            label="Code Owner"
            value={filters.code_owner}
            options={codeOwnerOptions}
            formatOption={(v) => userDisplayLabel(v, displayNames)}
            onChange={(v) => updateFilter("code_owner", v)}
          />
          <FilterSelect
            label="责任人"
            value={filters.owner_account}
            options={filterOptions?.owner_accounts ?? []}
            formatOption={(v) => userDisplayLabel(v, displayNames)}
            onChange={(v) => updateFilter("owner_account", v)}
          />
          <FilterSelect
            label="镜像版本"
            value={filters.maca_version}
            options={filterOptions?.maca_versions ?? []}
            onChange={(v) => updateFilter("maca_version", v)}
          />
          <FilterSelect
            label="Project"
            value={filters.maca_project}
            options={filterOptions?.maca_projects ?? []}
            onChange={(v) => updateFilter("maca_project", v)}
          />
          <FilterSelect
            label="Chip"
            value={filters.chip}
            options={filterOptions?.chips ?? []}
            onChange={(v) => updateFilter("chip", v)}
          />
          <FilterSelect
            label="Stage"
            value={filters.normalized_stage}
            options={filterOptions?.stages ?? []}
            onChange={(v) => updateFilter("normalized_stage", v)}
          />
          <FilterSelect
            label="Job_Type"
            value={filters.job_type}
            options={filterOptions?.job_types ?? []}
            onChange={(v) => updateFilter("job_type", v)}
          />
          <FilterSelect
            label="认定状态"
            value={filters.responsibility_status}
            options={filterOptions?.responsibility_statuses ?? []}
            formatOption={responsibilityStatusLabel}
            onChange={(v) => updateFilter("responsibility_status", v)}
          />
        </div>
      </section>

      <section className="cicd-agent-summary-section">
        <div className="cicd-agent-summary-head">
          <div>
            <h3>聚合</h3>
            <span className="muted small">
              显示 {summaryGroups.length} / {allSummaryGroups.length} 个分组
            </span>
          </div>
          <div className="cicd-agent-summary-actions">
            {currentSummaryFilterValue && (
              <button className="btn sm" type="button" onClick={clearSummaryFilter}>
                返回上层
              </button>
            )}
            <select
              value={summaryGroup}
              onChange={(event) => changeSummaryGroup(event.target.value as SummaryGroupKey)}
              aria-label="聚合维度"
            >
              {SUMMARY_GROUP_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </div>
        </div>
        {currentSummaryFilterValue && (
          <div className="cicd-agent-summary-crumb">
            当前聚合筛选：{summaryGroupLabel(summaryGroup)} ={" "}
            <b>{summaryDisplayValue(summaryGroup, currentSummaryFilterValue, displayNames)}</b>
          </div>
        )}
        <div className="cicd-agent-summary-grid">
          {summaryGroups.length ? summaryGroups.map((group) => (
            <button
              type="button"
              key={group.group}
              className="panel cicd-agent-summary-card"
              onClick={() => applySummaryFilter(group.group)}
            >
              <span>{summaryDisplayValue(summaryGroup, group.group, displayNames)}</span>
              <strong>{group.failure_count}</strong>
              <small>{group.job_count} jobs · {group.project_count} projects</small>
            </button>
          )) : (
            <div className="panel muted center p-2r">暂无聚合数据</div>
          )}
        </div>
        {allSummaryGroups.length > SUMMARY_COLLAPSED_LIMIT && (
          <div className="cicd-agent-summary-more">
            <button
              className="btn sm"
              type="button"
              onClick={() => setSummaryExpanded((value) => !value)}
            >
              {summaryExpanded ? "收起" : `显示全部 ${allSummaryGroups.length} 个分组`}
            </button>
          </div>
        )}
      </section>

      <section className="panel cicd-agent-records">
        <div className="section-head-row">
          <h3>{isTrashed ? "回收站记录" : "失败记录"}</h3>
          <div className="pager">
            <button
              className="btn sm"
              type="button"
              disabled={page <= 1}
              onClick={() => setPage((v) => Math.max(1, v - 1))}
            >
              上一页
            </button>
            <span className="muted small">{page} / {Math.max(pageInfo?.total_pages ?? 0, 1)}</span>
            <button
              className="btn sm"
              type="button"
              disabled={!pageInfo?.total_pages || page >= pageInfo.total_pages}
              onClick={() => setPage((v) => v + 1)}
            >
              下一页
            </button>
          </div>
        </div>
        <div className="cicd-agent-batch-toolbar">
          <span className="muted small">已选 {checkedRecords.length} 条</span>
          {!isTrashed && <button type="button" className="btn sm" disabled={!checkedRecords.length}
            onClick={() => setRuleRecords(checkedRecords)}><FileSearch size={14} />{isRm ? "故障规则 / 批量应用" : "上报 JIRA 故障 / 我的规则"}</button>}
          {isRm && (isTrashed ? <>
            <button type="button" className="btn sm" disabled={!checkedRecords.length}
              onClick={() => openLifecycle("restore", checkedRecords, true)}>
              <RotateCcw size={14} aria-hidden="true" />批量恢复
            </button>
            <button type="button" className="btn sm" disabled={!checkedRecords.length}
              onClick={() => openLifecycle("purge", checkedRecords, true)}>
              <Trash2 size={14} aria-hidden="true" />批量彻底删除
            </button>
          </> : <button type="button" className="btn sm" disabled={!checkedRecords.length}
            onClick={() => openLifecycle("trash", checkedRecords, true)}>
            <Trash2 size={14} aria-hidden="true" />批量删除
          </button>)}
          {checkedRecords.length > 0 && <button type="button" className="btn sm" title="取消选择"
            aria-label="取消选择" onClick={() => setCheckedIds([])}><X size={14} aria-hidden="true" /></button>}
        </div>
        {isRm && batchResult && <div className="cicd-agent-batch-result" role="status">
          <div className="section-head-row">
            <span>批量{({ trash: "移入回收站", restore: "恢复", purge: "彻底删除" })[batchResult.action]}：
              成功 {batchResult.succeeded} 条，未完成 {batchResult.failed} 条</span>
            <button type="button" className="btn sm" title="关闭操作结果" aria-label="关闭操作结果"
              onClick={() => setBatchResult(null)}><X size={14} aria-hidden="true" /></button>
          </div>
          {batchResult.failed > 0 && <ul>{batchResult.results.filter(item => !item.success).map(item =>
            <li key={item.id}>#{item.id}：{item.error || "处理失败，请刷新后重试"}</li>)}</ul>}
        </div>}
        <div className="table-scroll">
          <table className="data-table cicd-agent-table">
            <thead>
              <tr>
                <th className="cicd-agent-selection-cell"><input type="checkbox" aria-label="选择当前页全部记录"
                  title="选择当前页可操作记录" disabled={!selectableRecords.length}
                  checked={selectableRecords.length > 0 && checkedRecords.length === selectableRecords.length}
                  ref={element => { if (element) element.indeterminate = checkedRecords.length > 0 && checkedRecords.length < selectableRecords.length; }}
                  onChange={event => setCheckedIds(event.target.checked ? selectableRecords.map(record => record.id) : [])} /></th>
                <th>ID</th>
                <th>官方名称</th>
                <th>版本</th>
                <th>仓库/分支</th>
                <th>Project/Chip</th>
                <th>MACA_VERSION</th>
                <th>Job</th>
                <th>Stage</th>
                <th>Code Owner</th>
                <th>责任人/角色</th>
                <th>{isTrashed ? "删除原因" : "原因摘要"}</th>
                <th>{isTrashed ? "删除时间" : "时间"}</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {records.map((record) => (
                <tr
                  key={record.id}
                  className={selectedId === record.id || checkedIds.includes(record.id) ? "selected" : ""}
                  onClick={() => openDetail(record.id)}
                >
                  <td className="cicd-agent-selection-cell" onClick={event => event.stopPropagation()}>
                    <input type="checkbox" aria-label={`选择记录 #${record.id}`} disabled={!selectable(record)} checked={checkedIds.includes(record.id)}
                      onChange={event => setCheckedIds(ids => event.target.checked ? [...ids, record.id] : ids.filter(id => id !== record.id))} />
                  </td>
                  <td>#{record.id}</td>
                  <td><b>{fmt(record.official_name)}</b><JiraPill id={record.known_fault?.config?.jira_id} />{record.known_fault?.state === "partial" && <small>部分异常关联 JIRA</small>}</td>
                  <td>{fmt(record.app_version)}</td>
                  <td><b>{fmt(record.git_url)}</b><small>{fmt(record.git_branch)}</small></td>
                  <td><b>{fmt(record.maca_project)}</b><small>{fmt(record.chip)}</small></td>
                  <td>{fmt(record.maca_version)}</td>
                  <td><b>{record.job_name}</b><small>#{record.build_number} · {fmt(record.job_type)}</small></td>
                  <td>{record.record_source === "release_gate" ? "Release 构建准入" : record.record_source === "test_case_result" ? "测试 case" : fmt(record.normalized_stage || record.failed_stage)}</td>
                  <td>{userDisplayLabel(record.code_owner, displayNames)}</td>
                  <td>
                    <b>{ownerLabel(record, displayNames)}</b>
                    <div className="cicd-agent-owner-tags">
                      <small className={`pill ${ownerRoleClass(effectiveOwnerRole(record))}`}>
                        {fmt(effectiveOwnerRole(record))}
                      </small>
                      {record.responsibility_status && record.responsibility_status !== "ai_suggested" && (
                        record.responsibility_status === "disputed" && !isTrashed ?
                        <button type="button" className="pill responsibility-disputed cicd-agent-dispute-entry"
                          title="查看已提交的责任反馈" onClick={(event) => {
                            event.stopPropagation(); openDetail(record.id, "responsibility");
                          }}><MessageSquareWarning size={12} aria-hidden="true" />有争议</button> :
                        <small className={`pill ${responsibilityStatusClass(record.responsibility_status)}`}>
                          {responsibilityStatusLabel(record.responsibility_status)}
                        </small>
                      )}
                    </div>
                  </td>
                  <td className="reason-cell">{isTrashed ? <>
                    {fmt(record.record_state_reason)}
                    <small>删除人：{userDisplayLabel(record.record_state_updated_by, displayNames)}</small>
                  </> : effectiveReason(record) || "暂无摘要"}</td>
                  <td>{formatDateTime(isTrashed ? record.record_state_updated_at : record.created_at)}</td>
                  <td className="cicd-agent-table-action">
                    <div className="cicd-agent-row-actions">
                      <button
                        className="btn sm cicd-agent-detail-trigger"
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation();
                          openDetail(record.id);
                        }}
                      >
                        <span>查看详情</span>
                        <span aria-hidden="true">›</span>
                      </button>
                      {!isTrashed && supportsRepro(record) && (canParticipate(record, currentUsername, currentRole)
                        || (record.repro_review_state && record.repro_review_state !== "none")) && (
                        <ReproEntry record={record} onClick={() => openDetail(record.id, "repro")} />
                      )}
                      {isRm && isTrashed && <>
                        <button className="btn sm" type="button" title="恢复到正常失败列表"
                          onClick={(event) => { event.stopPropagation(); openLifecycle("restore", [record]); }}>
                          <RotateCcw size={14} aria-hidden="true" />恢复
                        </button>
                        <button className="btn sm" type="button" title="彻底删除，无法在界面恢复"
                          onClick={(event) => { event.stopPropagation(); openLifecycle("purge", [record]); }}>
                          <Trash2 size={14} aria-hidden="true" />彻底删除
                        </button>
                      </>}
                    </div>
                  </td>
                </tr>
              ))}
              {!records.length && (
                <tr>
                  <td colSpan={14} className="muted center">
                    {recordsQuery.isLoading ? "正在加载..." : "没有匹配记录"}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {recordsQuery.error && (
        <div className="error-banner">
          加载失败：{recordsQuery.error instanceof Error ? recordsQuery.error.message : String(recordsQuery.error)}
        </div>
      )}
      {(optionsQuery.error || summaryQuery.error) && <div className="error-banner" role="alert">
        加载失败：{errorText(optionsQuery.error || summaryQuery.error)}
      </div>}

      {isRm && lifecycle && <FailureLifecycleDialog
        key={`${lifecycle.action}:${lifecycle.records.map(record => record.id).join(",")}`} records={lifecycle.records}
        batch={lifecycle.batch} action={lifecycle.action}
        onSubmit={submitLifecycle} onRefresh={refreshLifecycle} onClose={() => setLifecycle(null)} />}
      {ruleRecords && <KnownFaultDialog viewer={currentUsername} manager={isRm} records={ruleRecords} onClose={() => setRuleRecords(null)}
        onApplied={() => { void queryClient.invalidateQueries({ queryKey: ["cicd-agent"] }); }} />}

      {selectedId != null ? (
        <div
          className="dialog-backdrop cicd-agent-detail-backdrop"
          role="dialog"
          aria-modal={!lifecycle && !ruleRecords}
          aria-hidden={lifecycle || ruleRecords ? true : undefined}
          ref={element => { element?.toggleAttribute("inert", Boolean(lifecycle || ruleRecords)); }}
          aria-labelledby="failure-detail-title"
          onClick={closeDetail}
        >
          <FailureDetail
            key={`${recordState}:${selectedId}:${initialRepro}:${initialResponsibility}`}
            initialRepro={initialRepro}
            initialResponsibility={initialResponsibility}
            record={detailQuery.error ? undefined : detailQuery.data}
            loading={detailQuery.isFetching}
            error={detailQuery.error}
            readOnly={isTrashed || detailQuery.data?.record_state === "trashed"}
            displayNames={displayNames}
            canResolve={user?.role === "RM"}
            onFeedback={submitResponsibilityFeedback}
            onResolve={resolveResponsibility}
            onTrash={isRm && !isTrashed ? record => openLifecycle("trash", [record]) : undefined}
            onRule={!isTrashed ? record => setRuleRecords([record]) : undefined}
            onClose={closeDetail}
          />
        </div>
      ) : null}
    </section>
  );
}

function FilterInput({ label, type, value, onChange }: {
  label: string;
  type: string;
  value?: string;
  onChange: (value: string) => void;
}) {
  return (
    <label>
      {label}
      <input type={type} value={value ?? ""} onChange={(event) => onChange(event.target.value)} />
    </label>
  );
}

function FilterSelect({ label, value, options, formatOption, onChange }: {
  label: string;
  value?: string;
  options: string[];
  formatOption?: (value: string) => string;
  onChange: (value: string) => void;
}) {
  return (
    <label>
      {label}
      <select value={value ?? ""} onChange={(event) => onChange(event.target.value)}>
        <option value="">全部</option>
        {options.filter(Boolean).map((option) => (
          <option key={option} value={option}>{formatOption ? formatOption(option) : option}</option>
        ))}
      </select>
    </label>
  );
}

function FailureDetail({
  initialRepro,
  initialResponsibility,
  record,
  loading,
  error,
  readOnly,
  displayNames,
  canResolve,
  onFeedback,
  onResolve,
  onTrash,
  onRule,
  onClose,
}: {
  initialRepro: boolean;
  initialResponsibility: boolean;
  record?: FailureRecordDetail;
  loading: boolean;
  error: unknown;
  readOnly: boolean;
  displayNames: Record<string, string>;
  canResolve: boolean;
  onFeedback: (recordId: number, payload: FailureResponsibilityFeedbackPayload) => Promise<void>;
  onResolve: (recordId: number, payload: FailureResponsibilityResolutionPayload) => Promise<void>;
  onTrash?: (record: FailureRecordListItem) => void;
  onRule?: (record: FailureRecordListItem) => void;
  onClose: () => void;
}) {
  const { user } = useAuth();
  const canAdopt = Boolean(record && supportsRepro(record) && canParticipate(record, user?.username || "", user?.role));
  const [actionMode, setActionMode] = useState<"feedback" | "resolution" | null>(null);
  const [responsibilityExpanded, setResponsibilityExpanded] = useState(initialResponsibility);
  const [reproExpanded, setReproExpanded] = useState(initialRepro);
  const [feedbackForm, setFeedbackForm] = useState<FailureResponsibilityFeedbackPayload>({
    feedback_type: "owner_wrong",
    reason: "",
    suggested_owner_account: "",
    suggested_owner_role: "Code Owner",
    evidence: "",
  });
  const [resolutionForm, setResolutionForm] = useState<FailureResponsibilityResolutionPayload>({
    action: "confirm",
    final_owner_account: "",
    final_owner_role: "DevOps",
    final_reason_summary: "",
    final_action_suggestion: "",
    note: "",
  });
  const [submitting, setSubmitting] = useState<"feedback" | "resolution" | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    if (!record) return;
    const suggestion = latestFeedbackSuggestion(record);
    const feedbackRole = suggestion?.role ?? normalizeResponsibilityRole(effectiveOwnerRole(record));
    const feedbackAccount = suggestion?.account ?? responsibilityOwnerAccount(record, feedbackRole);
    const resolutionRole = (
      record.responsibility_status === "disputed" && suggestion
        ? suggestion.role
        : normalizeResponsibilityRole(effectiveOwnerRole(record))
    );
    setActionMode(null);
    setResponsibilityExpanded(initialResponsibility);
    setFormError(null);
    setFeedbackForm({
      feedback_type: "owner_wrong",
      reason: "",
      suggested_owner_account: feedbackAccount,
      suggested_owner_role: feedbackRole,
      evidence: "",
    });
    setResolutionForm({
      action: ["disputed", "known_fault_temporary", "known_fault_assigned"].includes(record.responsibility_status || "") ? "correct" : "confirm",
      final_owner_account: responsibilityOwnerAccount(record, resolutionRole),
      final_owner_role: resolutionRole,
      final_reason_summary: record.final_reason_summary || "",
      final_action_suggestion: record.final_action_suggestion || "",
      note: "",
    });
  }, [record, initialResponsibility]);

  function openFeedback() {
    setReproExpanded(false);
    setResponsibilityExpanded(true);
    setFormError(null);
    setActionMode((value) => value === "feedback" ? null : "feedback");
  }

  function openResolution() {
    setReproExpanded(false);
    setResolutionForm((value) => ({ ...value, source_repro_task_id: undefined }));
    setResponsibilityExpanded(true);
    setFormError(null);
    setActionMode((value) => value === "resolution" ? null : "resolution");
  }

  function toggleResponsibilityChain() {
    setResponsibilityExpanded((value) => {
      const nextValue = !value;
      if (!nextValue) {
        setActionMode(null);
        setFormError(null);
      }
      return nextValue;
    });
  }

  function useReproReport(task: ReproTask) {
    const diagnosis = task.report?.diagnosis;
    if (!record || !diagnosis) return;
    setResolutionForm({
      action: diagnosis.suggested_role === "Unresolved" ? "unresolved" : "correct",
      final_owner_role: diagnosis.suggested_role,
      final_owner_account: diagnosis.suggested_role === "DevOps" ? DEVOPS_OWNER_ACCOUNT : record.code_owner || "",
      final_reason_summary: diagnosis.summary,
      final_action_suggestion: diagnosis.action_suggestion,
      note: `参考复议 ${task.id}: ${diagnosis.responsibility_reason}`,
      source_repro_task_id: task.id,
    });
    setReproExpanded(false);
    setResponsibilityExpanded(true);
    setActionMode("resolution");
    setFormError(null);
  }

  async function submitFeedback(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!record) return;
    if (!String(feedbackForm.reason || "").trim()) {
      setFormError("请填写反馈原因");
      return;
    }
    if (!String(feedbackForm.suggested_owner_account || "").trim()) {
      setFormError("请选择建议责任归属");
      return;
    }
    setSubmitting("feedback");
    setFormError(null);
    try {
      await onFeedback(record.id, feedbackForm);
      setActionMode(null);
    } catch (error) {
      setFormError(errorText(error));
    } finally {
      setSubmitting(null);
    }
  }

  async function submitResolution(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!record) return;
    if (resolutionForm.action === "correct") {
      if (!String(resolutionForm.final_owner_account || "").trim()) {
        setFormError("请选择最终责任归属");
        return;
      }
      if (!String(resolutionForm.final_owner_role || "").trim()) {
        setFormError("请选择最终责任角色");
        return;
      }
    }
    setSubmitting("resolution");
    setFormError(null);
    try {
      await onResolve(record.id, resolutionForm);
      setActionMode(null);
    } catch (error) {
      setFormError(errorText(error));
    } finally {
      setSubmitting(null);
    }
  }

  if (!record) {
    return (
      <section
        className="panel p-2r cicd-agent-detail-dialog"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="section-head-row">
          <h3 id="failure-detail-title">记录详情</h3>
          <button className="btn sm cicd-agent-detail-close" type="button" onClick={onClose}>
            <span aria-hidden="true">×</span>
            关闭
          </button>
        </div>
        {error ? <p className="action-err" role="alert">加载失败：{errorText(error)}</p>
          : <p className="muted">{loading ? "正在加载..." : "没有找到记录详情"}</p>}
      </section>
    );
  }

  const latestSuggestion = latestFeedbackSuggestion(record);

  return (
    <section
      className="panel p-2r cicd-agent-detail-dialog"
      onClick={(event) => event.stopPropagation()}
    >
      <div className="section-head-row">
        <h3 id="failure-detail-title">记录详情</h3>
        <div className="cicd-agent-detail-actions">
          {record.build_url && (
            <a className="btn sm jenkins-link" href={record.build_url} target="_blank" rel="noreferrer">
              打开 Jenkins
            </a>
          )}
          {!readOnly && (record.record_source !== "release_gate" || canResolve) && <button
            className="btn sm cicd-agent-feedback-trigger"
            type="button"
            onClick={openFeedback}
          >
            责任反馈
          </button>}
          {!readOnly && canResolve && (
            <button
              className="btn sm cicd-agent-resolution-trigger"
              type="button"
              onClick={openResolution}
            >
              处理责任
            </button>
          )}
          {!readOnly && supportsRepro(record) && (
            <button type="button" className="btn sm cicd-agent-detail-trigger" aria-expanded={reproExpanded}
              onClick={() => { setReproExpanded((value) => !value); setResponsibilityExpanded(false); setActionMode(null); }}>
              复议诊断
            </button>
          )}
          <button
            className="btn ghost sm cicd-agent-chain-trigger"
            type="button"
            aria-expanded={responsibilityExpanded}
            onClick={toggleResponsibilityChain}
          >
            责任链
          </button>
          {!readOnly && onTrash && <button
            className="btn sm cicd-agent-detail-trash"
            type="button" title="移入回收站，需再次确认"
            disabled={loading || submitting !== null}
            onClick={() => onTrash(record)}
          >
            <Trash2 size={18} strokeWidth={2.2} aria-hidden="true" />
            移入回收站
          </button>}
          {!readOnly && onRule && record.record_source !== "release_gate" && (user?.role === "RM" || (record.record_source === "test_case_result" && record.code_owner?.toLowerCase() === user?.username.toLowerCase())) && <button className="btn sm" onClick={() => onRule(record)}>
            <FileSearch size={16} />{user?.role === "RM" ? "据此创建故障规则" : "上报 JIRA 故障"}
          </button>}
          <button className="btn sm cicd-agent-detail-close" type="button" onClick={onClose}>
            <span aria-hidden="true">×</span>
            关闭
          </button>
        </div>
      </div>
      <div className="cicd-agent-responsibility-strip">
        <span>责任</span>
        <b>{ownerLabel(record, displayNames)}</b>
        <small>{fmt(effectiveOwnerRole(record))}</small>
        <small className={`pill ${responsibilityStatusClass(record.responsibility_status)}`}>
          {record.record_source === "release_gate" && record.responsibility_status === "ai_suggested" ? "发布准入规则分配" : record.record_source === "test_case_result" && record.responsibility_status === "ai_suggested" ? "测试结果规则分配" : responsibilityStatusLabel(record.responsibility_status)}
        </small>
      </div>
      {!readOnly && supportsRepro(record) && reproExpanded && <FailureReproPanel key={record.id} recordId={record.id}
        canResolve={canAdopt} canRequest={canAdopt} onUseReport={useReproReport} />}
      {record.known_fault && <div className="known-fault-record">
        {record.known_fault.state === "conflict" ? <>已知故障规则冲突：{record.known_fault.rules?.map(r => `#${r.id} ${r.name}`).join("、")}；未自动改派。</>
          : <><strong>{record.known_fault.name}</strong> <JiraPill id={record.known_fault.config?.jira_id} /> · #{record.known_fault.rule_id} v{record.known_fault.revision}
            <span> · {record.known_fault.state === "partial" ? `部分命中 ${record.known_fault.evidence?.matched_count}/${record.known_fault.evidence?.total_abnormal} 个异常；整条记录责任保持原状` : record.known_fault.state === "scope_changed" ? "后续批次超出匹配范围，已撤回自动挂靠" : ["known_fault_temporary", "known_fault_assigned"].includes(record.responsibility_status || "") ? "当前生效" : "后续已有人工处理"}</span>
            {record.known_fault.config?.summary && <div>故障说明：{record.known_fault.config.summary}</div>}
            {record.known_fault.config?.root_team && <div>关联团队：{record.known_fault.config.root_team}</div>}
            <details><summary>命中证据</summary><pre>{record.known_fault.evidence?.quotes.join("\n")}</pre>{!!record.known_fault.evidence?.unmatched_quotes?.length && <><b>未覆盖的异常</b><pre>{record.known_fault.evidence.unmatched_quotes.join("\n")}</pre></>}</details></>}
      </div>}
      {responsibilityExpanded && (
        <section className="cicd-agent-responsibility-panel">
        <div className="cicd-agent-responsibility-head">
          <div>
            <h4>责任链</h4>
            <span className="muted small">
              当前状态：
              <b className={`pill ${responsibilityStatusClass(record.responsibility_status)}`}>
                {record.record_source === "release_gate" && record.responsibility_status === "ai_suggested" ? "发布准入规则分配" : record.record_source === "test_case_result" && record.responsibility_status === "ai_suggested" ? "测试结果规则分配" : responsibilityStatusLabel(record.responsibility_status)}
              </b>
            </span>
          </div>
        </div>
        <div className="cicd-agent-responsibility-grid">
          <Detail label={["test_case_result", "release_gate"].includes(record.record_source || "") ? "规则分配责任人" : "AI建议责任人"} value={userDisplayLabel(record.owner_account, displayNames)} />
          <Detail label={["test_case_result", "release_gate"].includes(record.record_source || "") ? "规则分配角色" : "AI建议角色"} value={record.owner_role} />
          <Detail
            label="反馈建议责任人"
            value={latestSuggestion ? userDisplayLabel(latestSuggestion.account, displayNames) : null}
          />
          <Detail label="反馈建议角色" value={latestSuggestion?.role} />
          <Detail label="最终责任人" value={userDisplayLabel(record.final_owner_account, displayNames)} />
          <Detail label="最终责任角色" value={record.final_owner_role} />
          <Detail label="最近处理人" value={userDisplayLabel(record.responsibility_updated_by, displayNames)} />
          <Detail label="最近处理时间" value={formatDateTime(record.responsibility_updated_at)} />
          <Detail label="责任备注" value={record.responsibility_note} wide />
          <Detail label={["test_case_result", "release_gate"].includes(record.record_source || "") ? "分配依据" : "AI定责依据"} value={record.route_reason || record.owner_reason} wide />
        </div>

        {!readOnly && actionMode === "feedback" && (
          <form className="cicd-agent-responsibility-form" onSubmit={(event) => void submitFeedback(event)}>
            <div className="cicd-agent-form-grid">
              <label>
                反馈类型
                <select
                  value={feedbackForm.feedback_type}
                  onChange={(event) => setFeedbackForm((current) => ({
                    ...current,
                    feedback_type: event.target.value,
                  }))}
                >
                  {FEEDBACK_TYPE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>{option.label}</option>
                  ))}
                </select>
              </label>
              <label>
                建议责任归属
                <select
                  value={normalizeResponsibilityRole(feedbackForm.suggested_owner_role)}
                  onChange={(event) => setFeedbackForm((current) => ({
                    ...current,
                    suggested_owner_role: event.target.value as ResponsibilityOwnerRole,
                    suggested_owner_account: responsibilityOwnerAccount(
                      record,
                      event.target.value as ResponsibilityOwnerRole,
                    ),
                  }))}
                >
                  {RESPONSIBILITY_OWNER_ROLES.map((role) => (
                    <option key={role} value={role}>
                      {responsibilityChoiceLabel(record, role, displayNames)}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label>
              反馈原因
              <textarea
                value={feedbackForm.reason}
                onChange={(event) => setFeedbackForm((current) => ({
                  ...current,
                  reason: event.target.value,
                }))}
                rows={3}
                placeholder="说明为什么当前责任认定不准确"
              />
            </label>
            <label>
              证据/补充日志
              <textarea
                value={feedbackForm.evidence ?? ""}
                onChange={(event) => setFeedbackForm((current) => ({
                  ...current,
                  evidence: event.target.value,
                }))}
                rows={3}
                placeholder="可选，贴关键日志、链接或沟通结论"
              />
            </label>
            <FormActions
              error={formError}
              submitting={submitting === "feedback"}
              submitLabel="提交反馈"
              onCancel={() => {
                setActionMode(null);
                setFormError(null);
              }}
            />
          </form>
        )}

        {!readOnly && actionMode === "resolution" && (canResolve || (canAdopt && resolutionForm.source_repro_task_id)) && (
          <form className="cicd-agent-responsibility-form" onSubmit={(event) => void submitResolution(event)}>
            <div className="cicd-agent-form-grid">
              <label>
                处理方式
                <select
                  value={resolutionForm.action}
                  disabled={!canResolve}
                  onChange={(event) => setResolutionForm((current) => ({
                    ...current,
                    action: event.target.value as FailureResponsibilityResolutionPayload["action"],
                    ...(
                      event.target.value === "correct"
                        ? rolePayload(record, normalizeResponsibilityRole(current.final_owner_role))
                        : {}
                    ),
                  }))}
                >
                  <option value="confirm">确认 AI 判断正确</option>
                  <option value="correct">{!canResolve ? "采纳复议责任结论" : "修正最终责任人"}</option>
                  <option value="unresolved">暂无法判定</option>
                </select>
              </label>
              <label>
                最终责任归属
                <select
                  value={normalizeResponsibilityRole(resolutionForm.final_owner_role)}
                  disabled={!canResolve || resolutionForm.action !== "correct"}
                  onChange={(event) => setResolutionForm((current) => ({
                    ...current,
                    ...rolePayload(record, event.target.value as ResponsibilityOwnerRole),
                  }))}
                >
                  {RESPONSIBILITY_OWNER_ROLES.map((role) => (
                    <option key={role} value={role}>
                      {responsibilityChoiceLabel(record, role, displayNames)}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label>
              最终原因摘要
              <textarea
                value={resolutionForm.final_reason_summary ?? ""}
                readOnly={!canResolve}
                onChange={(event) => setResolutionForm((current) => ({
                  ...current,
                  final_reason_summary: event.target.value,
                }))}
                rows={3}
                placeholder="可选；填写后周报和查询会优先使用这里"
              />
            </label>
            <label>
              最终处理建议
              <textarea
                value={resolutionForm.final_action_suggestion ?? ""}
                readOnly={!canResolve}
                onChange={(event) => setResolutionForm((current) => ({
                  ...current,
                  final_action_suggestion: event.target.value,
                }))}
                rows={3}
                placeholder="可选；填写后周报和查询会优先使用这里"
              />
            </label>
            <label>
              处理备注
              <textarea
                value={resolutionForm.note ?? ""}
                onChange={(event) => setResolutionForm((current) => ({
                  ...current,
                  note: event.target.value,
                }))}
                rows={3}
                placeholder="记录确认依据或改派原因"
              />
            </label>
            <FormActions
              error={formError}
              submitting={submitting === "resolution"}
              submitLabel="保存处理"
              onCancel={() => {
                setActionMode(null);
                setFormError(null);
              }}
            />
          </form>
        )}


        {(record.responsibility_events ?? []).length > 0 && (
          <div className="cicd-agent-responsibility-events">
            <h5>处理历史</h5>
            {(record.responsibility_events ?? []).slice(0, 6).map((event) => (
              <div key={event.id} className="cicd-agent-responsibility-event">
                <b>{responsibilityStatusLabel(event.to_status)}</b>
                <span>
                  {userDisplayLabel(event.actor, displayNames)} · {fmt(event.actor_role)} ·{" "}
                  {formatDateTime(event.created_at)}
                </span>
                <p>
                  {event.reason || event.evidence || event.feedback_type || "无备注"}
                  {feedbackSuggestionLabel(record, event, displayNames)
                    ? `；建议：${feedbackSuggestionLabel(record, event, displayNames)}`
                    : ""}
                </p>
              </div>
            ))}
          </div>
        )}
        </section>
      )}
      <div className="cicd-agent-detail-grid">
        {readOnly && <>
          <Detail label="记录状态" value="回收站（只读）" />
          <Detail label="删除人" value={userDisplayLabel(record.record_state_updated_by, displayNames)} />
          <Detail label="删除时间" value={formatDateTime(record.record_state_updated_at)} />
          <Detail label="删除原因" value={record.record_state_reason} wide />
        </>}
        <Detail label="Job" value={`${record.job_name} #${record.build_number}`} />
        <Detail label="Stage" value={record.record_source === "release_gate" ? "Release 构建准入" : record.record_source === "test_case_result" ? "测试 case（按构建汇总）" : record.normalized_stage || record.failed_stage} />
        <Detail label="Code Owner" value={userDisplayLabel(record.code_owner, displayNames)} />
        <Detail label="责任人" value={ownerLabel(record, displayNames)} />
        <Detail label="责任角色" value={effectiveOwnerRole(record)} />
        <Detail label="官方名称" value={record.official_name} />
        <Detail label="版本" value={record.app_version} />
        <Detail label="仓库" value={record.git_url} />
        <Detail label="分支" value={record.git_branch} />
        <Detail label="Project/Chip" value={`${fmt(record.maca_project)} / ${fmt(record.chip)}`} />
        <Detail label="MACA_VERSION（镜像版本）" value={record.maca_version} />
        {record.record_source !== "test_case_result" && <Detail label="Rule" value={record.matched_rule_id} />}
        <Detail label="原因摘要" value={effectiveReason(record)} wide />
        {record.record_source !== "test_case_result" && <Detail label="关键错误" value={record.key_error_snippet} wide preserve />}
        <Detail label="建议" value={effectiveAction(record)} wide />
      </div>
      {record.test_summary && <section className="cicd-case-results" aria-label="测试 case 结果">
        <h4>测试 case 结果</h4>
        {record.test_summary.groups.map(group => <details key={`${group.ecc_state}-${group.chip}-${group.arch}-${group.platform}-${group.image_alias}`}>
          <summary>
            <b>ECC {group.ecc_state} · {group.chip} · {group.platform} · {group.image_alias}</b>
            <span>通过 {group.counts.Passed}/{group.total} · 失败 {group.counts.Failed} · 超时 {group.counts.Timeout} · 中止 {group.counts.Aborted} · 取消 {group.counts.CANCEL}{group.counts.Exception ? ` · 执行异常 ${group.counts.Exception}` : ""}</span>
          </summary>
          <table className="cicd-case-table">
            <thead><tr><th>Case</th><th>结果</th><th>耗时</th><th>测试镜像</th></tr></thead>
            <tbody>{group.cases.map(testCase => <tr key={`${testCase.name}-${testCase.image}`}>
              <td>{testCase.name}</td>
              <td className={testCase.status === "Failed" || testCase.status === "Timeout" ? "case-result-failed" : ""}>{({Passed: "通过", Failed: "失败", Timeout: "超时", Aborted: "中止", CANCEL: "取消", Exception: "执行异常"} as Record<string, string>)[testCase.status] || testCase.status}</td>
              <td>{testCase.duration || "N/A"}</td><td>{testCase.image}</td>
            </tr>)}</tbody>
          </table>
        </details>)}
        {record.test_summary.pending_groups ? record.test_summary.pending_groups.map(group =>
          <p className="muted" key={`${group.ecc_state}-${group.chip}-${group.arch}-${group.platform}-${group.image_alias}`}>ECC {group.ecc_state} · {group.chip} · {group.platform} · {group.image_alias}：尚未收到测试结果</p>) :
          record.test_summary.expected_ecc_states.filter(mode => !record.test_summary?.reported_ecc_states.includes(mode)).map(mode => <p className="muted" key={mode}>ECC {mode}：尚未收到测试结果</p>)}
      </section>}
    </section>
  );
}

function FormActions({ submitting, submitLabel, onCancel, error }: {
  submitting: boolean;
  submitLabel: string;
  onCancel: () => void;
  error: string | null;
}) {
  return (
    <div className="cicd-agent-form-actions">
      {error && <span className="action-err" role="alert">{error}</span>}
      <button className="btn primary sm" type="submit" disabled={submitting}>
        {submitting ? "保存中..." : submitLabel}
      </button>
      <button className="btn ghost sm" type="button" disabled={submitting} onClick={onCancel}>
        取消
      </button>
    </div>
  );
}

function Detail({ label, value, wide = false, preserve = false }: {
  label: string;
  value?: string | null;
  wide?: boolean;
  preserve?: boolean;
}) {
  return (
    <div className={wide ? "detail-item wide" : "detail-item"}>
      <span>{label}</span>
      <p className={preserve ? "preserve" : ""}>{fmt(value)}</p>
    </div>
  );
}
