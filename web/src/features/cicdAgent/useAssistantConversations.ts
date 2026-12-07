import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  useExternalStoreRuntime,
  type AppendMessage,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import { useAuth } from "../../api/AuthContext";
import { toast } from "../../lib/toast";
import {
  createAssistantConversation,
  deleteAssistantConversation,
  fetchAssistantConversation,
  fetchAssistantConversations,
  regenerateAssistantConversationMessageStream,
  sendAssistantConversationMessageStream,
  updateAssistantConversation,
  type AssistantConversation,
  type AssistantConversationState,
  type AssistantStreamEvent,
  type CicdAssistantMessage,
} from "./cicdAgentApi";

export type UiMessage = CicdAssistantMessage & {
  error?: boolean;
  streaming?: boolean;
};

const EMPTY_STATE: AssistantConversationState = {
  conversation_id: "",
  rolling_summary: "",
  slots: {},
  summarized_until_sequence: 0,
  updated_at: "",
};

function compactTitle(value: string): string {
  const title = value.trim().replace(/\s+/g, " ");
  return title.length > 36 ? `${title.slice(0, 36)}...` : title;
}

function sortConversations(items: AssistantConversation[]): AssistantConversation[] {
  return [...items].sort((left, right) => right.updated_at.localeCompare(left.updated_at));
}

function upsertConversation(
  items: AssistantConversation[],
  conversation: AssistantConversation,
): AssistantConversation[] {
  return sortConversations([
    conversation,
    ...items.filter((item) => item.id !== conversation.id),
  ]);
}

function appendTool(metadata: Record<string, unknown> | undefined, toolName: string): Record<string, unknown> {
  const tools = Array.isArray(metadata?.tools)
    ? metadata.tools.map((item) => String(item)).filter(Boolean)
    : [];
  return {
    ...(metadata ?? {}),
    tools: tools.includes(toolName) ? tools : [...tools, toolName],
  };
}

function isAbortError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    error.name === "AbortError"
  );
}

function stoppedAssistantContent(content: string): string {
  const text = content.trim();
  if (text) return `${text}\n\n（已停止生成）`;
  return "已停止生成，未产生可展示内容。";
}

async function writeClipboard(text: string) {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.style.position = "fixed";
  textarea.style.left = "-9999px";
  document.body.appendChild(textarea);
  textarea.focus();
  textarea.select();
  const copied = document.execCommand("copy");
  textarea.remove();
  if (!copied) throw new Error("浏览器不允许写入剪贴板");
}

function parseDate(value: string | null | undefined): Date | undefined {
  if (!value) return undefined;
  const date = new Date(value.includes("T") ? value : value.replace(" ", "T"));
  return Number.isNaN(date.getTime()) ? undefined : date;
}

function convertMessage(message: UiMessage, index: number): ThreadMessageLike {
  const createdAt = parseDate(message.created_at);
  const fallbackId = `${message.role}-${message.sequence ?? index}`;
  const custom: Record<string, unknown> = {
    ...(message.metadata ?? {}),
    ...(message.sequence !== undefined ? { sequence: message.sequence } : {}),
    ...(message.conversation_id ? { conversation_id: message.conversation_id } : {}),
    ...(message.error ? { error: true } : {}),
    ...(message.streaming ? { streaming: true } : {}),
  };
  const agentError =
    typeof custom.agent_error === "string" ? custom.agent_error : "助手调用失败";

  return {
    id: message.id || fallbackId,
    role: message.role,
    content: message.content,
    ...(createdAt ? { createdAt } : {}),
    ...(message.role === "assistant"
      ? {
          status: message.streaming
            ? ({ type: "running" } as const)
            : message.error
              ? ({ type: "incomplete", reason: "error", error: agentError } as const)
              : ({ type: "complete", reason: "stop" } as const),
        }
      : {}),
    metadata: {
      custom,
    },
  };
}

function appendMessageText(message: AppendMessage): string {
  return message.content
    .map((part) => (part.type === "text" ? part.text : ""))
    .filter(Boolean)
    .join("\n")
    .trim();
}

export function displayAssistantTime(value: string | null | undefined): string {
  if (!value) return "";
  return value.slice(5, 16);
}

export function useAssistantConversations() {
  const { user } = useAuth();
  const abortControllerRef = useRef<AbortController | null>(null);
  const [conversations, setConversations] = useState<AssistantConversation[]>([]);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [conversationState, setConversationState] = useState<AssistantConversationState>(EMPTY_STATE);
  const [loadingConversations, setLoadingConversations] = useState(false);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [sending, setSending] = useState(false);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  const [error, setError] = useState("");

  const activeConversation = useMemo(
    () => conversations.find((item) => item.id === activeConversationId) ?? null,
    [activeConversationId, conversations],
  );
  const slotEntries = useMemo(
    () =>
      Object.entries(conversationState.slots)
        .filter(([, value]) => value !== undefined && value !== null && value !== "")
        .filter(([, value]) => !Array.isArray(value) || value.length > 0),
    [conversationState.slots],
  );
  const lastAssistantMessageId = useMemo(
    () =>
      [...messages]
        .reverse()
        .find((message) => message.role === "assistant" && !message.streaming)?.id ?? "",
    [messages],
  );

  useEffect(() => {
    let cancelled = false;
    const timer = window.setTimeout(() => {
      setLoadingConversations(true);
      setError("");
      fetchAssistantConversations("")
        .then((data) => {
          if (cancelled) return;
          const sorted = sortConversations(data.conversations);
          setConversations(sorted);
          setActiveConversationId((current) => {
            if (current && sorted.some((item) => item.id === current)) return current;
            return sorted[0]?.id ?? null;
          });
          if (!sorted.length) {
            setMessages([]);
            setConversationState(EMPTY_STATE);
          }
        })
        .catch((err) => {
          if (cancelled) return;
          setError(err instanceof Error ? err.message : String(err));
        })
        .finally(() => {
          if (!cancelled) setLoadingConversations(false);
        });
    }, 0);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [user?.username]);

  useEffect(() => () => abortControllerRef.current?.abort(), []);

  useEffect(() => {
    setEditingTitle(false);
    setTitleDraft(activeConversation?.title || "");
  }, [activeConversation?.id, activeConversation?.title]);

  useEffect(() => {
    if (!activeConversationId) {
      setMessages([]);
      setConversationState(EMPTY_STATE);
      return;
    }
    let cancelled = false;
    setLoadingMessages(true);
    setError("");
    fetchAssistantConversation(activeConversationId)
      .then((data) => {
        if (cancelled) return;
        setConversations((current) => upsertConversation(current, data.conversation));
        setMessages(data.messages);
        setConversationState(data.state);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoadingMessages(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeConversationId]);

  const createConversation = useCallback(async (title?: string): Promise<AssistantConversation> => {
    setCreating(true);
    try {
      const data = await createAssistantConversation(title);
      setConversations((current) => upsertConversation(current, data.conversation));
      setActiveConversationId(data.conversation.id);
      setMessages([]);
      setConversationState({ ...EMPTY_STATE, conversation_id: data.conversation.id });
      return data.conversation;
    } finally {
      setCreating(false);
    }
  }, []);

  const handleStreamEvent = useCallback((
    streamEvent: AssistantStreamEvent,
    userTempId: string | null,
    assistantTempId: string,
  ) => {
    if (streamEvent.type === "start") {
      setConversations((current) => upsertConversation(current, streamEvent.conversation));
      if (userTempId && streamEvent.user_message) {
        setMessages((current) =>
          current.map((item) => (item.id === userTempId ? streamEvent.user_message! : item)),
        );
      }
      return;
    }

    if (streamEvent.type === "metadata") {
      setMessages((current) =>
        current.map((item) => {
          if (item.id !== assistantTempId) return item;
          const metadata = { ...(item.metadata ?? {}) };
          if (streamEvent.provider) metadata.provider = streamEvent.provider;
          if (streamEvent.model) metadata.model = streamEvent.model;
          if (streamEvent.available_tools) metadata.available_tools = streamEvent.available_tools;
          if (streamEvent.tools) metadata.tools = streamEvent.tools;
          if (streamEvent.route) metadata.route = streamEvent.route;
          if (streamEvent.timings) metadata.timings = streamEvent.timings;
          if (streamEvent.publish_skill_included !== undefined) {
            metadata.publish_skill_included = streamEvent.publish_skill_included;
          }
          if (streamEvent.publish_tool_enabled !== undefined) {
            metadata.publish_tool_enabled = streamEvent.publish_tool_enabled;
          }
          if (streamEvent.query_tools_enabled !== undefined) {
            metadata.query_tools_enabled = streamEvent.query_tools_enabled;
          }
          if (streamEvent.tool_error !== undefined) metadata.tool_error = streamEvent.tool_error;
          return { ...item, metadata };
        }),
      );
      return;
    }

    if (streamEvent.type === "status") {
      setMessages((current) =>
        current.map((item) =>
          item.id !== assistantTempId
            ? item
            : {
                ...item,
                metadata: {
                  ...(item.metadata ?? {}),
                  status_stage: streamEvent.stage,
                  status_message: streamEvent.message,
                  ...(streamEvent.route ? { route: streamEvent.route } : {}),
                  ...(streamEvent.timings ? { timings: streamEvent.timings } : {}),
                },
              },
        ),
      );
      return;
    }

    if (streamEvent.type === "tool") {
      setMessages((current) =>
        current.map((item) =>
          item.id !== assistantTempId
            ? item
            : { ...item, metadata: appendTool(item.metadata, streamEvent.name) },
        ),
      );
      return;
    }

    if (streamEvent.type === "token") {
      setMessages((current) =>
        current.map((item) =>
          item.id !== assistantTempId
            ? item
            : { ...item, content: `${item.content}${streamEvent.content}` },
        ),
      );
      return;
    }

    if (streamEvent.type === "done") {
      setConversations((current) => upsertConversation(current, streamEvent.conversation));
      setActiveConversationId(streamEvent.conversation.id);
      setConversationState(streamEvent.state);
      setMessages((current) =>
        current.map((item) =>
          item.id === assistantTempId ? streamEvent.assistant_message : item,
        ),
      );
      return;
    }

    if (streamEvent.type === "error") {
      const messageText = streamEvent.error || streamEvent.assistant?.agent_error || "CICD助手调用失败";
      const conversation = streamEvent.conversation;
      setError(messageText);
      if (conversation) {
        setConversations((current) => upsertConversation(current, conversation));
        setActiveConversationId(conversation.id);
      }
      if (streamEvent.state) setConversationState(streamEvent.state);
      setMessages((current) =>
        current.map((item) =>
          item.id === assistantTempId
            ? { ...(streamEvent.assistant_message ?? item), error: true, streaming: false }
            : item,
        ),
      );
    }
  }, []);

  const sendMessageText = useCallback(async (message: string) => {
    const text = message.trim();
    if (!text || sending || creating) return;

    setError("");
    setSending(true);

    const controller = new AbortController();
    abortControllerRef.current = controller;
    const tempId = `pending-user-${Date.now()}`;
    const assistantTempId = `pending-assistant-${Date.now()}`;
    setMessages((current) => [
      ...current,
      { id: tempId, role: "user", content: text },
      { id: assistantTempId, role: "assistant", content: "", streaming: true },
    ]);

    try {
      let targetConversationId = activeConversationId;
      if (!targetConversationId) {
        setCreating(true);
        try {
          const created = await createAssistantConversation(compactTitle(text));
          targetConversationId = created.conversation.id;
          setConversations((current) => upsertConversation(current, created.conversation));
        } finally {
          setCreating(false);
        }
      }
      if (!targetConversationId) throw new Error("无法创建 CICD助手会话");

      await sendAssistantConversationMessageStream(targetConversationId, text, (streamEvent) => {
        handleStreamEvent(streamEvent, tempId, assistantTempId);
      }, { signal: controller.signal });
    } catch (err) {
      if (isAbortError(err)) {
        setMessages((current) =>
          current.map((item) =>
            item.id !== assistantTempId
              ? item
              : {
                  ...item,
                  content: stoppedAssistantContent(item.content),
                  streaming: false,
                  metadata: {
                    ...(item.metadata ?? {}),
                    agent_error: "用户停止了生成",
                    agent_status_code: 499,
                  },
                },
          ),
        );
        return;
      }
      const messageText = err instanceof Error ? err.message : String(err);
      setError(messageText);
      setMessages((current) => [
        ...current.filter((item) => item.id !== tempId && item.id !== assistantTempId),
        { role: "user", content: text },
        { role: "assistant", content: `CICD助手调用失败：${messageText}`, error: true },
      ]);
    } finally {
      if (abortControllerRef.current === controller) abortControllerRef.current = null;
      setSending(false);
    }
  }, [activeConversationId, creating, handleStreamEvent, sending]);

  const regenerateAssistantMessageById = useCallback(async (targetMessageId: string) => {
    if (!activeConversationId || !targetMessageId || sending || creating) return;
    setError("");
    setSending(true);

    const controller = new AbortController();
    abortControllerRef.current = controller;
    const assistantTempId = `pending-regenerate-${Date.now()}`;
    setMessages((current) => [
      ...current,
      {
        id: assistantTempId,
        role: "assistant",
        content: "",
        streaming: true,
        metadata: { regenerated_from_message_id: targetMessageId },
      },
    ]);

    try {
      await regenerateAssistantConversationMessageStream(activeConversationId, targetMessageId, (streamEvent) => {
        handleStreamEvent(streamEvent, null, assistantTempId);
      }, { signal: controller.signal });
    } catch (err) {
      if (isAbortError(err)) {
        setMessages((current) =>
          current.map((item) =>
            item.id !== assistantTempId
              ? item
              : {
                  ...item,
                  content: stoppedAssistantContent(item.content),
                  streaming: false,
                  metadata: {
                    ...(item.metadata ?? {}),
                    agent_error: "用户停止了生成",
                    agent_status_code: 499,
                  },
                },
          ),
        );
        return;
      }
      const messageText = err instanceof Error ? err.message : String(err);
      setError(messageText);
      setMessages((current) =>
        current.map((item) =>
          item.id === assistantTempId
            ? {
                ...item,
                content: `CICD助手重新生成失败：${messageText}`,
                error: true,
                streaming: false,
                metadata: { ...(item.metadata ?? {}), agent_error: messageText },
              }
            : item,
        ),
      );
    } finally {
      if (abortControllerRef.current === controller) abortControllerRef.current = null;
      setSending(false);
    }
  }, [activeConversationId, creating, handleStreamEvent, sending]);

  const runtime = useExternalStoreRuntime<UiMessage>({
    messages,
    isLoading: loadingMessages,
    isRunning: sending,
    isSendDisabled: sending || creating || loadingMessages,
    convertMessage,
    onNew: async (message) => {
      await sendMessageText(appendMessageText(message));
    },
    onCancel: async () => {
      abortControllerRef.current?.abort();
    },
    unstable_capabilities: { copy: true },
  });

  async function startNewConversation() {
    if (creating || sending) return;
    setError("");
    try {
      await createConversation();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function deleteCurrentConversation() {
    if (!activeConversationId || deleting || sending) return;
    const deletedId = activeConversationId;
    setDeleting(true);
    setError("");
    try {
      await deleteAssistantConversation(deletedId);
      const next = conversations.filter((item) => item.id !== deletedId);
      setConversations(next);
      setActiveConversationId(next[0]?.id ?? null);
      if (!next.length) {
        setMessages([]);
        setConversationState(EMPTY_STATE);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDeleting(false);
    }
  }

  function startRenameConversation() {
    if (!activeConversation || sending) return;
    setError("");
    setTitleDraft(activeConversation.title || "");
    setEditingTitle(true);
  }

  function cancelRenameConversation() {
    setEditingTitle(false);
    setTitleDraft(activeConversation?.title || "");
  }

  async function saveConversationTitle(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (!activeConversationId || renaming || sending) return;
    const title = titleDraft.trim().replace(/\s+/g, " ");
    if (!title) {
      setError("标题不能为空");
      return;
    }
    setRenaming(true);
    setError("");
    try {
      const data = await updateAssistantConversation(activeConversationId, title);
      setConversations((current) => upsertConversation(current, data.conversation));
      setEditingTitle(false);
      toast.success("会话标题已更新");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRenaming(false);
    }
  }

  async function copyAssistantText(text: string) {
    if (!text.trim()) return;
    try {
      await writeClipboard(text);
      toast.success("已复制回答");
    } catch (err) {
      toast.error(`复制失败：${err instanceof Error ? err.message : String(err)}`);
    }
  }

  return {
    conversations,
    activeConversationId,
    setActiveConversationId,
    activeConversation,
    messages,
    slotEntries,
    lastAssistantMessageId,
    loadingConversations,
    loadingMessages,
    sending,
    creating,
    deleting,
    renaming,
    editingTitle,
    titleDraft,
    setTitleDraft,
    error,
    runtime,
    startNewConversation,
    deleteCurrentConversation,
    startRenameConversation,
    cancelRenameConversation,
    saveConversationTitle,
    copyAssistantText,
    regenerateAssistantMessageById,
  };
}
