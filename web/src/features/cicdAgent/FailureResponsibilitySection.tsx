import type { Dispatch, FormEvent, SetStateAction } from "react";
import type {
  FailureRecordDetail,
  FailureResponsibilityFeedbackPayload,
  FailureResponsibilityResolutionPayload,
} from "./cicdAgentApi";
import {
  FEEDBACK_TYPE_OPTIONS,
  RESPONSIBILITY_OWNER_ROLES,
  feedbackSuggestionLabel,
  fmt,
  formatDateTime,
  latestFeedbackSuggestion,
  normalizeResponsibilityRole,
  responsibilityChoiceLabel,
  responsibilityOwnerAccount,
  responsibilityStatusClass,
  responsibilityStatusLabel,
  rolePayload,
  userDisplayLabel,
  type ResponsibilityOwnerRole,
} from "./failureFormatters";

export function Detail({
  label,
  value,
  wide = false,
  preserve = false,
}: {
  label: string;
  value?: string | null;
  wide?: boolean;
  preserve?: boolean;
}) {
  return (
    <div className={wide ? "detail-item wide" : "detail-item"}>
      <span>{label}</span>
      <p className={preserve ? "preserve" : ""}>{fmt(value)}</p>
    </div>
  );
}

function FormActions({
  submitting,
  submitLabel,
  onCancel,
  error,
}: {
  submitting: boolean;
  submitLabel: string;
  onCancel: () => void;
  error: string | null;
}) {
  return (
    <div className="cicd-agent-form-actions">
      {error && <span className="action-err" role="alert">{error}</span>}
      <button className="btn primary sm" type="submit" disabled={submitting}>
        {submitting ? "保存中..." : submitLabel}
      </button>
      <button className="btn ghost sm" type="button" disabled={submitting} onClick={onCancel}>
        取消
      </button>
    </div>
  );
}

interface FailureResponsibilitySectionProps {
  record: FailureRecordDetail;
  displayNames: Record<string, string>;
  readOnly: boolean;
  canResolve: boolean;
  canAdopt: boolean;
  actionMode: "feedback" | "resolution" | null;
  feedbackForm: FailureResponsibilityFeedbackPayload;
  resolutionForm: FailureResponsibilityResolutionPayload;
  submitting: "feedback" | "resolution" | null;
  formError: string | null;
  setFeedbackForm: Dispatch<SetStateAction<FailureResponsibilityFeedbackPayload>>;
  setResolutionForm: Dispatch<SetStateAction<FailureResponsibilityResolutionPayload>>;
  onSubmitFeedback: (event: FormEvent<HTMLFormElement>) => void;
  onSubmitResolution: (event: FormEvent<HTMLFormElement>) => void;
  onCancelForm: () => void;
}

export function FailureResponsibilitySection({
  record,
  displayNames,
  readOnly,
  canResolve,
  canAdopt,
  actionMode,
  feedbackForm,
  resolutionForm,
  submitting,
  formError,
  setFeedbackForm,
  setResolutionForm,
  onSubmitFeedback,
  onSubmitResolution,
  onCancelForm,
}: FailureResponsibilitySectionProps) {
  const latestSuggestion = latestFeedbackSuggestion(record);

  return (
    <section className="cicd-agent-responsibility-panel">
      <div className="cicd-agent-responsibility-head">
        <div>
          <h4>责任链</h4>
          <span className="muted small">
            当前状态：
            <b className={`pill ${responsibilityStatusClass(record.responsibility_status)}`}>
              {record.record_source === "release_gate" && record.responsibility_status === "ai_suggested"
                ? "发布准入规则分配"
                : record.record_source === "test_case_result" && record.responsibility_status === "ai_suggested"
                  ? "测试结果规则分配"
                  : responsibilityStatusLabel(record.responsibility_status)}
            </b>
          </span>
        </div>
      </div>
      <div className="cicd-agent-responsibility-grid">
        <Detail
          label={["test_case_result", "release_gate"].includes(record.record_source || "") ? "规则分配责任人" : "AI建议责任人"}
          value={userDisplayLabel(record.owner_account, displayNames)}
        />
        <Detail
          label={["test_case_result", "release_gate"].includes(record.record_source || "") ? "规则分配角色" : "AI建议角色"}
          value={record.owner_role}
        />
        <Detail
          label="反馈建议责任人"
          value={latestSuggestion ? userDisplayLabel(latestSuggestion.account, displayNames) : null}
        />
        <Detail label="反馈建议角色" value={latestSuggestion?.role} />
        <Detail label="最终责任人" value={userDisplayLabel(record.final_owner_account, displayNames)} />
        <Detail label="最终责任角色" value={record.final_owner_role} />
        <Detail label="最近处理人" value={userDisplayLabel(record.responsibility_updated_by, displayNames)} />
        <Detail label="最近处理时间" value={formatDateTime(record.responsibility_updated_at)} />
        <Detail label="责任备注" value={record.responsibility_note} wide />
        <Detail
          label={["test_case_result", "release_gate"].includes(record.record_source || "") ? "分配依据" : "AI定责依据"}
          value={record.route_reason || record.owner_reason}
          wide
        />
      </div>

      {!readOnly && actionMode === "feedback" && (
        <form className="cicd-agent-responsibility-form" onSubmit={onSubmitFeedback}>
          <div className="cicd-agent-form-grid">
            <label>
              反馈类型
              <select
                value={feedbackForm.feedback_type}
                onChange={(event) =>
                  setFeedbackForm((current) => ({ ...current, feedback_type: event.target.value }))
                }
              >
                {FEEDBACK_TYPE_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            </label>
            <label>
              建议责任归属
              <select
                value={normalizeResponsibilityRole(feedbackForm.suggested_owner_role)}
                onChange={(event) =>
                  setFeedbackForm((current) => ({
                    ...current,
                    suggested_owner_role: event.target.value as ResponsibilityOwnerRole,
                    suggested_owner_account: responsibilityOwnerAccount(
                      record,
                      event.target.value as ResponsibilityOwnerRole,
                    ),
                  }))
                }
              >
                {RESPONSIBILITY_OWNER_ROLES.map((role) => (
                  <option key={role} value={role}>
                    {responsibilityChoiceLabel(record, role, displayNames)}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label>
            反馈原因
            <textarea
              value={feedbackForm.reason}
              onChange={(event) =>
                setFeedbackForm((current) => ({ ...current, reason: event.target.value }))
              }
              rows={3}
              placeholder="说明为什么当前责任认定不准确"
            />
          </label>
          <label>
            证据/补充日志
            <textarea
              value={feedbackForm.evidence ?? ""}
              onChange={(event) =>
                setFeedbackForm((current) => ({ ...current, evidence: event.target.value }))
              }
              rows={3}
              placeholder="可选，贴关键日志、链接或沟通结论"
            />
          </label>
          <FormActions
            error={formError}
            submitting={submitting === "feedback"}
            submitLabel="提交反馈"
            onCancel={onCancelForm}
          />
        </form>
      )}

      {!readOnly && actionMode === "resolution" && (canResolve || (canAdopt && resolutionForm.source_repro_task_id)) && (
        <form className="cicd-agent-responsibility-form" onSubmit={onSubmitResolution}>
          <div className="cicd-agent-form-grid">
            <label>
              处理方式
              <select
                value={resolutionForm.action}
                disabled={!canResolve}
                onChange={(event) =>
                  setResolutionForm((current) => ({
                    ...current,
                    action: event.target.value as FailureResponsibilityResolutionPayload["action"],
                    ...(event.target.value === "correct"
                      ? rolePayload(record, normalizeResponsibilityRole(current.final_owner_role))
                      : {}),
                  }))
                }
              >
                <option value="confirm">确认 AI 判断正确</option>
                <option value="correct">{!canResolve ? "采纳分析报告中的责任结论" : "修正最终责任人"}</option>
                <option value="unresolved">暂无法判定</option>
              </select>
            </label>
            <label>
              最终责任归属
              <select
                value={normalizeResponsibilityRole(resolutionForm.final_owner_role)}
                disabled={!canResolve || resolutionForm.action !== "correct"}
                onChange={(event) =>
                  setResolutionForm((current) => ({
                    ...current,
                    ...rolePayload(record, event.target.value as ResponsibilityOwnerRole),
                  }))
                }
              >
                {RESPONSIBILITY_OWNER_ROLES.map((role) => (
                  <option key={role} value={role}>
                    {responsibilityChoiceLabel(record, role, displayNames)}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label>
            最终原因摘要
            <textarea
              value={resolutionForm.final_reason_summary ?? ""}
              readOnly={!canResolve}
              onChange={(event) =>
                setResolutionForm((current) => ({ ...current, final_reason_summary: event.target.value }))
              }
              rows={3}
              placeholder="可选；填写后周报和查询会优先使用这里"
            />
          </label>
          <label>
            最终处理建议
            <textarea
              value={resolutionForm.final_action_suggestion ?? ""}
              readOnly={!canResolve}
              onChange={(event) =>
                setResolutionForm((current) => ({
                  ...current,
                  final_action_suggestion: event.target.value,
                }))
              }
              rows={3}
              placeholder="可选；填写后周报和查询会优先使用这里"
            />
          </label>
          <label>
            处理备注
            <textarea
              value={resolutionForm.note ?? ""}
              onChange={(event) =>
                setResolutionForm((current) => ({ ...current, note: event.target.value }))
              }
              rows={3}
              placeholder="记录确认依据或改派原因"
            />
          </label>
          <FormActions
            error={formError}
            submitting={submitting === "resolution"}
            submitLabel="保存处理"
            onCancel={onCancelForm}
          />
        </form>
      )}

      {(record.responsibility_events ?? []).length > 0 && (
        <div className="cicd-agent-responsibility-events">
          <h5>处理历史</h5>
          {(record.responsibility_events ?? []).slice(0, 6).map((event) => (
            <div key={event.id} className="cicd-agent-responsibility-event">
              <b>{responsibilityStatusLabel(event.to_status)}</b>
              <span>
                {userDisplayLabel(event.actor, displayNames)} · {fmt(event.actor_role)} ·{" "}
                {formatDateTime(event.created_at)}
              </span>
              <p>
                {event.reason || event.evidence || event.feedback_type || "无备注"}
                {feedbackSuggestionLabel(record, event, displayNames)
                  ? `；建议：${feedbackSuggestionLabel(record, event, displayNames)}`
                  : ""}
              </p>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
