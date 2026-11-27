import { useEffect, useState, type FormEvent } from "react";
import { Server } from "lucide-react";
import { apiFetch, apiGet, apiPost } from "../../api/http";

type NodeConfig = {name: string; arch: "amd64" | "arm64"; docker_host: string; enabled: boolean;
  priority: number; buildkit_config: string; extra_hosts: Record<string, string>};
type Pool = {source: "file" | "platform"; revision: number; nodes: NodeConfig[]; updated_by?: string; updated_at?: string};
type Check = {ok: boolean; message: string; architecture?: string; docker_version?: string; checked_at: string};
type Draft = NodeConfig & {originalName?: string; hostsText: string; local: boolean};
type Change = {revision: number; actor: string; at: string; before: NodeConfig[]; after: NodeConfig[]};
const path = "/api/cicd-agent/repro-nodes";
const signature = (n: NodeConfig) => JSON.stringify(n);

export function ReproNodes() {
  const [pool, setPool] = useState<Pool>();
  const [draft, setDraft] = useState<Draft>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [checks, setChecks] = useState<Record<string, Check>>({});
  const [draftCheck, setDraftCheck] = useState<Check>();
  const [history, setHistory] = useState<Change[]>();
  const refresh = async () => setPool(await apiGet<Pool>(path));
  useEffect(() => {void refresh().catch(e => setError(e.message));}, []);
  async function run(action: () => Promise<void>) {
    setBusy(true); setError(""); setNotice("");
    try {await action();} catch(e) {setError(e instanceof Error ? e.message : "操作失败，请重试");}
    finally {setBusy(false);}
  }
  function open(node?: NodeConfig) {
    const n = node ?? {name:"", arch:"amd64", docker_host:"", enabled:true, priority:100,
      buildkit_config: pool?.nodes.find(n => n.buildkit_config)?.buildkit_config ?? "", extra_hosts:{}};
    setDraft({...n, originalName:node?.name, local:!!node && !node.docker_host,
      hostsText:Object.entries(n.extra_hosts).map(([host, ip]) => `${host}=${ip}`).join("\n")});
    setDraftCheck(undefined); setHistory(undefined); setError(""); setNotice("");
  }
  function change<K extends keyof Draft>(key: K, value: Draft[K]) {
    setDraft(d => d ? {...d, [key]:value} : d); setDraftCheck(undefined);
  }
  function nodeFromDraft(): NodeConfig {
    if (!draft) throw new Error("请先填写节点配置");
    const hosts: Record<string,string> = Object.create(null);
    for (const line of draft.hostsText.split("\n").map(s => s.trim()).filter(Boolean)) {
      const [host, ip, extra] = line.split("=").map(s => s.trim());
      if (!host || !ip || extra !== undefined || Object.prototype.hasOwnProperty.call(hosts, host)) throw new Error("域名映射每行填写 域名=IP，不能重复。");
      hosts[host] = ip;
    }
    return {name:draft.name.trim(), arch:draft.arch, docker_host:draft.local ? "" : draft.docker_host.trim(),
      enabled:draft.enabled, priority:draft.priority, buildkit_config:draft.buildkit_config.trim(), extra_hosts:hosts};
  }
  async function savePool(nodes: NodeConfig[]) {
    if (!pool) return;
    const updated = await apiFetch<Pool>(path, {method:"PUT", body:JSON.stringify({expected_revision:pool.revision, nodes})});
    setPool(updated); setHistory(undefined);
    setNotice("节点配置已生效，下次选节点时使用；已开始的构建继续使用原节点。");
  }
  function save(e: FormEvent) {
    e.preventDefault(); if (!draft || !pool) return;
    void run(async () => {
      const node = nodeFromDraft();
      if (pool.nodes.some(n => n.name === node.name && n.name !== draft.originalName)) throw new Error("节点名称重复");
      const nodes = draft.originalName ? pool.nodes.map(n => n.name === draft.originalName ? node : n) : [...pool.nodes, node];
      await savePool(nodes); setDraft(undefined);
    });
  }
  const ordered = [...(pool?.nodes ?? [])].sort((a,b) => Number(b.enabled)-Number(a.enabled) || b.priority-a.priority);
  return <>
    <div className="platform-section-heading"><h2>复议节点</h2><p>仅在需要复现构建时使用。数值越大越优先，同优先级按列表顺序；连接不可用时尝试下一节点。</p></div>
    {error && <p role="alert" className="repro-config-error">{error}</p>}
    {notice && <p role="status" className="repro-config-notice">{notice}</p>}
    <article className="platform-card">
      <header className="platform-card-header"><div><h3>构建节点池</h3><p>{pool ? `${pool.nodes.filter(n=>n.enabled).length} 个已启用 · ${pool.source === "platform" ? `平台配置 v${pool.revision}` : "当前沿用文件配置"}` : "正在加载节点…"}</p></div>
        <div className="platform-footer-actions"><button className="btn" disabled={busy} onClick={()=>void run(async()=>{await refresh();setDraft(undefined);setDraftCheck(undefined);})}>刷新</button>
          <button className="btn primary" disabled={busy || !!draft || !pool} onClick={()=>open()}>新增节点</button></div></header>
      <div className="platform-card-body repro-agent-list">
        {pool?.source === "file" && <p className="platform-help">首次保存会将当前节点列表纳入平台管理，后续不再读取 repro_nodes.json。SSH 密钥仍由 backend / Worker 配置。</p>}
        {pool && !pool.nodes.some(n=>n.enabled) && <p className="platform-notice">没有已启用的构建节点，需要复现的任务将无法构建；仅日志分析不受影响。</p>}
        {ordered.map(n => {const check=checks[signature(n)]; return <section key={n.name} className={`repro-agent-row repro-node-row${n.enabled ? "" : " is-disabled"}`} aria-label={n.name}>
          <div className="repro-node-heading"><div className="repro-node-name"><Server size={19}/><strong>{n.name}</strong></div>
            <div className="platform-footer-actions"><span className="platform-badge">{n.arch === "amd64" ? "x86_64" : "ARM64"}</span>
              <span className="platform-badge">优先级 {n.priority}</span><span className={`platform-badge ${n.enabled ? "success" : "neutral"}`}>{n.enabled ? "已启用" : "已停用"}</span></div></div>
          <div><p className="repro-config-url">{n.docker_host || "Worker 本机 Docker"}</p>
            {check ? <p className={`repro-node-check ${check.ok ? "ok" : "failed"}`} role="status">{check.ok ? "✓ " : "检查未通过："}{check.message}{check.docker_version ? ` · Docker ${check.docker_version}` : ""}<small>检测时间：{check.checked_at.replace("T"," ").slice(0,19)}</small></p> : <small className="platform-help">尚未检测；检查连接不会启动构建。</small>}</div>
          <div className="platform-footer-actions"><button className="btn sm" disabled={busy || !!draft} onClick={()=>open(n)}>编辑</button>
            <button className="btn sm" disabled={busy || !!draft} onClick={()=>void run(async()=>{const c=await apiPost<Check>(`${path}/check`,{node:n});setChecks(prev=>({...prev,[signature(n)]:c}));})}>检查连接</button>
            <button className="btn ghost sm" disabled={busy || !!draft} onClick={()=>void run(()=>savePool(pool!.nodes.map(x=>x.name===n.name ? {...x,enabled:!x.enabled} : x)))}>{n.enabled ? "停用" : "启用"}</button></div>
        </section>;})}
      </div>
      <footer className="platform-card-footer"><small className="platform-help">只选同架构节点。实际构建失败不会自动换节点重跑，确保诊断与补丁验证使用同一环境。</small>
        <button className="btn ghost sm" disabled={busy || !!draft} onClick={()=>void run(async()=>setHistory(await apiGet<Change[]>(`${path}/history`)))}>变更记录</button></footer>
    </article>
    {draft && <form className="platform-card repro-agent-editor" onSubmit={save} aria-label="编辑复议节点">
      <header className="platform-card-header"><h3>{draft.originalName ? "编辑节点" : "新增节点"}</h3></header>
      <fieldset className="platform-form-fields" disabled={busy}>
        <div className="repro-form-field"><label htmlFor="node-name">节点名称</label><input id="node-name" aria-describedby="node-name-help" className="input" required pattern={"[a-zA-Z0-9_\\-]{1,40}"} maxLength={40} value={draft.name} onChange={e=>change("name",e.target.value)} placeholder="例如 owner-x86-84"/><small id="node-name-help" className="platform-help">使用英文字母、数字、下划线或短横线。</small></div>
        <label>CPU 架构<select className="input" value={draft.arch} onChange={e=>change("arch",e.target.value as Draft["arch"])}><option value="amd64">x86_64 / amd64</option><option value="arm64">ARM64 / arm64</option></select></label>
        <div className="repro-form-field"><label htmlFor="node-endpoint">Docker SSH 地址</label><input id="node-endpoint" aria-describedby="node-endpoint-help" className="input" required={!draft.local} disabled={draft.local} value={draft.local ? "" : draft.docker_host} onChange={e=>change("docker_host",e.target.value)} placeholder="例如 ssh://fu_pde-hpc_bot@x.x.x.x"/><small id="node-endpoint-help" className="platform-help">backend 和 Worker 运行账号须已配置免密 SSH，并能访问该节点 Docker。</small></div>
        <div className="repro-form-field"><label htmlFor="node-priority">使用优先级</label><input id="node-priority" aria-describedby="node-priority-help" className="input" type="number" min={0} max={1000} required value={Number.isNaN(draft.priority) ? "" : draft.priority} onChange={e=>change("priority",e.target.valueAsNumber)}/><small id="node-priority-help" className="platform-help">0–1000，数值越大越优先。</small></div>
        <label><input type="checkbox" checked={draft.enabled} onChange={e=>change("enabled",e.target.checked)}/>启用此节点</label>
        <label><input type="checkbox" checked={draft.local} onChange={e=>change("local",e.target.checked)}/>使用 Worker 本机 Docker</label>
        <details className="repro-connection-options"><summary>高级构建配置</summary>
          <label>BuildKit 配置文件<input className="input" value={draft.buildkit_config} onChange={e=>change("buildkit_config",e.target.value)} placeholder="Worker 上的绝对路径；留空使用默认"/></label>
          <p className="platform-help">用于镜像仓库 CA 等配置，文件位于 backend / Worker 容器，不是远程节点。新增节点默认沿用已有文件路径，可按需修改。</p>
          <label>域名映射<textarea className="input" rows={4} value={draft.hostsText} onChange={e=>change("hostsText",e.target.value)} placeholder="每行 域名=IP；留空使用节点 DNS"/></label></details>
        {draftCheck && <p className={`repro-form-wide repro-node-check ${draftCheck.ok ? "ok" : "failed"}`} role="status">{draftCheck.message}</p>}
      </fieldset>
      <footer className="platform-card-footer"><button type="button" className="btn" disabled={busy || !draft.name || (!draft.local && !draft.docker_host)} onClick={()=>void run(async()=>setDraftCheck(await apiPost<Check>(`${path}/check`,{node:nodeFromDraft()})))}>检查当前填写</button>
        <div className="platform-footer-actions"><button type="button" className="btn" disabled={busy} onClick={()=>{setDraft(undefined);setError("");}}>取消</button><button className="btn primary" disabled={busy || !pool}>{busy ? "处理中…" : "保存节点"}</button></div></footer>
    </form>}
    {history && <article className="platform-card repro-node-history"><header className="platform-card-header"><h3>节点变更记录</h3><button className="btn ghost sm" onClick={()=>setHistory(undefined)}>关闭</button></header>
      <div className="platform-card-body">{history.length ? history.map(h=><details key={h.revision}><summary>v{h.revision} · {h.actor} · {h.at.replace("T"," ").slice(0,19)}</summary>
        <p>保存后的节点：</p><ul>{h.after.map(n=><li key={n.name}>{n.name} · {n.arch} · 优先级 {n.priority} · {n.enabled ? "启用" : "停用"}</li>)}</ul></details>) : <p className="platform-help">暂无变更记录。</p>}</div></article>}
  </>;
}
