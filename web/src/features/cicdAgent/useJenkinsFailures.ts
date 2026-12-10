import { useCallback, useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation } from "react-router-dom";
import { useAuth } from "../../api/AuthContext";
import { apiGet } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import type { StatePayload } from "../../types";
import {
  changeFailureState,
  changeFailureStates,
  fetchFailureDetail,
  fetchFailureFilterOptions,
  fetchFailureRecords,
  fetchFailureSummary,
  jiraReportRestriction,
  resolveFailureResponsibility,
  submitFailureResponsibilityFeedback,
  type FailureBatchLifecycleResponse,
  type FailureLifecycleAction,
  type FailureRecordFilters,
  type FailureRecordListItem,
  type FailureRecordView,
  type FailureResponsibilityFeedbackPayload,
  type FailureResponsibilityResolutionPayload,
} from "./cicdAgentApi";
import {
  SUMMARY_COLLAPSED_LIMIT,
  emptyFilters,
  filtersFromSearch,
  linkedFailureId,
  summaryFilterKey,
  uniqueOptions,
  type SummaryGroupKey,
} from "./failureFormatters";

export function useJenkinsFailures() {
  const { user } = useAuth();
  const currentUsername = user?.username ?? "";
  const currentRole = user?.role;
  const isRm = currentRole === "RM";
  const { search } = useLocation();
  const queryClient = useQueryClient();

  const [view, setView] = useState<FailureRecordView>("active");
  const recordState = isRm ? view : "active";
  const isTrashed = recordState === "trashed";
  const [normalFilters, setNormalFilters] = useState<FailureRecordFilters>(() =>
    filtersFromSearch(search, currentUsername, currentRole),
  );
  const [trashFilters, setTrashFilters] = useState<FailureRecordFilters>({});
  const filters = isTrashed ? trashFilters : normalFilters;
  const setFilters = isTrashed ? setTrashFilters : setNormalFilters;
  const [normalPage, setNormalPage] = useState(1);
  const [trashPage, setTrashPage] = useState(1);
  const page = isTrashed ? trashPage : normalPage;
  const setPage = isTrashed ? setTrashPage : setNormalPage;
  const [lifecycle, setLifecycle] = useState<{
    records: FailureRecordListItem[];
    action: FailureLifecycleAction;
    batch: boolean;
  } | null>(null);
  const [checkedIds, setCheckedIds] = useState<number[]>([]);
  const [ruleRecords, setRuleRecords] = useState<FailureRecordListItem[] | null>(null);
  const [batchResult, setBatchResult] = useState<
    (FailureBatchLifecycleResponse & { action: FailureLifecycleAction }) | null
  >(null);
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
      ...Object.fromEntries(
        Object.entries(filters).filter(
          ([key, value]) => value && (!isTrashed || !["pending_rm_review", "has_repro"].includes(key)),
        ),
      ),
      ...(isTrashed ? { record_state: "trashed" as const } : {}),
    }),
    [filters, isTrashed],
  );

  useEffect(() => {
    setCheckedIds([]);
  }, [activeFilters, page, currentUsername, user?.role]);

  const recordsQuery = useQuery({
    queryKey: queryKeys.cicdAgent.failures(user, activeFilters, page),
    queryFn: () => fetchFailureRecords(activeFilters, page),
    refetchInterval: 15000,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const optionsQuery = useQuery({
    queryKey: queryKeys.cicdAgent.filterOptions(
      user,
      recordState,
      filters.date_from ?? "",
      filters.date_to ?? "",
    ),
    queryFn: () =>
      fetchFailureFilterOptions({
        date_from: filters.date_from,
        date_to: filters.date_to,
        ...(isTrashed ? { record_state: "trashed" } : {}),
      }),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const summaryQuery = useQuery({
    queryKey: queryKeys.cicdAgent.summary(user, activeFilters, summaryGroup),
    queryFn: () => fetchFailureSummary(activeFilters, summaryGroup),
    refetchInterval: 15000,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const stateQuery = useQuery({
    queryKey: queryKeys.state.summary(user),
    queryFn: () => apiGet<StatePayload>("/api/state"),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const detailQuery = useQuery({
    queryKey: queryKeys.cicdAgent.failureDetail(user, selectedId ?? 0, recordState),
    queryFn: () => fetchFailureDetail(selectedId as number, recordState),
    enabled: selectedId != null,
    staleTime: 0,
    refetchOnWindowFocus: false,
  });

  const filterOptions = optionsQuery.data;
  const displayNames = stateQuery.data?.user_display_names ?? {};
  const records = useMemo(() => recordsQuery.data?.records ?? [], [recordsQuery.data?.records]);
  const selectable = useCallback(
    (record: FailureRecordListItem) => isRm || !jiraReportRestriction(record, currentUsername),
    [isRm, currentUsername],
  );
  const selectableRecords = useMemo(() => records.filter(selectable), [records, selectable]);
  const checkedRecords = useMemo(
    () => records.filter((record) => checkedIds.includes(record.id)),
    [records, checkedIds],
  );

  useEffect(() => {
    if (!recordsQuery.data) return;
    const visible = new Set(recordsQuery.data.records.map((record) => record.id));
    setCheckedIds((ids) => ids.filter((id) => visible.has(id)));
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
    () => uniqueOptions([...(filterOptions?.owners ?? []).map((o) => o.code_owner), filters.code_owner]),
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
    void queryClient.invalidateQueries({ queryKey: queryKeys.cicdAgent.root(user) });
  }

  async function submitResponsibilityFeedback(
    recordId: number,
    payload: FailureResponsibilityFeedbackPayload,
  ) {
    const result = await submitFailureResponsibilityFeedback(recordId, payload);
    queryClient.setQueryData(queryKeys.cicdAgent.failureDetail(user, recordId, "active"), result.record);
    await queryClient.invalidateQueries({ queryKey: queryKeys.cicdAgent.root(user) });
  }

  async function resolveResponsibility(
    recordId: number,
    payload: FailureResponsibilityResolutionPayload,
  ) {
    const result = await resolveFailureResponsibility(recordId, payload);
    queryClient.setQueryData(queryKeys.cicdAgent.failureDetail(user, recordId, "active"), result.record);
    await queryClient.invalidateQueries({ queryKey: queryKeys.cicdAgent.root(user) });
  }

  function openDetail(id: number, targetView: "record" | "repro" | "responsibility" = "record") {
    setInitialRepro(targetView === "repro");
    setInitialResponsibility(targetView === "responsibility");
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
    setLifecycle({ action, records: [...selected], batch });
  }

  async function submitLifecycle(reason: string) {
    if (!isRm || !lifecycle) return;
    let successfulIds: number[];
    if (lifecycle.batch) {
      const result = await changeFailureStates(
        lifecycle.records.map((record) => record.id),
        lifecycle.action,
        reason,
      );
      setBatchResult({ ...result, action: lifecycle.action });
      successfulIds = result.results.filter((item) => item.success).map((item) => item.id);
      setCheckedIds(result.results.filter((item) => !item.success).map((item) => item.id));
    } else {
      await changeFailureState(lifecycle.records[0].id, lifecycle.action, reason);
      successfulIds = [lifecycle.records[0].id];
      setCheckedIds((ids) => ids.filter((id) => !successfulIds.includes(id)));
    }
    closeDetail();
    if (records.length && records.every((record) => successfulIds.includes(record.id)) && page > 1) {
      setPage((value) => value - 1);
    }
    await refreshLifecycle();
  }

  async function refreshLifecycle() {
    closeDetail();
    await queryClient.cancelQueries({ queryKey: queryKeys.cicdAgent.root(user) });
    queryClient.removeQueries({ queryKey: queryKeys.cicdAgent.failureDetailRoot(user) });
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.cicdAgent.root(user) }),
      queryClient.invalidateQueries({ queryKey: queryKeys.cicdAgent.reproLogsRoot(user) }),
      queryClient.invalidateQueries({ queryKey: queryKeys.cicdAgent.reproLogRoot(user) }),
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

  return {
    user,
    currentUsername,
    currentRole,
    isRm,
    recordState,
    isTrashed,
    filters,
    page,
    setPage,
    lifecycle,
    setLifecycle,
    checkedIds,
    setCheckedIds,
    ruleRecords,
    setRuleRecords,
    batchResult,
    setBatchResult,
    selectedId,
    initialRepro,
    initialResponsibility,
    summaryGroup,
    summaryExpanded,
    setSummaryExpanded,
    recordsQuery,
    optionsQuery,
    summaryQuery,
    detailQuery,
    filterOptions,
    displayNames,
    records,
    selectable,
    selectableRecords,
    checkedRecords,
    pageInfo,
    allSummaryGroups,
    summaryGroups,
    onlyMine,
    currentSummaryFilterValue,
    codeOwnerOptions,
    updateFilter,
    toggleOnlyMine,
    applySummaryFilter,
    clearSummaryFilter,
    changeSummaryGroup,
    resetFilters,
    refresh,
    invalidateAll: () => void queryClient.invalidateQueries({ queryKey: queryKeys.cicdAgent.root(user) }),
    submitResponsibilityFeedback,
    resolveResponsibility,
    openDetail,
    closeDetail,
    switchView,
    openLifecycle,
    submitLifecycle,
    refreshLifecycle,
  };
}
