import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { can } from "../../lib/accessControl";
import { confirmDialog, promptDialog } from "../../lib/confirm";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import { toast } from "../../lib/toast";
import type { CicdRequest, CicdTask } from "../../types";
import {
  applyReturnedCicdRequest,
  deliverCicdRequest,
  fetchCicdDeliveries,
  reDispatchCicdRequest,
  rejectReturnedCicdRequest,
  returnDeliveryCicdRequest,
} from "./cicdApi";
import { REQ_TYPE_LABEL, allows, jiraIssueUrl, userLabel } from "./cicdFormatters";
import { DeliveryStatusSpan } from "./CicdStatusBadges";

interface PendingDeliveryPaneProps {
  username: string;
  role: string;
  delivered: boolean;
  tasks: CicdTask[];
  jiraBrowseUrl: string;
  onDetail: (req: CicdRequest) => void;
  onRefreshed: () => void;
  deliveryCount?: (n: number) => void;
}

export function PendingDeliveryPane({
  role,
  delivered,
  tasks: _tasks,
  jiraBrowseUrl,
  onDetail,
  onRefreshed,
  deliveryCount,
}: PendingDeliveryPaneProps) {
  const { user } = useAuth();
  const [search, setSearch] = useState("");
  const status = delivered
    ? "delivered"
    : can(role, "cicd.delivery.return") && !can(role, "cicd.delivery.redispatch")
      ? "pending"
      : "pending_or_returned";

  const { data, isLoading, error, refetch } = useQuery({
    queryKey: queryKeys.cicd.deliveries(user, status),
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
    if (
      !(await confirmDialog({
        title: "交付申请",
        body: `确认交付申请 #${id}？此操作将实际执行 CICD 配置变更。`,
        confirmText: "交付",
      }))
    ) {
      return;
    }
    try {
      await deliverCicdRequest({ request_id: id });
      void refetch();
      onRefreshed();
      toast.success(`申请 #${id} 已交付`);
    } catch (e) {
      toast.error("交付失败：" + errorMessage(e));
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
      toast.error("退回失败：" + errorMessage(e));
    }
  }

  async function handleReDispatch(id: number) {
    if (!(await confirmDialog({ body: `重新下发申请 #${id} 给 SPD？`, confirmText: "重新下发" }))) {
      return;
    }
    try {
      await reDispatchCicdRequest({ request_id: id });
      void refetch();
      toast.success(`申请 #${id} 已重新下发`);
    } catch (e) {
      toast.error("操作失败：" + errorMessage(e));
    }
  }

  async function handleApplyReturned(id: number) {
    if (
      !(await confirmDialog({
        title: "直接生效",
        body: `直接生效申请 #${id}？此操作绕过 SPD，由 RM 直接执行配置变更。`,
        danger: true,
        confirmText: "直接生效",
      }))
    ) {
      return;
    }
    try {
      await applyReturnedCicdRequest({ request_id: id });
      void refetch();
      onRefreshed();
      toast.success(`申请 #${id} 已生效`);
    } catch (e) {
      toast.error("操作失败：" + errorMessage(e));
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
      toast.error("拒绝失败：" + errorMessage(e));
    }
  }

  return (
    <div className="cicd-pane">
      <div className="cicd-pane-body">
        <div className="cicd-pane-toolbar">
          <div className="cicd-pane-toolbar-left">
            <input
              className="input sm cicd-search-input"
              placeholder={delivered ? "搜索 app / 交付人" : "搜索 app / 提交人"}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <span className="pill neutral num">
            共 {filtered.length} 条
          </span>
        </div>
        {Boolean(error) && (
          <Notice tone="error">{errorMessage(error)}</Notice>
        )}
        <div className="cicd-table-wrap table-wrap sticky-first-col">
          {isLoading && <div className="muted p-14">加载中…</div>}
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
                    <td colSpan={9} className="empty pane-empty">
                      <EmptyState compact title={delivered ? "暂无已交付记录" : "暂无待交付申请"} />
                    </td>
                  </tr>
                ) : delivered ? (
                  filtered.map((d) => (
                    <tr key={d.id}>
                      <td className="cicd-id">#{d.id}</td>
                      <td>{REQ_TYPE_LABEL[d.request_type] ?? d.request_type}</td>
                      <td className="cicd-id">{d.task_id ?? "—"}</td>
                      <td><b>{d.task_app_name || "—"}</b></td>
                      <td className="num">{d.task_app_version || "—"}</td>
                      <td>{d.delivered_by || "—"}</td>
                      <td className="small muted num">{formatServerTime(d.delivered_at ?? "")}</td>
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
                        <div className="cicd-row-actions">
                          <button className="btn sm" onClick={() => onDetail(d)}>
                            详情
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                ) : (
                  filtered.map((d) => (
                    <tr key={d.id}>
                      <td className="cicd-id">#{d.id}</td>
                      <td>{REQ_TYPE_LABEL[d.request_type] ?? d.request_type}</td>
                      <td><b>{d.task_app_name || "—"}</b></td>
                      <td className="num">{d.task_app_version || "—"}</td>
                      <td>{d.submitter_display || d.submitter}</td>
                      <td className="small muted num">{formatServerTime(d.reviewed_at ?? "")}</td>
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
                          <div className="cicd-returned-reason">{d.returned_reason}</div>
                        )}
                      </td>
                      <td className="nowrap">
                        <div className="cicd-row-actions">
                          {allows(d, "cicd.delivery.confirm") && (
                            <button className="btn sm primary" onClick={() => handleDeliver(d.id)}>
                              确认交付
                            </button>
                          )}
                          {allows(d, "cicd.delivery.return") && (
                            <button className="btn sm danger" onClick={() => handleReturn(d.id)}>
                              退回
                            </button>
                          )}
                          {allows(d, "cicd.delivery.redispatch") && (
                            <button className="btn sm" onClick={() => handleReDispatch(d.id)}>
                              重新下发
                            </button>
                          )}
                          {allows(d, "cicd.delivery.apply_returned") && (
                            <button className="btn sm warn" onClick={() => handleApplyReturned(d.id)}>
                              直接生效
                            </button>
                          )}
                          {allows(d, "cicd.delivery.reject_returned") && (
                            <button className="btn sm danger" onClick={() => handleRejectReturned(d.id)}>
                              拒绝
                            </button>
                          )}
                          <button className="btn sm" onClick={() => onDetail(d)}>
                            详情
                          </button>
                        </div>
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
