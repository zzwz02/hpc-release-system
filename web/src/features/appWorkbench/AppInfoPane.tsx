/**
 * app_info — the latest app_info.json from the App's repository, manual
 * synchronization, stored history and official (released) versions.
 */
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { apiGet } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import { DeliveryImages } from "../../components/DeliveryImages";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { TestScopeTable } from "../../components/TestScopeTable";
import { recordedImages } from "../../lib/deliveryImages";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import type { App } from "./types";
import type { DeliveryImage } from "../../types/common";
import { orderChips, shortCommit } from "./helpers";
import { BasicInfoSection } from "./BasicInfoSection";

interface AppDetailResponse {
  app_info_versions: Array<{
    id: number;
    commit_id: string;
    source: string;
    fetched_at: string;
    fetched_by: string;
  }>;
  official_versions: Array<{
    id: number | null;
    entry_id: number | null;
    release_name: string;
    version: string;
    image: string;
    digest: string;
    images?: DeliveryImage[];
    released_at: string;
  }>;
}

interface AppInfoPaneProps {
  app: App;
  canEdit: boolean;
  canEditRmFields: boolean;
  onSaved: () => void;
  onDirtyChange: (dirty: boolean) => void;
  onSync?: () => void;
  syncing: boolean;
  syncDisabled: boolean;
}

export function AppInfoPane({ app, canEdit, canEditRmFields, onSaved, onDirtyChange, onSync, syncing, syncDisabled }: AppInfoPaneProps) {
  const { user } = useAuth();
  const info = app.latest_app_info;
  const { data: detail, error, isPending } = useQuery({
    queryKey: queryKeys.appWorkbench.detail(user, app.id, info?.id ?? 0),
    queryFn: () => apiGet<AppDetailResponse>(`/api/apps/detail?app_id=${encodeURIComponent(app.id)}`),
    staleTime: 0,
    refetchOnMount: true,
  });

  return (
    <div className="detail-body" data-testid="app-info-pane">
      <BasicInfoSection app={app} canEdit={canEdit} canEditRmFields={canEditRmFields}
        onSaved={onSaved} onDirtyChange={onDirtyChange} />
      <details className="section" open data-testid="latest-app-info-section">
        <summary>
          <span className="chev">▶</span> 最新 app_info
          {onSync && (
            <button type="button" className="btn sm" disabled={syncing || syncDisabled}
              title={syncDisabled ? "请先保存或取消修改，再同步 app_info" : "commit 不变时跳过；commit 变化时更新 app_info，即使 JSON 内容相同也保存新版本"}
              data-testid="app-info-sync"
              onClick={(event) => {
                event.preventDefault();
                event.stopPropagation();
                onSync();
              }}>
              {syncing ? "同步中…" : "更新 commit 和 app_info"}
            </button>
          )}
        </summary>
        <div className="section-body">
          {!info ? (
            <Notice tone="warn" role="status" className="mb-0">尚未取得 app_info。</Notice>
          ) : (
            <>
              <div className="form">
                <label>版本<input className="input num" value={info.app_version} disabled /></label>
                <label>Commit<input className="input mono" value={shortCommit(info.commit_id)} disabled /></label>
                <label>取得时间<input className="input num" value={formatServerTime(info.fetched_at)} disabled /></label>
                <label>X86 芯片<input className="input" value={orderChips(info.x86_chips)} disabled /></label>
                <label>ARM 芯片<input className="input" value={orderChips(info.arm_chips)} disabled /></label>
                <label>OS<input className="input" value={info.build_os.join(",")} disabled /></label>
                <label>CPU 架构<input className="input" value={info.build_arches.join(",")} disabled /></label>
                <label>Python label<input className="input" value={info.python_labels.join(",")} disabled /></label>
                <label>PyTorch label<input className="input" value={info.pytorch_labels.join(",")} disabled /></label>
                <label>依赖组件（app_dependency）
                  <input className="input" disabled
                    value={info.dependencies === null ? "未声明" : info.dependencies.join(", ") || "（空）"} />
                </label>
              </div>
              <TestScopeTable tests={info.tests} />
            </>
          )}
        </div>
      </details>

      <details className="section">
        <summary><span className="chev">▶</span> app_info 版本历史</summary>
        <div className="section-body">
          {!(detail?.app_info_versions ?? []).length ? (
            <EmptyState compact title="暂无版本历史。" />
          ) : (
            <div className="table-wrap">
              <table>
                <thead><tr><th>#</th><th>Commit</th><th>取得时间</th><th>来源</th><th>操作人</th></tr></thead>
                <tbody>
                  {(detail?.app_info_versions ?? []).map((version) => (
                    <tr key={version.id}>
                      <td className="num">{version.id}</td>
                      <td className="mono small">{shortCommit(version.commit_id)}</td>
                      <td className="num nowrap">{formatServerTime(version.fetched_at)}</td>
                      <td className="small cell-wrap">{version.source}</td>
                      <td>{version.fetched_by}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </details>

      <details className="section" open data-testid="official-version-history">
        <summary><span className="chev">▶</span> 正式版发布历史</summary>
        <div className="section-body">
          {isPending ? <EmptyState compact title="正在加载发布历史…" />
            : error ? <Notice tone="error" className="mb-0">发布历史加载失败：{errorMessage(error)}</Notice>
            : !(detail?.official_versions ?? []).length ? (
            <EmptyState compact title="尚无正式版。" />
          ) : (
            <div className="official-version-list" data-testid="official-version-table">
              {(detail?.official_versions ?? []).map((row) => (
                <div key={row.id ?? `entry-${row.entry_id}`} data-testid="official-version-row"
                  className="official-history-version">
                  <div className="official-history-head">
                    <b data-testid="official-release-name">{row.release_name}</b>
                    <span className="pill neutral">版本 <span data-testid="official-app-version">{row.version}</span></span>
                    <span className="small muted num">{formatServerTime(row.released_at)}</span>
                  </div>
                  <DeliveryImages images={recordedImages(row.images, row.image, row.digest)} />
                </div>
              ))}
            </div>
          )}
        </div>
      </details>
    </div>
  );
}
