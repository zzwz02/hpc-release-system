import { useEffect, useState, type FormEvent } from "react";
import { Plus, RefreshCw } from "lucide-react";
import { apiFetch, apiGet, apiPost } from "../../api/http";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { errorMessage } from "../../lib/errorMessage";

type ModelOption = {
  id: string;
  name: string;
  provider_id: string;
  variants: string[];
  context_limit?: number;
  output_limit?: number;
};
type ModelCatalog = { version?: string; models: ModelOption[] };
type Profile = {
  id: string;
  name: string;
  engine: "codex" | "opencode";
  revision: number;
  enabled: boolean;
  model: string;
  timeout_seconds: number;
  base_url?: string;
  variant?: string;
  workdir?: string;
  has_api_key: boolean;
  checked_revision?: number;
  check?: { ok: boolean; message: string; models?: { id: string; variants: string[] }[] };
};
type Registry = {
  default_agent_id: string;
  selection_revision: number;
  active: { agent_name: string; revision: number; model: string; variant?: string };
  agents: Profile[];
};
type Draft = {
  id?: string;
  expected_revision?: number;
  name: string;
  engine: "codex" | "opencode";
  enabled: boolean;
  model: string;
  timeout_seconds: number;
  base_url: string;
  api_key: string;
  variant: string;
  workdir: string;
};

const fresh = (): Draft => ({
  name: "",
  engine: "opencode",
  enabled: true,
  model: "",
  timeout_seconds: 600,
  base_url: "",
  api_key: "",
  variant: "",
  workdir: "/home/opencode/workspace",
});
const path = "/api/cicd-agent/repro-agents";

export function ReproAgents() {
  const [data, setData] = useState<Registry>();
  const [draft, setDraft] = useState<Draft>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [history, setHistory] = useState<{ action: string; actor: string; at: string }[]>();
  const [catalog, setCatalog] = useState<ModelCatalog>();
  const [readingModels, setReadingModels] = useState(false);
  const [modelNotice, setModelNotice] = useState("");
  const [deleting, setDeleting] = useState<Profile>();

  const selectedModel = catalog?.models.find(m => m.id === draft?.model);
  const existingProfile = data?.agents.find(p => p.id === draft?.id);
  const editingDefault = !!draft?.id && data?.default_agent_id === draft.id;
  const canReuseKey = !!existingProfile?.has_api_key
    && existingProfile.base_url === draft?.base_url.trim().replace(/\/+$/, "");
  const canReadModels = !!draft?.base_url.trim() && !!draft?.workdir.trim()
    && (!!draft?.api_key.trim() || canReuseKey);
  const modelReady = !!selectedModel && (!draft?.variant || selectedModel.variants.includes(draft.variant));

  const refresh = async () => setData(await apiGet<Registry>(path));

  useEffect(() => {
    void refresh().catch(e => setError(errorMessage(e)));
  }, []);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (e) {
      setError(errorMessage(e, "操作失败，请刷新重试"));
    } finally {
      setBusy(false);
    }
  }

  function edit(p: Profile) {
    setDeleting(undefined);
    setHistory(undefined);
    setNotice("");
    setError("");
    setCatalog(undefined);
    setModelNotice("");
    setDraft({
      id: p.id,
      expected_revision: p.revision,
      name: p.name,
      engine: p.engine,
      enabled: p.enabled,
      model: p.model,
      timeout_seconds: p.timeout_seconds,
      base_url: p.base_url ?? "",
      api_key: "",
      variant: p.variant ?? "",
      workdir: p.workdir ?? "/home/opencode/workspace",
    });
  }

  function change<K extends keyof Draft>(key: K, value: Draft[K]) {
    if (["base_url", "api_key", "workdir"].includes(key)) {
      setCatalog(undefined);
      setModelNotice("");
      setError("");
    }
    setDraft(d => (d ? { ...d, [key]: value, ...(key === "model" ? { variant: "" } : {}) } : d));
  }

  async function readModels() {
    if (!draft) return;
    setReadingModels(true);
    setCatalog(undefined);
    setModelNotice("");
    try {
      await run(async () => {
        const result = await apiPost<ModelCatalog>(`${path}/discover-models`, {
          base_url: draft.base_url.trim(),
          api_key: draft.api_key,
          workdir: draft.workdir,
          ...(draft.id ? { agent_id: draft.id, expected_revision: draft.expected_revision } : {}),
        });
        if (!result.models.length) {
          throw new Error("实例未返回可选模型，请先在 OpenCode 中配置模型。");
        }
        const selected = result.models.find(m => m.id === draft.model);
        const variant = selected?.variants.includes(draft.variant) ? draft.variant : "";
        const changed = !!draft.model && (!selected || variant !== draft.variant);
        setCatalog(result);
        setDraft({ ...draft, model: selected?.id ?? "", variant });
        setModelNotice(
          `已读取 ${result.models.length} 个模型，请选择模型和参数预设。`
          + (changed ? " 原模型或 Variant 已不可用，请重新选择后保存。" : ""),
        );
      });
    } finally {
      setReadingModels(false);
    }
  }

  function save(e: FormEvent) {
    e.preventDefault();
    if (!draft) return;
    if (draft.engine === "opencode" && !modelReady) {
      setError("请先读取实例模型并完成选择。");
      return;
    }
    void run(async () => {
      const { id, ...body } = draft;
      await apiFetch(path + (id ? `/${id}` : ""), {
        method: id ? "PUT" : "POST",
        body: JSON.stringify({ ...body, expected_selection_revision: data?.selection_revision }),
      });
      setDraft(undefined);
      const updated = await apiGet<Registry>(path);
      setData(updated);
      if (id && updated.default_agent_id === id) {
        const saved = updated.agents.find(p => p.id === id);
        if (!saved || updated.active.revision !== saved.revision) {
          throw new Error("配置已保存但尚未生效，请确认 CICD backend 已更新到支持保存即生效的版本。");
        }
        setNotice(`配置已保存并生效，新发起的失败分析使用 ${updated.active.model || "运行时默认模型"}。已有任务保留原配置。`);
      } else {
        setNotice("配置已保存。此 Agent 当前未使用，如需切换，请检查连接后设为默认。");
      }
    });
  }

  return (
    <>
      <PageHeader
        headingLevel={2}
        title="失败分析"
        subtitle="配置构建失败分析使用的 Codex / OpenCode Agent，切换仅对新任务生效"
        className="platform-section-heading"
      />
      {error && !draft && <Notice tone="error">{error}</Notice>}
      {notice && <Notice tone="ok">{notice}</Notice>}
      <article className="platform-card">
        <header className="platform-card-header">
          <div>
            <h3>诊断 Agent</h3>
            <p className="num">
              {data
                ? `当前生效：${data.active.agent_name} · ${data.active.model || "运行时默认模型"}${data.active.variant ? ` · ${data.active.variant}` : ""} · v${data.active.revision}`
                : "正在加载配置…"}
            </p>
          </div>
          <div className="platform-footer-actions">
            <button className="btn sm" disabled={busy || !!draft} onClick={() => void run(refresh)}>
              <RefreshCw size={14} />
              刷新
            </button>
            <button
              className="btn primary sm"
              disabled={busy || !!draft || !data}
              onClick={() => {
                setDraft(fresh());
                setDeleting(undefined);
                setHistory(undefined);
                setCatalog(undefined);
                setModelNotice("");
                setError("");
                setNotice("");
              }}
            >
              <Plus size={14} />
              新增 Agent
            </button>
          </div>
        </header>
        <div className="platform-card-body repro-agent-list">
          {data && data.agents.length === 0 && (
            <EmptyState compact title="暂无诊断 Agent" description="点击右上角「新增 Agent」创建配置。" />
          )}
          {data?.agents.map(p => (
            <section key={p.id} className="repro-agent-row" aria-label={p.name}>
              <div>
                <div className="repro-agent-title">
                  <strong>{p.name}</strong>
                  <span className="platform-badge neutral">{p.engine === "opencode" ? "OpenCode" : "Codex"}</span>
                  {data.default_agent_id === p.id && (
                    <span className="platform-badge accent">当前使用</span>
                  )}
                  {data.default_agent_id === p.id && data.active.revision !== p.revision && (
                    <span className="platform-badge preview">有未应用的旧版修改，请编辑后保存</span>
                  )}
                  {!p.enabled && <span className="platform-badge preview">已停用</span>}
                </div>
                <p>
                  {p.model || "运行时默认模型"}
                  {p.engine === "opencode" && ` · Variant：${p.variant || "默认"}`} · 配置 v{p.revision} · 超时 {p.timeout_seconds} 秒
                </p>
                {p.base_url && <p className="repro-config-url">{p.base_url}</p>}
                <small className="muted">
                  {p.checked_revision === p.revision && p.check
                    ? `${p.check.ok ? "检查通过" : "检查失败"}：${p.check.message}`
                    : "当前版本尚未检查"}
                </small>
              </div>
              <div className="platform-footer-actions">
                <button className="btn sm" disabled={busy || !!draft} onClick={() => edit(p)}>编辑</button>
                <button
                  className="btn sm"
                  disabled={busy || !!draft || !p.enabled}
                  onClick={() => void run(async () => {
                    await apiPost(`${path}/${p.id}/check`, { expected_revision: p.revision });
                    await refresh();
                  })}
                >
                  检查连接
                </button>
                <button
                  className="btn primary sm"
                  disabled={
                    busy || !!draft || !p.enabled || !p.check?.ok || p.checked_revision !== p.revision
                    || data.default_agent_id === p.id
                  }
                  onClick={() => void run(async () => {
                    await apiPost(`${path}/${p.id}/select`, {
                      expected_revision: p.revision,
                      expected_selection_revision: data.selection_revision,
                    });
                    await refresh();
                    setNotice("默认 Agent 已更新，仅新建分析任务使用此版本。");
                  })}
                >
                  {data.default_agent_id === p.id ? "正在使用" : "设为默认"}
                </button>
                <button
                  className="btn ghost sm"
                  disabled={busy || !!draft}
                  onClick={() => void run(async () => setHistory(await apiGet(`${path}/${p.id}/history`)))}
                >
                  变更记录
                </button>
                <button
                  className="btn ghost sm"
                  disabled={busy || !!draft || data.default_agent_id === p.id}
                  title={data.default_agent_id === p.id ? "请先切换默认 Agent，再删除" : "删除平台配置，保留历史分析"}
                  onClick={() => {
                    setDeleting(p);
                    setHistory(undefined);
                    setError("");
                    setNotice("");
                  }}
                >
                  删除
                </button>
              </div>
            </section>
          ))}
        </div>
        <footer className="platform-card-footer">
          <small className="platform-help">删除配置会保留历史分析与远端实例。删除默认项前，请先切换默认 Agent。</small>
        </footer>
      </article>

      {deleting && (
        <section className="platform-card" aria-label="删除 Agent 确认">
          <header className="platform-card-header">
            <h3>删除 Agent 配置</h3>
          </header>
          <div className="platform-card-body">
            <p className="m-0">确认删除「{deleting.name}」？历史任务继续保留原模型、凭据快照和报告，远端 OpenCode 实例不受影响。</p>
          </div>
          <footer className="platform-card-footer">
            <span />
            <div className="platform-footer-actions">
              <button className="btn" disabled={busy} onClick={() => setDeleting(undefined)}>取消删除</button>
              <button
                className="btn danger"
                disabled={busy}
                onClick={() => void run(async () => {
                  await apiFetch(`${path}/${deleting.id}`, {
                    method: "DELETE",
                    body: JSON.stringify({ expected_revision: deleting.revision }),
                  });
                  setDeleting(undefined);
                  setHistory(undefined);
                  await refresh();
                  setNotice("Agent 配置已删除，历史分析及远端实例保留。");
                })}
              >
                确认删除
              </button>
            </div>
          </footer>
        </section>
      )}

      {draft && (
        <form className="platform-card repro-agent-editor" onSubmit={save} aria-label="编辑诊断 Agent">
          <header className="platform-card-header">
            <h3>{draft.id ? "编辑 Agent" : "新增 Agent"}</h3>
          </header>
          <fieldset disabled={busy} className="platform-card-body platform-form-fields">
            <label>
              名称
              <input
                className="input"
                required
                maxLength={100}
                value={draft.name}
                onChange={e => change("name", e.target.value)}
                placeholder="例如 OpenCode GLM-5.3"
              />
            </label>
            <label>
              引擎
              <select
                className="input"
                disabled={!!draft.id}
                value={draft.engine}
                onChange={e => {
                  setDraft({ ...fresh(), name: draft.name, engine: e.target.value as Draft["engine"] });
                  setCatalog(undefined);
                  setModelNotice("");
                  setError("");
                }}
              >
                <option value="codex">Codex · Worker 本地</option>
                <option value="opencode">OpenCode · 远端实例</option>
              </select>
              {draft.id && <small className="platform-help">更换引擎请新增；模型与 Variant 可直接修改。</small>}
            </label>

            {draft.engine === "opencode" && (
              <>
                <div className="repro-form-step">
                  <strong>1. 连接实例</strong>
                  <span>填写地址与密钥，读取可选模型</span>
                </div>
                <div className="repro-form-field">
                  <label htmlFor="repro-base-url">服务地址</label>
                  <input
                    id="repro-base-url"
                    className="input"
                    type="url"
                    required
                    value={draft.base_url}
                    onChange={e => change("base_url", e.target.value)}
                    placeholder="https://opencode-实例域名"
                    aria-describedby="repro-url-help"
                  />
                  <small id="repro-url-help" className="platform-help">填写 AI Factory 助手 HTTPS 地址（不含聊天页面路径）。</small>
                </div>
                <div className="repro-form-field">
                  <label htmlFor="repro-api-key">API Key</label>
                  <input
                    id="repro-api-key"
                    className="input"
                    type="password"
                    autoComplete="new-password"
                    value={draft.api_key}
                    onChange={e => change("api_key", e.target.value)}
                    placeholder={draft.id ? "留空保留；更换地址须重新填写" : "填写 AI Factory 平台 API Key"}
                    aria-describedby="repro-key-help"
                  />
                  <small id="repro-key-help" className="platform-help">
                    在 AI Factory「设置 → API 访问密钥」创建。{canReuseKey ? "留空可复用原密钥。" : "新增或更换地址需填写。"}
                  </small>
                </div>
                <details className="repro-connection-options">
                  <summary>更多连接选项</summary>
                  <label>
                    工作目录
                    <input className="input" required value={draft.workdir} onChange={e => change("workdir", e.target.value)} />
                  </label>
                  <p className="platform-help">远端实例工作目录，一般保留默认值。</p>
                </details>
                <div className="repro-model-discovery">
                  <button
                    className="btn"
                    type="button"
                    disabled={busy || !canReadModels}
                    onClick={() => void readModels()}
                  >
                    {readingModels ? "正在读取模型…" : "读取模型"}
                  </button>
                  <span className="platform-help">仅查询模型列表，不保存或切换配置。</span>
                </div>
                {modelNotice && (
                  <Notice tone="ok" className="repro-model-notice m-0">{modelNotice}</Notice>
                )}
                <div className="repro-form-step">
                  <strong>2. 选择模型</strong>
                  <span>完整模型 ID 由系统填写</span>
                </div>
                <div className="repro-form-field">
                  <label htmlFor="repro-model">模型</label>
                  <select
                    id="repro-model"
                    className="input"
                    required
                    disabled={!catalog}
                    value={draft.model}
                    onChange={e => change("model", e.target.value)}
                    aria-describedby="repro-model-help"
                  >
                    <option value="">{catalog ? "请选择模型" : "请先读取模型"}</option>
                    {!catalog && draft.model && <option value={draft.model}>当前配置：{draft.model}</option>}
                    {Array.from(new Set(catalog?.models.map(m => m.provider_id))).map(provider => (
                      <optgroup key={provider} label={provider}>
                        {catalog?.models
                          .filter(m => m.provider_id === provider)
                          .map(m => <option key={m.id} value={m.id}>{m.name}</option>)}
                      </optgroup>
                    ))}
                  </select>
                  <small id="repro-model-help" className="platform-help">
                    {selectedModel ? `完整模型 ID：${selectedModel.id}` : "读取后从列表选择。"}
                  </small>
                  {selectedModel?.output_limit && (
                    <small className="platform-help">
                      实例生成上限：{selectedModel.output_limit.toLocaleString()} token（推理与正文合计）；由 OpenCode 实例配置。
                    </small>
                  )}
                </div>
                <div className="repro-form-field">
                  <label htmlFor="repro-variant">模型 Variant（可选）</label>
                  <select
                    id="repro-variant"
                    className="input"
                    disabled={!selectedModel || !selectedModel.variants.length}
                    value={draft.variant}
                    onChange={e => change("variant", e.target.value)}
                    aria-describedby="repro-variant-help"
                  >
                    <option value="">默认（不指定 Variant）</option>
                    {!catalog && draft.variant && <option value={draft.variant}>当前配置：{draft.variant}</option>}
                    {selectedModel?.variants.map(v => <option key={v} value={v}>{v}</option>)}
                  </select>
                  <small id="repro-variant-help" className="platform-help">
                    {!catalog
                      ? "先点击「读取模型」获取可选 Variant。"
                      : selectedModel && !selectedModel.variants.length
                        ? "实例未提供 Variant（需先在 OpenCode 配置，如 cicd-low）。"
                        : "同模型参数预设，切换模型后会重置。"}
                  </small>
                </div>
              </>
            )}

            {draft.engine === "codex" && (
              <label>
                模型
                <input
                  className="input"
                  value={draft.model}
                  onChange={e => change("model", e.target.value)}
                  placeholder="留空使用运行时默认模型"
                />
              </label>
            )}
            <label>
              单次模型请求超时（秒）
              <input
                className="input"
                type="number"
                required
                min={30}
                max={1800}
                value={draft.timeout_seconds}
                onChange={e => change("timeout_seconds", Number(e.target.value))}
              />
            </label>
            <label>
              <input type="checkbox" checked={draft.enabled} onChange={e => change("enabled", e.target.checked)} />
              启用此配置
            </label>
            {error && <Notice tone="error" className="repro-form-wide m-0">{error}</Notice>}
            <p className="platform-help repro-form-wide m-0">
              {editingDefault
                ? "当前正在使用此 Agent。保存时自动检查连接，通过后立即用于新任务；失败则保留原配置，已有任务不变。"
                : "此 Agent 当前未使用。保存后如需切换，请检查连接再设为默认。"}
              {" 单次请求超时不含源码准备与构建，多轮请求分别计时。"}
              {draft.engine === "opencode" && " 超时、空回复或 JSON 格式错误最多重试一次；达到生成上限时保留进度。"}
            </p>
          </fieldset>
          <footer className="platform-card-footer">
            <span />
            <div className="platform-footer-actions">
              <button
                className="btn"
                type="button"
                disabled={busy}
                onClick={() => {
                  setDraft(undefined);
                  setCatalog(undefined);
                  setError("");
                }}
              >
                取消
              </button>
              <button
                className="btn primary"
                type="submit"
                disabled={busy || (draft.engine === "opencode" && !modelReady)}
              >
                {busy && !readingModels ? "保存中…" : "保存"}
              </button>
            </div>
          </footer>
        </form>
      )}

      {history && (
        <article className="platform-card">
          <header className="platform-card-header">
            <h3>最近变更</h3>
            <button className="btn ghost sm" onClick={() => setHistory(undefined)}>关闭</button>
          </header>
          <div className="platform-card-body">
            {history.length ? (
              history.map((h, i) => (
                <p key={i} className="num">
                  {h.at} · {h.actor} · {{ save: "保存配置", check: "连接检查", apply: "保存生效", select: "设为默认", delete: "删除配置" }[h.action] ?? h.action}
                </p>
              ))
            ) : (
              <EmptyState compact title="暂无变更记录" />
            )}
          </div>
        </article>
      )}
    </>
  );
}
