import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import {
  approveSkillCandidate, createSkillCandidate, exportLearningBundle, linkLearningValidation,
  listLearningValidations, publishLearningBundle, recordLearningDeployment,
  type LearningChange, type LearningProposal,
} from "./jiraLearningApi";
import { CURRENT_LABELS, listTestCases, listTestSuites, startTestSuite, suiteSummary } from "./jiraTestingApi";
import { executionRequestId } from "./jiraAgentApi";
import { LearningChanges } from "./LearningChanges";
import { SkillUpdateDialog } from "../platformConfig/SkillUpdateDialog";
import { downloadSkillPackage } from "./skillPackagesApi";

export function LearningHandoff({ jobId, group, change, proposals, disabled, canMessage, onRevise, onUpdate }: {
  jobId: string; group: string; change: LearningChange; proposals: LearningProposal[];
  disabled: boolean; canMessage: boolean; onRevise: () => void; onUpdate: () => Promise<void>;
}) {
  const { user } = useAuth();
  const [choosing, setChoosing] = useState(false);
  const [chosen, setChosen] = useState<string[]>([]);
  const [updating, setUpdating] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const cases = useQuery({ queryKey: queryKeys.jiraTesting.cases(user), queryFn: listTestCases, enabled: choosing });
  const records = useQuery({ queryKey: queryKeys.jiraLearning.validations(user, jobId, change.revision), queryFn: () => listLearningValidations(jobId),
    refetchInterval: query => query.state.data?.validations.some(row => row.active) ? 5000 : false });
  const approved = Boolean(change.review.reviewer);
  const blocked = disabled || busy || Boolean(change.blocker);
  const current = records.data?.validations.filter(row => !row.superseded) || [];
  const previous = records.data?.validations.filter(row => row.superseded) || [];
  const updates = [...new Map(proposals.flatMap(p => p.service_updates || []).map(row => [row.id, row])).values()];
  const updated = updates.some(row => row.current && proposals.every(p => p.service_updates?.some(item => item.id === row.id && item.current)));
  useEffect(() => {
    if (choosing) dialog.current?.showModal();
    else if (dialog.current?.open) dialog.current.close();
  }, [choosing]);
  async function act(action: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await action(); await onUpdate(); await records.refetch(); }
    catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  async function candidate() { return createSkillCandidate(jobId, change.proposal_ids, change.revision); }
  async function start() {
    const version = await candidate();
    await startTestSuite({ case_ids: chosen, agent_group: group, candidate_id: version.id,
      preflight_id: "", acknowledged_issue_ids: [], request_id: executionRequestId() });
    setChoosing(false);
  }
  async function download(patch: boolean) {
    const version = await candidate();
    if (!patch) { await downloadSkillPackage("candidates", version.id); return; }
    const data = await exportLearningBundle(jobId, change.proposal_ids);
    const url = URL.createObjectURL(data);
    const link = document.createElement("a"); link.href = url; link.download = "skill-changes.zip"; link.click(); URL.revokeObjectURL(url);
  }
  function validation(row: NonNullable<typeof records.data>["validations"][number]) {
    const link = `?view=testing&tab=records&suite=${encodeURIComponent(row.suite_id)}${row.candidate_id ? `&candidate=${encodeURIComponent(row.candidate_id)}` : ""}`;
    return <div className="learning-validation-row" key={row.id}>
      <div><a href={link}>{row.created_at} · {row.total} 个用例</a>
        <p>{row.active ? "测试中 · " : ""}{Object.entries(row.counts).filter(([, count]) => count).map(([status, count]) => `${CURRENT_LABELS[status] || status} ${count}`).join(" · ") || "等待执行"}</p>
        {!row.active && !row.matches && !row.superseded && <Notice tone="warn" className="mt-6 mb-0">测试使用的 Skill 与本次修改不一致，请核对。</Notice>}</div>
      <a className="btn sm" href={link}>查看结果</a>
    </div>;
  }
  return <section className="learning-version" aria-label="完整 Skill 修改">
    {!!change.files.length && <LearningChanges proposal={change} />}
    {change.blocker && <Notice tone="error" className="mt-8 mb-8">{change.blocker}</Notice>}
    <section className="learning-verification" aria-label="测试验证">
      <header><div><h4>测试验证</h4><p className="muted">在独立目录使用本次修改的完整 Skill 运行。</p></div>
        <button className="btn" disabled={blocked} onClick={() => setChoosing(true)}>选择用例测试</button></header>
      {records.isPending && <p className="muted">正在读取测试记录…</p>}
      {records.isError && <Notice tone="error" className="mt-8 mb-0">读取测试记录失败：{errorMessage(records.error)}</Notice>}
      {!records.isPending && !current.length && <EmptyState compact title="本版本尚无测试记录" />}
      {current.map(validation)}
      {!!previous.length && <details className="jira-learning-disclosure"><summary>旧版本测试（{previous.length}）</summary>{previous.map(validation)}</details>}
    </section>
    <div className="learning-version-footer">
      <div>{approved ? <><strong>{updated ? "已更新到服务" : "此版本已审核"}</strong><p className="muted">{change.review.reviewer} · {change.review.created_at}</p></> : <strong>此版本待审核</strong>}</div>
      <div className="actions">
        <button className="btn" disabled={disabled || busy || !canMessage} onClick={onRevise}>提出修改</button>
        {!approved ? <button className="btn primary" disabled={blocked} onClick={() => void act(async () => { const version = await candidate(); await approveSkillCandidate(version.id); })}>审核通过</button> : <>
          <details className="learning-download"><summary className="btn">下载</summary><div>
            <button disabled={blocked} onClick={() => void act(() => download(false))}>完整 Skill ZIP</button>
            <button disabled={blocked} onClick={() => void act(() => download(true))}>合并补丁包</button>
          </div></details>
          <button className="btn primary" disabled={blocked} onClick={() => setUpdating(true)}>更新到分析服务</button>
        </>}
      </div>
    </div>
    {error && <Notice tone="error" className="mt-8 mb-0">{error}</Notice>}
    {updating && <SkillUpdateDialog group={group} candidateId={change.id} onClose={() => { setUpdating(false); void onUpdate(); }} />}
    {approved && <ExternalOperations jobId={jobId} proposals={proposals} onUpdate={onUpdate} />}
    {!!updates.length && <details className="jira-learning-disclosure"><summary>服务更新记录（{updates.length}）</summary>{updates.map(row => <p key={row.id}>{row.target_name || "分析服务"} · {row.status === "succeeded" ? row.current ? "已更新" : "历史更新" : row.status === "updating" ? "更新中" : row.status === "uncertain" ? "待核对" : "更新失败"} · {row.created_at}{row.error && ` · ${row.error}`}</p>)}</details>}
    <dialog ref={dialog} className="test-dialog learning-test-picker" aria-label="选择测试用例" onCancel={event => { event.preventDefault(); if (!busy) setChoosing(false); }}>
      <div className="test-dialog-heading"><h3>选择测试用例</h3><button className="btn sm" disabled={busy} onClick={() => setChoosing(false)}>关闭</button></div>
      <div className="test-dialog-body">
        {cases.isPending && <p>正在读取用例…</p>}{cases.isError && <Notice tone="error" className="mb-0">{errorMessage(cases.error)}</Notice>}
        {!!cases.data?.cases.length && <><label className="jira-learning-checkbox"><input type="checkbox" checked={cases.data.cases.every(c => chosen.includes(c.id))} onChange={e => setChosen(e.target.checked ? cases.data!.cases.map(c => c.id) : [])} />全选<span className="muted"> · 已选 {chosen.length} 个</span></label>
          <div className="learning-test-options">{cases.data.cases.map(item => <label className="jira-learning-checkbox" key={item.id}><input type="checkbox" checked={chosen.includes(item.id)} onChange={event => setChosen(event.target.checked ? [...chosen, item.id] : chosen.filter(id => id !== item.id))} />{item.title}</label>)}</div></>}
        {cases.data && !cases.data.cases.length && <EmptyState compact title="暂无测试用例" description="请先在测试页面新建或导入。" />}
        {error && <Notice tone="error" className="mb-8">{error}</Notice>}
        <div className="actions"><button className="btn primary" disabled={blocked || !chosen.length} onClick={() => void act(start)}>{busy ? "正在提交…" : `开始测试（${chosen.length}）`}</button></div>
      </div>
    </dialog>
  </section>;
}

function ExternalOperations({ jobId, proposals, onUpdate }: { jobId: string; proposals: LearningProposal[]; onUpdate: () => Promise<void> }) {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState("publish");
  const [commit, setCommit] = useState("");
  const [target, setTarget] = useState("");
  const [result, setResult] = useState("succeeded");
  const [suite, setSuite] = useState("");
  const [purpose, setPurpose] = useState("original");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const ids = proposals.filter(p => p.status === "approved" || (mode !== "publish" && p.status === "published")).map(p => p.id);
  const commits = [...new Set(proposals.filter(p => p.status === "published").map(p => p.published_commit))];
  const deployments = [...new Map(proposals.flatMap(p => p.deployments || []).map(row => [row.id, row])).values()];
  const suites = useQuery({ queryKey: queryKeys.jiraLearning.validationSuites(user), queryFn: listTestSuites, enabled: open && mode === "validation" });
  async function save() {
    setBusy(true); setError(""); setNotice("");
    try {
      if (mode === "publish") await publishLearningBundle(jobId, ids, commit, note);
      if (mode === "validation") await linkLearningValidation(jobId, ids, suite, purpose, note);
      if (mode === "deployment") await recordLearningDeployment(jobId, target, commits.includes(commit) ? commit : commits[0], result, note);
      setNotice("已登记"); await onUpdate();
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  return <details className="jira-learning-disclosure" onToggle={event => setOpen(event.currentTarget.open)}><summary>登记外部操作</summary>{open && <div className="jira-learning-actions">
    <p className="muted">登记网站外完成的提交、测试或部署。</p>
    <div className="jira-learning-tabs" role="tablist" aria-label="外部操作">{[["publish", "登记提交"], ["validation", "关联验证"], ["deployment", "登记部署"]].map(([value, label]) => <button key={value} role="tab" aria-selected={mode === value} onClick={() => { setMode(value); setError(""); setNotice(""); }}>{label}</button>)}</div>
    {mode === "publish" && <input aria-label="统一入库提交 SHA" value={commit} onChange={event => setCommit(event.target.value)} placeholder="已提交的 SHA" />}
    {mode === "deployment" && <><label>入库版本<select aria-label="部署提交" value={commits.includes(commit) ? commit : commits[0] || ""} onChange={event => setCommit(event.target.value)}>{!commits.length && <option value="">暂无已入库提交</option>}{commits.map(value => <option key={value} value={value}>{value.slice(0, 12)}</option>)}</select></label>
      <input aria-label="部署目标服务" value={target} onChange={event => setTarget(event.target.value)} placeholder="目标服务名称或地址" /><select aria-label="部署结果" value={result} onChange={event => setResult(event.target.value)}><option value="succeeded">部署成功</option><option value="failed">部署失败</option></select></>}
    {mode === "validation" && <><label>测试记录<select aria-label="关联测试记录" value={suite} onChange={event => setSuite(event.target.value)}><option value="">请选择</option>{suites.data?.suites.map(item => <option key={item.id} value={item.id}>{item.created_at} · {item.total} 个用例 · {suiteSummary(item)}</option>)}</select></label>
      {suites.isError && <Notice tone="error" className="mb-0">读取测试记录失败：{errorMessage(suites.error)}</Notice>}<select aria-label="验证用途" value={purpose} onChange={event => setPurpose(event.target.value)}><option value="original">原案例复测</option><option value="other">其他场景验证</option></select></>}
    <textarea aria-label="交付备注" value={note} onChange={event => setNote(event.target.value)} placeholder="备注（可选）" />
    <button className="btn" disabled={busy || (mode === "publish" ? !ids.length || !commit.trim() : mode === "validation" ? !suite : !target.trim() || !commits.length)} onClick={() => void save()}>{mode === "publish" ? "登记提交" : mode === "validation" ? "关联测试" : "登记部署结果"}</button>
    {error && <Notice tone="error" className="mb-0">{error}</Notice>}{notice && <Notice tone="ok" className="mb-0">{notice}</Notice>}
    {mode === "deployment" && deployments.map(row => <p key={row.id}>{row.target} · {row.result === "succeeded" ? "部署成功" : "部署失败"} · 人工登记 · {row.created_at}{row.note && ` · ${row.note}`}</p>)}
  </div>}</details>;
}
