import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import { toast } from "../../lib/toast";
import type { CicdRequest, CicdTask } from "../../types";
import { approveCicdRequest, fetchCicdTaskHistory, rejectCicdRequest } from "./cicdApi";
import {
  DELIVERY_STATUS_LABEL,
  REQ_TYPE_LABEL,
  allows,
  isStopModifyRequest,
  jiraIssueUrl,
  payloadContextValue,
  requestTaskInfo,
  userLabel,
} from "./cicdFormatters";
import { DiffTable, OriginBadge, ReqStatusSpan } from "./CicdStatusBadges";

interface ApproveDialogProps {
  req: CicdRequest;
  tasks: CicdTask[];
  onDone: () => void;
  onClose: () => void;
}

export function ApproveDialog({ req, tasks, onDone, onClose }: ApproveDialogProps) {
  const { user } = useAuth();
  const isSelfApproval = req.submitter === (user?.username ?? "");
  const [note, setNote] = useState("");
  const [approvalMode, setApprovalMode] = useState<"immediate" | "dispatch_spd">("immediate");
  const [jiraMode, setJiraMode] = useState<"none" | "auto" | "manual">("none");
  const [jiraIdImmediate, setJiraIdImmediate] = useState("");
  const [jiraIdManual, setJiraIdManual] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const payload = (req.payload ?? {}) as Record<string, unknown>;
  const rejectAllowed = allows(req, "cicd.request.reject");
  const task = tasks.find((t) => t.id === req.task_id || t.app_id === req.app_id);
  const taskName =
    (payload.app_name as string) ||
    task?.app_name ||
    req.task_app_name ||
    req.task_id ||
    "";
  const taskBranch = task?.branch || req.task_branch || payloadContextValue(payload, "branch");
  let jiraTitle = `[Change] ${taskName} 【修改项目】`;
  if (isStopModifyRequest(req, payload)) {
    jiraTitle = taskBranch
      ? `[Stop] ${taskName} 【停止发布 ${taskBranch} 分支】`
      : `[Stop] ${taskName} 【停止发布】`;
  } else if (req.request_type === "create") {
    jiraTitle = tasks.some((t) => t.app_name === taskName)
      ? `[Append] ${taskName} 【追加发布新版本】`
      : `[New] ${taskName} 【新发布项目】`;
  }

  async function handleApprove() {
    setSaving(true);
    setError("");
    try {
      let jira_id = "";
      let jira_auto_created = 0;
      if (approvalMode === "immediate") {
        jira_id = jiraIdImmediate.trim();
      } else {
        if (jiraMode === "auto") {
          jira_auto_created = 1;
        } else if (jiraMode === "manual") {
          jira_id = jiraIdManual.trim();
        }
      }
      const res = await approveCicdRequest({
        request_id: req.id,
        review_note: note.trim(),
        approval_mode: approvalMode,
        jira_id,
        jira_auto_created,
      });
      if (res.jira_error) toast.error(`已审批，但 JIRA 自动建单失败：${res.jira_error}`);
      onDone();
      onClose();
    } catch (e) {
      setError("审批失败：" + errorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  async function handleReject() {
    if (!note.trim()) {
      setError("拒绝必须填写理由");
      return;
    }
    setSaving(true);
    setError("");
    try {
      await rejectCicdRequest({ request_id: req.id, review_note: note.trim() });
      onDone();
      onClose();
    } catch (e) {
      setError("拒绝失败：" + errorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="dialog-backdrop" role="dialog" aria-modal="true">
      <div className="dialog-card dialog-md cicd-dialog-card">
        <div className="dialog-head">
          <h2>审批申请 #{req.id}</h2>
        </div>
        <div className="dialog-body">
          <div className="cicd-detail-meta">
            <span>
              提交人：<b>{userLabel(req.submitter, req.submitter_display)}</b>
              {isSelfApproval && <span className="pill accent ml-4">本人提交</span>}
            </span>
            <span>
              类型：{REQ_TYPE_LABEL[req.request_type] ?? req.request_type}
              <OriginBadge origin={req.origin} />
            </span>
            <span>{req.task_id ? `任务：${req.task_id}` : "新建任务"}</span>
          </div>

          <DiffTable payload={payload} reqType={req.request_type} />

          {!rejectAllowed && (
            <Notice tone="info">
              该申请来自 release/cicd_only → stopped 的 release 决策，CICD 审批不能拒绝或取消。
            </Notice>
          )}

          <div className="cicd-form-section">
            <div className="field-label">审批意见（拒绝时必填）</div>
            <textarea
              className="input w-full resize-v"
              rows={2}
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>

          <div className="cicd-form-section">
            <div className="field-label">审批模式</div>
            <div className="cicd-radio-row">
              <label className="check">
                <input
                  type="radio"
                  name="approvalMode"
                  value="immediate"
                  checked={approvalMode === "immediate"}
                  onChange={() => setApprovalMode("immediate")}
                />
                立即生效
              </label>
              <label className="check">
                <input
                  type="radio"
                  name="approvalMode"
                  value="dispatch_spd"
                  checked={approvalMode === "dispatch_spd"}
                  onChange={() => setApprovalMode("dispatch_spd")}
                />
                下发 SPD
              </label>
            </div>
          </div>

          {approvalMode === "immediate" && (
            <div className="cicd-form-section">
              <label className="field-label cicd-inline-field">
                <span>Jira ID（选填）</span>
                <input
                  className="input sm"
                  value={jiraIdImmediate}
                  placeholder="例：HPC-123"
                  onChange={(e) => setJiraIdImmediate(e.target.value)}
                />
              </label>
            </div>
          )}

          {approvalMode === "dispatch_spd" && (
            <div className="cicd-form-section">
              <div className="field-label">Jira 处理方式</div>
              <div className="cicd-radio-row">
                <label className="check">
                  <input
                    type="radio"
                    name="jiraMode"
                    value="none"
                    checked={jiraMode === "none"}
                    onChange={() => setJiraMode("none")}
                  />
                  不创建
                </label>
                <label className="check">
                  <input
                    type="radio"
                    name="jiraMode"
                    value="auto"
                    checked={jiraMode === "auto"}
                    onChange={() => setJiraMode("auto")}
                  />
                  自动创建
                </label>
                <label className="check">
                  <input
                    type="radio"
                    name="jiraMode"
                    value="manual"
                    checked={jiraMode === "manual"}
                    onChange={() => setJiraMode("manual")}
                  />
                  手动填写
                </label>
              </div>
              {jiraMode === "auto" && (
                <div className="small muted">将自动创建 Jira：{jiraTitle}</div>
              )}
              {jiraMode === "manual" && (
                <div className="cicd-inline-field">
                  <input
                    className="input sm"
                    value={jiraIdManual}
                    placeholder="例：HPC-123"
                    onChange={(e) => setJiraIdManual(e.target.value)}
                  />
                </div>
              )}
            </div>
          )}

          {error && <Notice tone="error">{error}</Notice>}
        </div>
        <div className="dialog-foot">
          <button className="btn" onClick={onClose} disabled={saving}>
            取消
          </button>
          {rejectAllowed && (
            <button className="btn danger" onClick={handleReject} disabled={saving}>
              拒绝
            </button>
          )}
          <button className="btn primary" onClick={handleApprove} disabled={saving}>
            {saving ? "…" : "通过"}
          </button>
        </div>
      </div>
    </div>
  );
}

export function HistoryDialog({
  taskId,
  tasks,
  onClose,
}: {
  taskId: string;
  tasks: CicdTask[];
  onClose: () => void;
}) {
  const { user } = useAuth();
  const task = tasks.find((t) => t.id === taskId);
  const { data, isLoading, error } = useQuery({
    queryKey: queryKeys.cicd.history(user, taskId),
    queryFn: () => fetchCicdTaskHistory(taskId),
    staleTime: 0,
    refetchOnMount: true,
  });

  const title = `历史记录：${taskId}${task ? " · " + task.app_name : ""}`;
  const history = data?.history ?? [];

  return (
    <div className="dialog-backdrop" role="dialog" aria-modal="true">
      <div className="dialog-card dialog-lg cicd-dialog-card">
        <div className="dialog-head">
          <h2>{title}</h2>
        </div>
        <div className="dialog-body">
          {isLoading && <div className="muted">加载中…</div>}
          {Boolean(error) && (
            <Notice tone="error">加载失败：{errorMessage(error)}</Notice>
          )}
          {!isLoading && !error && !history.length && (
            <EmptyState compact title="暂无历史记录" />
          )}
          {[...history].reverse().map((h) => (
            <div key={h.id} className="cicd-history-entry">
              <div className="cicd-history-meta">
                <b>{REQ_TYPE_LABEL[h.request_type] ?? h.request_type}</b>
                <OriginBadge origin={h.origin} />
                <span>· 提交人：{userLabel(h.submitter, h.submitter_display)}</span>
                <span className="num">· {formatServerTime(h.reviewed_at || h.submitted_at || "")}</span>
                {h.is_self_approved ? (
                  <span className="pill accent">RM 本人提交</span>
                ) : h.reviewer ? (
                  <span>· 审批人：{h.reviewer}</span>
                ) : null}
                {h.review_note && (
                  <span>
                    · 备注：<b>{h.review_note}</b>
                  </span>
                )}
              </div>
              <DiffTable
                payload={(h.payload ?? {}) as Record<string, unknown>}
                reqType={h.request_type}
              />
            </div>
          ))}
        </div>
        <div className="dialog-foot">
          <button className="btn" onClick={onClose}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}

export function DetailDialog({
  req,
  tasks,
  jiraBrowseUrl,
  onClose,
}: {
  req: CicdRequest;
  tasks: CicdTask[];
  jiraBrowseUrl: string;
  onClose: () => void;
}) {
  const payload = (req.payload ?? {}) as Record<string, unknown>;
  const jiraHref = jiraIssueUrl(jiraBrowseUrl, req.jira_id);
  const taskInfoItems = requestTaskInfo(req, tasks);

  return (
    <div className="dialog-backdrop" role="dialog" aria-modal="true">
      <div className="dialog-card dialog-lg cicd-dialog-card">
        <div className="dialog-head">
          <h2>申请详情 #{req.id}</h2>
        </div>
        <div className="dialog-body">
          <div className="cicd-detail-meta">
            <span>
              提交人：<b>{req.submitter_display || req.submitter}</b>
            </span>
            <span>
              类型：{REQ_TYPE_LABEL[req.request_type] ?? req.request_type}
              <OriginBadge origin={req.origin} />
            </span>
            <span>{req.task_id ? `任务：${req.task_id}` : "新建任务"}</span>
            <span>
              状态：<ReqStatusSpan status={req.status} />
            </span>
            {req.jira_id && jiraHref && (
              <span>
                Jira：
                <a href={jiraHref} target="_blank" rel="noopener noreferrer">
                  {req.jira_id}
                </a>
              </span>
            )}
            {req.delivery_status && (
              <span>
                交付状态：
                <b>{DELIVERY_STATUS_LABEL[req.delivery_status] ?? req.delivery_status}</b>
              </span>
            )}
          </div>
          {req.reviewer && (
            <div className="cicd-detail-meta secondary">
              <span>审批人：{req.reviewer}</span>
              <span className="num">审批时间：{formatServerTime(req.reviewed_at || "")}</span>
              {req.review_note && (
                <span>
                  备注：<b>{req.review_note}</b>
                </span>
              )}
            </div>
          )}
          <div className="cicd-context">
            <div className="cicd-context-title">任务基础信息</div>
            <div className="cicd-context-grid">
              {taskInfoItems.map(([label, value]) => (
                <div key={label} className="cicd-context-item">
                  <div className="cicd-context-label">{label}</div>
                  <div className="cicd-context-value">{value}</div>
                </div>
              ))}
            </div>
          </div>
          <div>
            <div className="cicd-context-title">变更详情</div>
            <DiffTable payload={payload} reqType={req.request_type} />
          </div>
        </div>
        <div className="dialog-foot">
          <button className="btn" onClick={onClose}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}
