import "./cicdAgent.css";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { errorMessage } from "../../lib/errorMessage";
import { FailureNotificationToggle } from "./FailureNotificationToggle";
import { DingTalkNotificationSetting } from "./DingTalkNotificationSetting";
import { FailureLifecycleDialog } from "./FailureLifecycleDialog";
import { KnownFaultDialog } from "./KnownFaultRules";
import { FailureFilterBar } from "./FailureFilterBar";
import { FailureListTable } from "./FailureListTable";
import { FailureDetailDrawer } from "./FailureDetailDrawer";
import { useJenkinsFailures } from "./useJenkinsFailures";

export function JenkinsFailuresPage() {
  const vm = useJenkinsFailures();

  return (
    <section className="view active cicd-agent-view">
      {vm.isRm && (
        <div className="subtabs" role="tablist" aria-label="失败记录状态">
          <button
            className={`subtab${!vm.isTrashed ? " active" : ""}`}
            type="button"
            role="tab"
            aria-selected={!vm.isTrashed}
            onClick={() => vm.switchView("active")}
          >
            正常失败
          </button>
          <button
            className={`subtab${vm.isTrashed ? " active" : ""}`}
            type="button"
            role="tab"
            aria-selected={vm.isTrashed}
            onClick={() => vm.switchView("trashed")}
          >
            回收站
          </button>
        </div>
      )}

      <PageHeader
        title="Jenkins失败查询"
        meta={
          <>
            <span className="muted small num">
              匹配记录：{vm.pageInfo?.total ?? vm.summaryQuery.data?.total_records ?? 0}
            </span>
            <label className="check cicd-agent-own-toggle">
              <input
                type="checkbox"
                checked={vm.onlyMine}
                disabled={!vm.currentUsername}
                onChange={(event) => vm.toggleOnlyMine(event.target.checked)}
              />
              只看我的
            </label>
            {!vm.isTrashed && (
              <label className="check cicd-agent-review-toggle">
                <input
                  type="checkbox"
                  checked={Boolean(vm.filters.has_repro)}
                  onChange={(event) => vm.updateFilter("has_repro", event.target.checked)}
                />
                只看有构建分析记录（待更新 {vm.pageInfo?.pending_repro_update_count ?? 0}）
              </label>
            )}
            {!vm.isTrashed && vm.filters.pending_rm_review && (
              <button
                className="btn ghost sm"
                type="button"
                onClick={() => vm.updateFilter("pending_rm_review", false)}
                title="取消旧链接带入的待更新筛选"
              >
                取消待更新筛选
              </button>
            )}
          </>
        }
        actions={
          <>
            {!vm.isTrashed && (
              <FailureNotificationToggle
                key={vm.currentUsername}
                username={vm.currentUsername}
                role={vm.currentRole}
              />
            )}
            {!vm.isTrashed && (
              <DingTalkNotificationSetting
                key={`dingtalk:${vm.currentUsername}`}
                username={vm.currentUsername}
                role={vm.currentRole}
              />
            )}
            <button className="btn sm" type="button" onClick={vm.refresh}>刷新</button>
            <button className="btn ghost sm" type="button" onClick={vm.resetFilters}>重置</button>
          </>
        }
      />

      <FailureFilterBar
        filters={vm.filters}
        filterOptions={vm.filterOptions}
        codeOwnerOptions={vm.codeOwnerOptions}
        displayNames={vm.displayNames}
        summaryGroup={vm.summaryGroup}
        summaryGroups={vm.summaryGroups}
        allSummaryGroupsCount={vm.allSummaryGroups.length}
        summaryExpanded={vm.summaryExpanded}
        currentSummaryFilterValue={vm.currentSummaryFilterValue}
        onUpdateFilter={vm.updateFilter}
        onApplySummaryFilter={vm.applySummaryFilter}
        onClearSummaryFilter={vm.clearSummaryFilter}
        onChangeSummaryGroup={vm.changeSummaryGroup}
        onToggleSummaryExpanded={() => vm.setSummaryExpanded((value) => !value)}
      />

      <FailureListTable
        isRm={vm.isRm}
        isTrashed={vm.isTrashed}
        currentUsername={vm.currentUsername}
        currentRole={vm.currentRole}
        page={vm.page}
        totalPages={vm.pageInfo?.total_pages ?? 0}
        isLoading={vm.recordsQuery.isLoading}
        records={vm.records}
        selectable={vm.selectable}
        selectableRecords={vm.selectableRecords}
        checkedIds={vm.checkedIds}
        checkedRecords={vm.checkedRecords}
        selectedId={vm.selectedId}
        displayNames={vm.displayNames}
        batchResult={vm.batchResult}
        onPageChange={vm.setPage}
        onSetCheckedIds={vm.setCheckedIds}
        onOpenDetail={vm.openDetail}
        onOpenRules={vm.setRuleRecords}
        onOpenLifecycle={vm.openLifecycle}
        onDismissBatchResult={() => vm.setBatchResult(null)}
      />

      {vm.recordsQuery.error && (
        <Notice tone="error">
          加载失败：{errorMessage(vm.recordsQuery.error)}
        </Notice>
      )}
      {(vm.optionsQuery.error || vm.summaryQuery.error) && (
        <Notice tone="error">
          加载失败：{errorMessage(vm.optionsQuery.error || vm.summaryQuery.error)}
        </Notice>
      )}

      {vm.isRm && vm.lifecycle && (
        <FailureLifecycleDialog
          key={`${vm.lifecycle.action}:${vm.lifecycle.records.map((record) => record.id).join(",")}`}
          records={vm.lifecycle.records}
          batch={vm.lifecycle.batch}
          action={vm.lifecycle.action}
          onSubmit={vm.submitLifecycle}
          onRefresh={vm.refreshLifecycle}
          onClose={() => vm.setLifecycle(null)}
        />
      )}
      {vm.ruleRecords && (
        <KnownFaultDialog
          viewer={vm.currentUsername}
          auth={vm.user}
          manager={vm.isRm}
          records={vm.ruleRecords}
          onClose={() => vm.setRuleRecords(null)}
          onApplied={vm.invalidateAll}
        />
      )}

      {vm.selectedId != null && (
        <FailureDetailDrawer
          key={`${vm.recordState}:${vm.selectedId}:${vm.initialRepro}:${vm.initialResponsibility}`}
          initialRepro={vm.initialRepro}
          initialResponsibility={vm.initialResponsibility}
          record={vm.detailQuery.error ? undefined : vm.detailQuery.data}
          loading={vm.detailQuery.isFetching}
          error={vm.detailQuery.error}
          readOnly={vm.isTrashed || vm.detailQuery.data?.record_state === "trashed"}
          displayNames={vm.displayNames}
          canResolve={vm.user?.role === "RM"}
          modalHidden={Boolean(vm.lifecycle || vm.ruleRecords)}
          onFeedback={vm.submitResponsibilityFeedback}
          onResolve={vm.resolveResponsibility}
          onTrash={vm.isRm && !vm.isTrashed ? (record) => vm.openLifecycle("trash", [record]) : undefined}
          onRule={!vm.isTrashed ? (record) => vm.setRuleRecords([record]) : undefined}
          onClose={vm.closeDetail}
        />
      )}
    </section>
  );
}
