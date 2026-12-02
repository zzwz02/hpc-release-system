import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { createSkillCandidate } from "./jiraLearningApi";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { exportLearningBundle, linkLearningValidation, listLearningValidations, publishLearningBundle, recordLearningDeployment, type LearningProposal } from "./jiraLearningApi";
import { CURRENT_LABELS, listTestSuites, suiteSummary } from "./jiraTestingApi";

import { SkillUpdateDialog } from "../platformConfig/SkillUpdateDialog";
import { downloadSkillPackage } from "./skillPackagesApi";

export function LearningHandoff({ jobId, group, proposals, onUpdate }: { jobId: string; group: string; proposals: LearningProposal[]; onUpdate: () => Promise<void> }) {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [candidate, setCandidate] = useState("");
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [mode, setMode] = useState("export");
  const [commit, setCommit] = useState("");
  const [target, setTarget] = useState("");
  const [result, setResult] = useState("succeeded");
  const [deployedCommit, setDeployedCommit] = useState("");
  const [suite, setSuite] = useState("");
  const [purpose, setPurpose] = useState("original");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const eligible = proposals.filter((p) => !p.superseded_by && (p.status === "approved" || (mode !== "publish" && p.status === "published")));
  const commits = [...new Set(proposals.filter((p) => p.status === "published").map((p) => p.published_commit))];
  const deploymentCommit = commits.includes(deployedCommit) ? deployedCommit : commits[0] || "";
  const deployments = [...new Map(proposals.flatMap((p) => p.deployments || []).map((entry) => [entry.id, entry])).values()];
  const updates = [...new Map(proposals.flatMap(p => p.service_updates || []).map(entry => [entry.id, entry])).values()].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const ids = selected.filter((id) => eligible.some((p) => p.id === id));
  const suites = useQuery({ queryKey: ["jira-learning", user?.username, "validation-suites"], queryFn: listTestSuites, enabled: open && mode === "validation" });
  const records = useQuery({ queryKey: ["jira-learning", user?.username, "validations", jobId], queryFn: () => listLearningValidations(jobId), enabled: open,
    refetchInterval: (query) => query.state.data?.validations.some((row) => row.active) ? 5000 : false });
  async function verify() {
    setBusy(true); setError("");
    try {
      const candidate = await createSkillCandidate(jobId, ids);
      navigate(`/jira-agent?view=testing&candidate=${candidate.id}`);
    } catch (failure) { setError(failure instanceof Error ? failure.message : String(failure)); }
    finally { setBusy(false); }
  }
  async function prepareUpdate(download = false) {
    setBusy(true); setError("");
    try { const item = await createSkillCandidate(jobId, ids); if (download) await downloadSkillPackage("candidates", item.id); else setCandidate(item.id); }
    catch (failure) { setError(String(failure)); }
    finally { setBusy(false); }
  }
  async function act() {
    setBusy(true); setError(""); setNotice("");
    try {
      if (mode === "export") {
        const data = await exportLearningBundle(jobId, ids);
        const url = URL.createObjectURL(data);
        const link = document.createElement("a"); link.href = url; link.download = "skill-proposals.zip"; link.click(); URL.revokeObjectURL(url);
        setNotice("补丁包已下载，包含基线、修改和验证说明。");
      }
      if (mode === "publish") {
        await publishLearningBundle(jobId, ids, commit, note); setSelected([]); setNotice("提交已登记；上传包任务不访问 Git 核验。");
      }
      if (mode === "validation") {
        await linkLearningValidation(jobId, ids, suite, purpose, note); setNotice("已关联测试记录。");
      }
      if (mode === "deployment") {
        await recordLearningDeployment(jobId, target, deploymentCommit, result, note); setNotice("已登记部署，同组相同提交的提案共享此记录。");
      }
      await onUpdate();
    } catch (failure) { setError(failure instanceof Error ? failure.message : String(failure)); }
    finally { setBusy(false); }
  }
  return <details className="jira-learning-handoff jira-learning-disclosure" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>更新与验证 <span className="muted">下载、独立测试和更新服务</span></summary>
    {open && <div className="jira-learning-actions">
      <details className="jira-learning-disclosure" onToggle={event => { if (!event.currentTarget.open) setMode("export"); }}>
        <summary>登记外部操作</summary>
        <p className="muted">仅用于网站外完成的提交、测试或部署。网站内的操作自动记录。</p>
        <div className="jira-learning-tabs" role="tablist" aria-label="外部操作">
          {[["publish", "登记提交"], ["validation", "关联验证"], ["deployment", "登记部署"]].map(([value, label]) => <button key={value} role="tab" aria-selected={mode === value} onClick={() => { setMode(value); setNotice(""); setError(""); }}>{label}</button>)}
        </div>
      </details>
      <p className="muted">{mode === "export" ? "选择审核通过的提案，下载、验证或更新到分析服务。" : mode === "publish" ? "人工提交到正式 skill 仓库后，在此统一登记；内容不同需重新审核。" : mode === "deployment" ? "人工完成部署后，按提交和目标服务登记一次，同组相同提交的提案共享记录。" : "选择独立测试记录，用原案例和其他场景检查修改。测试结果不会送入本轮学习，也不会自动更新分析服务。"}</p>
      {mode !== "deployment" && eligible.map((proposal) => <label className="jira-learning-checkbox" key={proposal.id}><input type="checkbox" checked={ids.includes(proposal.id)} onChange={(event) => setSelected(event.target.checked ? [...selected, proposal.id] : selected.filter((id) => id !== proposal.id))} />{proposal.title} · 第 {proposal.version || 1} 版</label>)}
      {mode !== "deployment" && !eligible.length && <p className="muted">暂无可选提案。</p>}
      {candidate && <SkillUpdateDialog group={group} candidateId={candidate} onClose={() => { setCandidate(""); void onUpdate(); }} />}
      {mode === "export" && <div className="actions"><button className="btn" disabled={busy || !ids.length} onClick={() => void prepareUpdate(true)}>下载候选 Skill</button><button className="btn" disabled={busy || !ids.length} onClick={() => void prepareUpdate()}>更新到分析服务</button><button className="btn" disabled={busy || !ids.length} onClick={() => void verify()}>验证修改</button><span className="muted">选择测试用例后，在独立项目中使用所选修改。</span></div>}
      {mode === "publish" && <input aria-label="统一入库提交 SHA" placeholder="已提交的 SHA" value={commit} onChange={(event) => setCommit(event.target.value)} />}
      {mode === "deployment" && <>
        <label>入库版本<select aria-label="部署提交" value={deploymentCommit} onChange={(event) => setDeployedCommit(event.target.value)}>{!commits.length && <option value="">暂无已入库提交</option>}{commits.map((value) => <option key={value} value={value}>{value.slice(0, 12)}</option>)}</select></label>
        <input aria-label="部署目标服务" value={target} onChange={(event) => setTarget(event.target.value)} placeholder="目标服务名称或地址" />
        <select aria-label="部署结果" value={result} onChange={(event) => setResult(event.target.value)}><option value="succeeded">部署成功</option><option value="failed">部署失败</option></select>
      </>}
      {mode === "validation" && <>
        <p className="muted">候选 skill 应在独立验证环境使用。系统核对测试保存的 skill 内容是否匹配所选修改；少量案例通过不能代表所有场景。</p>
        <label>测试记录<select aria-label="关联测试记录" value={suite} onChange={(event) => setSuite(event.target.value)}><option value="">请选择</option>{suites.data?.suites.map((item) => <option key={item.id} value={item.id}>{item.created_at} · {item.total} 个用例 · {suiteSummary(item)}</option>)}</select></label>
        {suites.isError && <p role="alert">读取测试记录失败：{String(suites.error)}</p>}
        <select aria-label="验证用途" value={purpose} onChange={(event) => setPurpose(event.target.value)}><option value="original">原案例复测</option><option value="other">其他场景验证</option></select>
      </>}
      {mode !== "export" && <textarea aria-label="交付备注" value={note} onChange={(event) => setNote(event.target.value)} placeholder="验证情况或需要说明的限制（可选）" />}
      {error && <p role="alert" className="jira-agent-warning">{error}</p>}{notice && <p role="status" className="jira-agent-ok">{notice}</p>}
      <div className="actions"><button className="btn primary" disabled={busy || (mode === "deployment" ? !deploymentCommit || !target.trim() : !ids.length) || (mode === "publish" && !commit.trim()) || (mode === "validation" && !suite)} onClick={() => void act()}>{busy ? "处理中…" : mode === "export" ? "下载补丁包" : mode === "publish" ? "登记提交" : mode === "deployment" ? "登记部署结果" : "关联测试"}</button></div>
      {mode === "deployment" && deployments.map((deployment) => <p key={deployment.id}><code>{deployment.commit_sha.slice(0, 12)}</code> · {deployment.target} · {deployment.result === "succeeded" ? "部署成功" : "部署失败"} · 人工登记 · {deployment.recorded_by} · {deployment.created_at} {deployment.note}</p>)}
      {!!updates.length && <details className="jira-learning-disclosure"><summary>服务更新记录（{updates.length}）</summary>
        {updates.map(update => <div key={update.id}><p>{update.target_name || "分析服务"} · {update.status === "succeeded" ? update.current ? "已更新" : "历史更新" : ({ updating: "更新中", failed: "更新失败", uncertain: "待核对" })[update.status]} · {update.created_by} · {update.created_at}</p>{update.error && <p className="jira-agent-warning">{update.error}</p>}</div>)}
      </details>}
      {records.isError && <p role="alert">读取验证记录失败：{String(records.error)}</p>}
      {!!records.data?.validations.length && <div className="jira-learning-validations"><strong>验证记录</strong>{records.data.validations.map((row) => <div key={row.id}>
        <a href={`?view=testing&tab=records&suite=${encodeURIComponent(row.suite_id)}`}>{row.purpose === "original" ? "原案例复测" : "其他场景验证"} · {row.created_at}</a>
        <p>{Object.entries(row.counts).filter(([, count]) => count).map(([status, count]) => `${CURRENT_LABELS[status] || status} ${count}`).join(" · ") || "尚无结果"}</p>
        <p className={row.matches && !row.superseded ? "muted" : "jira-agent-warning"}>{row.superseded ? "提案已有新版，此记录仅对应旧版。" : row.matches ? "测试保存的 skill 内容与所选修改一致。" : "测试 skill 未确认或与所选修改不同，不能据此确认修改有效。"}</p>
        {row.note && <p>{row.note}</p>}
        <details><summary>测试版本</summary>{row.tests.map((test) => <p key={test.case_id}>{test.case_id} · <code>{test.skill_sha256 || "未记录"}</code></p>)}</details>
      </div>)}</div>}
    </div>}
  </details>;
}
