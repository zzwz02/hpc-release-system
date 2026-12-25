import { useState } from "react";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import type { CicdRequest } from "../../types";
import { REQ_TYPE_LABEL, userLabel } from "./cicdFormatters";
import { DeliveryStatusSpan, OriginBadge, ReqStatusSpan } from "./CicdStatusBadges";

interface RecentRequestsPaneProps {
  requests: CicdRequest[];
  isLoading: boolean;
  error: Error | null;
  sinceDays: number;
  onSinceDaysChange: (days: number) => void;
  onlyMine: boolean;
  onOnlyMineChange: (checked: boolean) => void;
  onDetail: (req: CicdRequest) => void;
}

const TIME_FILTERS = [
  { label: "近1个月", days: 30 },
  { label: "近3个月", days: 90 },
  { label: "近半年", days: 180 },
  { label: "全部", days: 0 },
];

export function RecentRequestsPane({
  requests,
  isLoading,
  error,
  sinceDays,
  onSinceDaysChange,
  onlyMine,
  onOnlyMineChange,
  onDetail,
}: RecentRequestsPaneProps) {
  const [search, setSearch] = useState("");

  const q = search.toLowerCase();
  const filtered = requests.filter(
    (r) =>
      !q ||
      ((r.payload as Record<string, unknown>)?.app_name as string || "")
        .toLowerCase()
        .includes(q) ||
      (r.task_app_name ?? "").toLowerCase().includes(q) ||
      r.submitter.toLowerCase().includes(q) ||
      userLabel(r.submitter, r.submitter_display).toLowerCase().includes(q) ||
      (r.task_id ?? "").toLowerCase().includes(q),
  );

  return (
    <div className="cicd-pane" data-testid="cicd-recent-section">
      <div className="panel-head">
        <h2>近期申请</h2>
        <span className="pill neutral num">共 {filtered.length} 条</span>
      </div>
      <div className="cicd-pane-body">
        <div className="cicd-pane-toolbar">
          <div className="cicd-pane-toolbar-left">
            <div className="cicd-filters">
              {TIME_FILTERS.map((f) => (
                <button
                  key={f.days}
                  className={`cicd-filter-btn${sinceDays === f.days ? " active" : ""}`}
                  onClick={() => onSinceDaysChange(f.days)}
                >
                  {f.label}
                </button>
              ))}
            </div>
            <label className="check" title="包含我提交的申请及我负责的 App 的申请">
              <input
                type="checkbox"
                checked={onlyMine}
                onChange={(e) => onOnlyMineChange(e.target.checked)}
              />
              只看我的
            </label>
            <input
              className="input sm cicd-search-input"
              placeholder="搜索 app / 提交人"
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
          {!isLoading && (
            <table className="cicd-table">
              <thead>
                <tr>
                  <th>申请ID</th>
                  <th>类型</th>
                  <th>任务ID</th>
                  <th>App</th>
                  <th>提交人</th>
                  <th>提交时间</th>
                  <th>状态</th>
                  <th>审批人</th>
                  <th>审批备注</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="empty pane-empty">
                      <EmptyState compact title="暂无申请记录" />
                    </td>
                  </tr>
                ) : (
                  filtered.map((r) => (
                    <tr key={r.id}>
                      <td className="cicd-id">#{r.id}</td>
                      <td>
                        {REQ_TYPE_LABEL[r.request_type] ?? r.request_type}
                        <OriginBadge origin={r.origin} />
                      </td>
                      <td className="cicd-id">{r.task_id ?? "(新建)"}</td>
                      <td>{r.task_app_name || "—"}</td>
                      <td>{userLabel(r.submitter, r.submitter_display)}</td>
                      <td className="small muted num">{formatServerTime(r.submitted_at ?? "")}</td>
                      <td>
                        <div className="pill-group">
                          <ReqStatusSpan status={r.status} />
                          {r.delivery_status && <DeliveryStatusSpan status={r.delivery_status} />}
                        </div>
                        {r.returned_reason && (
                          <div className="cicd-returned-reason">{r.returned_reason}</div>
                        )}
                      </td>
                      <td className="small muted">{r.reviewer ? userLabel(r.reviewer) : "—"}</td>
                      <td className="maxw-160 fs-12">{r.review_note || "—"}</td>
                      <td>
                        <button className="btn sm" onClick={() => onDetail(r)}>
                          详情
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
