import "./cicdAgent.css";
import { Notice } from "../../components/Notice";
import { AssistantSidebar } from "./AssistantSidebar";
import { AssistantThreadPane } from "./AssistantThreadPane";
import { useAssistantConversations } from "./useAssistantConversations";

export function CicdAssistantPage() {
  const assistant = useAssistantConversations();

  return (
    <section className="view active cicd-agent-chat-view cicd-agent-v2-view">
      {assistant.error && <Notice tone="error">调用失败：{assistant.error}</Notice>}

      <section className="cicd-agent-chat-shell cicd-agent-v2-shell">
        <AssistantSidebar
          conversations={assistant.conversations}
          activeConversationId={assistant.activeConversationId}
          loadingConversations={assistant.loadingConversations}
          creating={assistant.creating}
          deleting={assistant.deleting}
          sending={assistant.sending}
          slotEntries={assistant.slotEntries}
          onSelect={assistant.setActiveConversationId}
          onNew={() => void assistant.startNewConversation()}
          onDelete={() => void assistant.deleteCurrentConversation()}
        />

        <AssistantThreadPane
          runtime={assistant.runtime}
          activeConversation={assistant.activeConversation}
          messages={assistant.messages}
          loadingMessages={assistant.loadingMessages}
          sending={assistant.sending}
          renaming={assistant.renaming}
          editingTitle={assistant.editingTitle}
          titleDraft={assistant.titleDraft}
          lastAssistantMessageId={assistant.lastAssistantMessageId}
          onTitleDraftChange={assistant.setTitleDraft}
          onStartRename={assistant.startRenameConversation}
          onCancelRename={assistant.cancelRenameConversation}
          onSaveTitle={(event) => void assistant.saveConversationTitle(event)}
          onCopy={(text) => void assistant.copyAssistantText(text)}
          onRegenerate={(messageId) => void assistant.regenerateAssistantMessageById(messageId)}
        />
      </section>
    </section>
  );
}
