import { useState } from "react";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { formatCicdRepoPath } from "../../lib/git";
import type { CicdTask } from "../../types";
import { buildProductStr, communityArtifactStr, ownerLabel } from "./cicdFormatters";
import { StatusPill } from "./CicdStatusBadges";

interface CicdOverviewPaneProps {
  tasks: CicdTask[];
  isLoading: boolean;
  error: unknown;
  onHistory: (task: CicdTask) => void;
}

export function CicdOverviewPane({
  tasks,
  isLoading,
  error,
  onHistory,
}: CicdOverviewPaneProps) {
  const [search, setSearch] = useState("");
  const q = search.toLowerCase();
  const filtered = q
    ? tasks.filter(
        (t) =>
          t.id.toLowerCase().includes(q) ||
          t.app_name.toLowerCase().includes(q) ||
          t.app_version.toLowerCase().includes(q) ||
          formatCicdRepoPath(t.repo_name, t.repo_type).toLowerCase().includes(q) ||
          ownerLabel(t).toLowerCase().includes(q) ||
          t.owner_username.toLowerCase().includes(q) ||
          t.status.toLowerCase().includes(q),
      )
    : tasks;

  const runningCount = tasks.filter((t) => t.status.toLowerCase() === "running").length;
  const stoppedCount = tasks.filter((t) => t.status.toLowerCase() === "stopped").length;

  return (
    <div className="cicd-pane active" data-testid="cicd-info-section">
      <div className="panel-head">
        <h2>CICD 信息</h2>
        <div className="cicd-summary-pills">
          <span className="pill ok num">运行中 {runningCount}</span>
          {stoppedCount > 0 && <span className="pill warn num">已停止 {stoppedCount}</span>}
          <span className="pill neutral num">
            共 {filtered.length} / {tasks.length} 项
          </span>
        </div>
      </div>
      <div className="cicd-pane-body">
        <div className="cicd-pane-toolbar">
          <div className="cicd-pane-toolbar-left">
            <input
              className="input sm cicd-search-input"
              placeholder="搜索 app / 负责人 / 状态"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
        </div>
        {Boolean(error) && (
          <Notice tone="error">加载失败：{errorMessage(error)}</Notice>
        )}
        <div className="cicd-table-wrap table-wrap sticky-first-col">
          {isLoading && <div className="muted p-14">加载中…</div>}
          {!isLoading && !error && (
            <table className="cicd-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>项目名称</th>
                  <th>版本</th>
                  <th>仓库类型</th>
                  <th>仓库名</th>
                  <th>分支</th>
                  <th>构建产物</th>
                  <th>开发者社区产物</th>
                  <th>构建依赖镜像</th>
                  <th>超时(min)</th>
                  <th>负责人</th>
                  <th>状态</th>
                  <th>备注</th>
                  <th>历史</th>
                </tr>
              </thead>
              <tbody>
                {filtered.length === 0 ? (
                  <tr>
                    <td colSpan={14} className="empty pane-empty">
                      <EmptyState compact title="暂无 CICD 信息" />
                    </td>
                  </tr>
                ) : (
                  filtered.map((t) => (
                    <tr key={t.id}>
                      <td className="cicd-id">{t.id}</td>
                      <td>
                        <b>{t.app_name}</b>
                        {t.has_pending && <span className="pill accent ml-4">待审批</span>}
                        {t.has_pending_delivery && <span className="pill neutral ml-4">待交付</span>}
                      </td>
                      <td className="num">{t.app_version}</td>
                      <td>{t.repo_type}</td>
                      <td className="maxw-160 break-all">
                        {formatCicdRepoPath(t.repo_name, t.repo_type)}
                      </td>
                      <td>{t.branch}</td>
                      <td>{buildProductStr(t.build_product)}</td>
                      <td>{communityArtifactStr(t.community_artifact)}</td>
                      <td className="maxw-160 break-all">{t.build_image || "—"}</td>
                      <td className="ta-c num">{t.test_timeout}</td>
                      <td>{ownerLabel(t)}</td>
                      <td><StatusPill status={t.status} /></td>
                      <td className="maxw-160">{t.notes || "—"}</td>
                      <td>
                        <button className="btn sm" onClick={() => onHistory(t)}>
                          历史
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
