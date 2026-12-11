import { useEffect, useRef, useState } from "react";
import { Download, Plus, X } from "lucide-react";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { useBeforeUnloadGuard } from "../../lib/useBeforeUnloadGuard";
import { backendLabel, checkAgentConnection, downloadAgentSkill, listAgentModels, saveAgentConnection, type AgentConnection, type AgentConnectionInput, type AgentConnectionCheck } from "../jiraAgent/jiraAgentApi";

import { SkillUpdateDialog } from "./SkillUpdateDialog";

export function AgentConnections({ group, rows, defaultBackend, defaultConnection, onSaved, purpose = "analysis" }: {
  purpose?: "analysis" | "review";
  group: string;
  rows: AgentConnection[];
  defaultBackend: string;
  defaultConnection: string;
  onSaved: () => Promise<void>;
}) {
  const [editing, setEditing] = useState<AgentConnection | null | undefined>();
  const [updating, setUpdating] = useState<AgentConnection>();
  const [notice, setNotice] = useState("");
  const [downloading, setDownloading] = useState("");
  const [error, setError] = useState("");
  const [checking, setChecking] = useState("");
  const [checked, setChecked] = useState("");

  async function checkAntigravity(row: AgentConnection) {
    setChecking(row.url);
    setChecked("");
    setNotice("");
    setError("");
    try {
      const { models } = await listAgentModels(group, "antigravity", "", row.connection_id);
      if (!models.length) throw new Error("未读取到可用模型");
      setChecked(row.url);
      setNotice(`Antigravity 连接已验证，读到 ${models.length} 个模型。`);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setChecking("");
    }
  }

  async function download(row: AgentConnection) {
    setDownloading(row.id);
    setError("");
    try {
      const data = await downloadAgentSkill(group, row);
      const url = URL.createObjectURL(data);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${group}-${row.executor_backend}-skill.zip`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (cause) {
      setError(`${row.name}：${errorMessage(cause)}`);
    } finally {
      setDownloading("");
    }
  }

  return (
    <section className="platform-card jira-connections" aria-label="服务连接">
      <header className="platform-card-header">
        <h3>服务连接</h3>
        <button className="btn sm" onClick={() => { setNotice(""); setEditing(null); }}>
          <Plus size={15} />
          添加连接
        </button>
      </header>
      {notice && <Notice tone="ok" className="jira-connection-notice">{notice}</Notice>}
      {error && <Notice tone="error" className="jira-connection-notice">{error}</Notice>}
      {rows.length === 0 ? (
        <EmptyState compact title="暂无服务连接" description="点击右上角「添加连接」配置执行服务。" />
      ) : (
        <table>
          <thead>
            <tr>
              <th>名称 / 地址</th>
              <th>最近检查</th>
              <th className="jira-connection-edit-column">连接</th>
              {purpose === "analysis" && <th className="jira-connection-skill-column">Skill</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map(row => (
              <tr key={row.id}>
                <td>
                  <span>{row.name}</span>
                  {row.executor_backend === defaultBackend && row.connection_id === defaultConnection && (
                    <span className="platform-badge accent">默认</span>
                  )}
                  <small>{backendLabel(row.executor_backend)} · {row.url}</small>
                </td>
                <td>
                  {row.updated_at ? (
                    <>
                      <span>检查通过</span>
                      <small>{row.updated_at}</small>
                    </>
                  ) : (
                    <span className="muted">{checked === row.url ? "检查通过" : "未检查"}</span>
                  )}
                </td>
                <td>
                  <div className="jira-connection-actions">
                    {row.editable ? (
                      <button
                        className="btn ghost sm"
                        aria-label={`编辑 ${row.name}`}
                        onClick={() => { setNotice(""); setEditing(row); }}
                      >
                        编辑
                      </button>
                    ) : row.executor_backend === "antigravity" ? (
                      <button
                        className="btn ghost sm"
                        disabled={!!checking}
                        onClick={() => void checkAntigravity(row)}
                      >
                        {checking === row.url ? "检查中…" : "检查连接"}
                      </button>
                    ) : (
                      <span className="muted">配置文件</span>
                    )}
                  </div>
                </td>
                {purpose === "analysis" && (
                  <td>
                    <div className="jira-connection-skill-actions">
                      <button
                        type="button"
                        className="btn ghost sm"
                        disabled={!!downloading}
                        aria-label={`下载 ${row.name} 当前 Skill`}
                        onClick={() => void download(row)}
                      >
                        <Download size={14} />
                        {downloading === row.id ? "正在打包…" : "下载 Skill"}
                      </button>
                      {row.executor_backend === "antigravity" ? (
                        <span className="muted">只读知识包</span>
                      ) : (
                        <button type="button" className="btn sm" onClick={() => setUpdating(row)}>
                          更新 Skill
                        </button>
                      )}
                    </div>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {updating && <SkillUpdateDialog group={group} connection={updating} onClose={() => setUpdating(undefined)} />}
      {editing !== undefined && (
        <ConnectionEditor
          key={editing?.id || "new"}
          group={group}
          purpose={purpose}
          saved={editing}
          onClose={() => setEditing(undefined)}
          onSaved={async () => {
            await onSaved();
            setNotice(editing ? "连接已更新，默认模型保持不变。" : "连接已保存，可在上方选择此服务并保存默认设置。");
            setEditing(undefined);
          }}
        />
      )}
    </section>
  );
}

function ConnectionEditor({ group, purpose, saved, onClose, onSaved }: {
  group: string;
  purpose: "analysis" | "review";
  saved: AgentConnection | null;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const [draft, setDraft] = useState<AgentConnectionInput>({
    executor_backend: saved?.executor_backend === "codex" ? "codex" : "opencode",
    purpose,
    name: saved?.name || "",
    url: saved?.url || "",
    token: "",
    agent: saved?.agent || "",
    workspace_root: saved?.workspace_root || "",
    ssh_key_path: saved?.ssh_key_path || "",
    ca_pem: null,
    revision: saved?.revision || 0,
  });
  const [info, setInfo] = useState<AgentConnectionCheck>();
  const [verified, setVerified] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [customCa, setCustomCa] = useState(saved?.has_custom_ca || false);

  useEffect(() => {
    const previous = document.activeElement;
    dialog.current?.showModal();
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);

  useBeforeUnloadGuard(dirty);

  function update(value: Partial<AgentConnectionInput>) {
    setDraft(previous => ({ ...previous, ...value }));
    setDirty(true);
    setVerified(false);
    setError("");
  }

  function close() {
    if (!busy && (!dirty || window.confirm("连接尚未保存，确定关闭？"))) onClose();
  }

  async function check() {
    if (!form.current?.reportValidity()) return;
    setBusy("check");
    setError("");
    setVerified(false);
    try {
      const response = await checkAgentConnection(group, draft, saved?.id);
      setInfo(response);
      setDraft(value => ({ ...value, agent: response.agent, workspace_root: response.workspace_root }));
      setVerified(true);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy("");
    }
  }

  async function save() {
    if (!verified || !form.current?.reportValidity()) return;
    setBusy("save");
    setError("");
    try {
      await saveAgentConnection(group, draft, saved?.id);
      setDirty(false);
      setDraft(value => ({ ...value, token: "" }));
      await onSaved();
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy("");
    }
  }

  return (
    <dialog
      ref={dialog}
      className="dialog-card jira-connection-dialog"
      aria-labelledby="jira-connection-title"
      onCancel={event => {
        event.preventDefault();
        close();
      }}
    >
      <header className="platform-card-header">
        <h3 id="jira-connection-title">{saved ? "编辑服务连接" : "添加服务连接"}</h3>
        <button className="btn ghost sm" aria-label="关闭连接设置" disabled={!!busy} onClick={close}>
          <X size={18} />
        </button>
      </header>
      <form ref={form} onSubmit={event => { event.preventDefault(); void save(); }}>
        <fieldset className="jira-connection-fields" disabled={!!busy}>
          <label>
            后端
            <select
              aria-label="连接后端"
              value={draft.executor_backend}
              disabled={!!saved}
              onChange={event => {
                setInfo(undefined);
                setCustomCa(false);
                update({ executor_backend: event.target.value === "codex" ? "codex" : "opencode", agent: "", token: "", ca_pem: "" });
              }}
            >
              <option value="opencode">OpenCode</option>
              <option value="codex">Codex</option>
            </select>
          </label>
          <label>
            名称
            <input
              className="input"
              required
              maxLength={80}
              value={draft.name}
              onChange={event => update({ name: event.target.value })}
              placeholder="例如：学习与初评服务"
            />
          </label>
          <label>
            服务 URL
            <input
              className="input"
              required
              type="url"
              maxLength={2048}
              readOnly={!!saved}
              value={draft.url}
              onChange={event => update({ url: event.target.value })}
              placeholder={draft.executor_backend === "codex" ? "ws://host:4510" : "https://opencode.example.com"}
            />
            {saved && <small>更换服务地址请添加新连接。</small>}
          </label>
          <label>
            Token
            <input
              required={!saved}
              type="password"
              autoComplete="new-password"
              value={draft.token}
              onChange={event => update({ token: event.target.value })}
              placeholder={saved ? "已设置；留空保留原 Token" : "填写服务访问 Token"}
            />
          </label>
          {draft.executor_backend !== "opencode" && (
            <label>
              工作目录
              <input
                className="input"
                required
                value={draft.workspace_root}
                onChange={event => update({ workspace_root: event.target.value })}
                placeholder="服务上的绝对路径"
              />
            </label>
          )}
          <div className="platform-footer-actions">
            <button type="button" className="btn" onClick={() => void check()}>
              {busy === "check" ? "检查中…" : info ? "重新检查" : "检查连接"}
            </button>
            {verified && <span className="platform-saved" role="status">检查通过，已读取模型列表</span>}
          </div>
          {error && <Notice tone="error" className="m-0">{error}</Notice>}
          {draft.executor_backend === "opencode" && (info || saved) && (
            <>
              <label>
                Agent
                <select aria-label="Agent" required value={draft.agent} onChange={event => update({ agent: event.target.value })}>
                  <option value="">请选择</option>
                  {(info?.agents || [saved?.agent || ""]).filter(Boolean).map(agent => <option key={agent}>{agent}</option>)}
                </select>
              </label>
              <label>
                任务目录
                <input
                  className="input"
                  required
                  value={draft.workspace_root}
                  onChange={event => update({ workspace_root: event.target.value })}
                />
              </label>
              <p className="platform-help m-0">
                {purpose === "analysis" ? "使用该服务已有的知识包和执行机器授权。" : "在独立任务目录中读取材料，不执行问题复现。"}
              </p>
            </>
          )}
          {(purpose === "analysis" || draft.executor_backend === "opencode") && (
            <details>
              <summary>高级设置</summary>
              {purpose === "analysis" && (
                <label>
                  SSH 密钥路径
                  <input
                    className="input"
                    value={draft.ssh_key_path}
                    onChange={event => update({ ssh_key_path: event.target.value })}
                    placeholder="留空不启用自填机器公钥上传"
                  />
                </label>
              )}
              {draft.executor_backend === "opencode" && (
                <>
                  <label>
                    证书信任
                    <select
                      value={customCa ? "custom" : "system"}
                      onChange={event => {
                        setCustomCa(event.target.value === "custom");
                        update({ ca_pem: event.target.value === "custom" ? null : "" });
                      }}
                    >
                      <option value="system">使用网站已有证书信任</option>
                      <option value="custom">补充 CA 证书</option>
                    </select>
                  </label>
                  {customCa && (
                    <label>
                      CA 证书
                      <input
                        type="file"
                        accept=".pem,.crt"
                        required={!saved?.has_custom_ca && !draft.ca_pem}
                        onChange={event => {
                          const file = event.target.files?.[0];
                          setVerified(false);
                          if (!file) { update({ ca_pem: null }); return; }
                          if (file.size > 128 * 1024) {
                            setError("CA 证书不能超过 128 KiB");
                            event.target.value = "";
                            return;
                          }
                          void file.text().then(text => update({ ca_pem: text })).catch(() => setError("无法读取证书文件"));
                        }}
                      />
                      {saved?.has_custom_ca && <small>已保存证书；不选择文件则保留原证书。</small>}
                    </label>
                  )}
                </>
              )}
            </details>
          )}
        </fieldset>
        <footer className="platform-card-footer">
          <span className="platform-help">保存连接不会切换默认服务。</span>
          <div className="platform-footer-actions">
            <button type="button" className="btn" disabled={!!busy} onClick={close}>取消</button>
            <button
              type="submit"
              className="btn primary"
              disabled={!!busy || !verified || (draft.executor_backend === "opencode" && !draft.agent) || !draft.workspace_root}
            >
              {busy === "save" ? "正在保存…" : "保存连接"}
            </button>
          </div>
        </footer>
      </form>
    </dialog>
  );
}
