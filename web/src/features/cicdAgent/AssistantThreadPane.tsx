import type { FormEvent } from "react";
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  ThreadPrimitive,
  type AssistantRuntime,
} from "@assistant-ui/react";
import { EmptyState } from "../../components/EmptyState";
import type { AssistantConversation } from "./cicdAgentApi";
import { AssistantUiMessage } from "./AssistantToolCard";
import { displayAssistantTime, type UiMessage } from "./useAssistantConversations";

const EXAMPLE_HINTS = [
  "帮我查询 <xx> app 最近发布的镜像",
  "帮我查询 <xx> app 在 maca 分支最近的测试结果",
  "我想发布一个 APP，请帮我生成 app_info.json 和 app_keyword.json 的内容模板",
];

interface AssistantThreadPaneProps {
  runtime: AssistantRuntime;
  activeConversation: AssistantConversation | null;
  messages: UiMessage[];
  loadingMessages: boolean;
  sending: boolean;
  renaming: boolean;
  editingTitle: boolean;
  titleDraft: string;
  lastAssistantMessageId: string;
  onTitleDraftChange: (value: string) => void;
  onStartRename: () => void;
  onCancelRename: () => void;
  onSaveTitle: (event?: FormEvent<HTMLFormElement>) => void;
  onCopy: (text: string) => void;
  onRegenerate: (messageId: string) => void;
}

export function AssistantThreadPane({
  runtime,
  activeConversation,
  messages,
  loadingMessages,
  sending,
  renaming,
  editingTitle,
  titleDraft,
  lastAssistantMessageId,
  onTitleDraftChange,
  onStartRename,
  onCancelRename,
  onSaveTitle,
  onCopy,
  onRegenerate,
}: AssistantThreadPaneProps) {
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <section className="panel cicd-agent-chat-panel cicd-agent-v2-panel">
        <div className="cicd-agent-chat-toolbar">
          <div className="cicd-agent-chat-title">
            {editingTitle ? (
              <form className="cicd-agent-chat-title-edit" onSubmit={onSaveTitle}>
                <input
                  className="input"
                  value={titleDraft}
                  onChange={(event) => onTitleDraftChange(event.target.value)}
                  maxLength={80}
                  autoFocus
                />
                <button className="btn primary sm" type="submit" disabled={renaming || !titleDraft.trim()}>
                  保存
                </button>
                <button className="btn ghost sm" type="button" onClick={onCancelRename} disabled={renaming}>
                  取消
                </button>
              </form>
            ) : (
              <>
                <strong>{activeConversation?.title || "新会话"}</strong>
                <span className="num">
                  {activeConversation
                    ? `${activeConversation.message_count} 条消息 · ${displayAssistantTime(activeConversation.updated_at)}`
                    : "发送消息后自动保存"}
                </span>
              </>
            )}
          </div>
          {activeConversation && !editingTitle ? (
            <button
              className="btn ghost sm"
              type="button"
              onClick={onStartRename}
              disabled={sending || renaming}
            >
              重命名
            </button>
          ) : null}
        </div>

        <ThreadPrimitive.Root className="cicd-agent-v2-thread">
          <ThreadPrimitive.Viewport
            className={`cicd-agent-v2-viewport ${messages.length ? "" : "is-empty"}`}
            autoScroll
            scrollToBottomOnInitialize
            scrollToBottomOnRunStart
            scrollToBottomOnThreadSwitch
          >
            {loadingMessages ? (
              <EmptyState compact className="cicd-agent-chat-empty" title="加载会话中" />
            ) : (
              <>
                <ThreadPrimitive.Empty>
                  <EmptyState
                    className="cicd-agent-chat-empty cicd-agent-v2-empty"
                    title="今天想推进哪件 CICD 事情？"
                    description="可查询 APP 镜像与测试结果，或生成发布配置模板。"
                  />
                </ThreadPrimitive.Empty>
                <ThreadPrimitive.Messages>
                  {({ message }) => (
                    <AssistantUiMessage
                      message={message}
                      sending={sending}
                      lastAssistantMessageId={lastAssistantMessageId}
                      onCopy={onCopy}
                      onRegenerate={onRegenerate}
                    />
                  )}
                </ThreadPrimitive.Messages>
              </>
            )}
            <ThreadPrimitive.ViewportFooter className="cicd-agent-v2-footer">
              <ThreadPrimitive.ScrollToBottom className="btn ghost sm cicd-agent-v2-scroll-bottom">
                到底部
              </ThreadPrimitive.ScrollToBottom>
              <ComposerPrimitive.Root className="cicd-agent-v2-composer">
                <ComposerPrimitive.Input
                  className="cicd-agent-v2-input"
                  placeholder="查询 APP 最近镜像、测试结果，或让我输出 app_info.json / app_keyword.json 内容建议"
                  minRows={4}
                  maxRows={10}
                />
                <div className="cicd-agent-v2-composer-actions">
                  {sending ? (
                    <ComposerPrimitive.Cancel className="btn ghost cicd-agent-v2-stop" type="button">
                      停止
                    </ComposerPrimitive.Cancel>
                  ) : null}
                  <ComposerPrimitive.Send
                    className="cicd-agent-v2-send"
                    type="submit"
                    aria-label={sending ? "发送中" : "发送"}
                  >
                    ↑
                  </ComposerPrimitive.Send>
                </div>
              </ComposerPrimitive.Root>
              {!messages.length && !loadingMessages ? (
                <div className="cicd-agent-v2-suggestions">
                  {EXAMPLE_HINTS.map((hint) => (
                    <span key={hint}>{hint}</span>
                  ))}
                </div>
              ) : null}
            </ThreadPrimitive.ViewportFooter>
          </ThreadPrimitive.Viewport>
        </ThreadPrimitive.Root>
      </section>
    </AssistantRuntimeProvider>
  );
}
