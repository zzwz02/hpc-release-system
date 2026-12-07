import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { ModelChoice, type ModelSelection } from "../jiraAgent/ModelChoice";
import { listAgentConnections, listAgentModelDefaults, saveAgentModelDefaults, type AgentModelDefaults } from "../jiraAgent/jiraAgentApi";
import { ReviewDefaults } from "./ReviewDefaults";
import { AgentConnections } from "./AgentConnections";

export function JiraAgentDefaults() {
  const { user } = useAuth();
  const query = useQuery({ queryKey: queryKeys.jiraAgent.modelDefaultsRoot(user),
    queryFn: listAgentModelDefaults, staleTime: 0, refetchOnMount: "always" });
  const [dirty, setDirty] = useState(false);
  const [purpose, setPurpose] = useState<"analysis" | "learning" | "evaluation">("analysis");
  const [group, setGroup] = useState("");
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState("");
  const selected = query.data?.groups.find(item => item.agent_group === group) || query.data?.groups[0];
  return <div>
    <div className="platform-section-heading"><h2>Jira agent</h2><p>管理执行服务和各类任务的默认模型。</p></div>
    <div className="jira-purpose-tabs" role="tablist" aria-label="任务类型">{([["analysis", "问题分析"], ["learning", "知识学习"], ["evaluation", "AI 初评"]] as const).map(([id, title]) => <button key={id} role="tab" aria-selected={purpose === id} onClick={() => { if (id !== purpose && (!dirty || window.confirm("设置尚未保存，确定切换？"))) { setDirty(false); setPurpose(id); setNotice(""); } }}>{title}</button>)}</div>
    {query.isPending && <p className="muted">正在读取配置…</p>}
    {query.isError && <div className="platform-error" role="alert">{String(query.error)}
      <button className="btn sm" onClick={() => void query.refetch()}>重试</button></div>}
    {query.data?.groups.length === 0 && <p className="platform-notice">尚未配置 Jira agent 分析组。</p>}
    {notice && <p className="platform-saved" role="status">{notice}</p>}
    {purpose !== "analysis" && (query.data?.groups.length || 0) > 1 && <label>分析组 <select value={selected?.agent_group} onChange={event => { if (!dirty || window.confirm("设置尚未保存，确定切换？")) { setDirty(false); setGroup(event.target.value); } }}>{query.data?.groups.map(item => <option key={item.agent_group} value={item.agent_group}>{item.display_name}</option>)}</select></label>}
    {selected && purpose !== "analysis" && <ReviewDefaults key={`${selected.agent_group}:${purpose}`} group={selected.agent_group} purpose={purpose} onDirty={setDirty} />}
    {selected && purpose === "analysis" && <DefaultsForm key={`${user?.username}:${selected.agent_group}:${selected.revision}:${version}`}
      saved={selected} onDirty={setDirty} groups={query.data?.groups || []} onGroup={value => { setGroup(value); setNotice(""); }}
      onReload={async () => { const result = await query.refetch(); if (result.error) throw result.error; setVersion(value => value + 1); }}
      onSaved={() => setNotice("已保存，新任务将使用此配置。")} onEdit={() => setNotice("")} />}
  </div>;
}

function DefaultsForm({ saved, groups, onGroup, onReload, onSaved, onEdit, onDirty }: {
  saved: AgentModelDefaults; groups: AgentModelDefaults[]; onGroup: (group: string) => void; onReload: () => Promise<unknown>;
  onSaved: () => void; onEdit: () => void; onDirty: (dirty: boolean) => void;
}) {
  const { user } = useAuth();
  const cache = useQueryClient();
  const connections = useQuery({ queryKey: queryKeys.jiraAgent.connections(user, saved.agent_group),
    queryFn: () => listAgentConnections(saved.agent_group), staleTime: 0, refetchOnMount: "always" });
  const [connectionId, setConnectionId] = useState(saved.connection_id || "");
  const [selection, setSelection] = useState<ModelSelection>({ executor_backend: saved.executor_backend,
    model_provider: saved.model_provider, model: saved.model, effort: saved.effort });
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => { onDirty(dirty); return () => onDirty(false); }, [dirty, onDirty]);
  useEffect(() => {
    if (!dirty) return;
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    const navigate = (event: MouseEvent) => {
      const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
      if (link && !event.ctrlKey && !event.metaKey && link.getAttribute("target") !== "_blank"
          && !window.confirm("默认模型尚未保存，确定离开？")) {
        event.preventDefault(); event.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", unload);
    document.addEventListener("click", navigate, true);
    return () => { window.removeEventListener("beforeunload", unload); document.removeEventListener("click", navigate, true); };
  }, [dirty]);
  async function save() {
    setBusy(true); setError(""); onEdit();
    try {
      await saveAgentModelDefaults(saved.agent_group, { ...selection,
        executor_backend: selection.executor_backend || saved.executor_backend, connection_id: connectionId, revision: saved.revision });
      setDirty(false); onSaved();
      await Promise.all([
        queryKeys.jiraAgent.modelsRoot(user),
        queryKeys.jiraAgent.executorsRoot(user),
        queryKeys.jiraAgent.defaultModelRoot(user),
      ].map(queryKey => cache.invalidateQueries({ queryKey })));
      await onReload();
    } catch (cause) { setError(String(cause)); }
    finally { setBusy(false); }
  }
  const service = `${selection.executor_backend}:${connectionId}`;
  return <><form className="platform-card jira-defaults" aria-label="Jira agent 默认模型" onSubmit={event => { event.preventDefault(); void save(); }}>
    <header className="platform-card-header"><div><h3>默认模型</h3><p>已有对话及已提交的测试继续使用原配置。</p></div>
      {groups.length > 1 ? <label>分析组 <select aria-label="分析组" value={saved.agent_group} disabled={busy}
        onChange={event => { if (!dirty || window.confirm("默认模型尚未保存，确定切换分析组？")) onGroup(event.target.value); }}>
        {groups.map(item => <option key={item.agent_group} value={item.agent_group}>{item.display_name}</option>)}
      </select></label> : <span className="platform-badge neutral">{saved.display_name}</span>}
    </header>
    <div className="platform-card-body">
      {error && <div className="platform-error" role="alert">{error}</div>}
      {connections.isError && <div className="platform-error" role="alert">服务连接读取失败：{String(connections.error)}
        <button className="btn sm" type="button" onClick={() => void connections.refetch()}>重试</button></div>}
      <div onChange={() => { setDirty(true); onEdit(); }}>
        <ModelChoice group={saved.agent_group} value={selection} onChange={setSelection} disabled={busy} resolveDefaults
          hint="" connectionId={connectionId} executorControl={<label>执行服务
            <select aria-label="执行服务" value={service} disabled={busy || !connections.data}
              onChange={event => {
                const item = connections.data?.connections.find(row => `${row.executor_backend}:${row.connection_id}` === event.target.value);
                if (item) { setConnectionId(item.connection_id); setSelection({ executor_backend: item.executor_backend }); }
              }}>
              {!connections.data?.connections.some(item => `${item.executor_backend}:${item.connection_id}` === service)
                && <option value={service}>{connections.isPending ? "加载中…" : "原服务不可用，请重新选择"}</option>}
              {connections.data?.connections.map(item => <option key={item.id} value={`${item.executor_backend}:${item.connection_id}`}>
                {item.name}{item.connection_id ? ` · ${item.executor_backend === "codex" ? "Codex" : "OpenCode"}` : ""}</option>)}
            </select></label>} />
      </div>
    </div>
    <footer className="platform-card-footer">
      <span className="platform-help">保存后立即用于新任务，无需重启网站。</span>
      <div className="platform-footer-actions">
        {saved.updated_at && !dirty && <span className="platform-help">{saved.updated_by} · {saved.updated_at}</span>}
        <button type="button" className="btn" disabled={busy} onClick={() => {
          if (!dirty || window.confirm("重新读取会放弃未保存的修改，是否继续？")) {
            onEdit(); void onReload().catch(cause => setError(String(cause)));
          }
        }}>重新读取</button>
        <button type="submit" className="btn primary" disabled={busy || !selection.model || !selection.effort}>
          {busy ? "正在保存…" : "保存"}</button>
      </div>
    </footer>
  </form><AgentConnections key={`${user?.username}:${user?.role}:${saved.agent_group}`} group={saved.agent_group}
    rows={connections.data?.connections || []} defaultBackend={saved.executor_backend} defaultConnection={saved.connection_id || ""}
    onSaved={async () => {
      await Promise.all([
        queryKeys.jiraAgent.connectionsRoot(user),
        queryKeys.jiraAgent.modelsRoot(user),
        queryKeys.jiraAgent.executorsRoot(user),
        queryKeys.jiraAgent.defaultModelRoot(user),
      ].map(queryKey => cache.invalidateQueries({ queryKey })));
    }} /></>;
}
