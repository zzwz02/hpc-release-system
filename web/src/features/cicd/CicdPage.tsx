/**
 * CicdPage — CICD 工作台 tab.
 *
 * Owners track requests in 近期申请. Approval and delivery actions use the
 * permissions returned by the API. Changes are submitted from App 工作台.
 */

import React, { useState, useCallback, useEffect, useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { RefreshBar } from "../../components/RefreshBar";
import { formatServerTime } from "../../lib/time";
import {
  cicdCommunityArtifactMetadata,
  cicdPayloadConfigLabels,
  cicdStatusLabel,
  type CicdCommunityArtifact,
} from "../../lib/domainMetadata";
import { formatCicdRepoPath } from "../../lib/git";
import {
  CICD_TASKS_KEY,
  CICD_NOTIFICATIONS_KEY,
  CICD_CONFIG_KEY,
  fetchCicdConfig,
  fetchCicdTasks,
  fetchCicdTaskHistory,
  fetchCicdRequests,
  fetchCicdNotifications,
  fetchCicdDeliveries,
  approveCicdRequest,
  rejectCicdRequest,
  rejectReturnedCicdRequest,
  cancelCicdRequest,
  deliverCicdRequest,
  returnDeliveryCicdRequest,
  reDispatchCicdRequest,
  applyReturnedCicdRequest,
  markCicdVisited,
} from "./cicdApi";
import type { CicdTask, CicdRequest } from "../../types";
import { toast } from "../../lib/toast";
import { confirmDialog, promptDialog } from "../../lib/confirm";
import { can } from "../../lib/accessControl";
import { ReleaseGatePane } from "./ReleaseGatePane";
import { KnownFaultRules } from "../cicdAgent/KnownFaultRules";

// Re-export so consumers (tests, TabNav) can import from either location.
export { CICD_CONFIG_KEY, CICD_TASKS_KEY, CICD_NOTIFICATIONS_KEY };

// ---------------------------------------------------------------------------
// Label helpers (mirrors index.html:3897-3905)
// ---------------------------------------------------------------------------

const REQ_TYPE_LABEL: Record<string, string> = {
  create: "新建",
  modify: "修改",
  owner_transfer: "负责人变更",
};

/** Historical requests created by the retired release-decision sync keep
 *  their origin; mark them so the history stays readable. */
function OriginBadge({ origin }: { origin?: string }) {
  if (origin !== "release_decision_sync") return null;
  return (
    <span
      className="pill accent fs-11 ml-4"
      title="旧发布模型中由 App 发布决策自动联动创建的历史申请"
    >
      决策联动（历史）
    </span>
  );
}

function allows(req: CicdRequest, action: string): boolean {
  return (req.allowed_actions ?? []).includes(action);
}

const REQ_STATUS_LABEL: Record<string, string> = {
  pending: "等待 RM 审批",
  approved: "已通过",
  rejected: "已拒绝",
  cancelled: "已取消",
};

const FIELD_LABEL: Record<string, string> = {
  app_name: "项目名称",
  app_version: "项目版本",
  repo_name: "仓库名",
  branch: "分支",
  doc_target: "类型",
  app_type: "App 类型",
  build_product: "构建产物",
  owner_username: "负责人",
  status: "CICD 状态",
  ...cicdPayloadConfigLabels,
};

const DELIVERY_STATUS_LABEL: Record<string, string> = {
  pending: "待交付",
  delivered: "已交付",
  returned: "已退回",
};

// ---------------------------------------------------------------------------
// Pure UI helpers
// ---------------------------------------------------------------------------

function buildProductStr(arr: string[] | null | undefined): string {
  return (Array.isArray(arr) ? arr : []).join(", ") || "—";
}

function communityArtifactStr(arr: string[] | null | undefined): string {
  const items = Array.isArray(arr) ? arr : [];
  if (!items.length) return "—";
  return items
    .map((value) => cicdCommunityArtifactMetadata[value as CicdCommunityArtifact]?.label ?? value)
    .join("、");
}

function jiraIssueUrl(browseUrl: string, issueId: string): string {
  const base = browseUrl.trim();
  const issue = issueId.trim();
  if (!base || !issue) return "";
  return `${base.replace(/\/*$/, "/")}${encodeURIComponent(issue)}`;
}

function cicdFieldValue(field: string, value: unknown): string {
  if (Array.isArray(value)) return value.join(", ");
  if (field === "repo_name") return formatCicdRepoPath(String(value ?? ""));
  return String(value ?? "");
}

function payloadContextValue(payload: Record<string, unknown>, field: string): string {
  const value = payload[field];
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const entry = value as DiffEntry;
    return cicdFieldValue(field, entry.old || entry.new || "");
  }
  return cicdFieldValue(field, value);
}

function requestTaskInfo(req: CicdRequest, tasks: CicdTask[]): [string, string][] {
  const payload = (req.payload ?? {}) as Record<string, unknown>;
  const task = tasks.find((t) => t.id === req.task_id || t.app_id === req.app_id);
  const repoType = task?.repo_type;
  const appName = task?.app_name || req.task_app_name || payloadContextValue(payload, "app_name");
  const appVersion =
    task?.app_version || req.task_app_version || payloadContextValue(payload, "app_version");
  const repoName = formatCicdRepoPath(
    task?.repo_name || req.task_repo_name || payloadContextValue(payload, "repo_name"),
    repoType,
  );
  const branch = task?.branch || req.task_branch || payloadContextValue(payload, "branch");
  return [
    ["项目名称", appName || "—"],
    ["版本", appVersion || "—"],
    ["仓库名", repoName || "—"],
    ["分支", branch || "—"],
  ];
}

function orderedDiffEntries(payload: Record<string, unknown>): [string, unknown][] {
  const priority = ["repo_name", "branch"];
  const seen = new Set<string>();
  const ordered: [string, unknown][] = [];
  for (const key of priority) {
    if (Object.prototype.hasOwnProperty.call(payload, key)) {
      ordered.push([key, payload[key]]);
      seen.add(key);
    }
  }
  for (const entry of Object.entries(payload)) {
    if (!seen.has(entry[0])) ordered.push(entry);
  }
  return ordered;
}

function diffSide(payload: Record<string, unknown>, field: string, side: "old" | "new"): string {
  const value = payload[field];
  if (!value || typeof value !== "object" || Array.isArray(value)) return "";
  return String((value as DiffEntry)[side] ?? "").trim();
}

function isStopModifyRequest(req: CicdRequest, payload: Record<string, unknown>): boolean {
  return (
    req.request_type === "modify" &&
    diffSide(payload, "status", "new") === "stopped"
  );
}

function ownerLabel(task: CicdTask): string {
  return task.owner_display || task.owner_username || "";
}

function userLabel(username: string, display?: string): string {
  return display && display !== username ? display : username;
}

function StatusPill({ status }: { status: string }) {
  const cls = status === "running" ? "ok" : status === "stopped" ? "warnp" : "";
  return <span className={`pill ${cls}`}>{cicdStatusLabel(status)}</span>;
}

// ---------------------------------------------------------------------------
// ReqStatusSpan
// ---------------------------------------------------------------------------

function ReqStatusSpan({ status }: { status: string }) {
  return (
    <span className={`cicd-req-status-${status}`}>
      {REQ_STATUS_LABEL[status] ?? status}
    </span>
  );
}

function DeliveryStatusSpan({ status }: { status: string }) {
  return (
    <span className={`cicd-delivery-status-${status}`}>
      {DELIVERY_STATUS_LABEL[status] ?? status}
    </span>
  );
}

// ---------------------------------------------------------------------------
// diff helpers (mirrors index.html:4162-4198)
// ---------------------------------------------------------------------------

interface DiffEntry {
  old: unknown;
  new: unknown;
}

function diffSummary(
  payload: Record<string, unknown>,
  reqType: string,
): React.ReactNode {
  if (reqType === "create") {
    const name = (payload?.app_name as string) || "";
    return (
      <>
        新建任务：<b>{name}</b>
      </>
    );
  }
  if (reqType === "owner_transfer") {
    const ch = (payload?.owner_username as DiffEntry) || { old: "", new: "" };
    return (
      <>
        负责人：{String(ch.old ?? "")} → {String(ch.new ?? "")}
      </>
    );
  }
  if (!payload || !Object.keys(payload).length) return "—";
  return Object.keys(payload)
    .map((field) => FIELD_LABEL[field] ?? field)
    .join(", ");
}

function DiffTable({
  payload,
  reqType,
}: {
  payload: Record<string, unknown>;
  reqType: string;
}) {
  if (reqType === "create") {
    const rows = Object.entries(payload ?? {}).filter(([k]) => FIELD_LABEL[k]);
    return (
      <table className="cicd-diff-table">
        <thead>
          <tr>
            <th>字段</th>
            <th colSpan={2}>值</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([k, v]) => {
            const val = cicdFieldValue(k, v);
            return (
              <tr key={k}>
                <td>{FIELD_LABEL[k] ?? k}</td>
                <td colSpan={2} className="cicd-diff-new">
                  {val}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    );
  }
  return (
    <table className="cicd-diff-table">
      <thead>
        <tr>
          <th>字段</th>
          <th>原值</th>
          <th>新值</th>
        </tr>
      </thead>
      <tbody>
        {orderedDiffEntries(payload ?? {}).map(([field, ch]) => {
          const entry = ch as DiffEntry;
          const oldV = cicdFieldValue(field, entry?.old);
          const newV = cicdFieldValue(field, entry?.new);
          return (
            <tr key={field}>
              <td>{FIELD_LABEL[field] ?? field}</td>
              <td className="cicd-diff-old">{oldV || <em>(空)</em>}</td>
              <td className="cicd-diff-new">{newV || <em>(空)</em>}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// ---------------------------------------------------------------------------
// Approve dialog
// ---------------------------------------------------------------------------

interface ApproveDialogProps {
  req: CicdRequest;
  tasks: CicdTask[];
  onDone: () => void;
  onClose: () => void;
}

function ApproveDialog({ req, tasks, onDone, onClose }: ApproveDialogProps) {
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
      setError("审批失败：" + (e instanceof Error ? e.message : String(e)));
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
      setError("拒绝失败：" + (e instanceof Error ? e.message : String(e)));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="dialog-backdrop" role="dialog" aria-modal="true">
      <div className="dialog-card maxw-580">
        <h2>审批申请 #{req.id}</h2>
        <div className="dialog-body">
          <div className="small muted mb-8">
            提交人：{userLabel(req.submitter, req.submitter_display)}
            {isSelfApproval && (
              <span className="pill accent fs-11 ml-4">
                本人提交
              </span>
            )}{" "}
            &nbsp;|&nbsp;
            类型：{REQ_TYPE_LABEL[req.request_type] ?? req.request_type}
            <OriginBadge origin={req.origin} /> &nbsp;|&nbsp;
            {req.task_id ? `任务：${req.task_id}` : "新建任务"}
          </div>
          <DiffTable
            payload={payload}
            reqType={req.request_type}
          />
          {!rejectAllowed && (
            <div className="small muted mt-8">
              该申请来自 release/cicd_only → stopped 的 release 决策，停止是 App owner 的决定，CICD 审批不能拒绝或取消。
            </div>
          )}
          <div className="mt-12">
            <div className="field-label">审批意见（拒绝时必填）</div>
            <textarea
              className="input w-full resize-v"
              rows={2}
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
          <div className="mt-8">
            <div className="field-label">审批模式</div>
            <label className="check">
              <input
                type="radio"
                name="approvalMode"
                value="immediate"
                checked={approvalMode === "immediate"}
                onChange={() => setApprovalMode("immediate")}
              />{" "}
              立即生效
            </label>
            {" "}
            <label className="check">
              <input
                type="radio"
                name="approvalMode"
                value="dispatch_spd"
                checked={approvalMode === "dispatch_spd"}
                onChange={() => setApprovalMode("dispatch_spd")}
              />{" "}
              下发 SPD
            </label>
          </div>
          {approvalMode === "immediate" && (
            <div className="mt-8">
              <label className="field-label">
                Jira ID（选填）
                <input
                  className="input sm ml-8 w-160"
                  value={jiraIdImmediate}
                  placeholder="例：HPC-123"
                  onChange={(e) => setJiraIdImmediate(e.target.value)}
                />
              </label>
            </div>
          )}
          {approvalMode === "dispatch_spd" && (
            <div className="mt-8">
              <div className="field-label">Jira 处理方式</div>
              <label className="check">
                <input
                  type="radio"
                  name="jiraMode"
                  value="none"
                  checked={jiraMode === "none"}
                  onChange={() => setJiraMode("none")}
                />{" "}
                不创建
              </label>{" "}
              <label className="check">
                <input
                  type="radio"
                  name="jiraMode"
                  value="auto"
                  checked={jiraMode === "auto"}
                  onChange={() => setJiraMode("auto")}
                />{" "}
                自动创建
              </label>{" "}
              <label className="check">
                <input
                  type="radio"
                  name="jiraMode"
                  value="manual"
                  checked={jiraMode === "manual"}
                  onChange={() => setJiraMode("manual")}
                />{" "}
                手动填写
              </label>
              {jiraMode === "auto" && (
                <div className="small muted mt-4">
                  将自动创建 Jira：{jiraTitle}
                </div>
              )}
              {jiraMode === "manual" && (
                <input
                  className="input sm mt-4 w-160"
                  value={jiraIdManual}
                  placeholder="例：HPC-123"
                  onChange={(e) => setJiraIdManual(e.target.value)}
                />
              )}
            </div>
          )}
          {error && <div className="lerr mt-8">{error}</div>}
        </div>
        <div className="row dialog-actions justify-end gap-8 mt-12">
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

// ---------------------------------------------------------------------------
// History dialog
// ---------------------------------------------------------------------------

function HistoryDialog({
  taskId,
  tasks,
  onClose,
}: {
  taskId: string;
  tasks: CicdTask[];
  onClose: () => void;
}) {
  const task = tasks.find((t) => t.id === taskId);
  const { data, isLoading, error } = useQuery({
    queryKey: ["cicd", "history", taskId],
    queryFn: () => fetchCicdTaskHistory(taskId),
    staleTime: 0,
    refetchOnMount: true,
  });

  const title = `历史记录：${taskId}${task ? " · " + task.app_name : ""}`;
  const history = data?.history ?? [];

  return (
    <div className="dialog-backdrop" role="dialog" aria-modal="true">
      <div className="dialog-card maxw-660 scroll-y-80vh">
        <h2>{title}</h2>
        <div className="dialog-body">
          {isLoading && <div className="muted">加载中…</div>}
          {error && (
            <div className="lerr">
              加载失败：{error instanceof Error ? error.message : String(error)}
            </div>
          )}
          {!isLoading && !error && !history.length && (
            <div className="muted empty">暂无历史记录</div>
          )}
          {[...history].reverse().map((h) => (
            <div key={h.id} className="cicd-history-entry">
              <div className="cicd-history-meta">
                <b>{REQ_TYPE_LABEL[h.request_type] ?? h.request_type}</b>
                <OriginBadge origin={h.origin} />
                &nbsp;·&nbsp; 提交人：{userLabel(h.submitter, h.submitter_display)}
                &nbsp;·&nbsp; {formatServerTime(h.reviewed_at || h.submitted_at || "")}
                {h.is_self_approved
                  ? <>&nbsp;·&nbsp;<span className="pill accent fs-11">RM 本人提交</span></>
                  : h.reviewer
                  ? <>&nbsp;·&nbsp; 审批人：{h.reviewer}</>
                  : null}
                {h.review_note && (
                  <>&nbsp;·&nbsp; 备注：<b>{h.review_note}</b></>
                )}
              </div>
              <DiffTable
                payload={(h.payload ?? {}) as Record<string, unknown>}
                reqType={h.request_type}
              />
            </div>
          ))}
        </div>
        <div className="row dialog-actions justify-end mt-12">
          <button className="btn" onClick={onClose}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Detail dialog (read-only — mirrors index.html:4506-4533)
// ---------------------------------------------------------------------------

function DetailDialog({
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
      <div className="dialog-card maxw-720">
        <h2>申请详情 #{req.id}</h2>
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
              <span>审批时间：{formatServerTime(req.reviewed_at || "")}</span>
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
        <div className="row dialog-actions justify-end mt-12">
          <button className="btn" onClick={onClose}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// TaskInfoSection — CICD 信息（只读，展示全部状态）
// ---------------------------------------------------------------------------

interface TaskInfoSectionProps {
  tasks: CicdTask[];
  isLoading: boolean;
  error: unknown;
  onHistory: (task: CicdTask) => void;
}

function TaskInfoSection({
  tasks,
  isLoading,
  error,
  onHistory,
}: TaskInfoSectionProps) {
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

  return (
    <div className="cicd-pane active" data-testid="cicd-info-section">
      <div className="panel-head">
        <h2>CICD 信息</h2>
      </div>
      <div className="cicd-toolbar">
        <input
          className="input sm cicd-search"
          placeholder="搜索 app / 负责人 / 状态"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <span className="small muted">共 {filtered.length} / {tasks.length} 项</span>
      </div>
      <div className="cicd-table-wrap sticky-first-col">
        {isLoading && <div className="muted p-14">加载中…</div>}
        {Boolean(error) && (
          <div className="lerr p-14">
            加载失败：{error instanceof Error ? error.message : String(error)}
          </div>
        )}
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
                  <td
                    colSpan={14}
                    className="empty pane-empty"
                  >
                    暂无 CICD 信息
                  </td>
                </tr>
              ) : (
                filtered.map((t) => (
                  <tr key={t.id}>
                    <td className="cicd-id">{t.id}</td>
                    <td>
                      <b>{t.app_name}</b>
                      {t.has_pending && (
                        <span className="pill accent fs-11 ml-4">
                          待审批
                        </span>
                      )}
                      {t.has_pending_delivery && (
                        <span className="pill fs-11 ml-4">
                          待交付
                        </span>
                      )}
                    </td>
                    <td>{t.app_version}</td>
                    <td>{t.repo_type}</td>
                    <td className="maxw-160 break-all">
                      {formatCicdRepoPath(t.repo_name, t.repo_type)}
                    </td>
                    <td>{t.branch}</td>
                    <td>{buildProductStr(t.build_product)}</td>
                    <td>{communityArtifactStr(t.community_artifact)}</td>
                    <td className="maxw-160 break-all">
                      {t.build_image || "—"}
                    </td>
                    <td className="ta-c">{t.test_timeout}</td>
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
  );
}

// ---------------------------------------------------------------------------
// RecentRequestsSection — 近期申请（只读）
// ---------------------------------------------------------------------------

interface RecentRequestsSectionProps {
  requests: CicdRequest[];
  isLoading: boolean;
  error: Error | null;
  sinceDays: number;
  onSinceDaysChange: (days: number) => void;
  onlyMine: boolean;
  onOnlyMineChange: (checked: boolean) => void;
  onDetail: (req: CicdRequest) => void;
}

function RecentRequestsSection({
  requests,
  isLoading,
  error,
  sinceDays,
  onSinceDaysChange,
  onlyMine,
  onOnlyMineChange,
  onDetail,
}: RecentRequestsSectionProps) {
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

  const TIME_FILTERS = [
    { label: "近1个月", days: 30 },
    { label: "近3个月", days: 90 },
    { label: "近半年", days: 180 },
    { label: "全部", days: 0 },
  ];

  return (
    <div className="cicd-pane" data-testid="cicd-recent-section">
      <div className="panel-head">
        <h2>近期申请</h2>
      </div>
      <div className="cicd-toolbar">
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
        <label className="check ml-10">
          <input
            type="checkbox"
            checked={onlyMine}
            onChange={(e) => onOnlyMineChange(e.target.checked)}
          />{" "}
          只看我的
        </label>
        <input
          className="input sm cicd-search ml-8"
          placeholder="搜索 app / 提交人"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <div className="cicd-table-wrap sticky-first-col">
        {isLoading && <div className="muted p-14">加载中…</div>}
        {error && (
          <div className="lerr p-14">
            加载失败：{error instanceof Error ? error.message : String(error)}
          </div>
        )}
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
                  <td
                    colSpan={10}
                    className="empty pane-empty"
                  >
                    暂无申请记录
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
                    <td className="small muted">
                      {formatServerTime(r.submitted_at ?? "")}
                    </td>
                    <td>
                      <div className="pill-group">
                        <ReqStatusSpan status={r.status} />
                        {r.delivery_status && <DeliveryStatusSpan status={r.delivery_status} />}
                      </div>
                    </td>
                    <td className="small muted">
                      {r.reviewer ? userLabel(r.reviewer) : "—"}
                    </td>
                    <td className="maxw-160 fs-12">
                      {r.review_note || "—"}
                    </td>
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
  );
}

// ---------------------------------------------------------------------------
// PendingPane — 待审批
// ---------------------------------------------------------------------------

interface PendingPaneProps {
  username: string;
  canApprove: boolean;
  tasks: CicdTask[];
  onApprove: (req: CicdRequest) => void;
  onDetail: (req: CicdRequest) => void;
  onCancelled: () => void;
  pendingCount: (n: number) => void;
}

function PendingPane({
  username,
  canApprove,
  tasks: _tasks,
  onApprove,
  onDetail,
  onCancelled,
  pendingCount,
}: PendingPaneProps) {
  const [search, setSearch] = useState("");
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["cicd", "requests", "pending"],
    queryFn: () => fetchCicdRequests({ status: "pending" }),
    staleTime: 0,
    refetchInterval: 1000,
    refetchOnMount: true,
  });

  // Memoize so the array reference is stable across renders, satisfying
  // useEffect's exhaustive-deps rule (react-hooks/exhaustive-deps).
  const reqs = useMemo(() => data?.requests ?? [], [data]);
  const q = search.toLowerCase();
  const filtered = reqs.filter(
    (r) =>
      !q ||
      ((r.payload as Record<string, unknown>)?.app_name as string || "")
        .toLowerCase()
        .includes(q) ||
      r.submitter.toLowerCase().includes(q) ||
      userLabel(r.submitter, r.submitter_display).toLowerCase().includes(q) ||
      (r.task_id ?? "").toLowerCase().includes(q),
  );

  // Update subtab badge count
  useEffect(() => {
    const own = canApprove
      ? reqs.length
      : reqs.filter((r) => r.submitter === username).length;
    pendingCount(own);
  }, [reqs, canApprove, username, pendingCount]);

  async function handleCancel(r: CicdRequest) {
    if (!(await confirmDialog({ body: "确认取消该申请？", danger: true, confirmText: "取消申请", cancelText: "返回" }))) return;
    try {
      await cancelCicdRequest({ request_id: r.id });
      void refetch();
      onCancelled();
      toast.success("申请已取消");
    } catch (e) {
      toast.error("取消失败：" + (e instanceof Error ? e.message : String(e)));
    }
  }

  return (
    <div className="cicd-pane">
      <div className="cicd-toolbar">
        <input
          className="input sm cicd-search"
          placeholder="搜索 app / 提交人"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <div className="cicd-table-wrap sticky-first-col">
        {isLoading && <div className="muted p-14">加载中…</div>}
        {error && (
          <div className="lerr p-14">
            加载失败：{error instanceof Error ? error.message : String(error)}
          </div>
        )}
        {!isLoading && (
          <table className="cicd-table">
            <thead>
              <tr>
                <th>申请ID</th>
                <th>类型</th>
                <th>任务ID</th>
                <th>提交人</th>
                <th>提交时间</th>
                <th>变更内容</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {filtered.length === 0 ? (
                <tr>
                  <td
                    colSpan={7}
                    className="empty pane-empty"
                  >
                    暂无待审批申请
                  </td>
                </tr>
              ) : (
                filtered.map((r) => {
                  const payload = (r.payload ?? {}) as Record<string, unknown>;
                  return (
                    <tr key={r.id}>
                      <td className="cicd-id">#{r.id}</td>
                      <td>
                        {REQ_TYPE_LABEL[r.request_type] ?? r.request_type}
                        <OriginBadge origin={r.origin} />
                      </td>
                      <td className="cicd-id">{r.task_id ?? "(新建)"}</td>
                      <td>{userLabel(r.submitter, r.submitter_display)}</td>
                      <td className="small muted">
                        {formatServerTime(r.submitted_at ?? "")}
                      </td>
                      <td className="maxw-220 fs-12">
                        {diffSummary(payload, r.request_type)}
                      </td>
                      <td className="nowrap">
                        {allows(r, "cicd.request.approve") && (
                          <button
                            className="btn sm primary"
                            onClick={() => onApprove(r)}
                          >
                            审批
                          </button>
                        )}{" "}
                        {allows(r, "cicd.request.cancel") && (
                          <button
                            className="btn sm warn"
                            onClick={() => handleCancel(r)}
                          >
                            取消
                          </button>
                        )}{" "}
                        <button
                          className="btn sm"
                          onClick={() => onDetail(r)}
                        >
                          详情
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// DeliveryPane — 待交付 + 已交付 combined (via status param)
// ---------------------------------------------------------------------------

interface DeliveryPaneProps {
  username: string;
  role: string;
  delivered: boolean;  // false = pending/returned; true = delivered
  tasks: CicdTask[];
  jiraBrowseUrl: string;
  onDetail: (req: CicdRequest) => void;
  onRefreshed: () => void;
  deliveryCount?: (n: number) => void;
}

function DeliveryPane({
  role,
  delivered,
  tasks: _tasks,
  jiraBrowseUrl,
  onDetail,
  onRefreshed,
  deliveryCount,
}: DeliveryPaneProps) {
  const [search, setSearch] = useState("");
  const status = delivered
    ? "delivered"
    : can(role, "cicd.delivery.return") && !can(role, "cicd.delivery.redispatch")
    ? "pending"
    : "pending_or_returned";

  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["cicd", "deliveries", status],
    queryFn: () => fetchCicdDeliveries(status),
    staleTime: 0,
    refetchInterval: delivered ? false : 1000,
    refetchOnMount: true,
  });

  const deliveries = data?.deliveries ?? [];
  const q = search.toLowerCase();
  const filtered = deliveries.filter(
    (d) =>
      !q ||
      (d.task_app_name ?? "").toLowerCase().includes(q) ||
      (d.submitter ?? "").toLowerCase().includes(q) ||
      userLabel(d.submitter, d.submitter_display).toLowerCase().includes(q) ||
      (d.task_id ?? "").toLowerCase().includes(q),
  );

  useEffect(() => {
    if (!delivered && deliveryCount) {
      deliveryCount(deliveries.length);
    }
  }, [deliveries.length, delivered, deliveryCount]);

  async function handleDeliver(id: number) {
    if (!(await confirmDialog({
      title: "交付申请",
      body: `确认交付申请 #${id}？此操作将实际执行 CICD 配置变更。`,
      confirmText: "交付",
    }))) return;
    try {
      await deliverCicdRequest({ request_id: id });
      void refetch();
      onRefreshed();
      toast.success(`申请 #${id} 已交付`);
    } catch (e) {
      toast.error("交付失败：" + (e instanceof Error ? e.message : String(e)));
    }
  }

  async function handleReturn(id: number) {
    const reason = await promptDialog({
      title: "退回申请",
      body: `请填写退回申请 #${id} 的原因（必填）：`,
      placeholder: "退回原因",
      confirmText: "退回",
      danger: true,
    });
    if (reason === null) return;
    try {
      await returnDeliveryCicdRequest({ request_id: id, reason: reason.trim() });
      void refetch();
      toast.success(`申请 #${id} 已退回`);
    } catch (e) {
      toast.error("退回失败：" + (e instanceof Error ? e.message : String(e)));
    }
  }

  async function handleReDispatch(id: number) {
    if (!(await confirmDialog({ body: `重新下发申请 #${id} 给 SPD？`, confirmText: "重新下发" }))) return;
    try {
      await reDispatchCicdRequest({ request_id: id });
      void refetch();
      toast.success(`申请 #${id} 已重新下发`);
    } catch (e) {
      toast.error("操作失败：" + (e instanceof Error ? e.message : String(e)));
    }
  }

  async function handleApplyReturned(id: number) {
    if (!(await confirmDialog({
      title: "直接生效",
      body: `直接生效申请 #${id}？此操作绕过 SPD，由 RM 直接执行配置变更。`,
      danger: true,
      confirmText: "直接生效",
    }))) return;
    try {
      await applyReturnedCicdRequest({ request_id: id });
      void refetch();
      onRefreshed();
      toast.success(`申请 #${id} 已生效`);
    } catch (e) {
      toast.error("操作失败：" + (e instanceof Error ? e.message : String(e)));
    }
  }

  async function handleRejectReturned(id: number) {
    const reason = await promptDialog({
      title: "拒绝申请",
      body: `请填写拒绝申请 #${id} 的理由（必填）：`,
      placeholder: "拒绝理由",
      confirmText: "拒绝",
      danger: true,
    });
    if (reason === null) return;
    try {
      await rejectReturnedCicdRequest({ request_id: id, review_note: reason.trim() });
      void refetch();
      onRefreshed();
      toast.success(`申请 #${id} 已拒绝`);
    } catch (e) {
      toast.error("拒绝失败：" + (e instanceof Error ? e.message : String(e)));
    }
  }

  return (
    <div className="cicd-pane">
      <div className="cicd-toolbar">
        <input
          className="input sm cicd-search"
          placeholder={delivered ? "搜索 app / 交付人" : "搜索 app / 提交人"}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <div className="cicd-table-wrap sticky-first-col">
        {isLoading && <div className="muted p-14">加载中…</div>}
        {error && (
          <div className="lerr p-14">
            {error instanceof Error ? error.message : String(error)}
          </div>
        )}
        {!isLoading && (
          <table className="cicd-table">
            <thead>
              {delivered ? (
                <tr>
                  <th>申请ID</th>
                  <th>类型</th>
                  <th>任务ID</th>
                  <th>项目名称</th>
                  <th>版本</th>
                  <th>交付人</th>
                  <th>交付时间</th>
                  <th>Jira</th>
                  <th>操作</th>
                </tr>
              ) : (
                <tr>
                  <th>申请ID</th>
                  <th>类型</th>
                  <th>项目名称</th>
                  <th>版本</th>
                  <th>提交人</th>
                  <th>审批时间</th>
                  <th>Jira</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              )}
            </thead>
            <tbody>
              {filtered.length === 0 ? (
                <tr>
                  <td
                    colSpan={9}
                    className="empty pane-empty"
                  >
                    {delivered ? "暂无已交付记录" : "暂无待交付申请"}
                  </td>
                </tr>
              ) : delivered ? (
                filtered.map((d) => (
                  <tr key={d.id}>
                    <td className="cicd-id">#{d.id}</td>
                    <td>{REQ_TYPE_LABEL[d.request_type] ?? d.request_type}</td>
                    <td className="cicd-id">{d.task_id ?? "—"}</td>
                    <td>
                      <b>{d.task_app_name || "—"}</b>
                    </td>
                    <td>{d.task_app_version || "—"}</td>
                    <td>{d.delivered_by || "—"}</td>
                    <td>{formatServerTime(d.delivered_at ?? "")}</td>
                    <td>
                      {d.jira_id && jiraBrowseUrl ? (
                        <a
                          href={jiraIssueUrl(jiraBrowseUrl, d.jira_id)}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {d.jira_id}
                        </a>
                      ) : d.jira_id || "—"}
                    </td>
                    <td className="nowrap">
                      <button className="btn sm" onClick={() => onDetail(d)}>
                        详情
                      </button>
                    </td>
                  </tr>
                ))
              ) : (
                filtered.map((d) => (
                  <tr key={d.id}>
                    <td className="cicd-id">#{d.id}</td>
                    <td>{REQ_TYPE_LABEL[d.request_type] ?? d.request_type}</td>
                    <td>
                      <b>{d.task_app_name || "—"}</b>
                    </td>
                    <td>{d.task_app_version || "—"}</td>
                    <td>{d.submitter_display || d.submitter}</td>
                    <td>{formatServerTime(d.reviewed_at ?? "")}</td>
                    <td>
                      {d.jira_id && jiraBrowseUrl ? (
                        <a
                          href={jiraIssueUrl(jiraBrowseUrl, d.jira_id)}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {d.jira_id}
                        </a>
                      ) : d.jira_id || "—"}
                    </td>
                    <td>
                      {d.delivery_status && <DeliveryStatusSpan status={d.delivery_status} />}
                      {d.returned_reason && (
                        <div className="small muted mt-2">
                          {d.returned_reason}
                        </div>
                      )}
                    </td>
                    <td className="nowrap">
                      {allows(d, "cicd.delivery.confirm") && (
                        <button
                          className="btn sm primary"
                          onClick={() => handleDeliver(d.id)}
                        >
                          确认交付
                        </button>
                      )}{" "}
                      {allows(d, "cicd.delivery.return") && (
                        <button
                          className="btn sm danger"
                          onClick={() => handleReturn(d.id)}
                        >
                          退回
                        </button>
                      )}{" "}
                      {allows(d, "cicd.delivery.redispatch") && (
                            <button
                              className="btn sm"
                              onClick={() => handleReDispatch(d.id)}
                            >
                              重新下发
                            </button>
                      )}{" "}
                      {allows(d, "cicd.delivery.apply_returned") && (
                            <button
                              className="btn sm warn"
                              onClick={() => handleApplyReturned(d.id)}
                            >
                              直接生效
                            </button>
                      )}{" "}
                      {allows(d, "cicd.delivery.reject_returned") && (
                            <button
                              className="btn sm danger"
                              onClick={() => handleRejectReturned(d.id)}
                            >
                              拒绝
                            </button>
                      )}{" "}
                      <button className="btn sm" onClick={() => onDetail(d)}>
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
  );
}

// ---------------------------------------------------------------------------
// CicdPage
// ---------------------------------------------------------------------------

type SubPane =
  | "info"
  | "recent"
  | "pending"
  | "delivery"
  | "release-gate"
  | "known-faults"
  | "delivered";

export function CicdPage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();

  const role = user?.role ?? "";
  const username = user?.username ?? "";

  // Ruling C: Admin has NO CICD create/approve/deliver affordances.
  const canApprove = can(role, "cicd.request.approve");
  const canDelivery = can(role, "cicd.delivery.confirm");

  const isSPD = can(role, "cicd.delivery.return") && !canApprove;
  const availablePanes: SubPane[] = role === "Owner"
    ? ["recent"]
    : isSPD
    ? ["info", "delivery", "delivered", "release-gate"]
    : canDelivery
    ? ["info", "recent", "pending", "delivery", "delivered", "release-gate"]
    : ["info", "recent", "pending", "release-gate"];
  if (["RM", "Owner", "SPD"].includes(role)) availablePanes.push("known-faults");

  const defaultPane = isSPD ? "delivery" : availablePanes[0];
  const [selectedPane, setActivePane] = useState<SubPane>(defaultPane);
  const activePane = availablePanes.includes(selectedPane) ? selectedPane : defaultPane;

  // Dialog state
  const [approveReq, setApproveReq] = useState<CicdRequest | null>(null);
  const [historyTaskId, setHistoryTaskId] = useState<string | null>(null);
  const [detailReq, setDetailReq] = useState<CicdRequest | null>(null);
  const [recentSinceDays, setRecentSinceDays] = useState(30);
  const [recentOnlyMine, setRecentOnlyMine] = useState(role === "Owner");

  // Badge / sub-tab counts
  const [pendingBadge, setPendingBadge] = useState(0);
  const [deliveryBadge, setDeliveryBadge] = useState(0);

  const { data: configData } = useQuery({
    queryKey: CICD_CONFIG_KEY,
    queryFn: fetchCicdConfig,
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  // Tasks query provides task identity details for approval/delivery rows.
  const {
    data: tasksData,
    isLoading: tasksLoading,
    isFetching,
    error: tasksError,
    dataUpdatedAt,
    refetch: refetchTasks,
  } = useQuery({
    queryKey: CICD_TASKS_KEY,
    queryFn: () => fetchCicdTasks(),
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  const recentRequests = useQuery({
    queryKey: ["cicd", "requests", "recent", username, role, recentSinceDays, recentOnlyMine],
    queryFn: () => fetchCicdRequests({ sinceDays: recentSinceDays, onlyMine: recentOnlyMine }),
    enabled: activePane === "recent",
    staleTime: 0,
    refetchOnMount: true,
  });
  const { refetch: refetchRecentRequests } = recentRequests;

  // Notifications query (for badge in TabNav)
  const { data: notifData, refetch: refetchNotif } = useQuery({
    queryKey: CICD_NOTIFICATIONS_KEY,
    queryFn: fetchCicdNotifications,
    staleTime: Infinity,
    refetchInterval: 1000,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  const { data: pendingCountData } = useQuery({
    queryKey: ["cicd", "requests", "pending", "count"],
    queryFn: () => fetchCicdRequests({ status: "pending" }),
    enabled: availablePanes.includes("pending"),
    staleTime: 0,
    refetchInterval: 1000,
    refetchOnMount: true,
  });

  const { data: deliveryCountData } = useQuery({
    queryKey: ["cicd", "deliveries", "pending-count", role],
    queryFn: () => fetchCicdDeliveries(isSPD ? "pending" : "pending_or_returned"),
    enabled: availablePanes.includes("delivery"),
    staleTime: 0,
    refetchInterval: 1000,
    refetchOnMount: true,
  });

  // On mount: mark visited (mirrors bindCicd:4756 markCicdVisited)
  useEffect(() => {
    void markCicdVisited();
    // Invalidate notifications so TabNav badge clears
    void queryClient.invalidateQueries({ queryKey: CICD_NOTIFICATIONS_KEY });
  }, [queryClient]);

  const tasks = tasksData?.tasks ?? [];
  const jiraBrowseUrl = configData?.jira_browse_url ?? "";
  const notifCount = notifData?.count ?? 0;

  useEffect(() => {
    const pending = pendingCountData?.requests ?? [];
    setPendingBadge(canApprove ? pending.length : pending.filter((r) => r.submitter === username).length);
  }, [pendingCountData, canApprove, username]);

  useEffect(() => {
    setDeliveryBadge((deliveryCountData?.deliveries ?? []).length);
  }, [deliveryCountData]);

  const handleRefresh = useCallback(() => {
    if (activePane === "recent") void refetchRecentRequests();
    void refetchTasks();
    void refetchNotif();
  }, [activePane, refetchRecentRequests, refetchTasks, refetchNotif]);

  function handleMutated() {
    void refetchTasks();
    void refetchNotif();
    // Invalidate all request-related queries
    void queryClient.invalidateQueries({ queryKey: ["cicd", "requests"] });
    void queryClient.invalidateQueries({ queryKey: ["cicd", "deliveries"] });
  }

  const PANE_LABELS: Record<SubPane, string> = {
    info: "CICD 信息",
    recent: "近期申请",
    pending: "待审批",
    delivery: "待交付",
    delivered: "已交付",
    "release-gate": "Release 构建准入",
    "known-faults": "已知故障规则",
  };

  return (
    <section className="view active">
      {/* Dialogs */}
      {approveReq && (
        <ApproveDialog
          req={approveReq}
          tasks={tasks}
          onDone={handleMutated}
          onClose={() => setApproveReq(null)}
        />
      )}
      {historyTaskId && (
        <HistoryDialog
          taskId={historyTaskId}
          tasks={tasks}
          onClose={() => setHistoryTaskId(null)}
        />
      )}
      {detailReq && (
        <DetailDialog
          req={detailReq}
          tasks={tasks}
          jiraBrowseUrl={jiraBrowseUrl}
          onClose={() => setDetailReq(null)}
        />
      )}

      <div className="page-toolbar">
        <h2>CICD 工作台</h2>
        {notifCount > 0 && (
          <span className="cicd-badge ml-6">
            {notifCount > 99 ? "99+" : notifCount}
          </span>
        )}
        <span className="spacer" />
        <RefreshBar
          dataUpdatedAt={activePane === "recent" ? recentRequests.dataUpdatedAt : dataUpdatedAt}
          onRefresh={handleRefresh}
          isFetching={activePane === "recent" ? recentRequests.isFetching : isFetching}
        />
      </div>

      {/* Sub-tab nav */}
      <div className="cicd-subtabs cicd-workbench-tabs">
        {availablePanes.map((pane) => {
          let label = PANE_LABELS[pane];
          if (pane === "pending" && pendingBadge > 0) label += ` (${pendingBadge})`;
          if (pane === "delivery" && deliveryBadge > 0) label += ` (${deliveryBadge})`;
          return (
            <button
              key={pane}
              className={`cicd-subtab${activePane === pane ? " active" : ""}`}
              onClick={() => setActivePane(pane)}
            >
              {label}
            </button>
          );
        })}
      </div>

      {/* Pane content */}
      {activePane === "release-gate" && <ReleaseGatePane canManage={can(role, "release.manage")} />}
      {activePane === "known-faults" && <KnownFaultRules viewer={username} manager={role === "RM"} />}
      {activePane === "info" && (
        <TaskInfoSection
          tasks={tasks}
          isLoading={tasksLoading}
          error={tasksError}
          onHistory={(t) => setHistoryTaskId(t.id)}
        />
      )}
      {activePane === "recent" && (
        <RecentRequestsSection
          requests={recentRequests.data?.requests ?? []}
          isLoading={recentRequests.isLoading}
          error={recentRequests.error}
          sinceDays={recentSinceDays}
          onSinceDaysChange={setRecentSinceDays}
          onlyMine={recentOnlyMine}
          onOnlyMineChange={setRecentOnlyMine}
          onDetail={(r) => setDetailReq(r)}
        />
      )}
      {activePane === "pending" && (
        <PendingPane
          username={username}
          canApprove={canApprove}
          tasks={tasks}
          onApprove={(r) => setApproveReq(r)}
          onDetail={(r) => setDetailReq(r)}
          onCancelled={handleMutated}
          pendingCount={setPendingBadge}
        />
      )}
      {activePane === "delivery" && (
        <DeliveryPane
          username={username}
          role={role}
          delivered={false}
          tasks={tasks}
          jiraBrowseUrl={jiraBrowseUrl}
          onDetail={(r) => setDetailReq(r)}
          onRefreshed={handleMutated}
          deliveryCount={setDeliveryBadge}
        />
      )}
      {activePane === "delivered" && (
        <DeliveryPane
          username={username}
          role={role}
          delivered={true}
          tasks={tasks}
          jiraBrowseUrl={jiraBrowseUrl}
          onDetail={(r) => setDetailReq(r)}
          onRefreshed={handleMutated}
        />
      )}
    </section>
  );
}
