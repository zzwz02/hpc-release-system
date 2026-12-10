import { backendLabel } from "./jiraAgentApi";
import { useEffect, useState } from "react";
import { useAuth } from "../../api/AuthContext";
import { isRM } from "../../lib/roles";
import { toast } from "../../lib/toast";
import {
  sendConversationMessage,
  type AgentConversation,
  type UploadLimits,
} from "./jiraAgentApi";
import { AttachmentInput } from "./AttachmentInput";
import {
  RECOVERING_TEXT,
  errorMessage,
  readFiles,
  uploadError,
} from "./jiraAgentFormatters";
import { ModelChoice, type ModelSelection } from "./ModelChoice";

const MODE_LABELS: Record<string, string> = {
  handover: "交单",
  steer: "运行中补充，已直接发给 agent",
  merged: "已合并到排队中的这一轮",
  queued: "新一轮已排队",
};

export function TurnComposer({
  conversation,
  limits,
  onSent,
}: {
  conversation: AgentConversation;
  limits: UploadLimits | undefined;
  onSent: () => void;
}) {
  const { user } = useAuth();
  const savedModel = conversation.latest_turn?.model || "";
  const savedEffort = conversation.latest_turn?.effort || "";
  const savedProvider = conversation.model_provider || "";
  const savedBackend = conversation.executor_backend || "codex";
  const [selection, setSelection] = useState<ModelSelection>({
    executor_backend: savedBackend,
    model_provider: savedProvider,
    model: savedModel,
    effort: savedEffort,
  });
  const [modelChanged, setModelChanged] = useState(false);
  useEffect(() => {
    setSelection({
      executor_backend: savedBackend,
      model_provider: savedProvider,
      model: savedModel,
      effort: savedEffort,
    });
    setModelChanged(false);
  }, [conversation.id, savedBackend, savedProvider, savedModel, savedEffort]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const activeTurn =
    conversation.state === "running" || conversation.state === "queued"
      ? conversation.latest_turn
      : null;
  const [attachments, setAttachments] = useState<File[]>([]);
  const invalid = Boolean(uploadError(attachments, limits));

  const recovering = conversation.phase === "recovering";
  const delivering = conversation.state === "delivering";
  const waitForTurn = conversation.phase === "running" && ["antigravity", "opencode"].includes(savedBackend);
  let placeholder = "补充信息或新的要求，发送后开始新一轮（例如：继续）";
  if (conversation.state === "running") placeholder = "运行中补充信息，会直接发给 agent";
  if (waitForTurn) placeholder = `可先写下补充要求，${backendLabel(savedBackend)} 本轮结束后可以发送`;
  if (conversation.state === "queued") placeholder = "会合并到排队中的这一轮";
  if (recovering) placeholder = RECOVERING_TEXT;
  if (delivering) placeholder = "正在回收文件，完成后可以继续发送";

  async function send() {
    setBusy(true);
    try {
      const files = await readFiles(attachments, limits);
      const response = await sendConversationMessage(conversation.id, {
        text,
        files,
        ...(isRM(user) && !activeTurn && modelChanged ? selection : {}),
      });
      toast.success(MODE_LABELS[response.mode] ?? "已发送");
      setText("");
      setModelChanged(false);
      setAttachments([]);
      onSent();
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="panel">
      <div className="panel-body jira-agent-composer">
        <textarea
          aria-label="补充信息"
          rows={3}
          placeholder={placeholder}
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
        <ModelChoice
          group={conversation.agent_group}
          conversationId={conversation.id}
          value={selection}
          lockProvider
          onChange={(value) => {
            setSelection(value);
            setModelChanged(true);
          }}
          disabled={busy || Boolean(activeTurn) || recovering || delivering}
        />
        <AttachmentInput
          files={attachments}
          onChange={setAttachments}
          limits={limits}
          disabled={busy || recovering || delivering}
        >
          <button
            type="button"
            className="btn primary"
            disabled={busy || recovering || delivering || waitForTurn || !text.trim() || invalid}
            onClick={() => void send()}
          >
            发送
          </button>
        </AttachmentInput>
      </div>
    </div>
  );
}
