import "./jiraAgent.css";
import { useCallback, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useAuth } from "../../api/AuthContext";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { isRM } from "../../lib/roles";
import { ConversationTimeline } from "./ConversationTimeline";
import { HandoverModal } from "./HandoverModal";
import { IssueSelectorPane, type IssueListView } from "./IssueSelectorPane";
import { LearningPanel } from "./LearningPanel";
import { MachinesDialog } from "./MachinesDialog";
import { TestingWorkspace } from "./TestingWorkspace";
import { backendLabel, CLOSE_REASON_LABELS, STATE_LABELS } from "./jiraAgentApi";
import {
  DRAFT,
  RECOVERING_TEXT,
  STATE_TONE,
  errorMessage,
  machineSummary,
  stateText,
} from "./jiraAgentFormatters";
import { useConversationRedirect, useIssueConversation } from "./useJiraAgentConversation";

export { ConversationTimeline as ConversationBody };

export function JiraAgentPage() {
  const { user } = useAuth();
  return <JiraAgentWorkspace key={`${user?.username ?? ""}:${user?.role ?? ""}`} />;
}

function JiraAgentWorkspace() {
  const [searchParams, setSearchParams] = useSearchParams();
  const issueKey = searchParams.get("issue") ?? "";
  const conversationParam = searchParams.get("conversation") ?? "";
  const [showMachines, setShowMachines] = useState(false);
  const view: IssueListView =
    searchParams.get("view") === "learning"
      ? "learning"
      : searchParams.get("view") === "handled"
        ? "handled"
        : "search";

  function setView(value: IssueListView) {
    setSearchParams((params) => {
      const next = new URLSearchParams(params);
      next.set("view", value);
      next.delete("learning_job");
      next.delete("learning_tab");
      return next;
    });
  }

  const [learningKeys, setLearningKeys] = useState<string[]>([]);
  const { user } = useAuth();

  const navigate = useCallback(
    (issue: string, conversation = "", replace = false) => {
      const next: Record<string, string> = {};
      if (view !== "search") next.view = view;
      if (issue) next.issue = issue;
      if (conversation) next.conversation = conversation;
      setSearchParams(next, { replace });
    },
    [setSearchParams, view],
  );

  if (searchParams.get("view") === "testing" && isRM(user)) return <TestingWorkspace />;

  let main = (
    <div className="panel">
      <EmptyState
        title="从左侧选择 JIRA 工单"
        description="选择工单后可查看历史对话或交给数字员工处理。"
      />
    </div>
  );
  if (issueKey) {
    main = (
      <IssueView
        key={issueKey}
        issueKey={issueKey}
        conversationParam={conversationParam}
        onNavigate={navigate}
      />
    );
  } else if (conversationParam) {
    main = <ConversationRedirect id={conversationParam} onNavigate={navigate} />;
  }

  return (
    <section className="view active jira-agent" data-testid="jira-agent-page">
      <PageHeader
        title="JIRA agent"
        subtitle={
          view === "learning" && isRM(user)
            ? "从工单整理可复用经验，审核后更新 skill。"
            : "将工单交给数字员工分析并在 JIRA 评论结论，由 assignee 决定下一步。"
        }
        actions={
          <>
            {isRM(user) && (
              <button type="button" className="btn sm" onClick={() => setSearchParams({ view: "testing" })}>
                测试用例
              </button>
            )}
            <button type="button" className="btn sm" onClick={() => setShowMachines(true)}>
              系统机器
            </button>
          </>
        }
      />
      {showMachines && <MachinesDialog auth={user} onClose={() => setShowMachines(false)} />}
      <div
        className={`jira-agent-layout${view === "learning" && isRM(user) ? " jira-learning-workspace" : ""}`}
      >
        <aside className="jira-agent-sidebar">
          <IssueSelectorPane
            selectedKey={issueKey}
            view={view}
            learningKeys={learningKeys}
            onViewChange={setView}
            onLearningSelectionChange={setLearningKeys}
            onSelect={(key, conversation) => navigate(key, conversation)}
          />
        </aside>
        <div className="jira-agent-main">
          {view === "learning" && isRM(user) ? (
            <LearningPanel key={user?.username} focusedIssueKey={issueKey} />
          ) : (
            main
          )}
        </div>
      </div>
    </section>
  );
}

function ConversationRedirect({
  id,
  onNavigate,
}: {
  id: string;
  onNavigate: (issue: string, conversation?: string, replace?: boolean) => void;
}) {
  const detailQuery = useConversationRedirect(id, onNavigate);
  if (detailQuery.isError) {
    return (
      <div className="panel panel-body">
        <Notice tone="error" className="mb-0">加载对话失败：{errorMessage(detailQuery.error)}</Notice>
      </div>
    );
  }
  return (
    <div className="panel">
      <EmptyState compact title="加载中..." />
    </div>
  );
}

function IssueView({
  issueKey,
  conversationParam,
  onNavigate,
}: {
  issueKey: string;
  conversationParam: string;
  onNavigate: (issue: string, conversation?: string, replace?: boolean) => void;
}) {
  const [, setParams] = useSearchParams();
  const {
    user,
    previewQuery,
    preview,
    conversations,
    open,
    selectedId,
    conversation,
    deleting,
    refresh,
    cancel,
    removeHistory,
  } = useIssueConversation(issueKey, conversationParam, onNavigate);

  if (previewQuery.isError) {
    return (
      <div className="panel panel-body">
        <Notice tone="error" className="mb-0">加载 JIRA 工单失败：{errorMessage(previewQuery.error)}</Notice>
      </div>
    );
  }
  if (!preview) {
    return (
      <div className="panel">
        <EmptyState compact title="加载中..." />
      </div>
    );
  }

  const issue = preview.issue;
  const draft = !selectedId;
  const recovering = conversation?.phase === "recovering";

  return (
    <div className="jira-agent-conversation">
      <div className="panel">
        <div className="panel-body jira-agent-header">
          <div className="jira-agent-header-top">
            <div className="jira-agent-title-row">
              <a href={issue.url} target="_blank" rel="noreferrer">
                <strong>{issue.key}</strong>
              </a>
              <span>{issue.summary}</span>
              {conversations.length > 0 && (
                <select
                  aria-label="对话"
                  className="jira-agent-conversation-select"
                  value={selectedId || DRAFT}
                  onChange={(event) => onNavigate(issueKey, event.target.value)}
                >
                  {draft && <option value={DRAFT}>新对话（未交给 agent）</option>}
                  {conversations.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.owner} · {item.created_at.slice(5, 16)} ·{" "}
                      {item.read_only ? "只读" : STATE_LABELS[item.state]}
                    </option>
                  ))}
                </select>
              )}
            </div>
            {conversation ? (
              <span className={`pill ${STATE_TONE[conversation.state]}`}>{stateText(conversation)}</span>
            ) : (
              draft && <span className="pill">未交给 agent</span>
            )}
          </div>
          <div className="jira-agent-meta muted">
            <span>
              {issue.issue_type} · {issue.status} · {issue.priority}
            </span>
            <span>assignee：{issue.assignee?.display_name ?? "无"}</span>
            <span>组件：{issue.components.join(", ") || "无"}</span>
            <span>
              附件 {issue.attachment_count} · 评论 {issue.comment_count}
            </span>
          </div>
          {conversation && (
            <div className="jira-agent-meta muted">
              <span>owner：{conversation.owner}</span>
              <span>交单人：{conversation.created_by}</span>
              <span>数字员工：{conversation.agent_group}</span>
              <span>执行后端：{backendLabel(conversation.executor_backend || "codex")}</span>
              {conversation.model_provider && <span>服务商：{conversation.model_provider}</span>}
              <span>
                机器：
                {(() => {
                  const summary = machineSummary(conversation);
                  if (!summary.machine) return summary.fallback;
                  return (
                    <>
                      <code>{summary.machine}</code>
                      <span className="muted">（{summary.sourceLabel}）</span>
                    </>
                  );
                })()}
              </span>
              {conversation.latest_turn?.model && (
                <span>
                  模型：{conversation.latest_turn.model} · {conversation.latest_turn.effort}
                </span>
              )}
              <span>Thread：{conversation.thread_id || "未创建"}</span>
              <span>
                B 工作目录：<code>{conversation.workspace}</code>
              </span>
            </div>
          )}
          {(preview.risk_locked || conversation?.risk_locked) && (
            <Notice tone="warn" className="mb-0">
              该 JIRA 已触发 cybersecurity risk warning，owner 操作已锁定，仅 RM 可以处理。
            </Notice>
          )}
          {!preview.can_handover && !preview.risk_locked && !conversation?.risk_locked && (
            <Notice tone="warn" className="mb-0">
              只有当前 JIRA assignee 或 RM 可以把工单交给 agent 或与 agent 对话。
            </Notice>
          )}
          {conversation?.read_only && !conversation.risk_locked && (
            <Notice tone="warn" className="mb-0">
              {CLOSE_REASON_LABELS[conversation.close_reason] ?? "本对话已结束"}（只读）。
            </Notice>
          )}
          {draft && open && preview.can_handover && (!conversation?.risk_locked || isRM(user)) && (
            <Notice tone="warn" className="mb-0">
              {open.owner_is_assignee
                ? `交给 agent 后，当前对话（${open.owner}）将结束并变为只读，新对话使用新的 agent 会话和工作目录。`
                : `现有对话属于 ${open.owner}（assignee 已变更），交给 agent 后旧对话结束并新建对话。`}
            </Notice>
          )}
          {recovering && <Notice tone="warn" className="mb-0">{RECOVERING_TEXT}</Notice>}
          {conversation && (
            <div className="actions">
              {conversation.can_write &&
                (conversation.state === "queued" || conversation.state === "running") && (
                  <button
                    type="button"
                    className="btn sm danger"
                    disabled={recovering}
                    onClick={() => void cancel()}
                  >
                    取消本轮
                  </button>
                )}
              {preview.can_handover && (!conversation?.risk_locked || isRM(user)) && (
                <button
                  type="button"
                  className="btn sm"
                  disabled={recovering || conversation.state === "delivering"}
                  onClick={() => onNavigate(issueKey, DRAFT)}
                >
                  新建对话
                </button>
              )}
              {isRM(user) && (
                <button
                  type="button"
                  className="btn sm danger"
                  disabled={
                    deleting ||
                    recovering ||
                    ["queued", "running", "delivering"].includes(conversation.state)
                  }
                  onClick={() => void removeHistory()}
                >
                  {deleting ? "正在删除…" : "删除对话"}
                </button>
              )}
              {isRM(user) && (
                <button
                  className="btn sm"
                  disabled={["queued", "running", "delivering"].includes(conversation.state)}
                  onClick={() => setParams({ view: "testing", import: conversation.id })}
                >
                  保存为测试用例
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      {selectedId ? (
        <ConversationTimeline id={selectedId} onChanged={refresh} />
      ) : (
        <HandoverModal
          preview={preview}
          onCreated={(id) => {
            refresh();
            onNavigate(issueKey, id);
          }}
        />
      )}
    </div>
  );
}
