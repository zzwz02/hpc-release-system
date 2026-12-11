import React from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { apiGet } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { RefreshBar } from "../../components/RefreshBar";
import { downloadCsv } from "../../lib/csv";
import {
  compatibilityComponentLabel,
  universalComponentGroupMetadata,
  universalComponentMetadata,
} from "../../lib/domainMetadata";
import { errorMessage } from "../../lib/errorMessage";
import { archName, cell, cells, columns, detailColumns, groupGpuRows, type ReleaseRow } from "./compatibilityTable";

const universalComponents = new Set(Object.keys(universalComponentMetadata));
const universalGroup = universalComponentGroupMetadata.key;

function AppRows({ rows }: { rows: ReleaseRow[] }) {
  const [expanded, setExpanded] = React.useState(false);
  const detailId = React.useId();
  const app = rows[0];
  const displayed = React.useMemo(() => groupGpuRows(rows), [rows]);
  const imageCount = new Set(rows.map((row) => row.delivery_reference).filter(Boolean)).size;
  const testCount = new Set(rows.filter((row) => row.command).map((row) => row.path)).size;
  const commandCount = displayed.filter((row) => row.command).length;
  const versions = [...new Set(rows.map((row) => row.app_version).filter(Boolean))];
  const dependencies = [...new Set(rows.flatMap((row) => row.dependencies))];

  return (
    <>
      <tr data-testid={`compat-app-${app.app_id}`}>
        <td>
          <button
            type="button"
            className="dependency-app-toggle"
            aria-expanded={expanded}
            aria-controls={detailId}
            aria-label={`${expanded ? "收起" : "展开"} ${app.app_name} 的镜像和测试命令`}
            onClick={() => setExpanded(!expanded)}
          >
            <span className={`chev${expanded ? " open" : ""}`} aria-hidden="true">▶</span>
            <span>{app.app_name}</span>
          </button>
        </td>
        <td className="mono small">{app.app_id}</td>
        <td>{app.owners.join(", ") || "—"}</td>
        <td>{versions.join(", ") || "—"}</td>
        <td>{app.hpc_version || "—"}</td>
        <td className="small">{dependencies.join(", ") || "未声明"}</td>
        <td className="num nowrap">{imageCount} 个镜像</td>
        <td className="num nowrap">{testCount} 个测试项 / {commandCount} 条命令</td>
      </tr>
      {expanded && (
        <tr id={detailId} data-testid={`compat-detail-${app.app_id}`}>
          <td colSpan={8} className="compatibility-detail-cell">
            <div className="table-wrap">
              <table className="compatibility-detail-table">
                <thead>
                  <tr>
                    {detailColumns.map(([key, label]) => (
                      <th
                        key={key}
                        data-column={key}
                        title={key === "app_info_commit_id" ? "该交付镜像对应的 app_info commit id" : undefined}
                      >
                        {label}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {displayed.map((row, index) => (
                    <tr key={index}>
                      {detailColumns.map(([key]) => {
                        const value = cell(row, key);
                        if (key === "app_info_commit_id") {
                          return (
                            <td key={key} className="mono small" title={value} data-testid="compat-app-info-commit">
                              {value}
                            </td>
                          );
                        }
                        if (key === "command") {
                          return (
                            <td key={key}>
                              <div className="mono small cell-wrap" data-testid="compat-command">{value}</div>
                            </td>
                          );
                        }
                        const className = key === "delivery_reference" ? "mono small break" : key === "path" ? "mono small" : undefined;
                        return <td key={key} className={className}>{value}</td>;
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

function AppsTable({ rows }: { rows: ReleaseRow[] }) {
  const apps = new Map<string, ReleaseRow[]>();
  for (const row of rows) {
    if (!apps.has(row.app_id)) apps.set(row.app_id, []);
    apps.get(row.app_id)!.push(row);
  }
  return (
    <div className="table-wrap">
      <table className="compatibility-apps-table">
        <thead>
          <tr>
            <th>App</th>
            <th>app_id</th>
            <th>Owner</th>
            <th>App 版本</th>
            <th>来源 HPC 发布周期</th>
            <th>依赖组件</th>
            <th>镜像数</th>
            <th>测试项数 / 命令数</th>
          </tr>
        </thead>
        <tbody>
          {[...apps].map(([id, items]) => (
            <AppRows key={id} rows={items} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

const platformFilters = [
  ["arch", "CPU 架构"],
  ["os", "OS"],
  ["chip", "GPU 芯片"],
] as const;
type FilterKey = typeof platformFilters[number][0];

export function CompatibilityPane() {
  const { user } = useAuth();
  const [filter, setFilter] = React.useState("");
  const [component, setComponent] = React.useState("");
  const [platform, setPlatform] = React.useState<Record<FilterKey, string>>({ arch: "", os: "", chip: "" });
  const result = useQuery({
    queryKey: queryKeys.lookup.latestRunning(user),
    queryFn: () => apiGet<{ app_count: number; rows: ReleaseRow[] }>("/api/qa/lookup/latest-running"),
    staleTime: Infinity,
    refetchOnMount: "always",
  });
  const inventory = result.data?.rows ?? [];
  const components = new Map<string, Set<string>>();
  components.set(universalGroup, new Set(inventory.map((row) => row.app_id)));
  for (const row of inventory) {
    for (const name of row.dependencies) {
      if (universalComponents.has(name.toLowerCase())) continue;
      if (!components.has(name)) components.set(name, new Set());
      components.get(name)!.add(row.app_id);
    }
  }
  const needle = filter.trim().toLocaleLowerCase();
  const rows = inventory.filter(
    (row) =>
      (!component || component === universalGroup || row.dependencies.includes(component))
      && platformFilters.every(([key]) => !platform[key] || (key === "chip" ? row.chips?.includes(platform[key]) : row[key] === platform[key]))
      && (!needle || [row.app_id, ...cells(row)].join(" ").toLocaleLowerCase().includes(needle)),
  );
  const groups = [...components.keys()]
    .sort((a, b) => a.localeCompare(b))
    .filter((name) => !component || name === component)
    .map((name) => ({ name, rows: name === universalGroup ? rows : rows.filter((row) => row.dependencies.includes(name)) }))
    .filter((group) => group.rows.length > 0);

  return (
    <div className="panel" data-testid="compatibility-pane">
      <div className="panel-head dependency-pane-head">
        <div className="dependency-pane-title">
          <h2>测试 App 清单</h2>
          {result.data && (
            <span className="count num nowrap">
              {new Set(rows.map((row) => row.app_id)).size} / {result.data.app_count} 个 App
            </span>
          )}
        </div>
        <span className="spacer" />
        <RefreshBar dataUpdatedAt={result.dataUpdatedAt} isFetching={result.isFetching} onRefresh={() => void result.refetch()} />
      </div>
      <div className="panel-body">
        <p className="hint mt-0 mb-12">
          仅展示 CICD 运行中且成功发布过一次的 App（取最近一次有效发布，排除 enabled=false 构建，命令基于 QA report 交付镜像）。
        </p>
        <div className="compatibility-controls">
          <div className="row compatibility-filters">
            <label>
              <span>组件</span>
              <select
                className="select select-inline"
                value={component}
                onChange={(event) => setComponent(event.target.value)}
                aria-label="按组件筛选"
              >
                <option value="">全部组件</option>
                {[...components]
                  .sort(([a], [b]) => a.localeCompare(b))
                  .map(([name, apps]) => (
                    <option key={name} value={name}>
                      {compatibilityComponentLabel(name)}（{apps.size}）
                    </option>
                  ))}
              </select>
            </label>
            {platformFilters.map(([key, label]) => {
              const values = [...new Set(inventory.flatMap((row) => (key === "chip" ? row.chips ?? [] : [row[key] ?? ""])).filter(Boolean))].sort();
              return (
                <label key={key}>
                  <span>{label}</span>
                  <select
                    className="select select-inline"
                    value={platform[key]}
                    onChange={(event) => setPlatform({ ...platform, [key]: event.target.value })}
                    aria-label={`按${label}筛选`}
                  >
                    <option value="">全部</option>
                    {values.map((value) => (
                      <option key={value} value={value}>
                        {key === "arch" ? archName(value) : value}
                      </option>
                    ))}
                  </select>
                </label>
              );
            })}
          </div>
          <div className="row compatibility-search">
            <input
              className="input flex-1"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
              aria-label="筛选兼容性验证"
              placeholder="筛选 App、Owner、HPC 版本、digest、commit id 或命令…"
            />
            <button
              type="button"
              className="btn primary sm"
              disabled={!result.data || result.isFetching || !!result.error}
              onClick={() => downloadCsv("compatibility.csv", columns, groupGpuRows(rows).map(cells))}
            >
              导出当前测试清单 CSV
            </button>
            <button
              type="button"
              className="btn sm"
              onClick={() => {
                setFilter("");
                setComponent("");
                setPlatform({ arch: "", os: "", chip: "" });
              }}
            >
              清除筛选
            </button>
          </div>
        </div>
        {result.error && (
          <Notice tone="error" className="mb-0">
            {errorMessage(result.error)}
          </Notice>
        )}
        {result.isFetching && (
          <p className="muted mb-0" role="status">
            加载中…
          </p>
        )}
      </div>
      {!result.error && !result.isFetching && result.data && (
        <div className="dependency-groups-wrap">
          {rows.length === 0 && (
            <EmptyState
              compact
              title={result.data.app_count ? "没有匹配的记录。" : "暂无 CICD 仍在运行且成功发布过的 App。"}
            />
          )}
          {groups.map((group) => (
            <details
              key={group.name}
              className="panel section dependency-group"
              open={!!component}
              data-testid={`compatibility-group-${group.name}`}
            >
              <summary className="panel-head">
                <span className="chev" aria-hidden="true">▶</span>
                <h3>{compatibilityComponentLabel(group.name)}</h3>
                <span className="count num">{new Set(group.rows.map((row) => row.app_id)).size} 个 App</span>
              </summary>
              <div className="panel-body p-0">
                <AppsTable rows={group.rows} />
              </div>
            </details>
          ))}
        </div>
      )}
    </div>
  );
}
