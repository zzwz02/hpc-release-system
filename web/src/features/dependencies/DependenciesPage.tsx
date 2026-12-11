/** Official compatibility snapshots and a separate development dependency reference. */
import React from "react";
import "./dependencies.css";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { useAuth } from "../../api/AuthContext";
import { apiGet } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { RefreshBar } from "../../components/RefreshBar";
import { confirmDialog } from "../../lib/confirm";
import { errorMessage } from "../../lib/errorMessage";
import { useUiStore } from "../../store/uiStore";
import { QaTabs } from "../qa/QaTabs";
import { CompatibilityPane } from "./CompatibilityPane";
import { ComponentConclusionsPane } from "./ComponentConclusionsPane";

interface DependencyApp {
  app_id: string;
  name: string;
  owners: string[];
  dependencies: string[];
  app_info_version_id: number | null;
  commit_id: string;
  app_version: string;
}

interface DependencyOverview {
  components: Array<{ component: string; apps: DependencyApp[] }>;
  undeclared: DependencyApp[];
}

function AppsTable({ apps, testId }: { apps: DependencyApp[]; testId?: string }) {
  return (
    <div className="table-wrap" data-testid={testId}>
      <table>
        <thead>
          <tr>
            <th>App</th>
            <th>Owner</th>
            <th>开发版 app_info</th>
            <th>依赖组件</th>
          </tr>
        </thead>
        <tbody>
          {apps.map((app) => (
            <tr key={app.app_id} data-testid={`dependency-app-${app.app_id}`}>
              <td>
                <div className="fw-600">{app.name}</div>
                <div className="small muted mono">{app.app_id}</div>
              </td>
              <td>{app.owners.join(", ") || "—"}</td>
              <td>
                <div>{app.app_version || "—"}</div>
                <div className="small muted mono" title={app.commit_id}>{app.commit_id.slice(0, 12)}</div>
              </td>
              <td>{app.dependencies.join(", ") || "未声明"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DevelopmentDependenciesPane() {
  const { user } = useAuth();
  const [component, setComponent] = React.useState("");
  const { data, isFetching, dataUpdatedAt, refetch, error } = useQuery({
    queryKey: queryKeys.dependencies.development(user),
    queryFn: () => apiGet<DependencyOverview>("/api/apps/dependencies?source=development"),
    staleTime: Infinity,
    refetchOnMount: "always",
  });
  const groups = (data?.components ?? []).filter((group) => !component || group.component === component);

  return (
    <div className="panel">
      <div className="panel-head dependency-pane-head">
        <div className="dependency-pane-title">
          <h2>开发态依赖</h2>
        </div>
        <span className="spacer" />
        <RefreshBar dataUpdatedAt={dataUpdatedAt} isFetching={isFetching} onRefresh={() => void refetch()} />
      </div>
      <div className="panel-body">
        <div className="dependency-dev-toolbar">
          <label className="dependency-dev-filter">
            <span>组件</span>
            <select
              className="select select-inline"
              value={component}
              onChange={(event) => setComponent(event.target.value)}
              aria-label="按组件筛选"
            >
              <option value="">全部组件</option>
              {(data?.components ?? []).map((group) => (
                <option key={group.component} value={group.component}>
                  {group.component}（{group.apps.length}）
                </option>
              ))}
            </select>
          </label>
        </div>
        <p className="hint mt-8 mb-0">
          仅显示 CICD 运行中且曾报名的 App（来自最新开发态 app_info，仅供开发参考，不作为正式兼容验证清单）。
        </p>
        {error && (
          <Notice tone="error" className="mt-12 mb-0">
            加载失败：{errorMessage(error)}
          </Notice>
        )}
        {isFetching && (
          <p className="muted mt-12 mb-0" role="status">
            加载中…
          </p>
        )}
      </div>
      {!error && !isFetching && data && (
        <div className="dependency-groups-wrap">
          {groups.length === 0 && (
            <EmptyState compact title="暂无匹配的组件或 PyTorch + Python 组合依赖。" />
          )}
          {groups.map((group) => (
            <details
              key={group.component}
              className="panel section dependency-group"
              data-testid={`dependency-group-${group.component}`}
            >
              <summary className="panel-head">
                <span className="chev" aria-hidden="true">▶</span>
                <h2>{group.component}</h2>
                <span className="count num">{group.apps.length} 个 App</span>
              </summary>
              <div className="panel-body p-0">
                <AppsTable apps={group.apps} testId={`component-${group.component}`} />
              </div>
            </details>
          ))}
          {!component && (
            <details className="panel section dependency-group" data-testid="undeclared-apps">
              <summary className="panel-head">
                <span className="chev" aria-hidden="true">▶</span>
                <h2>未声明组件依赖的 App</h2>
                <span className="count num">{data.undeclared.length} 个</span>
              </summary>
              <div className="panel-body p-0">
                <AppsTable apps={data.undeclared} />
              </div>
            </details>
          )}
        </div>
      )}
    </div>
  );
}

export function DependenciesPage() {
  const [params, setParams] = useSearchParams();
  const source = params.get("tab") === "components" ? "components" : params.get("tab") === "development" ? "development" : "official";
  async function setSource(next: string) {
    if (source === next) return;
    if (
      useUiStore.getState().componentCompatibilityDirty
      && !(await confirmDialog({
        title: "未保存的修改",
        body: "有未保存的组件兼容性结论，确认放弃？",
        danger: true,
        confirmText: "放弃修改",
      }))
    ) {
      return;
    }
    setParams(next === "official" ? {} : { tab: next });
  }

  return (
    <section className="view active" data-testid="dependencies-page">
      <PageHeader title="兼容性验证" />
      <QaTabs />
      <div className="subtabs" role="group" aria-label="验证与参考">
        <button
          type="button"
          className={`subtab${source === "official" ? " active" : ""}`}
          aria-pressed={source === "official"}
          onClick={() => void setSource("official")}
        >
          兼容性验证
        </button>
        <button
          type="button"
          className={`subtab${source === "development" ? " active" : ""}`}
          aria-pressed={source === "development"}
          onClick={() => void setSource("development")}
        >
          开发态依赖
        </button>
        <button
          type="button"
          className={`subtab${source === "components" ? " active" : ""}`}
          aria-pressed={source === "components"}
          onClick={() => void setSource("components")}
        >
          组件兼容性结论
        </button>
      </div>
      {source === "official" ? (
        <CompatibilityPane />
      ) : source === "development" ? (
        <DevelopmentDependenciesPane />
      ) : (
        <ComponentConclusionsPane />
      )}
    </section>
  );
}
