import { useEffect, useRef, useState } from "react";
import "../jiraAgent/skillUpload.css";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { SkillDiff, SkillService } from "../jiraAgent/SkillPackage";
import { applySkill, previewSkill, uploadSkill, skillUpdates, skillBackup, reconcileSkill, saveSkillFile, type SkillPreview, type SkillUpdate } from "../jiraAgent/skillPackagesApi";
import type { AgentConnection } from "../jiraAgent/jiraAgentApi";

export function SkillUpdateDialog({ group, connection, candidateId = "", onClose }: {
  group: string;
  connection?: AgentConnection;
  candidateId?: string;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [service, setService] = useState(connection ? `${connection.executor_backend}:${connection.connection_id}` : "");
  const [upload, setUpload] = useState("");
  const [file, setFile] = useState<File>();
  const [preview, setPreview] = useState<SkillPreview>();
  const [records, setRecords] = useState<SkillUpdate[]>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [confirmed, setConfirmed] = useState(false);

  const [backend, cid = ""] = service.split(":");
  const target = { agent_group: group, executor_backend: backend, connection_id: cid };

  useEffect(() => {
    const previous = document.activeElement;
    dialog.current?.showModal();
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);

  async function check() {
    setBusy("preview");
    setError("");
    setPreview(undefined);
    setConfirmed(false);
    setNotice("");
    try {
      const id = file ? (upload || (await uploadSkill(group, file)).id) : "";
      setUpload(id);
      setPreview(await previewSkill(target, id, file ? "" : candidateId));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy("");
    }
  }

  async function apply() {
    if (!preview || !confirmed) return;
    setBusy("apply");
    setError("");
    try {
      await applySkill(target, upload, file ? "" : candidateId, preview);
      setNotice("Skill 已更新并通过加载检查，新任务使用当前版本。");
      setPreview(undefined);
      setConfirmed(false);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy("");
      setRecords(undefined);
    }
  }

  async function history() {
    setBusy("history");
    setError("");
    try {
      setRecords((await skillUpdates(target)).updates);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy("");
    }
  }

  async function backup(record: SkillUpdate, restore = false) {
    setBusy("backup");
    setError("");
    try {
      const data = await skillBackup(record.id);
      if (restore) {
        setFile(new File([data], "previous-skill.zip"));
        setUpload("");
        setPreview(undefined);
        setConfirmed(false);
        setNotice("已选择更新前版本，请重新预览并确认恢复。");
      } else {
        saveSkillFile(data, "previous-skill.zip");
      }
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy("");
    }
  }

  async function reconcile(record: SkillUpdate) {
    setBusy("reconcile");
    setError("");
    try {
      setRecords((await reconcileSkill(target, record.id)).updates);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy("");
    }
  }

  return (
    <dialog
      ref={dialog}
      className="dialog-card dialog-lg skill-update-dialog"
      onCancel={event => {
        event.preventDefault();
        if (!busy) onClose();
      }}
    >
      <header>
        <h3>更新 Skill</h3>
        <button className="btn ghost sm" disabled={!!busy} onClick={onClose}>关闭</button>
      </header>
      <div className="skill-update-body">
        <p className="muted mt-0">仅更新所选服务知识包，不影响授权与任务文件。</p>
        <SkillService
          group={group}
          value={service}
          disabled={!!busy}
          onChange={value => {
            setService(value);
            setPreview(undefined);
            setRecords(undefined);
            setConfirmed(false);
            setNotice("");
            setError("");
          }}
        />
        {candidateId && !file ? (
          <p>使用已审核提案生成的候选 Skill。</p>
        ) : (
          <div className="skill-upload-file">
            <label className="btn skill-file-picker">
              选择 ZIP
              <input
                type="file"
                aria-label="上传更新 Skill ZIP"
                accept=".zip"
                disabled={!!busy}
                onChange={event => {
                  setFile(event.target.files?.[0]);
                  setUpload("");
                  setPreview(undefined);
                  setConfirmed(false);
                }}
              />
            </label>
            <span>{file?.name || "未选择文件"}</span>
          </div>
        )}
        <button className="btn" disabled={!!busy || (!file && !candidateId)} onClick={() => void check()}>
          {busy === "preview" ? "正在比对…" : "预览更新"}
        </button>
        {preview && (
          <>
            <SkillDiff changes={preview.changes} />
            {!!preview.changes.length && (
              <label className="jira-learning-checkbox">
                <input
                  type="checkbox"
                  checked={confirmed}
                  disabled={!!busy}
                  onChange={event => setConfirmed(event.target.checked)}
                />
                确认更新此服务，共用该项目的其他网站也已空闲，期间不再提交新任务。
              </label>
            )}
          </>
        )}
        {error && <Notice tone="error" className="mt-12 mb-0">{error}</Notice>}
        {notice && <Notice tone="ok" className="mt-12 mb-0">{notice}</Notice>}
        <details className="skill-update-history">
          <summary onClick={() => { if (!records && !busy) void history(); }}>更新记录与备份</summary>
          <button className="btn ghost sm mt-8" disabled={!!busy} onClick={() => void history()}>重新读取</button>
          {records?.length === 0 && <EmptyState compact title="暂无更新记录" />}
          {records?.map(record => (
            <div key={record.id}>
              <p>
                {record.created_at} · {record.created_by} ·{" "}
                {({ succeeded: "已更新", failed: "未更新或已恢复", updating: "更新中", uncertain: "待核对" })[record.status]}
              </p>
              {record.error && <p className="muted">{record.error}</p>}
              <div className="actions">
                <button className="btn ghost sm" disabled={!!busy} onClick={() => void backup(record)}>下载更新前版本</button>
                {record.status === "succeeded" && (
                  <button className="btn ghost sm" disabled={!!busy} onClick={() => void backup(record, true)}>恢复此版本</button>
                )}
                {record.status === "uncertain" && (
                  <button className="btn sm" disabled={!!busy} onClick={() => void reconcile(record)}>核对当前内容</button>
                )}
              </div>
            </div>
          ))}
        </details>
      </div>
      <footer>
        <span className="muted small">检测到任务运行时会拒绝更新；无需重启网站。</span>
        <button
          className="btn primary"
          disabled={!!busy || !preview?.changes.length || !confirmed}
          onClick={() => void apply()}
        >
          {busy === "apply" ? "正在更新…" : "确认更新"}
        </button>
      </footer>
    </dialog>
  );
}
