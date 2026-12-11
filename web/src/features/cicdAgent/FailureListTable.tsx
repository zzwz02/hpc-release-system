import { Check, CircleAlert, Clock3, FileSearch, History, MessageSquareWarning, RotateCcw, Trash2 } from "lucide-react";
import { EmptyState } from "../../components/EmptyState";
import {
  jiraReportRestriction,
  type FailureBatchLifecycleResponse,
  type FailureLifecycleAction,
  type FailureRecordDetail,
  type FailureRecordListItem,
} from "./cicdAgentApi";
import { BatchActionBar } from "./BatchActionBar";
import {
  canParticipate,
  effectiveOwnerRole,
  effectiveReason,
  fmt,
  formatDateTime,
  ownerLabel,
  ownerRoleClass,
  responsibilityStatusClass,
  responsibilityStatusLabel,
  supportsRepro,
  userDisplayLabel,
} from "./failureFormatters";
import { JiraPill } from "./KnownFaultRules";

function ReproEntry({ record, onClick }: { record: FailureRecordDetail; onClick: () => void }) {
  const state = record.repro_review_state || "none";
  const choices = {
    none: { label: "复议诊断", icon: FileSearch, title: "发起复议诊断" },
    running: { label: "复议中", icon: Clock3, title: "查看最新复议进度" },
    pending_review: {
      label: record.repro_manual_review ? "需人工复核" : "复议待更新",
      icon: CircleAlert,
      title: record.repro_manual_review ? "需要人工复核诊断证据" : "待发起人确认并更新责任认定",
    },
    reviewed: { label: "复议已处理", icon: Check, title: "查看报告与实际处理人；不代表补丁构建通过" },
    exception: { label: "复议异常", icon: CircleAlert, title: "查看执行失败或环境阻塞原因" },
    stale: { label: "历史复议", icon: History, title: "责任认定已变化，旧报告仅供参考" },
    cancelled: { label: "复议已取消", icon: History, title: "查看已取消的复议，可重新发起" },
  };
  const { label, icon: Icon, title } = choices[state] || choices.none;
  return (
    <button
      type="button"
      className={`btn sm cicd-repro-row-trigger review-${state}`}
      title={title}
      onClick={(event) => {
        event.stopPropagation();
        onClick();
      }}
    >
      <Icon size={14} aria-hidden="true" />
      <span>{label}</span>
    </button>
  );
}

interface FailureListTableProps {
  isRm: boolean;
  isTrashed: boolean;
  currentUsername: string;
  currentRole?: string;
  page: number;
  totalPages: number;
  isLoading: boolean;
  records: FailureRecordListItem[];
  selectable: (record: FailureRecordListItem) => boolean;
  selectableRecords: FailureRecordListItem[];
  checkedIds: number[];
  checkedRecords: FailureRecordListItem[];
  selectedId: number | null;
  displayNames: Record<string, string>;
  batchResult: (FailureBatchLifecycleResponse & { action: FailureLifecycleAction }) | null;
  onPageChange: (nextPage: number) => void;
  onSetCheckedIds: (updater: number[] | ((ids: number[]) => number[])) => void;
  onOpenDetail: (id: number, view?: "record" | "repro" | "responsibility") => void;
  onOpenRules: (records: FailureRecordListItem[]) => void;
  onOpenLifecycle: (action: FailureLifecycleAction, records: FailureRecordListItem[], batch?: boolean) => void;
  onDismissBatchResult: () => void;
}

export function FailureListTable({
  isRm,
  isTrashed,
  currentUsername,
  currentRole,
  page,
  totalPages,
  isLoading,
  records,
  selectable,
  selectableRecords,
  checkedIds,
  checkedRecords,
  selectedId,
  displayNames,
  batchResult,
  onPageChange,
  onSetCheckedIds,
  onOpenDetail,
  onOpenRules,
  onOpenLifecycle,
  onDismissBatchResult,
}: FailureListTableProps) {
  return (
    <section className="panel cicd-agent-records">
      <div className="section-head-row">
        <h3>{isTrashed ? "回收站记录" : "失败记录"}</h3>
        <div className="pager">
          <button
            className="btn sm"
            type="button"
            disabled={page <= 1}
            onClick={() => onPageChange(Math.max(1, page - 1))}
          >
            上一页
          </button>
          <span className="muted small num">{page} / {Math.max(totalPages, 1)}</span>
          <button
            className="btn sm"
            type="button"
            disabled={!totalPages || page >= totalPages}
            onClick={() => onPageChange(page + 1)}
          >
            下一页
          </button>
        </div>
      </div>

      <BatchActionBar
        isRm={isRm}
        isTrashed={isTrashed}
        checkedRecords={checkedRecords}
        batchResult={batchResult}
        onOpenRules={onOpenRules}
        onOpenLifecycle={onOpenLifecycle}
        onClearChecked={() => onSetCheckedIds([])}
        onDismissResult={onDismissBatchResult}
      />

      <div className="table-scroll">
        <table className="data-table cicd-agent-table">
          <thead>
            <tr>
              <th className="cicd-agent-selection-cell">
                {isRm && (
                  <input
                    type="checkbox"
                    aria-label="选择当前页全部记录"
                    title="选择当前页可操作记录"
                    disabled={!selectableRecords.length}
                    checked={selectableRecords.length > 0 && checkedRecords.length === selectableRecords.length}
                    ref={(element) => {
                      if (element) {
                        element.indeterminate =
                          checkedRecords.length > 0 && checkedRecords.length < selectableRecords.length;
                      }
                    }}
                    onChange={(event) =>
                      onSetCheckedIds(
                        event.target.checked ? selectableRecords.map((record) => record.id) : [],
                      )
                    }
                  />
                )}
              </th>
              <th>ID</th>
              <th>官方名称</th>
              <th>版本</th>
              <th>仓库/分支</th>
              <th>Project/Chip</th>
              <th>MACA_VERSION</th>
              <th>Job</th>
              <th>Stage</th>
              <th>Code Owner</th>
              <th>责任人/角色</th>
              <th>{isTrashed ? "删除原因" : "原因摘要"}</th>
              <th>{isTrashed ? "删除时间" : "时间"}</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {records.map((record) => (
              <tr
                key={record.id}
                className={selectedId === record.id || checkedIds.includes(record.id) ? "selected" : ""}
                onClick={() => onOpenDetail(record.id)}
              >
                <td
                  className="cicd-agent-selection-cell"
                  title={isRm ? undefined : jiraReportRestriction(record, currentUsername) || "选择记录，上报 JIRA 故障"}
                  onClick={(event) => event.stopPropagation()}
                >
                  <input
                    type="checkbox"
                    aria-label={`选择记录 #${record.id}`}
                    disabled={!selectable(record)}
                    checked={checkedIds.includes(record.id)}
                    onChange={(event) =>
                      onSetCheckedIds((ids) =>
                        event.target.checked ? [...ids, record.id] : ids.filter((id) => id !== record.id),
                      )
                    }
                  />
                </td>
                <td className="num">#{record.id}</td>
                <td>
                  <b>{fmt(record.official_name)}</b>
                  <JiraPill id={record.known_fault?.config?.jira_id} />
                  {record.known_fault?.state === "partial" && <small>部分异常关联 JIRA</small>}
                </td>
                <td>{fmt(record.app_version)}</td>
                <td>
                  <b>{fmt(record.git_url)}</b>
                  <small>{fmt(record.git_branch)}</small>
                </td>
                <td>
                  <b>{fmt(record.maca_project)}</b>
                  <small>{fmt(record.chip)}</small>
                </td>
                <td>{fmt(record.maca_version)}</td>
                <td>
                  <b>{record.job_name}</b>
                  <small>#{record.build_number} · {fmt(record.job_type)}</small>
                </td>
                <td>
                  {record.record_source === "release_gate"
                    ? "Release 构建准入"
                    : record.record_source === "test_case_result"
                      ? "测试 case"
                      : fmt(record.normalized_stage || record.failed_stage)}
                </td>
                <td>{userDisplayLabel(record.code_owner, displayNames)}</td>
                <td>
                  <b>{ownerLabel(record, displayNames)}</b>
                  <div className="cicd-agent-owner-tags">
                    <small className={`pill ${ownerRoleClass(effectiveOwnerRole(record))}`}>
                      {fmt(effectiveOwnerRole(record))}
                    </small>
                    {record.responsibility_status && record.responsibility_status !== "ai_suggested" && (
                      record.responsibility_status === "disputed" && !isTrashed ? (
                        <button
                          type="button"
                          className="pill responsibility-disputed cicd-agent-dispute-entry"
                          title="查看已提交的责任反馈"
                          onClick={(event) => {
                            event.stopPropagation();
                            onOpenDetail(record.id, "responsibility");
                          }}
                        >
                          <MessageSquareWarning size={12} aria-hidden="true" />
                          有争议
                        </button>
                      ) : (
                        <small className={`pill ${responsibilityStatusClass(record.responsibility_status)}`}>
                          {responsibilityStatusLabel(record.responsibility_status)}
                        </small>
                      )
                    )}
                  </div>
                </td>
                <td className="reason-cell">
                  {isTrashed ? (
                    <>
                      {fmt(record.record_state_reason)}
                      <small>删除人：{userDisplayLabel(record.record_state_updated_by, displayNames)}</small>
                    </>
                  ) : (
                    effectiveReason(record) || "暂无摘要"
                  )}
                </td>
                <td className="num">{formatDateTime(isTrashed ? record.record_state_updated_at : record.created_at)}</td>
                <td className="cicd-agent-table-action">
                  <div className="cicd-agent-row-actions">
                    <button
                      className="btn sm cicd-agent-detail-trigger"
                      type="button"
                      onClick={(event) => {
                        event.stopPropagation();
                        onOpenDetail(record.id);
                      }}
                    >
                      <span>查看详情</span>
                      <span aria-hidden="true">›</span>
                    </button>
                    {!isTrashed && supportsRepro(record) && (
                      canParticipate(record, currentUsername, currentRole)
                      || (record.repro_review_state && record.repro_review_state !== "none")
                    ) && (
                      <ReproEntry record={record} onClick={() => onOpenDetail(record.id, "repro")} />
                    )}
                    {isRm && isTrashed && (
                      <>
                        <button
                          className="btn sm"
                          type="button"
                          title="恢复到正常失败列表"
                          onClick={(event) => {
                            event.stopPropagation();
                            onOpenLifecycle("restore", [record]);
                          }}
                        >
                          <RotateCcw size={14} aria-hidden="true" />
                          恢复
                        </button>
                        <button
                          className="btn sm"
                          type="button"
                          title="彻底删除，无法在界面恢复"
                          onClick={(event) => {
                            event.stopPropagation();
                            onOpenLifecycle("purge", [record]);
                          }}
                        >
                          <Trash2 size={14} aria-hidden="true" />
                          彻底删除
                        </button>
                      </>
                    )}
                  </div>
                </td>
              </tr>
            ))}
            {!records.length && (
              <tr>
                <td colSpan={14}>
                  <EmptyState compact title={isLoading ? "正在加载..." : "没有匹配记录"} />
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
