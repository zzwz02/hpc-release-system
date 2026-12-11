import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { createLearningJobs } from "./jiraLearningApi";

import { LearningSkillUpload, type LearningBaseline } from "./SkillPackage";

const requestId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");

export function LearningStart({ keys, parentJobId, onCreated }: { keys: string[]; parentJobId?: string; onCreated: () => void }) {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [instructions, setInstructions] = useState("");
  const [baseline, setBaseline] = useState<LearningBaseline | null>(null);
  const [request, setRequest] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [, setParams] = useSearchParams();
  const client = useQueryClient();
  async function start() {
    setBusy(true); setError("");
    try {
      const result = await createLearningJobs(keys, instructions, false, `联合学习 · ${keys.length} 张 Jira`, request, baseline ? { ...baseline, parent_job_id: parentJobId } : undefined);
      const job = result.job;
      setParams((previous) => { const next = new URLSearchParams(previous); next.set("view", "learning"); next.set("learning_list", "jobs"); next.set("learning_job", job.id); next.delete("issue"); return next; });
      onCreated(); setOpen(false);
      void client.invalidateQueries({ queryKey: queryKeys.jiraLearning.root(user) });
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  return <>
    <button className={parentJobId ? "btn sm" : "btn primary"} disabled={!keys.length} onClick={() => { setRequest(requestId()); setError(""); setBaseline(null); setOpen(true); }}>{parentJobId ? "上传新基线重新学习" : `联合学习${keys.length ? `（${keys.length} 张）` : ""}`}</button>
    {open && <div className="dialog-backdrop"><section role="dialog" aria-modal="true" aria-labelledby="learning-start-title" className="panel jira-learning-dialog"><div className="panel-body">
      <h3 id="learning-start-title">开始联合学习</h3><p className="muted">综合所选 Jira 生成待审核的 Skill 修改。</p>
      <div className="jira-learning-members">{keys.map((key) => <span className="pill" key={key}>{key}</span>)}</div>
      <div className="jira-learning-actions">
        <label>关注内容（可选）<textarea aria-label="本次整理要求" maxLength={20000} value={instructions} disabled={busy} onChange={(e) => { setInstructions(e.target.value); setRequest(requestId()); }} placeholder="例如：哪些判断在不同场景下有效，哪些需要限定条件" /></label>
        <LearningSkillUpload disabled={busy} group="HPC" onChange={value => { setBaseline(value); setRequest(requestId()); }} />
      </div>
      {error && <Notice tone="error" className="mt-8 mb-0">{error}</Notice>}
      <div className="actions"><button className="btn" disabled={busy} onClick={() => setOpen(false)}>取消</button><button className="btn primary" disabled={busy || !baseline} onClick={() => void start()}>{busy ? "提交中…" : "开始学习"}</button></div>
    </div></section></div>}
  </>;
}
