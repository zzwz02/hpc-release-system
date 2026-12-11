import { useState } from "react";
import { apiPost } from "../../api/http";
import { useAuth } from "../../api/AuthContext";
import { EmptyState } from "../../components/EmptyState";
import { can } from "../../lib/accessControl";
import { confirmDialog, promptDialog } from "../../lib/confirm";
import { scopeRequestStatusLabel } from "../../lib/domainMetadata";
import { errorMessage } from "../../lib/errorMessage";
import { displayName } from "../../lib/identity";
import { formatServerTime } from "../../lib/time";
import { toast } from "../../lib/toast";
import type { App, Entry, ScopeRequest, StatePayload } from "../../types";

export function QaChangeLogPanel({
  payload,
  rows,
}: {
  payload: StatePayload;
  rows: Array<{ app: App; entry: Entry }>;
}) {
  const auditLogs = payload.qa_audit_logs ?? {};

  const appEntries = rows.flatMap(({ app }) =>
    (auditLogs[app.id] ?? []).map((e) => ({
      ...e,
      app_label: displayName(app),
    })),
  );
  const allEntries = [
    ...appEntries,
    ...(payload.qa_batch_audit_logs ?? []).map((entry) => ({
      ...entry,
      app_label: `批量（${entry.detail.length} 个 App）`,
    })),
  ].sort((a, b) => {
    const at = new Date(a.ts || "").getTime() || 0;
    const bt = new Date(b.ts || "").getTime() || 0;
    return bt - at;
  });

  const countText = `${allEntries.length} 条`;

  return (
    <details className="section qa-change-log-panel" id="qaChangeLogPanel">
      <summary>
        <span className="chev">▶</span> QA 变更记录（本版本）
        <span className="badge">{countText}</span>
      </summary>
      <div className="section-body">
        <div className="table">
          <table>
            <thead>
              <tr>
                <th>时间（北京时间）</th>
                <th>App</th>
                <th>操作人</th>
                <th>角色</th>
                <th>事件</th>
              </tr>
            </thead>
            <tbody>
              {allEntries.length === 0 ? (
                <tr>
                  <td colSpan={5} className="muted">
                    无数据
                  </td>
                </tr>
              ) : (
                allEntries.map((e, i) => <ChangeLogRow key={i} entry={e} />)
              )}
            </tbody>
          </table>
        </div>
      </div>
    </details>
  );
}

interface ChangeLogRowProps {
  entry: {
    ts: string;
    app_label: string;
    user: string;
    role: string;
    message: string;
    detail: Array<{ field: string; label: string; old: unknown; new: unknown }>;
  };
}

function ChangeLogRow({ entry }: ChangeLogRowProps) {
  const [open, setOpen] = useState(false);
  const hasDetail = entry.detail.length > 0;
  return (
    <>
      <tr
        className={`cl-row ${hasDetail ? "cl-clickable pointer" : ""}`}
        onClick={hasDetail ? () => setOpen((v) => !v) : undefined}
      >
        <td>{formatServerTime(entry.ts)}</td>
        <td>{entry.app_label}</td>
        <td>{entry.user}</td>
        <td>{entry.role}</td>
        <td>
          {entry.message}
          {hasDetail && <span className="cl-toggle">{open ? " ▾ 详情" : " ▸ 详情"}</span>}
        </td>
      </tr>
      {hasDetail && open && (
        <tr className="cl-detail">
          <td colSpan={5}>
            <table className="cl-detail-table">
              <thead>
                <tr>
                  <th>字段</th>
                  <th>原值</th>
                  <th>新值</th>
                </tr>
              </thead>
              <tbody>
                {entry.detail.map((d, i) => (
                  <tr key={i}>
                    <td>{d.label || d.field || ""}</td>
                    <td>{auditDetailValue(d.old, d.field)}</td>
                    <td>{auditDetailValue(d.new, d.field)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </td>
        </tr>
      )}
    </>
  );
}

function auditDetailValue(v: unknown, field?: string): string {
  if (v === null || v === undefined) return "";
  if (field === "build_locked" && typeof v === "boolean") return v ? "已锁定" : "未锁定";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

export function ScopeRequestsPanel({
  payload,
  onDecided,
}: {
  payload: StatePayload;
  onDecided: () => void;
}) {
  const { user } = useAuth();
  const [showAll, setShowAll] = useState(false);
  const requests: ScopeRequest[] = payload.release?.scope_requests ?? [];
  const canDecide =
    can(user?.role, "app.app_info.expand_qa_scope") &&
    ["in_progress", "qa_closed"].includes(payload.release?.phase ?? "");
  const pending = requests.filter((r) => r.status === "pending");
  const shown = showAll ? requests : pending;
  if (!requests.length) return null;

  async function decide(request: ScopeRequest, approve: boolean) {
    let note = "";
    if (!approve) {
      const reason = await promptDialog({
        title: "拒绝测试范围扩大",
        body: `${request.app_name}：拒绝后本期仍按原 app_info 测试。请填写理由。`,
        confirmText: "拒绝",
        danger: true,
      });
      if (reason === null) return;
      note = reason;
    } else if (
      !(await confirmDialog({
        title: "同意测试范围扩大",
        body: `${request.app_name}：同意后报名条目改用新的 app_info，测试范围扩大为：\n${request.additions.join("\n")}`,
        confirmText: "同意",
      }))
    ) {
      return;
    }
    try {
      await apiPost("/api/entries/scope-requests/decide", { request_id: request.id, approve, note });
      toast.success(approve ? "已同意" : "已拒绝");
      onDecided();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }

  return (
    <div className="panel" data-testid="scope-requests-panel">
      <div className="panel-head">
        <h2>测试范围扩大申请</h2>
        <span className="count">待处理 {pending.length} 条</span>
        <span className="flex-1" />
        <label className="check small">
          <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />
          显示已处理
        </label>
      </div>
      <div className="panel-body">
        <p className="hint mt-0">
          报名截止后 app_info 扩大测试范围时生成；同意前按原版本测试。
        </p>
        {shown.length === 0 ? (
          <EmptyState compact title="没有待处理的申请。" />
        ) : (
          <div className="table">
            <table>
              <thead>
                <tr>
                  <th>#</th>
                  <th>App</th>
                  <th>扩大内容</th>
                  <th>时间</th>
                  <th>状态</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {shown.map((request) => (
                  <tr key={request.id} data-testid={`scope-request-${request.id}`}>
                    <td>{request.id}</td>
                    <td>{request.app_name}</td>
                    <td>
                      <ul className="small m-0">
                        {request.additions.map((a) => (
                          <li key={a}>{a}</li>
                        ))}
                      </ul>
                    </td>
                    <td className="small">{formatServerTime(request.created_at)}</td>
                    <td className="small">
                      {scopeRequestStatusLabel(request.status)}
                      {request.decided_by && (
                        <div className="muted">
                          {request.decided_by} {request.decision_note}
                        </div>
                      )}
                    </td>
                    <td className="nowrap">
                      {request.status === "pending" && canDecide && (
                        <>
                          <button className="btn primary sm" onClick={() => void decide(request, true)}>
                            同意
                          </button>
                          <button className="btn ghost sm" onClick={() => void decide(request, false)}>
                            拒绝
                          </button>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
