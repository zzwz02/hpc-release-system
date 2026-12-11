import React, { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { downloadCsv } from "../../lib/csv";
import { errorMessage } from "../../lib/errorMessage";
import { formatGerritUrl } from "../../lib/git";
import { formatServerTime } from "../../lib/time";
import type { QaReportRowMeta, StatePayload } from "../../types";
import { shortCommit } from "../appWorkbench/helpers";
import { QaChipLegend } from "./QaChipLegend";
import { fetchQaReports } from "./useQaReport";

const QA_RELEASE_REPORT_DEFAULT_HIDDEN = new Set([
  "描述",
  "官方URL",
  "OS",
  "Python version",
  "PyTorch version",
  "开发者社区发布包支持python版本",
  "开发者社区发布包支持的底层框架及版本",
]);

type ReportKind = "release" | "test";

interface QaReleaseListPaneProps {
  releaseId: string;
  kind: ReportKind;
  title: string;
  hint: string;
  releases: StatePayload["releases"];
}

interface ReportFilterState {
  filter: string;
  colFilters: Record<number, string>;
  sort: { col: number; dir: 1 | -1 };
  visibleCols: Set<string> | null;
  compareId: string;
}

function defaultFilter(): ReportFilterState {
  return {
    filter: "",
    colFilters: {},
    sort: { col: -1, dir: 1 },
    visibleCols: null,
    compareId: "",
  };
}

export function QaReleaseListPane({
  releaseId,
  kind,
  title,
  hint,
  releases,
}: QaReleaseListPaneProps) {
  const { user } = useAuth();
  const [filterState, setFilterState] = useState<ReportFilterState>(defaultFilter);

  useEffect(() => {
    setFilterState(defaultFilter());
  }, [releaseId]);

  const { data, isFetching, error, refetch } = useQuery({
    queryKey: queryKeys.qaReports.list(user, releaseId, filterState.compareId),
    queryFn: () => fetchQaReports(releaseId, filterState.compareId),
    enabled: false,
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: false,
  });

  const prevCompareRef = useRef(filterState.compareId);
  useEffect(() => {
    if (prevCompareRef.current !== filterState.compareId && data) {
      void refetch();
    }
    prevCompareRef.current = filterState.compareId;
  }, [filterState.compareId, data, refetch]);

  const columnsKey =
    (kind === "release" ? data?.release_report.columns : data?.test_cmd.columns)?.join("\0") ?? "";
  const previousColumns = useRef("");
  useEffect(() => {
    if (previousColumns.current && columnsKey && previousColumns.current !== columnsKey) {
      setFilterState((previous) => ({ ...previous, colFilters: {}, sort: { col: -1, dir: 1 } }));
    }
    if (columnsKey) previousColumns.current = columnsKey;
  }, [columnsKey]);

  if (!releaseId) {
    return (
      <div className="panel">
        <div className="panel-body">
          <EmptyState compact title="请选择 release。" />
        </div>
      </div>
    );
  }

  const rawData = data ? (kind === "release" ? data.release_report : data.test_cmd) : null;

  return (
    <div className="panel">
      <div className="panel-head">
        <h2>{title}</h2>
      </div>
      <div className="panel-body">
        {error && (
          <Notice tone="error">加载失败：{errorMessage(error)}</Notice>
        )}
        {!rawData && !isFetching && (
          <EmptyState
            compact
            title="点击加载当前版本报告"
            description={hint}
            action={
              <button className="btn primary" onClick={() => void refetch()} disabled={isFetching}>
                加载报告
              </button>
            }
          />
        )}
        {isFetching && <EmptyState compact title="加载中…" />}
        {rawData && data && (
          <ReportTable
            kind={kind}
            data={rawData}
            filterState={filterState}
            onFilterChange={setFilterState}
            releases={releases}
            releaseId={releaseId}
            generatedAt={data.generated_at}
            releaseName={data.release_name}
            onRefresh={() => void refetch()}
          />
        )}
      </div>
    </div>
  );
}

interface ReportTableProps {
  kind: ReportKind;
  data: {
    columns: string[];
    rows: string[][];
    rows_meta?: QaReportRowMeta[];
  };
  filterState: ReportFilterState;
  onFilterChange: React.Dispatch<React.SetStateAction<ReportFilterState>>;
  releases: StatePayload["releases"];
  releaseId: string;
  generatedAt: string;
  releaseName: string;
  onRefresh: () => void;
}

function ReportTable({
  kind,
  data,
  filterState,
  onFilterChange,
  releases,
  releaseId,
  generatedAt,
  releaseName,
  onRefresh,
}: ReportTableProps) {
  const { columns, rows, rows_meta } = data;

  const visibleIndexes = (() => {
    if (kind !== "release") {
      return columns.map((_, i) => i);
    }
    const colSet = filterState.visibleCols;
    const idxs = columns
      .map((c, i) => {
        const visible = colSet ? colSet.has(c) : !QA_RELEASE_REPORT_DEFAULT_HIDDEN.has(c);
        return visible ? i : -1;
      })
      .filter((i) => i >= 0);
    return idxs.length ? idxs : [0];
  })();

  const filteredRows = (() => {
    const q = filterState.filter.trim().toLowerCase();
    const colEntries = Object.entries(filterState.colFilters)
      .map(([k, v]) => [Number(k), v.trim().toLowerCase()] as [number, string])
      .filter(([, v]) => v !== "");
    const meta = rows_meta ?? [];
    let rs = rows.map((row, idx) => ({ row, meta: meta[idx] ?? null }));
    if (q) rs = rs.filter((x) => x.row.some((c) => String(c ?? "").toLowerCase().includes(q)));
    if (colEntries.length) {
      rs = rs.filter((x) =>
        colEntries.every(([i, v]) => String(x.row[i] ?? "").toLowerCase().includes(v)),
      );
    }
    const { col, dir } = filterState.sort;
    if (col >= 0) {
      rs.sort((a, b) =>
        dir *
        String(a.row[col] ?? "").localeCompare(String(b.row[col] ?? ""), "zh-CN", {
          numeric: true,
        }),
      );
    }
    return rs;
  })();

  function handleSortClick(colIdx: number) {
    onFilterChange((prev) => {
      const s = prev.sort;
      return {
        ...prev,
        sort:
          s.col === colIdx
            ? { col: colIdx, dir: (s.dir === 1 ? -1 : 1) as 1 | -1 }
            : { col: colIdx, dir: 1 },
      };
    });
  }

  function handleColFilterChange(colIdx: number, value: string) {
    onFilterChange((prev) => {
      const next = { ...prev.colFilters };
      if (value) next[colIdx] = value;
      else delete next[colIdx];
      return { ...prev, colFilters: next };
    });
  }

  function handleColToggle(colName: string, checked: boolean) {
    onFilterChange((prev) => {
      const current =
        prev.visibleCols ??
        new Set(columns.filter((c) => !QA_RELEASE_REPORT_DEFAULT_HIDDEN.has(c)));
      const next = new Set(current);
      if (checked) next.add(colName);
      else {
        next.delete(colName);
        if (next.size === 0) return prev;
      }
      return { ...prev, visibleCols: next };
    });
  }

  function handleCsvExport() {
    const selCols = visibleIndexes.map((i) => columns[i]);
    const selRows = filteredRows.map(({ row }) => visibleIndexes.map((i) => row[i]));
    const ts = generatedAt
      ? new Date(generatedAt).toISOString().replace(/[-:]/g, "").replace("T", "_").slice(0, 15)
      : new Date().toISOString().replace(/[-:]/g, "").replace("T", "_").slice(0, 15);
    const filename =
      kind === "release"
        ? `release_report_${releaseName || ""}_${ts}.csv`
        : `test_cmd_${releaseName || ""}_${ts}.csv`;
    downloadCsv(filename, selCols, selRows);
  }

  const visibleColSet =
    filterState.visibleCols ??
    new Set(columns.filter((c) => !QA_RELEASE_REPORT_DEFAULT_HIDDEN.has(c)));

  return (
    <>
      <div className="qa-report-bar">
        <button className="btn ghost sm" onClick={onRefresh}>
          ↻ 刷新
        </button>
        <button className="btn primary sm" onClick={handleCsvExport}>
          导出 CSV
        </button>

        {kind === "release" && (
          <details className="qa-col-picker">
            <summary>
              列 <span>{visibleIndexes.length}/{columns.length}</span>
            </summary>
            <div className="qa-col-menu">
              {columns.map((c, i) => (
                <label key={i} className="check">
                  <input
                    type="checkbox"
                    checked={visibleColSet.has(c)}
                    onChange={(e) => handleColToggle(c, e.target.checked)}
                  />
                  {c}
                </label>
              ))}
            </div>
          </details>
        )}

        <input
          className="input qa-report-search"
          placeholder="全表关键词筛选…"
          value={filterState.filter}
          onChange={(e) => onFilterChange((prev) => ({ ...prev, filter: e.target.value }))}
        />

        <span className="muted small qa-report-time">
          {generatedAt ? `生成于 ${formatServerTime(generatedAt)}` : ""}
        </span>
        <span className="muted small count">
          {filteredRows.length === rows.length
            ? `${rows.length} 行`
            : `${filteredRows.length} / ${rows.length} 行`}
        </span>

        {kind === "release" && (
          <span className="qa-report-compare">
            <span className="muted small fs-12">对比版本</span>
            <select
              className="select sm"
              value={filterState.compareId}
              onChange={(e) => onFilterChange((prev) => ({ ...prev, compareId: e.target.value }))}
            >
              <option value="">— 不对比 —</option>
              {releases
                .filter((r) => r.id !== releaseId)
                .map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
            </select>
          </span>
        )}
      </div>

      {kind === "release" && <QaChipLegend />}

      <div className="table report-table sticky-first-col" data-testid={`qa-report-table-${kind}`}>
        <table>
          <thead>
            <tr>
              {visibleIndexes.map((i) => {
                const c = columns[i];
                const sorted = filterState.sort.col === i;
                const cls = [
                  "sortable",
                  sorted ? "sorted" : "",
                  kind === "release" && String(c).startsWith("开发者社区") ? "col-comm" : "",
                ]
                  .filter(Boolean)
                  .join(" ");
                return (
                  <th key={i} className={cls} onClick={() => handleSortClick(i)}>
                    <span className="th-text">
                      {c}
                      <span className="sort-ind" aria-hidden="true">
                        {sorted ? (filterState.sort.dir > 0 ? "▲" : "▼") : "▲"}
                      </span>
                    </span>
                  </th>
                );
              })}
            </tr>
            <tr className="colfilter-row">
              {visibleIndexes.map((i) => (
                <th key={i}>
                  <input
                    placeholder="筛选…"
                    value={filterState.colFilters[i] ?? ""}
                    onChange={(e) => handleColFilterChange(i, e.target.value)}
                    autoComplete="off"
                  />
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filteredRows.length === 0 ? (
              <tr>
                <td colSpan={visibleIndexes.length} className="muted">
                  无匹配数据
                </td>
              </tr>
            ) : (
              filteredRows.map(({ row, meta }, ri) => {
                const trCls = [
                  meta && meta.signed_up === false ? "row-not-release" : "",
                ]
                  .filter(Boolean)
                  .join(" ");
                return (
                  <tr key={ri} className={trCls}>
                    {visibleIndexes.map((i) => {
                      const v = String(row[i] ?? "");
                      const c = columns[i];
                      if (kind === "test" && c === "docker_cmd") return <td key={i} className="cmd">{v}</td>;
                      if (kind === "test" && c === "commit_id") return <td key={i} title={v}>{shortCommit(v)}</td>;
                      if (kind === "test" && c === "cicd_status" && v) {
                        return <td key={i}><span className="pill warnp">{v}</span></td>;
                      }
                      if (kind === "release") {
                        if (c === "CICD状态" && v) return <td key={i}><span className="pill warnp">{v}</span></td>;
                        if (c === "描述") {
                          return (
                            <td key={i} className="clamp" title={v}>
                              <div className="clamp-box">{v}</div>
                            </td>
                          );
                        }
                        if (["X86支持芯片系列", "ARM支持芯片类型"].includes(c)) {
                          return (
                            <td key={i} className="col-chip">
                              <div className="cell-wrap">{v.replace(/,/g, ",​")}</div>
                            </td>
                          );
                        }
                        if (["git_url", "git_branch"].includes(c)) {
                          return (
                            <td key={i} className="col-git">
                              <div className="cell-wrap">{c === "git_url" ? formatGerritUrl(v) : v}</div>
                            </td>
                          );
                        }
                        if (c === "对比") {
                          return (
                            <td key={i} className="col-compare">
                              <div className="cell-wrap">{v}</div>
                            </td>
                          );
                        }
                      }
                      return <td key={i}>{v}</td>;
                    })}
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}
