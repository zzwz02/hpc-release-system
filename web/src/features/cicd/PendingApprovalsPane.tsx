import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { confirmDialog } from "../../lib/confirm";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import { toast } from "../../lib/toast";
import type { CicdRequest, CicdTask } from "../../types";
import { cancelCicdRequest, fetchCicdRequests } from "./cicdApi";
import { REQ_TYPE_LABEL, allows, userLabel } from "./cicdFormatters";
import { DiffSummary, OriginBadge } from "./CicdStatusBadges";

interface PendingApprovalsPaneProps {
  username: string;
  canApprove: boolean;
  tasks: CicdTask[];
  onApprove: (req: CicdRequest) => void;
  onDetail: (req: CicdRequest) => void;
  onCancelled: () => void;
  pendingCount: (n: number) => void;
}

export function PendingApprovalsPane({
  username,
  canApprove,
  tasks: _tasks,
  onApprove,
  onDetail,
  onCancelled,
  pendingCount,
}: PendingApprovalsPaneProps) {
  const { user } = useAuth();
  const [search, setSearch] = useState("");
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: queryKeys.cicd.pendingRequests(user),
    queryFn: () => fetchCicdRequests({ status: "pending" }),
    staleTime: 0,
    refetchInterval: 1000,
    refetchOnMount: true,
  });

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

  useEffect(() => {
    const own = canApprove
      ? reqs.length
      : reqs.filter((r) => r.submitter === username).length;
    pendingCount(own);
  }, [reqs, canApprove, username, pendingCount]);

  async function handleCancel(r: CicdRequest) {
    if (
      !(await confirmDialog({
        body: "确认取消该申请？",
        danger: true,
        confirmText: "取消申请",
        cancelText: "返回",
      }))
    ) {
      return;
    }
    try {
      await cancelCicdRequest({ request_id: r.id });
      void refetch();
      onCancelled();
      toast.success("申请已取消");
    } catch (e) {
      toast.error("取消失败：" + errorMessage(e));
    }
  }

  return (
    <div className="cicd-pane">
      <div className="cicd-pane-body">
        <div className="cicd-pane-toolbar">
          <div className="cicd-pane-toolbar-left">
            <input
              className="input sm cicd-search-input"
              placeholder="搜索 app / 提交人"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <span className="pill neutral num">
            共 {filtered.length} 条
          </span>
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
                  <th>提交人</th>
                  <th>提交时间</th>
                  <th>变更内容</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="empty pane-empty">
                      <EmptyState compact title="暂无待审批申请" />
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
                        <td className="small muted num">{formatServerTime(r.submitted_at ?? "")}</td>
                        <td className="maxw-220 fs-12"><DiffSummary payload={payload} reqType={r.request_type} /></td>
                        <td className="nowrap">
                          <div className="cicd-row-actions">
                            {allows(r, "cicd.request.approve") && (
                              <button className="btn sm primary" onClick={() => onApprove(r)}>
                                审批
                              </button>
                            )}
                            {allows(r, "cicd.request.cancel") && (
                              <button className="btn sm warn" onClick={() => handleCancel(r)}>
                                取消
                              </button>
                            )}
                            <button className="btn sm" onClick={() => onDetail(r)}>
                              详情
                            </button>
                          </div>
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
    </div>
  );
}
