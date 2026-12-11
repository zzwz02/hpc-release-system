import { useState } from "react";
import { useAuth } from "../../api/AuthContext";
import { Notice } from "../../components/Notice";
import { confirmDialog } from "../../lib/confirm";
import { errorMessage } from "../../lib/errorMessage";
import { isRM } from "../../lib/roles";
import { toast } from "../../lib/toast";
import { ExecutionPreflightDialog } from "./ExecutionPreflightDialog";
import {
  executionRequestId,
  handoverIssue,
  type ExecutionConfig,
  type ExecutionSubmission,
  type IssuePreview,
} from "./jiraAgentApi";
import { AttachmentInput } from "./AttachmentInput";
import {
  RECOVERING_TEXT,
  readFiles,
  uploadError,
} from "./jiraAgentFormatters";
import { MachineChoice } from "./MachineChoice";
import { ModelChoice, type ModelSelection } from "./ModelChoice";

export function HandoverModal({
  preview,
  onCreated,
}: {
  preview: IssuePreview;
  onCreated: (id: string) => void;
}) {
  const { user } = useAuth();
  const [selection, setSelection] = useState<ModelSelection>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [machine, setMachine] = useState<ExecutionConfig | null>(null);
  const [uploading, setUploading] = useState(false);
  const [attachments, setAttachments] = useState<File[]>([]);
  const invalid = Boolean(uploadError(attachments, preview.upload_limits));
  const recovering = Boolean(preview.open_conversation?.recovering);
  const disabled = !preview.can_handover;

  async function submit() {
    if (invalid) return;
    const open = preview.open_conversation;
    if (
      open &&
      !(await confirmDialog({
        title: "交给 agent",
        body: open.owner_is_assignee
          ? "当前对话将结束并变为只读（运行中会先中断），新对话使用新的 agent 会话和工作目录。确认交给 agent？"
          : `现有对话属于 ${open.owner}，将结束并新建对话。确认交给 agent？`,
        confirmText: "交给 agent",
      }))
    ) {
      return;
    }
    if (machine?.mode === "custom") {
      setUploading(true);
      return;
    }
    try {
      await handover({
        preflight_id: "",
        request_id: executionRequestId(),
        acknowledged_issue_ids: [],
      });
    } catch (error) {
      toast.error(errorMessage(error));
    }
  }

  async function handover(submission: ExecutionSubmission) {
    setBusy(true);
    try {
      const files = await readFiles(attachments, preview.upload_limits);
      const result = await handoverIssue({
        ...(isRM(user) ? selection : {}),
        issue_key: preview.issue.key,
        note: note.trim(),
        files,
        new_conversation: true,
        ...submission,
      });
      setUploading(false);
      toast.success("已交给 agent，进入排队");
      onCreated(result.conversation.id);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="panel">
      <div className="panel-body jira-agent-composer">
        <textarea
          aria-label="交单说明"
          rows={3}
          placeholder="交单说明（可选），例如验收标准"
          value={note}
          disabled={disabled || busy || uploading}
          onChange={(event) => setNote(event.target.value)}
        />
        <ModelChoice
          group={preview.agent_group}
          value={selection}
          onChange={setSelection}
          disabled={disabled || busy || uploading}
        />
        <MachineChoice
          auth={user}
          agentGroup={preview.agent_group}
          disabled={disabled || busy || uploading}
          onChange={setMachine}
        />
        <AttachmentInput
          files={attachments}
          onChange={setAttachments}
          limits={preview.upload_limits}
          disabled={disabled || busy || uploading || recovering}
        >
          <button
            type="button"
            className="btn primary"
            disabled={busy || disabled || recovering || uploading || machine === null || invalid}
            onClick={() => void submit()}
          >
            交给 agent
          </button>
        </AttachmentInput>
        {recovering && <Notice tone="warn" className="mb-0">{RECOVERING_TEXT}</Notice>}
      </div>
      {uploading && machine?.mode === "custom" && (
        <ExecutionPreflightDialog
          key={selection.executor_backend}
          auth={user}
          executorBackend={selection.executor_backend}
          agentGroup={preview.agent_group}
          execution={machine}
          context={{ kind: "jira", issue_key: preview.issue.key }}
          onReady={handover}
          onClose={() => setUploading(false)}
        />
      )}
    </div>
  );
}
