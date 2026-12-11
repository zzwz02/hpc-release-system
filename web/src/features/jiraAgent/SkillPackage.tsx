import { useEffect, useRef, useState } from "react";
import "./jiraAgent.css";
import "./skillUpload.css";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { listAgentConnections, type AgentConnection } from "./jiraAgentApi";
import { compareSkill, uploadSkill, type SkillComparison, type SkillUpload, type SkillChange } from "./skillPackagesApi";

export function SkillDiff({ changes }: { changes: SkillChange[] }) {
  return <div className="skill-changes">{changes.length === 0 ? <Notice tone="ok" className="mb-0">与当前部署一致</Notice> : <>
    <p>{changes.filter(c => c.status === "added").length} 个新增 · {changes.filter(c => c.status === "modified").length} 个修改 · {changes.filter(c => c.status === "deleted").length} 个删除</p>
    {changes.map(change => <details className="skill-file" key={change.path}><summary><span className={`skill-file-kind ${change.status}`}>{({ added: "新增", modified: "修改", deleted: "删除" })[change.status]}</span><code>{change.path}</code></summary>
      {change.mode_changed && <p className="muted">文件权限有变化</p>}{change.binary ? <p>二进制资源已变更，可下载包查看。</p> : change.diff && <pre className="jira-learning-diff">{change.diff.split("\n").map((line, i) => <span key={i} className={line.startsWith("+") ? "added" : line.startsWith("-") ? "removed" : line.startsWith("@@") ? "hunk" : ""}>{line}{"\n"}</span>)}</pre>}
    </details>)}</>}</div>;
}

export function SkillService({ group, value, onChange, disabled }: { group: string; value: string; onChange: (value: string, row?: AgentConnection) => void; disabled?: boolean }) {
  const { user } = useAuth();
  const rows = useQuery({ queryKey: queryKeys.jiraAgent.connections(user, group), queryFn: () => listAgentConnections(group) });
  return <label>分析服务<select aria-label="Skill 分析服务" value={value} disabled={disabled || rows.isPending} onChange={event => onChange(event.target.value, rows.data?.connections.find(r => `${r.executor_backend}:${r.connection_id}` === event.target.value))}>
    <option value="">当前默认服务</option>{rows.data?.connections.map(row => <option key={row.id} value={`${row.executor_backend}:${row.connection_id}`}>{row.name}</option>)}</select>{rows.isError && <span role="alert">无法读取服务连接：{errorMessage(rows.error)}</span>}</label>;
}

export type LearningBaseline = { upload_id: string; comparison_id: string; baseline_choice: string };
export function LearningSkillUpload({ group, disabled = false, onChange }: { group: string; disabled?: boolean; onChange: (value: LearningBaseline | null) => void }) {
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const [file, setFile] = useState<File>();
  const [uploaded, setUploaded] = useState<SkillUpload>();
  const [comparison, setComparison] = useState<SkillComparison>();
  const [choice, setChoice] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  function reset() { setComparison(undefined); setChoice(false); setError(""); onChange(null); }
  async function compare() {
    if (!file) return;
    setBusy(true); reset();
    try {
      const upload = uploaded || await uploadSkill(group, file); setUploaded(upload);
      const result = await compareSkill(upload.id, { agent_group: group, executor_backend: "", connection_id: "" }); if (!alive.current) return; setComparison(result);
      if (result.matched) onChange({ upload_id: upload.id, comparison_id: result.comparison_id, baseline_choice: "matched" });
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  return <section className="skill-upload"><h4>本次学习的 Skill</h4>
    <p className="muted">上传含 AGENTS.md 与 .agents/skills 的当前 Skill ZIP（最大 8 MiB）。</p>
    <div className="skill-upload-file"><label className="btn skill-file-picker">选择 ZIP<input aria-label="上传学习 Skill ZIP" type="file" accept=".zip" disabled={busy || disabled} onChange={event => { setFile(event.target.files?.[0]); setUploaded(undefined); reset(); }} /></label><span>{file?.name || "未选择文件"}</span><button className="btn" disabled={!file || busy || disabled} onClick={() => void compare()}>{busy ? "正在读取与比对…" : comparison ? "重新比对" : "上传并比对"}</button></div>
    {error && <Notice tone="error" className="mb-0">{error}</Notice>}
    {comparison && <>{comparison.error ? <Notice tone="error" className="mb-0">{comparison.error}</Notice> : <SkillDiff changes={comparison.changes} />}
      {!comparison.matched && <label className="jira-learning-checkbox"><input type="checkbox" disabled={busy || disabled} checked={choice} onChange={event => { setChoice(event.target.checked); onChange(event.target.checked && uploaded ? { upload_id: uploaded.id, comparison_id: comparison.comparison_id, baseline_choice: comparison.error ? "upload_only" : "uploaded" } : null); }} />{comparison.error ? "仅用上传包学习，不参考部署内容" : "以此次上传包为修改基线，部署内容仅作参考"}</label>}</>}
  </section>;
}
