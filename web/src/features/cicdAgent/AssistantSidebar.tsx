import { useState } from "react";
import { EmptyState } from "../../components/EmptyState";
import type { AssistantConversation } from "./cicdAgentApi";
import { displayAssistantTime } from "./useAssistantConversations";

const SLOT_LABELS: Record<string, string> = {
  intent: "意图",
  app_name: "APP",
  app_version: "版本",
  dockerfile_path: "Dockerfile",
  os: "OS",
  arch: "架构",
  sdk: "SDK",
  sdkversion: "SDK版本",
  supported_chip: "芯片",
  image_aliases: "镜像别名",
  test_cases: "测试用例",
  last_query_summary: "最近查询",
};

function slotValueText(value: unknown): string {
  if (Array.isArray(value)) return value.map((item) => String(item)).join(", ");
  if (value && typeof value === "object") return JSON.stringify(value);
  return String(value ?? "");
}

interface AssistantSidebarProps {
  conversations: AssistantConversation[];
  activeConversationId: string | null;
  loadingConversations: boolean;
  creating: boolean;
  deleting: boolean;
  sending: boolean;
  slotEntries: Array<[string, unknown]>;
  onSelect: (id: string) => void;
  onNew: () => void;
  onDelete: () => void;
}

export function AssistantSidebar({
  conversations,
  activeConversationId,
  loadingConversations,
  creating,
  deleting,
  sending,
  slotEntries,
  onSelect,
  onNew,
  onDelete,
}: AssistantSidebarProps) {
  const [slotsCollapsed, setSlotsCollapsed] = useState(true);

  return (
    <aside className="panel cicd-agent-chat-sidebar cicd-agent-v2-sidebar">
      <div className="cicd-agent-v2-sidebar-top">
        <div className="cicd-agent-v2-sidebar-brand">
          <span className="cicd-agent-v2-logo">CI</span>
          <div>
            <strong>CICD助手</strong>
          </div>
        </div>
        <div className="cicd-agent-v2-session-toolbar">
          <div className="cicd-agent-chat-sidebar-title">
            <strong>会话</strong>
            <span className="num">{loadingConversations ? "同步中" : `${conversations.length} 条`}</span>
          </div>
          <div className="cicd-agent-chat-sidebar-actions">
            <button
              className="cicd-agent-v2-icon-action"
              type="button"
              title="新建会话"
              aria-label="新建会话"
              onClick={onNew}
              disabled={creating || sending}
            >
              +
            </button>
            <button
              className="cicd-agent-v2-icon-action danger"
              type="button"
              title="删除当前会话"
              aria-label="删除当前会话"
              onClick={onDelete}
              disabled={!activeConversationId || deleting || sending}
            >
              -
            </button>
          </div>
        </div>
      </div>
      <div className="cicd-agent-chat-session-list">
        {!conversations.length && !loadingConversations ? (
          <EmptyState compact className="cicd-agent-chat-session-empty" title="暂无历史会话" />
        ) : null}
        {conversations.map((conversation) => (
          <button
            type="button"
            key={conversation.id}
            className={`cicd-agent-chat-session ${
              conversation.id === activeConversationId ? "active" : ""
            }`}
            onClick={() => onSelect(conversation.id)}
            disabled={sending}
          >
            <span>{conversation.title || "新会话"}</span>
            <small className="num">
              {conversation.message_count} 条 · {displayAssistantTime(conversation.updated_at)}
            </small>
          </button>
        ))}
      </div>
      <div className={`cicd-agent-chat-state cicd-agent-v2-state ${slotsCollapsed ? "is-collapsed" : ""}`}>
        <div className="cicd-agent-v2-state-head">
          <strong>已确认信息</strong>
          <button
            className="cicd-agent-v2-pill-toggle"
            type="button"
            aria-expanded={!slotsCollapsed}
            onClick={() => setSlotsCollapsed((current) => !current)}
          >
            {slotsCollapsed ? "展开" : "收起"}
          </button>
        </div>
        {!slotsCollapsed ? (
          slotEntries.length ? (
            <dl>
              {slotEntries.map(([key, value]) => (
                <div key={key}>
                  <dt>{SLOT_LABELS[key] || key}</dt>
                  <dd>{slotValueText(value)}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <span>暂无</span>
          )
        ) : null}
      </div>
    </aside>
  );
}
