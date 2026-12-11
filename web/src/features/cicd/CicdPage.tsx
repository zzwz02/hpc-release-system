import "./cicd.css";
import { PageHeader } from "../../components/PageHeader";
import { RefreshBar } from "../../components/RefreshBar";
import { can } from "../../lib/accessControl";
import { KnownFaultRules } from "../cicdAgent/KnownFaultRules";
import { CICD_CONFIG_KEY, CICD_NOTIFICATIONS_KEY, CICD_TASKS_KEY } from "./cicdApi";
import { ApproveDialog, DetailDialog, HistoryDialog } from "./CicdDialogs";
import { CicdOverviewPane } from "./CicdOverviewPane";
import { PendingApprovalsPane } from "./PendingApprovalsPane";
import { PendingDeliveryPane } from "./PendingDeliveryPane";
import { RecentRequestsPane } from "./RecentRequestsPane";
import { ReleaseGatePane } from "./ReleaseGatePane";
import { useCicdWorkbench, type SubPane } from "./useCicdWorkbench";

export { CICD_CONFIG_KEY, CICD_TASKS_KEY, CICD_NOTIFICATIONS_KEY };

const PANE_LABELS: Record<SubPane, string> = {
  info: "CICD 信息",
  recent: "近期申请",
  pending: "待审批",
  delivery: "待交付",
  delivered: "已交付",
  "release-gate": "Release 构建准入",
  "known-faults": "已知故障规则",
};

export function CicdPage() {
  const vm = useCicdWorkbench();

  return (
    <section className="view active">
      {vm.approveReq && (
        <ApproveDialog
          req={vm.approveReq}
          tasks={vm.tasks}
          onDone={vm.handleMutated}
          onClose={() => vm.setApproveReq(null)}
        />
      )}
      {vm.historyTaskId && (
        <HistoryDialog
          taskId={vm.historyTaskId}
          tasks={vm.tasks}
          onClose={() => vm.setHistoryTaskId(null)}
        />
      )}
      {vm.detailReq && (
        <DetailDialog
          req={vm.detailReq}
          tasks={vm.tasks}
          jiraBrowseUrl={vm.jiraBrowseUrl}
          onClose={() => vm.setDetailReq(null)}
        />
      )}

      <PageHeader
        title={
          <>
            CICD 工作台
            {vm.notifCount > 0 && (
              <span className="cicd-badge ml-6">
                {vm.notifCount > 99 ? "99+" : vm.notifCount}
              </span>
            )}
          </>
        }
        actions={
          <RefreshBar
            dataUpdatedAt={
              vm.activePane === "recent" ? vm.recentRequests.dataUpdatedAt : vm.dataUpdatedAt
            }
            onRefresh={vm.handleRefresh}
            isFetching={vm.activePane === "recent" ? vm.recentRequests.isFetching : vm.isFetching}
          />
        }
      />

      <div className="cicd-subtabs cicd-workbench-tabs">
        {vm.availablePanes.map((pane) => {
          let label = PANE_LABELS[pane];
          if (pane === "pending" && vm.pendingBadge > 0) label += ` (${vm.pendingBadge})`;
          if (pane === "delivery" && vm.deliveryBadge > 0) label += ` (${vm.deliveryBadge})`;
          return (
            <button
              key={pane}
              className={`cicd-subtab${vm.activePane === pane ? " active" : ""}`}
              onClick={() => vm.setActivePane(pane)}
            >
              {label}
            </button>
          );
        })}
      </div>

      {vm.activePane === "release-gate" && (
        <ReleaseGatePane canManage={can(vm.role, "release.manage")} auth={vm.user} />
      )}
      {vm.activePane === "known-faults" && (
        <KnownFaultRules viewer={vm.username} auth={vm.user} manager={vm.role === "RM"} />
      )}
      {vm.activePane === "info" && (
        <CicdOverviewPane
          tasks={vm.tasks}
          isLoading={vm.tasksLoading}
          error={vm.tasksError}
          onHistory={(t) => vm.setHistoryTaskId(t.id)}
        />
      )}
      {vm.activePane === "recent" && (
        <RecentRequestsPane
          requests={vm.recentRequests.data?.requests ?? []}
          isLoading={vm.recentRequests.isLoading}
          error={vm.recentRequests.error}
          sinceDays={vm.recentSinceDays}
          onSinceDaysChange={vm.setRecentSinceDays}
          onlyMine={vm.recentOnlyMine}
          onOnlyMineChange={vm.setRecentOnlyMine}
          onDetail={(r) => vm.setDetailReq(r)}
        />
      )}
      {vm.activePane === "pending" && (
        <PendingApprovalsPane
          username={vm.username}
          canApprove={vm.canApprove}
          tasks={vm.tasks}
          onApprove={(r) => vm.setApproveReq(r)}
          onDetail={(r) => vm.setDetailReq(r)}
          onCancelled={vm.handleMutated}
          pendingCount={vm.setPendingBadge}
        />
      )}
      {vm.activePane === "delivery" && (
        <PendingDeliveryPane
          username={vm.username}
          role={vm.role}
          delivered={false}
          tasks={vm.tasks}
          jiraBrowseUrl={vm.jiraBrowseUrl}
          onDetail={(r) => vm.setDetailReq(r)}
          onRefreshed={vm.handleMutated}
          deliveryCount={vm.setDeliveryBadge}
        />
      )}
      {vm.activePane === "delivered" && (
        <PendingDeliveryPane
          username={vm.username}
          role={vm.role}
          delivered={true}
          tasks={vm.tasks}
          jiraBrowseUrl={vm.jiraBrowseUrl}
          onDetail={(r) => vm.setDetailReq(r)}
          onRefreshed={vm.handleMutated}
        />
      )}
    </section>
  );
}
