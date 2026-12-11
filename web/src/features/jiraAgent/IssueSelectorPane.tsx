import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { isRM } from "../../lib/roles";
import {
  ACTION_REQUIRED_LABELS,
  CONCLUSION_LABELS,
  STATE_LABELS,
  listHandledIssues,
  resultState,
  searchIssues,
  type IssueSearchItem,
} from "./jiraAgentApi";
import { SEARCH_MODE_LABELS, STATE_TONE, errorMessage } from "./jiraAgentFormatters";
import { LearningIssueList } from "./LearningIssueList";

export type SelectIssue = (key: string, conversation?: string) => void;
export type IssueListView = "search" | "handled" | "learning";

export function IssueSelectorPane({
  selectedKey,
  view,
  learningKeys,
  onViewChange,
  onLearningSelectionChange,
  onSelect,
}: {
  selectedKey: string;
  view: IssueListView;
  learningKeys: string[];
  onViewChange: (view: IssueListView) => void;
  onLearningSelectionChange: (keys: string[]) => void;
  onSelect: SelectIssue;
}) {
  const { user } = useAuth();
  const rm = isRM(user);
  const handled = view === "handled";
  const learning = rm && view === "learning";

  return (
    <div className="panel">
      <div className="panel-head">
        <strong>JIRA 工单</strong>
        <div className="jira-agent-view-switch" role="group" aria-label="工单列表">
          <button
            type="button"
            className={`btn sm${view === "search" ? " active" : ""}`}
            aria-pressed={view === "search"}
            onClick={() => onViewChange("search")}
          >
            查找
          </button>
          <button
            type="button"
            className={`btn sm${handled ? " active" : ""}`}
            aria-pressed={handled}
            onClick={() => onViewChange("handled")}
          >
            agent 处理过
          </button>
          {rm && (
            <button
              type="button"
              className={`btn sm${learning ? " active" : ""}`}
              aria-pressed={learning}
              onClick={() => onViewChange("learning")}
            >
              知识学习
            </button>
          )}
        </div>
      </div>
      {learning ? (
        <LearningIssueList
          selectedKey={selectedKey}
          selectedKeys={learningKeys}
          onSelection={onLearningSelectionChange}
          onSelect={(key) => onSelect(key)}
        />
      ) : handled ? (
        <HandledIssueList selectedKey={selectedKey} onSelect={onSelect} />
      ) : (
        <IssueSearch selectedKey={selectedKey} onSelect={onSelect} />
      )}
    </div>
  );
}

function IssueSearch({ selectedKey, onSelect }: { selectedKey: string; onSelect: SelectIssue }) {
  const { user } = useAuth();
  const [input, setInput] = useState("");
  const [query, setQuery] = useState("");
  const searchQuery = useQuery({
    queryKey: queryKeys.jiraAgent.issueSearch(user, query),
    queryFn: () => searchIssues(query),
  });

  function search() {
    const next = input.trim();
    if (next === query) void searchQuery.refetch();
    else setQuery(next);
  }

  const result = searchQuery.data;
  return (
    <div className="panel-body jira-agent-search">
      <div className="row">
        <input
          aria-label="JIRA 编号或 JQL"
          placeholder="一个 JIRA 编号或 JQL，留空为默认列表"
          value={input}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") search();
          }}
        />
        <button type="button" className="btn sm" disabled={searchQuery.isFetching} onClick={search}>
          查询
        </button>
      </div>
      {searchQuery.isError && <Notice tone="error" className="mb-0">{errorMessage(searchQuery.error)}</Notice>}
      {result && (
        <div className="jira-agent-query-hint muted">
          <span>
            {SEARCH_MODE_LABELS[result.mode]} · 共 {result.total} 个
            {result.issues.length < result.total ? `，仅显示前 ${result.issues.length} 个` : ""}
          </span>
          {result.jql && <code>{result.jql}</code>}
          {result.missing.length > 0 && (
            <Notice tone="warn" className="mb-0">未找到或无权访问：{result.missing.join("、")}</Notice>
          )}
        </div>
      )}
      <IssueResults
        issues={result?.issues}
        empty={!searchQuery.isFetching}
        selectedKey={selectedKey}
        onSelect={onSelect}
      />
    </div>
  );
}

function HandledIssueList({
  selectedKey,
  onSelect,
}: {
  selectedKey: string;
  onSelect: SelectIssue;
}) {
  const { user } = useAuth();
  const rm = isRM(user);
  const [filter, setFilter] = useState("");
  const handledQuery = useQuery({
    queryKey: queryKeys.jiraAgent.handledIssues(user),
    queryFn: listHandledIssues,
  });
  const result = handledQuery.data;
  const needle = filter.trim().toLowerCase();
  const issues = result?.issues.filter(
    (issue) =>
      !needle ||
      [
        issue.key,
        issue.summary,
        issue.status,
        issue.assignee?.display_name ?? "",
        issue.agent?.latest_conversation.owner ?? "",
      ].some((value) => value.toLowerCase().includes(needle)),
  );
  return (
    <div className="panel-body jira-agent-search">
      <div className="row">
        {rm && (
          <input
            aria-label="过滤 agent 处理过的工单"
            placeholder="按编号、标题、状态或人员过滤"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
        )}
        <button
          type="button"
          className="btn sm"
          disabled={handledQuery.isFetching}
          onClick={() => {
            void handledQuery.refetch();
          }}
        >
          刷新
        </button>
      </div>
      {handledQuery.isError && <Notice tone="error" className="mb-0">{errorMessage(handledQuery.error)}</Notice>}
      {result && (
        <div className="jira-agent-query-hint muted">
          <span>
            {SEARCH_MODE_LABELS.handled} · 共 {result.total} 个
            {needle ? `，匹配 ${issues?.length ?? 0} 个` : ""}
            {!needle && result.issues.length + result.missing.length < result.total
              ? `，显示最近 ${result.issues.length + result.missing.length} 个`
              : ""}
          </span>
          {result.missing.length > 0 && (
            <Notice tone="warn" className="mb-0">JIRA 中未找到或无权访问：{result.missing.join("、")}</Notice>
          )}
        </div>
      )}
      <IssueResults
        issues={issues}
        empty={!handledQuery.isFetching}
        selectedKey={selectedKey}
        onSelect={onSelect}
      />
    </div>
  );
}

function IssueResults({
  issues,
  empty,
  selectedKey,
  onSelect,
}: {
  issues: IssueSearchItem[] | undefined;
  empty: boolean;
  selectedKey: string;
  onSelect: SelectIssue;
}) {
  if (!issues) return null;
  if (issues.length === 0) return empty ? <EmptyState compact title="没有匹配的工单" /> : null;
  return (
    <div className="jira-agent-issue-results" data-testid="jira-agent-issue-results">
      {issues.map((issue) => {
        const open = issue.open_conversation;
        const agent = issue.agent;
        const latest = agent?.latest_conversation;
        let agentPill = null;
        if (latest) {
          const concluded =
            (latest.state === "closed" || latest.state === "waiting_review") && latest.conclusion;
          const result = resultState(latest.conclusion, latest.action_required);
          const action = ACTION_REQUIRED_LABELS[result.action];
          agentPill = (
            <span className={"pill " + STATE_TONE[latest.state]}>
              agent ·{" "}
              {concluded
                ? (CONCLUSION_LABELS[result.conclusion] ?? result.conclusion) +
                  (action ? " · " + action : "")
                : STATE_LABELS[latest.state]}
            </span>
          );
        } else if (open) {
          agentPill = (
            <span className={`pill ${open.id ? STATE_TONE[open.state] : ""}`}>
              agent · {open.id ? STATE_LABELS[open.state] : `${open.owner} 的对话`}
            </span>
          );
        }
        return (
          <button
            type="button"
            key={issue.key}
            className={`jira-agent-list-item${issue.key === selectedKey ? " active" : ""}`}
            onClick={() => onSelect(issue.key, latest?.id)}
          >
            <span className="jira-agent-list-top">
              <strong>{issue.key}</strong>
              <span className="pill">{issue.status}</span>
            </span>
            <span className="jira-agent-list-summary">{issue.summary}</span>
            <span className="jira-agent-list-meta">
              <span className="muted">{issue.assignee?.display_name ?? "无 assignee"}</span>
              <span className="pill-group">{agentPill}</span>
            </span>
            {agent && latest && (
              <span className="jira-agent-list-meta muted">
                {agent.conversation_count} 个对话 · 最近 {latest.owner} · {agent.last_activity.slice(5, 16)}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}
