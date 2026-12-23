import { useEffect, useState, type FormEvent } from "react";
import { FileSearch, Trash2 } from "lucide-react";
import { useAuth } from "../../api/AuthContext";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import {
  jiraReportRestriction,
  type FailureRecordDetail,
  type FailureRecordListItem,
  type FailureResponsibilityFeedbackPayload,
  type FailureResponsibilityResolutionPayload,
} from "./cicdAgentApi";
import { FailureReproPanel, type ReproTask } from "./FailureReproPanel";
import { TestCaseResultRow } from "./TestCaseResultRow";
import { Detail, FailureResponsibilitySection } from "./FailureResponsibilitySection";
import {
  DEVOPS_OWNER_ACCOUNT,
  canParticipate,
  effectiveAction,
  effectiveOwnerRole,
  effectiveReason,
  fmt,
  formatDateTime,
  latestFeedbackSuggestion,
  normalizeResponsibilityRole,
  ownerLabel,
  responsibilityOwnerAccount,
  responsibilityStatusClass,
  responsibilityStatusLabel,
  supportsRepro,
  userDisplayLabel,
} from "./failureFormatters";
import { JiraPill } from "./KnownFaultRules";

interface FailureDetailDrawerProps {
  initialRepro: boolean;
  initialResponsibility: boolean;
  record?: FailureRecordDetail;
  loading: boolean;
  error: unknown;
  readOnly: boolean;
  displayNames: Record<string, string>;
  canResolve: boolean;
  modalHidden: boolean;
  onFeedback: (recordId: number, payload: FailureResponsibilityFeedbackPayload) => Promise<void>;
  onResolve: (recordId: number, payload: FailureResponsibilityResolutionPayload) => Promise<void>;
  onTrash?: (record: FailureRecordListItem) => void;
  onRule?: (record: FailureRecordListItem) => void;
  onClose: () => void;
}

export function FailureDetailDrawer(props: FailureDetailDrawerProps) {
  const {
    initialRepro,
    initialResponsibility,
    record,
    loading,
    error,
    readOnly,
    displayNames,
    canResolve,
    modalHidden,
    onFeedback,
    onResolve,
    onTrash,
    onRule,
    onClose,
  } = props;
  const { user } = useAuth();
  const canAdopt = Boolean(
    record && supportsRepro(record) && canParticipate(record, user?.username || "", user?.role),
  );
  const [actionMode, setActionMode] = useState<"feedback" | "resolution" | null>(null);
  const [responsibilityExpanded, setResponsibilityExpanded] = useState(initialResponsibility);
  const [reproExpanded, setReproExpanded] = useState(initialRepro);
  const [feedbackForm, setFeedbackForm] = useState<FailureResponsibilityFeedbackPayload>({
    feedback_type: "owner_wrong",
    reason: "",
    suggested_owner_account: "",
    suggested_owner_role: "Code Owner",
    evidence: "",
  });
  const [resolutionForm, setResolutionForm] = useState<FailureResponsibilityResolutionPayload>({
    action: "confirm",
    final_owner_account: "",
    final_owner_role: "DevOps",
    final_reason_summary: "",
    final_action_suggestion: "",
    note: "",
  });
  const [submitting, setSubmitting] = useState<"feedback" | "resolution" | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    if (!record) return;
    const suggestion = latestFeedbackSuggestion(record);
    const feedbackRole = suggestion?.role ?? normalizeResponsibilityRole(effectiveOwnerRole(record));
    const feedbackAccount = suggestion?.account ?? responsibilityOwnerAccount(record, feedbackRole);
    const resolutionRole =
      record.responsibility_status === "disputed" && suggestion
        ? suggestion.role
        : normalizeResponsibilityRole(effectiveOwnerRole(record));
    setActionMode(null);
    setResponsibilityExpanded(initialResponsibility);
    setFormError(null);
    setFeedbackForm({
      feedback_type: "owner_wrong",
      reason: "",
      suggested_owner_account: feedbackAccount,
      suggested_owner_role: feedbackRole,
      evidence: "",
    });
    setResolutionForm({
      action: ["disputed", "known_fault_temporary", "known_fault_assigned"].includes(
        record.responsibility_status || "",
      )
        ? "correct"
        : "confirm",
      final_owner_account: responsibilityOwnerAccount(record, resolutionRole),
      final_owner_role: resolutionRole,
      final_reason_summary: record.final_reason_summary || "",
      final_action_suggestion: record.final_action_suggestion || "",
      note: "",
    });
  }, [record, initialResponsibility]);

  function openFeedback() {
    setReproExpanded(false);
    setResponsibilityExpanded(true);
    setFormError(null);
    setActionMode((value) => (value === "feedback" ? null : "feedback"));
  }

  function openResolution() {
    setReproExpanded(false);
    setResolutionForm((value) => ({ ...value, source_repro_task_id: undefined }));
    setResponsibilityExpanded(true);
    setFormError(null);
    setActionMode((value) => (value === "resolution" ? null : "resolution"));
  }

  function toggleResponsibilityChain() {
    setResponsibilityExpanded((value) => {
      const nextValue = !value;
      if (!nextValue) {
        setActionMode(null);
        setFormError(null);
      }
      return nextValue;
    });
  }

  function useReproReport(task: ReproTask) {
    const diagnosis = task.report?.diagnosis;
    if (!record || !diagnosis) return;
    setResolutionForm({
      action: diagnosis.suggested_role === "Unresolved" ? "unresolved" : "correct",
      final_owner_role: diagnosis.suggested_role,
      final_owner_account: diagnosis.suggested_role === "DevOps" ? DEVOPS_OWNER_ACCOUNT : record.code_owner || "",
      final_reason_summary: diagnosis.summary,
      final_action_suggestion: diagnosis.action_suggestion,
      note: `参考失败分析 ${task.id}: ${diagnosis.responsibility_reason}`,
      source_repro_task_id: task.id,
    });
    setReproExpanded(false);
    setResponsibilityExpanded(true);
    setActionMode("resolution");
    setFormError(null);
  }

  async function submitFeedback(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!record) return;
    if (!String(feedbackForm.reason || "").trim()) {
      setFormError("请填写反馈原因");
      return;
    }
    if (!String(feedbackForm.suggested_owner_account || "").trim()) {
      setFormError("请选择建议责任归属");
      return;
    }
    setSubmitting("feedback");
    setFormError(null);
    try {
      await onFeedback(record.id, feedbackForm);
      setActionMode(null);
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setSubmitting(null);
    }
  }

  async function submitResolution(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!record) return;
    if (resolutionForm.action === "correct") {
      if (!String(resolutionForm.final_owner_account || "").trim()) {
        setFormError("请选择最终责任归属");
        return;
      }
      if (!String(resolutionForm.final_owner_role || "").trim()) {
        setFormError("请选择最终责任角色");
        return;
      }
    }
    setSubmitting("resolution");
    setFormError(null);
    try {
      await onResolve(record.id, resolutionForm);
      setActionMode(null);
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setSubmitting(null);
    }
  }

  return (
    <div
      className="dialog-backdrop cicd-agent-detail-backdrop"
      role="dialog"
      aria-modal={!modalHidden}
      aria-hidden={modalHidden ? true : undefined}
      ref={(element) => {
        element?.toggleAttribute("inert", modalHidden);
      }}
      aria-labelledby="failure-detail-title"
      onClick={onClose}
    >
      {!record ? (
        <section className="panel p-2r cicd-agent-detail-dialog" onClick={(event) => event.stopPropagation()}>
          <div className="section-head-row">
            <h3 id="failure-detail-title">记录详情</h3>
            <button className="btn sm cicd-agent-detail-close" type="button" onClick={onClose}>
              <span aria-hidden="true">×</span>
              关闭
            </button>
          </div>
          {error ? (
            <Notice tone="error">加载失败：{errorMessage(error)}</Notice>
          ) : loading ? (
            <p className="muted">正在加载...</p>
          ) : (
            <EmptyState compact title="没有找到记录详情" />
          )}
        </section>
      ) : (
        <section className="panel p-2r cicd-agent-detail-dialog" onClick={(event) => event.stopPropagation()}>
          <div className="section-head-row">
            <h3 id="failure-detail-title">记录详情</h3>
            <div className="cicd-agent-detail-actions">
              {record.build_url && (
                <a className="btn sm jenkins-link" href={record.build_url} target="_blank" rel="noreferrer">
                  打开 Jenkins
                </a>
              )}
              {!readOnly && (record.record_source !== "release_gate" || canResolve) && (
                <button className="btn sm cicd-agent-feedback-trigger" type="button" onClick={openFeedback}>
                  责任反馈
                </button>
              )}
              {!readOnly && canResolve && (
                <button className="btn sm cicd-agent-resolution-trigger" type="button" onClick={openResolution}>
                  处理责任
                </button>
              )}
              {!readOnly && supportsRepro(record) && (
                <button
                  type="button"
                  className="btn sm cicd-agent-detail-trigger"
                  aria-expanded={reproExpanded}
                  onClick={() => {
                    setReproExpanded((value) => !value);
                    setResponsibilityExpanded(false);
                    setActionMode(null);
                  }}
                >
                  失败分析
                </button>
              )}
              <button
                className="btn ghost sm cicd-agent-chain-trigger"
                type="button"
                aria-expanded={responsibilityExpanded}
                onClick={toggleResponsibilityChain}
              >
                责任链
              </button>
              {!readOnly && onTrash && (
                <button
                  className="btn sm cicd-agent-detail-trash"
                  type="button"
                  title="移入回收站，需再次确认"
                  disabled={loading || submitting !== null}
                  onClick={() => onTrash(record)}
                >
                  <Trash2 size={18} strokeWidth={2.2} aria-hidden="true" />
                  移入回收站
                </button>
              )}
              {!readOnly && onRule && record.record_source !== "release_gate" && (
                user?.role === "RM" || !jiraReportRestriction(record, user?.username || "")
              ) && (
                <button className="btn sm" onClick={() => onRule(record)}>
                  <FileSearch size={16} />
                  {user?.role === "RM" ? "据此创建故障规则" : "上报 JIRA 故障"}
                </button>
              )}
              <button className="btn sm cicd-agent-detail-close" type="button" onClick={onClose}>
                <span aria-hidden="true">×</span>
                关闭
              </button>
            </div>
          </div>

          <div className="cicd-agent-responsibility-strip">
            <span>责任</span>
            <b>{ownerLabel(record, displayNames)}</b>
            <small>{fmt(effectiveOwnerRole(record))}</small>
            <small className={`pill ${responsibilityStatusClass(record.responsibility_status)}`}>
              {record.record_source === "release_gate" && record.responsibility_status === "ai_suggested"
                ? "发布准入规则分配"
                : record.record_source === "test_case_result" && record.responsibility_status === "ai_suggested"
                  ? "测试结果规则分配"
                  : responsibilityStatusLabel(record.responsibility_status)}
            </small>
          </div>

          {!readOnly && supportsRepro(record) && reproExpanded && (
            <FailureReproPanel
              key={record.id}
              recordId={record.id}
              canResolve={canAdopt}
              canRequest={canAdopt}
              onUseReport={useReproReport}
            />
          )}

          {record.known_fault && (
            <div className="known-fault-record">
              {record.known_fault.state === "conflict" ? (
                <>
                  已知故障规则冲突：
                  {record.known_fault.rules?.map((r) => `#${r.id} ${r.name}`).join("、")}
                  ；未自动改派。
                </>
              ) : (
                <>
                  <strong>{record.known_fault.name}</strong> <JiraPill id={record.known_fault.config?.jira_id} /> · #
                  {record.known_fault.rule_id} v{record.known_fault.revision}
                  <span>
                    {" "}·{" "}
                    {record.known_fault.state === "partial"
                      ? `部分命中 ${record.known_fault.evidence?.matched_count}/${record.known_fault.evidence?.total_abnormal} 个异常；整条记录责任保持原状`
                      : record.known_fault.state === "scope_changed"
                        ? "后续批次超出匹配范围，已撤回自动挂靠"
                        : ["known_fault_temporary", "known_fault_assigned"].includes(record.responsibility_status || "")
                          ? "当前生效"
                          : "后续已有人工处理"}
                  </span>
                  {record.known_fault.config?.summary && <div>故障说明：{record.known_fault.config.summary}</div>}
                  {record.known_fault.config?.root_team && <div>关联团队：{record.known_fault.config.root_team}</div>}
                  <details>
                    <summary>命中证据</summary>
                    <pre>{record.known_fault.evidence?.quotes.join("\n")}</pre>
                    {!!record.known_fault.evidence?.unmatched_quotes?.length && (
                      <>
                        <b>未覆盖的异常</b>
                        <pre>{record.known_fault.evidence.unmatched_quotes.join("\n")}</pre>
                      </>
                    )}
                  </details>
                </>
              )}
            </div>
          )}

          {responsibilityExpanded && (
            <FailureResponsibilitySection
              record={record}
              displayNames={displayNames}
              readOnly={readOnly}
              canResolve={canResolve}
              canAdopt={canAdopt}
              actionMode={actionMode}
              feedbackForm={feedbackForm}
              resolutionForm={resolutionForm}
              submitting={submitting}
              formError={formError}
              setFeedbackForm={setFeedbackForm}
              setResolutionForm={setResolutionForm}
              onSubmitFeedback={(event) => void submitFeedback(event)}
              onSubmitResolution={(event) => void submitResolution(event)}
              onCancelForm={() => {
                setActionMode(null);
                setFormError(null);
              }}
            />
          )}

          {!readOnly && ((record.build_type === "master" && record.created_at) ||
            (record.build_type === "release" && record.maca_version)) && (
            <a className="btn sm" target="_blank" rel="noreferrer" href={"/coverage?" + new URLSearchParams({
              mode: record.build_type,
              scope: "all",
              q: record.official_name || record.git_url || "",
              ...(record.build_type === "release"
                ? { version: record.maca_version || "" }
                : { day: record.created_at?.slice(0, 10) || "" }),
            })}>
              查看 CICD覆盖率
            </a>
          )}
          <div className="cicd-agent-detail-grid">
            {readOnly && (
              <>
                <Detail label="记录状态" value="回收站（只读）" />
                <Detail label="删除人" value={userDisplayLabel(record.record_state_updated_by, displayNames)} />
                <Detail label="删除时间" value={formatDateTime(record.record_state_updated_at)} />
                <Detail label="删除原因" value={record.record_state_reason} wide />
              </>
            )}
            <Detail label="Job" value={`${record.job_name} #${record.build_number}`} />
            <Detail
              label="Stage"
              value={
                record.record_source === "release_gate"
                  ? "Release 构建准入"
                  : record.record_source === "test_case_result"
                    ? "测试 case（按构建汇总）"
                    : record.normalized_stage || record.failed_stage
              }
            />
            <Detail label="Code Owner" value={userDisplayLabel(record.code_owner, displayNames)} />
            <Detail label="责任人" value={ownerLabel(record, displayNames)} />
            <Detail label="责任角色" value={effectiveOwnerRole(record)} />
            <Detail label="官方名称" value={record.official_name} />
            <Detail label="版本" value={record.app_version} />
            <Detail label="仓库" value={record.git_url} />
            <Detail label="分支" value={record.git_branch} />
            <Detail label="Project/Chip" value={`${fmt(record.maca_project)} / ${fmt(record.chip)}`} />
            <Detail label="MACA_VERSION（镜像版本）" value={record.maca_version} />
            {record.record_source !== "test_case_result" && <Detail label="Rule" value={record.matched_rule_id} />}
            <Detail label="原因摘要" value={effectiveReason(record)} wide />
            {record.record_source !== "test_case_result" && (
              <Detail label="关键错误" value={record.key_error_snippet} wide preserve />
            )}
            <Detail label="建议" value={effectiveAction(record)} wide />
          </div>

          {record.test_summary && (
            <section className="cicd-case-results" aria-label="测试 case 结果">
              <h4>测试 case 结果</h4>
              {record.test_summary.groups.map((group) => (
                <details key={`${record.id}-${group.ecc_state}-${group.chip}-${group.arch}-${group.platform}-${group.image_alias}`}>
                  <summary>
                    <b>ECC {group.ecc_state} · {group.chip} · {group.platform} · {group.image_alias}</b>
                    <span>
                      通过 {group.counts.Passed}/{group.total} · 失败 {group.counts.Failed} · 超时{" "}
                      {group.counts.Timeout} · 中止 {group.counts.Aborted} · 取消 {group.counts.CANCEL}
                      {group.counts.Exception ? ` · 执行异常 ${group.counts.Exception}` : ""}
                    </span>
                  </summary>
                  <table className="cicd-case-table">
                    <thead>
                      <tr>
                        <th>Case</th>
                        <th>结果</th>
                        <th>耗时</th>
                        <th>测试镜像</th>
                        {!readOnly && <th>操作</th>}
                      </tr>
                    </thead>
                    <tbody>
                      {group.cases.map((testCase) => (
                        <TestCaseResultRow key={`${testCase.name}-${testCase.image}`}
                          recordId={record.id} group={group} testCase={testCase} readOnly={readOnly} />
                      ))}
                    </tbody>
                  </table>
                </details>
              ))}
              {record.test_summary.pending_groups
                ? record.test_summary.pending_groups.map((group) => (
                    <p
                      className="muted"
                      key={`${group.ecc_state}-${group.chip}-${group.arch}-${group.platform}-${group.image_alias}`}
                    >
                      ECC {group.ecc_state} · {group.chip} · {group.platform} · {group.image_alias}：尚未收到测试结果
                    </p>
                  ))
                : record.test_summary.expected_ecc_states
                    .filter((mode) => !record.test_summary?.reported_ecc_states.includes(mode))
                    .map((mode) => (
                      <p className="muted" key={mode}>ECC {mode}：尚未收到测试结果</p>
                    ))}
            </section>
          )}
        </section>
      )}
    </div>
  );
}
