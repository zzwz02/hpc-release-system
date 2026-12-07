import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { confirmDialog } from "../../lib/confirm";
import { toast } from "../../lib/toast";
import {
  cancelConversationTurn,
  deleteConversation,
  getConversation,
  getConversationEvents,
  previewIssue,
  type AgentEvent,
} from "./jiraAgentApi";
import { DRAFT, errorMessage, isActive, mergeEvents } from "./jiraAgentFormatters";

export function useConversationRedirect(
  id: string,
  onNavigate: (issue: string, conversation?: string, replace?: boolean) => void,
) {
  const { user } = useAuth();
  const detailQuery = useQuery({
    queryKey: queryKeys.jiraAgent.conversation(user, id),
    queryFn: () => getConversation(id),
  });
  const issueKey = detailQuery.data?.conversation.issue_key;
  useEffect(() => {
    if (issueKey) onNavigate(issueKey, id, true);
  }, [issueKey, id, onNavigate]);
  return detailQuery;
}

export function useIssueConversation(
  issueKey: string,
  conversationParam: string,
  onNavigate: (issue: string, conversation?: string, replace?: boolean) => void,
) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const [deleting, setDeleting] = useState(false);

  const previewQuery = useQuery({
    queryKey: queryKeys.jiraAgent.issue(user, issueKey),
    queryFn: () => previewIssue(issueKey),
  });
  const preview = previewQuery.data;
  const conversations = preview?.conversations ?? [];
  const open = preview?.open_conversation ?? null;

  let selectedId = conversationParam === DRAFT ? "" : conversationParam;
  if (!conversationParam && open?.owner_is_assignee && conversations.some((c) => c.id === open.id)) {
    selectedId = open.id;
  }

  const detailQuery = useQuery({
    queryKey: queryKeys.jiraAgent.conversation(user, selectedId),
    queryFn: () => getConversation(selectedId),
    enabled: Boolean(selectedId),
  });
  const conversation = selectedId ? detailQuery.data?.conversation : undefined;

  const refresh = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.jiraAgent.issue(user, issueKey) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.jiraAgent.issueSearchRoot(user) });
    if (selectedId) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.jiraAgent.conversation(user, selectedId) });
    }
  }, [queryClient, user, issueKey, selectedId]);

  async function cancel() {
    if (
      !(await confirmDialog({
        body: "确认取消当前排队或运行中的这一轮？",
        danger: true,
        confirmText: "取消本轮",
      }))
    ) {
      return;
    }
    try {
      await cancelConversationTurn(selectedId);
      toast.info("已请求取消");
      refresh();
    } catch (error) {
      toast.error(errorMessage(error));
    }
  }

  async function removeHistory() {
    if (
      !preview ||
      !conversation ||
      !(await confirmDialog({
        body: `确认删除 ${issueKey} 中 ${conversation.owner} 创建于 ${conversation.created_at} 的对话？本网站的全部轮次、分析结果和本地文件都将删除且无法恢复，同时尝试删除服务器 B 上该对话的整个工作目录。已发布的 JIRA 评论保留。B 端清理失败也会继续删除对话，并提示未清理目录的机器地址和完整路径。`,
        danger: true,
        confirmText: "删除对话",
      }))
    ) {
      return;
    }
    setDeleting(true);
    try {
      const response = await deleteConversation(selectedId);
      const remaining = conversations.filter((item) => item.id !== selectedId);
      const next = remaining.find((item) => item.status === "open") ?? remaining[0];
      await queryClient.cancelQueries({ queryKey: queryKeys.jiraAgent.conversation(user, selectedId) });
      queryClient.setQueryData(queryKeys.jiraAgent.issue(user, issueKey), {
        ...preview,
        conversations: remaining,
        open_conversation: remaining.find((item) => item.status === "open") ?? null,
      });
      onNavigate(issueKey, next?.id ?? DRAFT, true);
      queryClient.removeQueries({ queryKey: queryKeys.jiraAgent.conversation(user, selectedId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.jiraAgent.root(user) });
      if (response.warning) toast.info(response.warning);
      else toast.success("对话已删除");
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setDeleting(false);
    }
  }

  return {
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
  };
}

export function useConversationTimeline(
  id: string,
  onChanged: () => void,
  refetchOnMount: "always" | false,
) {
  const { user } = useAuth();
  const detailQuery = useQuery({
    queryKey: queryKeys.jiraAgent.conversation(user, id),
    queryFn: () => getConversation(id),
    refetchOnMount,
  });
  const detail = detailQuery.data;
  const conversation = detail?.conversation;
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const revRef = useRef(0);

  useEffect(() => {
    if (!detail) return;
    setEvents(detail.events);
    revRef.current = detail.rev;
  }, [detail]);

  const active = isActive(conversation);
  useEffect(() => {
    if (!active || !conversation) return undefined;
    let stopped = false;
    const timer = window.setInterval(async () => {
      try {
        const response = await getConversationEvents(id, revRef.current);
        if (stopped) return;
        if (response.events.length > 0) {
          revRef.current = response.rev;
          setEvents((previous) => mergeEvents(previous, response.events));
        }
        const before = conversation.latest_turn;
        const after = response.conversation.latest_turn;
        if (
          response.conversation.state !== conversation.state ||
          response.conversation.phase !== conversation.phase ||
          response.conversation.opencode_session_url !== conversation.opencode_session_url ||
          after?.id !== before?.id ||
          after?.status !== before?.status ||
          after?.comment_status !== before?.comment_status ||
          after?.delivery_status !== before?.delivery_status ||
          after?.queue_position !== before?.queue_position
        ) {
          onChanged();
        }
      } catch {
        // Keep polling; transient errors are expected while the server restarts.
      }
    }, 2000);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [active, conversation, id, onChanged]);

  const turnsById = useMemo(
    () => new Map((detail?.turns ?? []).map((turn) => [turn.id, turn])),
    [detail],
  );

  return {
    detailQuery,
    detail,
    conversation,
    events,
    active,
    turnsById,
  };
}
