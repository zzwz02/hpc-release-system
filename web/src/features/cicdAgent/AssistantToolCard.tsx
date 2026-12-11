import {
  MessagePrimitive,
  type MessageState,
  type TextMessagePartComponent,
} from "@assistant-ui/react";
import { Markdown } from "../../components/Markdown";
import { Notice } from "../../components/Notice";

const ROUTE_LABELS: Record<string, string> = {
  static_publish_overview: "发布概要",
  static_publish_onboarding: "发布起步",
  plain_model_publish: "发布配置",
  publish_tool: "发布工具",
  plain_model_general: "普通问答",
  agent_query_tools: "查询工具",
};

const AssistantMarkdownPart: TextMessagePartComponent = ({ text }) => (
  <Markdown value={text} className="md-view cicd-agent-chat-md" />
);

const UserTextPart: TextMessagePartComponent = ({ text }) => <p>{text}</p>;

const EmptyMessagePart = () => null;

function messageTools(message: MessageState): string[] {
  const tools = message.metadata.custom.tools;
  return Array.isArray(tools) ? tools.map((item) => String(item)).filter(Boolean) : [];
}

function customText(message: MessageState, key: string): string {
  const value = message.metadata.custom[key];
  return typeof value === "string" ? value : "";
}

function customFlag(message: MessageState, key: string): boolean {
  return Boolean(message.metadata.custom[key]);
}

function regenerateTargetMessageId(message: MessageState): string {
  const sourceMessageId = customText(message, "regenerated_from_message_id");
  return sourceMessageId || message.id || "";
}

function messageTimings(message: MessageState): Record<string, number> {
  const value = message.metadata.custom.timings;
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  return Object.fromEntries(
    Object.entries(value)
      .map(([key, item]) => [key, Number(item)])
      .filter(([, item]) => Number.isFinite(item)),
  );
}

function displayMessageTime(value: Date): string {
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  const hour = String(value.getHours()).padStart(2, "0");
  const minute = String(value.getMinutes()).padStart(2, "0");
  return `${month}-${day} ${hour}:${minute}`;
}

function routeLabel(route: string): string {
  return ROUTE_LABELS[route] || route;
}

function formatDuration(ms: number): string {
  if (!Number.isFinite(ms)) return "";
  if (ms >= 10000) return `${(ms / 1000).toFixed(0)}s`;
  if (ms >= 1000) return `${(ms / 1000).toFixed(1)}s`;
  return `${Math.max(Math.round(ms), 0)}ms`;
}

function timingSummary(timings: Record<string, number>): string[] {
  const items: string[] = [];
  if (timings.total_ms !== undefined) items.push(`总耗时 ${formatDuration(timings.total_ms)}`);
  if (timings.queue_wait_ms !== undefined && timings.queue_wait_ms > 0) {
    items.push(`排队 ${formatDuration(timings.queue_wait_ms)}`);
  }
  if (timings.first_token_ms !== undefined) {
    items.push(`首 token ${formatDuration(timings.first_token_ms)}`);
  }
  if (timings.mcp_load_ms !== undefined) items.push(`MCP ${formatDuration(timings.mcp_load_ms)}`);
  if (timings.prompt_chars !== undefined) items.push(`Prompt ${timings.prompt_chars} 字符`);
  return items;
}

function messageContentText(message: MessageState): string {
  return message.content
    .map((part) => {
      if (part.type === "text" || part.type === "reasoning") return part.text;
      return "";
    })
    .filter(Boolean)
    .join("\n")
    .trim();
}

export interface AssistantUiMessageProps {
  message: MessageState;
  sending: boolean;
  lastAssistantMessageId: string;
  onCopy: (text: string) => void;
  onRegenerate: (messageId: string) => void;
}

export function AssistantUiMessage({
  message,
  sending,
  lastAssistantMessageId,
  onCopy,
  onRegenerate,
}: AssistantUiMessageProps) {
  const content = messageContentText(message);
  const tools = messageTools(message);
  const toolError = customText(message, "tool_error");
  const agentError = customText(message, "agent_error");
  const route = customText(message, "route");
  const statusMessage = customText(message, "status_message");
  const timingItems = timingSummary(messageTimings(message));
  const regenerateTargetId = regenerateTargetMessageId(message);
  const canCopy = message.role === "assistant" && !!content;
  const canRegenerate =
    canCopy &&
    !sending &&
    !!regenerateTargetId &&
    message.id === lastAssistantMessageId &&
    message.status?.type !== "running";

  return (
    <MessagePrimitive.Root
      className={`cicd-agent-chat-message ${message.role}${customFlag(message, "error") ? " bad" : ""}`}
    >
      <div className="cicd-agent-chat-role">
        <span>{message.role === "user" ? "你" : "CICD助手"}</span>
        <span className="num">{displayMessageTime(message.createdAt)}</span>
      </div>
      {content ? (
        <MessagePrimitive.Parts
          components={{
            Text: message.role === "assistant" ? AssistantMarkdownPart : UserTextPart,
            Empty: EmptyMessagePart,
          }}
        />
      ) : message.role === "assistant" ? (
        <p className="muted">{statusMessage || "思考中..."}</p>
      ) : null}
      {message.role === "assistant" && message.status?.type === "running" && statusMessage && content ? (
        <small className="cicd-agent-chat-status">{statusMessage}</small>
      ) : null}
      {canCopy ? (
        <div className="cicd-agent-chat-message-actions">
          <button className="btn ghost sm" type="button" onClick={() => onCopy(content)}>
            复制
          </button>
          {canRegenerate ? (
            <button className="btn ghost sm" type="button" onClick={() => onRegenerate(regenerateTargetId)}>
              {customFlag(message, "error") ? "重试" : "重新生成"}
            </button>
          ) : null}
        </div>
      ) : null}
      {tools.length ? (
        <div className="cicd-agent-chat-tools">
          <span className="muted small">{message.status?.type === "running" ? "正在使用工具" : "使用工具"}：</span>
          {tools.map((toolName) => (
            <span key={toolName} className="pill neutral">{toolName}</span>
          ))}
        </div>
      ) : null}
      {message.role === "assistant" && (route || timingItems.length) ? (
        <small className="cicd-agent-chat-observation num">
          {route ? `路线：${routeLabel(route)}` : ""}
          {route && timingItems.length ? " · " : ""}
          {timingItems.join(" · ")}
        </small>
      ) : null}
      {toolError ? <Notice tone="error" className="cicd-agent-chat-notice">查询工具不可用：{toolError}</Notice> : null}
      {agentError ? <Notice tone="error" className="cicd-agent-chat-notice">助手调用异常：{agentError}</Notice> : null}
    </MessagePrimitive.Root>
  );
}
