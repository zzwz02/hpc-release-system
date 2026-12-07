import {
  ACTION_REQUIRED_LABELS,
  CONCLUSION_LABELS,
  STATE_LABELS,
  fileToUpload,
  resultState,
  type AgentConversation,
  type AgentEvent,
  type AgentFile,
  type AgentTurn,
  type ConversationState,
  type IssueSearchResponse,
  type UploadLimits,
} from "./jiraAgentApi";

export const DRAFT = "new";
export const RECOVERING_TEXT = "正在重新接管本轮并核对远端状态，稍后可以操作";

export const SEARCH_MODE_LABELS: Record<IssueSearchResponse["mode"], string> = {
  mine: "默认列表",
  key: "按 JIRA 编号",
  jql: "JQL",
  handled: "agent 处理过（含已关闭）",
};

export const STATE_TONE: Record<ConversationState, string> = {
  idle: "",
  queued: "warn",
  running: "accent",
  waiting_review: "ok",
  delivering: "accent",
  delivery_incomplete: "warn",
  failed: "bad",
  cancelled: "",
  interrupted: "warn",
  closed: "",
};

export const SOURCE_LABELS: Record<AgentFile["source"], string> = {
  jira: "JIRA 附件",
  upload: "上传",
  artifact: "产物",
};

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function isActive(conversation: AgentConversation | undefined): boolean {
  if (!conversation) return false;
  return (
    conversation.state === "queued" ||
    conversation.state === "running" ||
    conversation.state === "delivering" ||
    conversation.latest_turn?.comment_status === "pending"
  );
}

export function stateText(conversation: AgentConversation): string {
  const turn = conversation.latest_turn;
  if (conversation.state === "queued" && turn?.queue_position != null) {
    return turn.queue_position > 0
      ? "排队中，前面还有 " + turn.queue_position + " 轮"
      : "排队中，即将开始";
  }
  if (conversation.state === "waiting_review" && turn?.conclusion) {
    const result = resultState(turn.conclusion, turn.result?.action_required);
    const action = ACTION_REQUIRED_LABELS[result.action];
    return (CONCLUSION_LABELS[result.conclusion] ?? result.conclusion) + (action ? " · " + action : "");
  }
  return STATE_LABELS[conversation.state];
}

export function machineSummary(conversation: AgentConversation): {
  machine: string;
  sourceLabel?: string;
  fallback?: string;
} {
  const specified = conversation.execution?.targets.map((t) => t.target) ?? [];
  const machine =
    (conversation.machines_used?.length ? conversation.machines_used : specified).join("、") ||
    conversation.machine ||
    conversation.machine_used;
  if (!machine) {
    return {
      machine: "",
      fallback:
        conversation.state === "running"
          ? "处理中，agent 尚未登录机器"
          : "待 agent 从系统机器列表选择",
    };
  }
  return {
    machine,
    sourceLabel:
      conversation.execution?.mode === "custom" || conversation.machine ? "用户指定" : "agent 选择",
  };
}

export function mergeEvents(previous: AgentEvent[], incoming: AgentEvent[]): AgentEvent[] {
  const byId = new Map(previous.map((event) => [event.id, event]));
  for (const event of incoming) byId.set(event.id, event);
  return [...byId.values()].sort((a, b) => a.seq - b.seq);
}

export function uploadError(files: File[], limits: UploadLimits | undefined) {
  if (!files.length) return "";
  if (!limits) return "未获取到附件限制，请刷新页面后重试。";
  if (files.length > limits.max_files) {
    return `已选择 ${files.length} 个文件，每次最多 ${limits.max_files} 个，请重新选择或清除附件。`;
  }
  const oversized = files.find((file) => file.size > limits.max_file_bytes);
  if (!oversized) return "";
  const size = Math.ceil((oversized.size / (1024 * 1024)) * 100) / 100;
  return `文件“${oversized.name}”（${size} MB）超过单个文件 ${limits.max_file_bytes / (1024 * 1024)} MB 的限制，请重新选择或清除附件。`;
}

export async function readFiles(files: File[], limits: UploadLimits | undefined) {
  const error = uploadError(files, limits);
  if (error) throw new Error(error);
  return Promise.all(files.map(fileToUpload));
}

const TOOL_KINDS = new Set(["command", "file_change", "tool", "reasoning"]);

export interface TimelineItem {
  key: string;
  turnId: string;
  kind: "event" | "tools" | "process";
  events: AgentEvent[];
}

export function groupTimeline(events: AgentEvent[]): TimelineItem[] {
  const items: TimelineItem[] = [];
  for (const event of events) {
    const tools = TOOL_KINDS.has(event.kind);
    const last = items[items.length - 1];
    if (tools && last?.kind === "tools" && last.turnId === event.turn_id) {
      last.events.push(event);
    } else {
      items.push({
        key: event.id,
        turnId: event.turn_id,
        kind: tools ? "tools" : "event",
        events: [event],
      });
    }
  }
  return items;
}

const PROCESS_KINDS = new Set([...TOOL_KINDS, "agent_message", "environment_check"]);

export function groupProcessTimeline(events: AgentEvent[], pendingTurn?: AgentTurn): TimelineItem[] {
  const items: TimelineItem[] = [];
  let boundary = "start";
  function processGroup(turnId: string) {
    const last = items.at(-1);
    if (last?.kind === "process" && last.turnId === turnId) return last;
    const item: TimelineItem = {
      key: `process-${turnId}-${boundary}`,
      turnId,
      kind: "process",
      events: [],
    };
    items.push(item);
    return item;
  }
  for (const event of events) {
    const progress =
      event.kind === "status" && ["queued", "running"].includes(String(event.payload.status));
    if (PROCESS_KINDS.has(event.kind) || progress) {
      processGroup(event.turn_id).events.push(event);
    } else {
      items.push({ key: event.id, turnId: event.turn_id, kind: "event", events: [event] });
      boundary = event.id;
    }
  }
  if (pendingTurn) processGroup(pendingTurn.id);
  return items;
}
