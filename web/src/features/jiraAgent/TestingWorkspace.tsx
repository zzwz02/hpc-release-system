import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { ArrowLeft, History, Play, Plus, SlidersHorizontal, Upload } from "lucide-react";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Markdown } from "../../components/Markdown";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { errorMessage } from "../../lib/errorMessage";
import { toast } from "../../lib/toast";
import { ScoreSummary } from "./TestingScoring";
import { TestingEvaluation } from "./TestingEvaluation";
import { TestingRecords } from "./TestingRecords";
import { TestingMetrics } from "./TestingMetrics";
import { TestingImport } from "./TestingImport";
import { getSkillCandidate } from "./jiraLearningApi";
import { ConversationBody } from "./JiraAgentPage";
import { MachineChoice } from "./MachineChoice";
import { ModelChoice, type ModelSelection } from "./ModelChoice";
import { ExecutionPreflightDialog } from "./ExecutionPreflightDialog";
import { backendLabel, cancelConversationTurn, fileToUpload, defaultExecution, executionRequestId, type ExecutionConfig, type ExecutionSubmission } from "./jiraAgentApi";
import {
  getTestCase, listTestCases, REVIEW_LABELS, reviewTestRun, saveTestCase, startTestSuite, listTestSuites, stopTestSuite, retryTestSuite, resultLabel, currentResult, draftTestCriteria, resumeTestRun, retryTestEvaluation,
  exportTestPackage, previewTestPackage, refreshTestUsage,
  type CaseDraft, type CaseVersion, type ReviewDecision, type TestBatch, type TestRun, type TestInput,
} from "./jiraTestingApi";

const blank = (): CaseDraft => ({ title: "", input: { issue: { key: "TEST-1", summary: "", description: "", attachments: [], comments: [] }, note: "", files: [] }, provenance: {} });
const isActive = (run: TestRun) => ["queued", "running"].includes(run.status) || run.delivery_status === "collecting";
const reviewTone = (run: TestRun) => ({ pass: "ok", fail: "bad", partial: "warn" })[currentResult(run).decision as "pass" | "fail" | "partial"] ?? "";
type ReviewDraft = { decision: ReviewDecision | ""; note: string; editing: boolean };

export function TestingWorkspace() {
  const { user } = useAuth();
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const id = params.get("case") ?? "";
  const imported = params.get("import") ?? "";
  const selected = params.get("run") ?? "";
  const candidateId = params.get("candidate") || "";
  const candidate = useQuery({ queryKey: queryKeys.jiraTesting.skillCandidate(user, candidateId), queryFn: () => getSkillCandidate(candidateId), enabled: !!candidateId });
  const options = useQuery({ queryKey: queryKeys.jiraTesting.cases(user), queryFn: listTestCases });
  const detail = useQuery({ queryKey: queryKeys.jiraTesting.caseDetail(user, id), queryFn: () => getTestCase(id), enabled: !!id });
  const suites = useQuery({ queryKey: queryKeys.jiraTesting.suites(user), queryFn: listTestSuites,
    refetchInterval: (query) => query.state.data?.suites.some((item) => item.active) ? 3000 : false });
  const records = suites.data?.suites.filter((item) => !id || item.entries.some((entry) => entry.case_id === id)) ?? [];
  const suite = records.find((item) => item.id === params.get("suite")) ?? records.find((item) => item.entries.some((entry) => entry.batch?.runs.some((run) => run.conversation_id === selected)));
  const entry = suite?.entries.filter((item) => !id || item.case_id === id).flatMap((item) => item.batch ? item.batch.runs.map((run) => ({ batch: item.batch!, run, caseId: item.case_id, title: item.title })) : []).find((item) => item.run.conversation_id === selected);
  const selectedCase = useQuery({ queryKey: queryKeys.jiraTesting.caseDetail(user, entry?.caseId ?? ""), queryFn: () => getTestCase(entry!.caseId), enabled: !!entry });
  const [chosen, setChosen] = useState<string[]>([]);
  const submitting = useRef(false);
  const pending = useRef<string[]>([]);
  const [draft, setDraft] = useState<CaseDraft | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [transfer, setTransfer] = useState("");
  const [packageError, setPackageError] = useState("");
  const [editing, setEditing] = useState("");
  const [busy, setBusy] = useState(false);
  const [configuring, setConfiguring] = useState(false);
  const [failure, setFailure] = useState("");
  const [groupName, setGroupName] = useState("");
  const [machine, setMachine] = useState<ExecutionConfig | null>(defaultExecution);
  const [uploading, setUploading] = useState(false);
  const [selection, setSelection] = useState<ModelSelection>({});
  const [reviews, setReviews] = useState<Record<string, ReviewDraft>>({});
  const [folds, setFolds] = useState<Record<string, boolean>>({});
  const group = options.data?.groups.find((item) => item.name === (candidate.data?.agent_group || groupName)) ?? options.data?.groups[0];
  const current = detail.data?.versions[0];
  const cases = options.data?.cases ?? [];
  const picked = cases.filter((item) => chosen.includes(item.id));
  const occupied = new Set(suites.data?.suites.flatMap((item) => item.entries.filter((entry) => item.status === "preparing" || entry.batch?.runs.some(isActive)).map((entry) => entry.case_id)) ?? []);
  const conflicts = picked.filter((item) => occupied.has(item.id));

  const importedReady = useCallback((value: CaseDraft) => {
    setDraft(value); setEditing(""); setParams({ view: "testing" });
  }, [setParams]);
  const selectedConversation = entry?.run.conversation_id;
  const selectedStatus = entry?.run.status;
  const selectedDelivery = entry?.run.delivery_status;
  useEffect(() => {
    if (selected && selectedConversation) void client.invalidateQueries({ queryKey: queryKeys.jiraAgent.conversation(user, selectedConversation) });
  }, [client, selected, selectedConversation, selectedStatus, selectedDelivery, user]);
  const refresh = useCallback(() => {
    void client.invalidateQueries({ queryKey: queryKeys.jiraTesting.root(user) });
    if (selected && selected !== "none") void client.invalidateQueries({ queryKey: queryKeys.jiraAgent.conversation(user, selected) });
  }, [client, user, selected]);

  function navigate(caseId: string, runId?: string) {
    setParams({ view: "testing", ...(candidateId ? { candidate: candidateId } : {}), ...(caseId ? { case: caseId } : {}), ...(runId ? { tab: "records", run: runId } : {}) });
    setDraft(null);
  }
  async function start(ids: string[], submission?: ExecutionSubmission) {
    if (candidateId && !candidate.data) { setFailure("候选 skill 尚未读取成功，请稍后重试。"); return; }
    if (!group || machine === null || submitting.current || !ids.length) return;
    if (!submission && machine.mode === "custom") { pending.current = ids; setUploading(true); return; }
    const body = { case_ids: ids, agent_group: group.name, ...selection, ...(candidateId ? { candidate_id: candidateId } : {}),
      ...(submission ?? { preflight_id: "", request_id: executionRequestId(), acknowledged_issue_ids: [] }) };
    setFailure(""); setBusy(true); submitting.current = true;
    try {
      const result = await startTestSuite(body);
      setUploading(false);
      await suites.refetch();
      setParams({ view: "testing", tab: "records", suite: result.id, ...(candidateId ? { candidate: candidateId } : {}) });
    } catch (error) {
      if (submission) throw error;
      setFailure(errorMessage(error));
    } finally { setBusy(false); submitting.current = false; }
  }
  async function save(value: CaseDraft) {
    const result = await saveTestCase(value, editing);
    client.setQueryData(queryKeys.jiraTesting.caseDetail(user, result.id), result);
    await options.refetch();
    navigate(result.id);
    if (result.existing) toast.success("相同测试输入已存在，已打开已有用例。");
  }
  async function retry(caseId: string, run: TestRun) {
    if (busy || isActive(run)) return;
    const action = currentResult(run).retest?.action;
    if (action === "retest") return start([caseId]);
    if (action !== "reevaluate") return;
    setBusy(true);
    try { await retryTestEvaluation(run.conversation_id); refresh(); }
    catch (error) { toast.error(errorMessage(error)); } finally { setBusy(false); }
  }
  async function importPackage(file: File) {
    setPackageError(""); setTransfer("import");
    try {
      if (file.size > 41 * 1024 * 1024) throw new Error("用例包超过 41MB 限制");
      const value = await previewTestPackage(file);
      setParams({ view: "testing" }); setEditing(""); setDraft(value);
    } catch (error) { setPackageError(errorMessage(error)); } finally { setTransfer(""); }
  }
  async function exportPackage() {
    if (!current || transfer) return;
    setTransfer("export"); setPackageError("");
    try {
      const blob = await exportTestPackage(id, current.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a"); link.href = url;
      link.download = `${current.title.replace(/[\\/:*?"<>|]/g, "_").slice(0, 80)}.zip`;
      document.body.appendChild(link); link.click(); link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { setPackageError(errorMessage(error)); } finally { setTransfer(""); }
  }
  async function suiteAction(action: "stop" | "retry") {
    if (!suite) return;
    try { await (action === "stop" ? stopTestSuite(suite.id) : retryTestSuite(suite.id)); refresh(); }
    catch (error) { toast.error(errorMessage(error)); }
  }
  function selectSuite(value: string) {
    setParams((previous) => { const next = new URLSearchParams(previous); next.set("tab", "records"); next.delete("run"); value ? next.set("suite", value) : next.delete("suite"); return next; });
  }
  return <section className="view active jira-agent jira-testing-workspace">
    <PageHeader
      className="test-page-toolbar"
      title="测试用例"
      meta={<button className="test-back-button" onClick={() => setParams({ view: "handled" })}><ArrowLeft size={16} aria-hidden="true" />返回工单</button>}
      actions={<button className={`btn test-records-button ${!id && !draft ? "active" : ""}`} aria-current={!id && !draft ? "page" : undefined} disabled={!!draft} onClick={() => navigate("")}><History size={16} aria-hidden="true" />测试记录</button>}
    />
    {failure && <Notice tone="error">{failure}</Notice>}
    {candidateId && <div className="panel skill-candidate-banner">
      <div><strong>验证 Skill 修改</strong>{candidate.data && <p>{candidate.data.proposals.map(p => p.title).join("、")}<span className="muted"> · 基线 {candidate.data.base_commit.slice(0, 12)}</span></p>}
        {candidate.isPending && <p className="muted">正在读取候选包…</p>}{candidate.isError && <Notice tone="error" className="mt-6 mb-0">{errorMessage(candidate.error)}</Notice>}
        <p className="muted">勾选用例测试，结果将关联至学习提案。</p></div>
      <div className="actions">{candidate.data && <a className="btn" href={`?view=learning&learning_job=${candidate.data.job_id}&learning_list=jobs`}>返回学习结果</a>}<button className="btn" onClick={() => setParams({ view: "testing" })}>退出验证</button></div>
    </div>}
    {!candidateId && suite?.candidate_id && <p className="muted">本批次使用候选 Skill。<a href={`/jira-agent?view=testing&candidate=${suite.candidate_id}`}>查看修改并再次验证</a></p>}
    {options.isError && <Notice tone="error">{errorMessage(options.error)}</Notice>}
    {options.data?.builtin_warning && <Notice tone="warn">{options.data.builtin_warning}</Notice>}
    {imported && <TestingImport key={imported} conversation={imported} ready={importedReady} close={() => navigate("")} />}
    <div className="test-layout">
      <aside className="panel test-sidebar" aria-label="测试用例">
        <div className="test-sidebar-heading"><h3>用例 <span className="test-case-count" aria-label={`${cases.length} 个用例`}>{cases.length}</span></h3><div className="actions">
          <button className="btn sm" aria-label="新建用例" disabled={!!transfer || !!draft} onClick={() => { setDraft(blank()); setEditing(""); }}><Plus size={15} aria-hidden="true" />新建</button>
          <button className="btn sm" aria-label={transfer === "import" ? "正在导入用例" : "导入用例"} disabled={!!transfer || !!draft} onClick={() => picker.current?.click()}><Upload size={15} aria-hidden="true" />{transfer === "import" ? "正在导入…" : "导入"}</button>
          <input ref={picker} type="file" accept=".zip" aria-label="上传用例包" hidden onChange={(event) => { const file = event.target.files?.[0]; if (file) void importPackage(file); event.target.value = ""; }} />
        </div></div>
        <div className="test-selection-heading"><label><input type="checkbox" aria-label="选择全部用例" disabled={!cases.length} checked={!!cases.length && picked.length === cases.length} ref={(element) => { if (element) element.indeterminate = picked.length > 0 && picked.length < cases.length; }} onChange={(event) => setChosen(event.target.checked ? cases.map((item) => item.id) : [])} />全选</label>
          <div className="test-selected-count"><span>{picked.length ? `已选 ${picked.length} 个` : "未选择"}</span>{!!picked.length && <button className="test-text-button" aria-label="清空选择" onClick={() => setChosen([])}>清空</button>}</div>
        </div>
        <ul className="test-sidebar-list" aria-label="用例列表">
          {options.isPending && <li role="status" className="empty">正在读取用例…</li>}
          {!options.isPending && !cases.length && <li><EmptyState compact title="暂无用例" description="可新建或导入。" /></li>}
          {cases.map((item) => <li key={item.id} className={`test-sidebar-case ${id === item.id ? "selected" : ""}`}>
              <label className="test-case-select"><input type="checkbox" aria-label={`选择 ${item.title}`} checked={chosen.includes(item.id)} onChange={(event) => setChosen((previous) => event.target.checked ? [...previous, item.id] : previous.filter((value) => value !== item.id))} /></label>
              <button className="test-case-button" aria-current={id === item.id ? "page" : undefined} disabled={!!draft} onClick={() => navigate(item.id)}><span>{item.title}</span>
                {occupied.has(item.id) && <small className="test-running">排队或执行中</small>}
                {!item.criteria?.trim() && <small className="muted">未设置通过标准</small>}
              </button>
            </li>)}
        </ul>
        <div className="test-sidebar-footer">
          {picked.some((item) => !item.criteria?.trim()) && <p className="hint">未设标准的用例可执行，不作 AI 通过判定。</p>}
          {!!conflicts.length && <p className="hint">{conflicts.length} 个所选用例正在测试，请等待或取消勾选。</p>}
          <div className="test-start-actions"><button className="test-text-button test-settings-button" disabled={busy} onClick={() => setConfiguring(true)}><SlidersHorizontal size={16} aria-hidden="true" />测试设置</button><button className="btn primary" disabled={busy || !!draft || !picked.length || !group || machine === null || !!conflicts.length || (!!candidateId && !candidate.data)} onClick={() => void start(picked.map((item) => item.id))}><Play size={16} aria-hidden="true" />{busy ? "正在提交…" : "开始测试"}</button></div>
        </div>
      </aside>
      <div className="test-main">
        {packageError && <Notice tone="error">{packageError}</Notice>}
        {draft ? <CaseEditor draft={draft} save={save} close={() => setDraft(null)} openCase={navigate} group={group?.name ?? ""} /> : <section className="panel test-workspace" aria-label={id ? "用例详情" : "测试记录"}>
          <div className="panel-head test-case-heading"><h3>{id ? current?.title || "用例详情" : "测试记录"}</h3>
            {id && current && <div className="actions"><button className="test-text-button" disabled={!!transfer} onClick={() => void exportPackage()}>{transfer === "export" ? "正在导出…" : "导出用例"}</button><button className="btn sm" onClick={() => { setDraft(current); setEditing(id); }}>修改用例</button></div>}
          </div>
          <div className="panel-body">
            {id && detail.isPending && <p role="status">正在读取用例…</p>}{id && detail.isError && <Notice tone="error">{errorMessage(detail.error)}</Notice>}
            {id && current && <div className="test-case-input" key={id}><CaseInput value={current} label="用例内容与通过标准" /></div>}
            {id && <h3 className="test-history-heading">测试记录</h3>}
            {suites.isPending && <p role="status">正在读取测试记录…</p>}{suites.isError && <Notice tone="error">{errorMessage(suites.error)}</Notice>}
            {suites.isSuccess && <TestingRecords records={records} caseId={id} suite={suite} selected={selected} selectSuite={selectSuite}
              selectRun={(value) => setParams((previous) => { const next = new URLSearchParams(previous); if (id) next.delete("suite"); else if (suite) next.set("suite", suite.id); value ? next.set("run", value) : next.delete("run"); return next; })}
              action={(value) => void suiteAction(value)} rerun={(ids) => void start(ids)} retry={(caseId, run) => void retry(caseId, run)} occupied={occupied} busy={busy}>
              {entry && <RunDetail key={selected} title={entry.title} close={() => setParams((previous) => { const next = new URLSearchParams(previous); next.delete("run"); return next; })} batch={entry.batch} run={entry.run} input={selectedCase.data?.versions.find((version) => version.id === entry.batch.version_id)} refresh={refresh}
                retry={() => void retry(entry.caseId, entry.run)} retryDisabled={busy || (currentResult(entry.run).retest?.action === "retest" && occupied.has(entry.caseId))}
                review={reviews[selected]} setReview={(value) => setReviews((previous) => ({ ...previous, [selected]: value }))}
                processOpen={folds[selected] ?? false} toggleProcess={(open) => setFolds((previous) => ({ ...previous, [selected]: open }))} />}
            </TestingRecords>}
          </div>
        </section>}
      </div>
    </div>
    <TestDialog title="测试设置" open={configuring} close={() => setConfiguring(false)}>
      {configuring && <>
        {(options.data?.groups.length ?? 0) > 1 && <label>分析组<select aria-label="分析组" disabled={!!candidateId} value={group?.name ?? ""} onChange={(event) => { setGroupName(event.target.value); setMachine(defaultExecution()); setSelection({}); }}>{options.data?.groups.map((item) => <option key={item.name}>{item.name}</option>)}</select></label>}
        {group && <MachineChoice key={group.name} auth={user} agentGroup={group.name} initialValue={machine ?? undefined} disabled={busy} onChange={setMachine} />}
        {group && <ModelChoice group={group.name} value={selection} onChange={setSelection} disabled={busy || uploading}
          hint="设置应用于下一次提交的整批测试。" />}
        <p className="hint">使用分析服务当前的 skill。</p>
        <div className="dialog-actions"><button className="btn primary" disabled={machine === null || !group} onClick={() => setConfiguring(false)}>完成</button></div>
      </>}
    </TestDialog>
    {uploading && machine?.mode === "custom" && group && <ExecutionPreflightDialog key={selection.executor_backend} auth={user} executorBackend={selection.executor_backend} agentGroup={group.name} execution={machine}
      context={{ kind: "suite", case_ids: pending.current }} onReady={submission => start(pending.current, submission)} onClose={() => setUploading(false)} />}

  </section>;
}

function TestDialog({ title, open, close, children, className = "" }: { title: string; open: boolean; close: () => void; children: ReactNode; className?: string }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (open && !dialog.current?.open) dialog.current?.showModal();
    if (!open && dialog.current?.open) dialog.current.close();
  }, [open]);
  return <dialog ref={dialog} className={`test-dialog ${className}`} aria-label={title} onCancel={(event) => { event.preventDefault(); close(); }}>
    <div className="test-dialog-heading"><h3>{title}</h3><button className="btn sm" aria-label={`关闭${title}`} onClick={close}>关闭</button></div>
    <div className="test-dialog-body">{children}</div>
  </dialog>;
}

function RunDetail({ title, close, batch, run, input, refresh, review, setReview, processOpen, toggleProcess, retry, retryDisabled }: {
  title: string; close: () => void; batch: TestBatch; run: TestRun; input?: CaseVersion; refresh: () => void;
  review?: ReviewDraft; setReview: (value: ReviewDraft) => void; processOpen: boolean; toggleProcess: (open: boolean) => void;
  retry: () => void; retryDisabled: boolean;
}) {
  const { user } = useAuth();
  const [busy, setBusy] = useState(false);
  const usageBackend = batch.config.executor_backend;
  const canRefreshUsage = (usageBackend === "antigravity" || usageBackend === "opencode")
    && run.status !== "running" && (run.status !== "queued" || (usageBackend === "antigravity" && !!run.resume_count))
    && run.metrics?.tokens?.status !== "reported";
  async function cancel() {
    setBusy(true);
    try { await cancelConversationTurn(run.conversation_id); refresh(); }
    catch (error) { toast.error(errorMessage(error)); } finally { setBusy(false); }
  }
  async function resume() {
    if (!run.turn_id) return;
    setBusy(true);
    try { await resumeTestRun(run.conversation_id, run.turn_id); refresh(); }
    catch (error) { toast.error(errorMessage(error)); } finally { setBusy(false); }
  }
  async function refreshUsage() {
    setBusy(true);
    try { await refreshTestUsage(run.conversation_id); refresh(); }
    catch (error) { toast.error(errorMessage(error)); } finally { setBusy(false); }
  }
  return <section id="test-run-detail" className="test-run-detail" aria-label="测试详情">
    <div className="test-run-heading test-detail-heading"><h3>{title}</h3><div className="actions">
      {(run.can_resume || run.can_retry_start) && <button className="btn primary sm" disabled={busy} onClick={() => void resume()}>{busy ? "正在提交…" : run.can_retry_start ? "重试启动" : "继续执行"}</button>}
      {["queued", "running"].includes(run.status) && <button className="btn danger sm" disabled={busy} onClick={() => void cancel()}>取消测试</button>}
      <button className="test-text-button" onClick={close}>收起详情</button></div>
    </div>
    <RunReview run={run} refresh={refresh} draft={review} update={setReview} retry={retry} retryDisabled={busy || retryDisabled} />
    <TestingMetrics metrics={run.metrics} />
    {canRefreshUsage && <button className="btn sm" disabled={busy} onClick={() => void refreshUsage()}>
        {busy ? "正在读取…" : `补录 ${backendLabel(usageBackend)} 用量`}</button>}
    {run.error && (run.can_resume || run.can_retry_start ? <details className="jira-agent-warning"><summary>{run.can_retry_start ? "尚未取得执行会话，可重试启动" : run.status === "cancelled" ? "测试已取消，可继续执行" : "模型调用或响应处理失败，可继续执行"}</summary><p>{run.error}</p></details>
      : <Notice tone="error" className="mt-8 mb-8">{run.error}</Notice>)}
    <TestingEvaluation run={run} refresh={refresh} auth={user} />
    <ConversationBody id={run.conversation_id} onChanged={refresh} testing={{ processOpen, onProcessToggle: toggleProcess }} />
    <details className="test-run-config"><summary>本次配置</summary>
      <p>执行后端：{backendLabel(batch.config.executor_backend || "codex")} · {batch.config.model_provider && <>服务商：{batch.config.model_provider} · </>}模型：{batch.config.model} · 推理强度：{batch.config.effort}</p>
      <p>选机方式：{batch.config.execution?.targets.map(t => t.target).join("、") || batch.config.machine || "agent 自动选择机器"}</p>
      {(run.machines_used?.length || run.machine_used) && <p>实际执行机器：{run.machines_used?.join("、") || run.machine_used}</p>}
      <p>{batch.config.skill_source === "candidate" ? "候选 skill 快照" : batch.config.skill_source === "analysis_service" ? "skill 服务快照" : "skill 仓库提交"}：<code>{batch.config.skill_commit || batch.config.skill_sha256}</code></p>
      <p>开始：{run.started_at || "—"} · 结束：{run.finished_at || "—"}</p>
      {run.evaluation && <><p>初评模型：{run.evaluation.config.model || "未配置"} / {run.evaluation.config.effort || "—"}</p>
        <p>初评规则：<code>{run.evaluation.config.rule_sha256 || "—"}</code></p><p>评价材料：<code>{run.evaluation.material_hash || "尚未采集"}</code></p></>}
      {input && <CaseInput value={input} label="本次测试输入" />}
    </details>

  </section>;
}

function CaseInput({ value, label, expanded = false }: { value: CaseVersion; label: string; expanded?: boolean }) {
  const description = <Markdown value={value.input.issue.description ?? ""} />;
  const content = <div className="test-input-content">
    <h4>{value.input.issue.summary}</h4>
    {expanded ? <details className="test-input-section"><summary>用例描述</summary><div className="test-input-content">{description}</div></details> : description}
    {value.criteria && <section className="test-input-criteria"><h4>通过标准</h4><ul>{value.criteria.split("\n").filter((line) => line.trim()).map((line, index) => <li key={index}>{line}</li>)}</ul></section>}
    {value.reference && <details><summary>参考结果（仅供评价）</summary><Markdown value={value.reference} /></details>}
    <div className="test-input-meta"><p>任务要求：{value.input.note || "无额外要求"}</p><p>输入文件：{value.input.files.map((file) => file.path).join("、") || "无"}</p></div>
    <details className="test-input-source"><summary>原始数据</summary><div className="test-input-source-body"><pre className="test-json">{JSON.stringify(value.input.issue, null, 2)}</pre><small>输入校验：{value.input_sha256}</small></div></details>
  </div>;
  return expanded ? content : <details className="test-input-section"><summary>{label}</summary>{content}</details>;
}

function CaseEditor({ draft, save, close, openCase, group }: {
  draft: CaseDraft; save: (value: CaseDraft) => Promise<void>; close: () => void; openCase: (id: string) => void; group: string;
}) {
  const [title, setTitle] = useState(draft.title);
  const [issue, setIssue] = useState(JSON.stringify(draft.input.issue, null, 2));
  const [note, setNote] = useState(draft.input.note);
  const [files, setFiles] = useState(draft.input.files);
  const [checked, setChecked] = useState(false);
  const [criteria, setCriteria] = useState(draft.criteria ?? "");
  const [reference, setReference] = useState(draft.reference ?? "");
  const [update, setUpdate] = useState("");
  const [suggestion, setSuggestion] = useState("");
  const [busy, setBusy] = useState(false);
  const preview = (() => { try { return JSON.parse(issue) as TestInput["issue"]; } catch { return null; } })();
  async function submit() {
    setBusy(true);
    try { await save({ ...draft, title, criteria, reference, import_update: update, input: { ...draft.input, issue: JSON.parse(issue), note, files } }); }
    catch (error) { toast.error(errorMessage(error)); } finally { setBusy(false); }
  }
  async function suggest() {
    setBusy(true);
    try { setSuggestion((await draftTestCriteria(group, { ...draft.input, issue: JSON.parse(issue), note, files }, reference)).criteria); }
    catch (error) { toast.error(errorMessage(error)); } finally { setBusy(false); }
  }
  return <div className="panel"><div className="panel-body test-editor"><h3>保存测试输入</h3>
    <p className="hint">{draft.notice || "仅保留复现所需输入，勿包含答案或已有修复；修改不影响历史记录。"}</p>
    {draft.package_import && <>
      {draft.duplicates?.map((item) => <p className="jira-agent-warning" key={item.id}>上传包的输入已存在：{item.title}。{item.review_differs && <><strong>通过标准或参考结果不同。</strong><details><summary>查看现有标准与参考结果</summary><pre>{item.criteria || "未设置标准"}</pre><pre>{item.reference || "无参考结果"}</pre></details><label><input type="checkbox" checked={update === item.id} onChange={(event) => setUpdate(event.target.checked ? item.id : "")} />将导入内容保存为该用例的新版本</label></>} <button className="btn sm" disabled={busy} onClick={() => openCase(item.id)}>打开已有用例</button></p>)}
      {!!draft.same_name?.length && <p className="jira-agent-warning">已有同名但内容不同的用例，请修改名称后保存。</p>}
      {preview && <section aria-label="导入内容预览"><h4>{preview.summary}</h4><Markdown value={preview.description} />
        {Array.isArray(preview.comments) && preview.comments.map((comment: unknown, index: number) => (
          comment && typeof comment === "object" && "body" in comment && typeof comment.body === "string"
            ? <Markdown key={index} value={comment.body} /> : null
        ))}
      </section>}

    </>}
    <label>用例名称<input aria-label="用例名称" value={title} onChange={(event) => setTitle(event.target.value)} /></label>
    <details open={draft.package_import ? undefined : true}><summary>编辑工单快照</summary>
      <label>工单快照（JSON，可删除含答案的评论）<textarea aria-label="工单快照" rows={12} value={issue} onChange={(event) => setIssue(event.target.value)} /></label>
    </details>
    <div>输入文件：{files.length === 0 && "无"}{files.map((file) => <p key={file.path}>{file.path} <button className="btn sm" onClick={() => {
      if (!preview) { toast.error("请先修正工单快照格式"); return; }
      setFiles(files.filter((item) => item.path !== file.path));
      setIssue(JSON.stringify({ ...preview, attachments: Array.isArray(preview.attachments) ? preview.attachments.filter((item: { local_path?: string }) => item.local_path !== file.path) : [] }, null, 2));
    }}>移除</button></p>)}</div>
    <input aria-label="测试输入文件" type="file" multiple onChange={async (event) => {
      const incoming = Array.from(event.target.files ?? []);
      try {
        if (incoming.reduce((size, file) => size + file.size, 0) > 20 * 1024 * 1024) throw new Error("文件总大小不能超过 20MB");
        const additions = await Promise.all(incoming.map(async (file) => ({ path: `uploads/${file.name}`, content_base64: (await fileToUpload(file)).content_base64 })));
        setFiles((previous) => [...previous.filter((file) => !additions.some((item) => item.path === file.path)), ...additions]);
      } catch (error) { toast.error(errorMessage(error)); }
    }} />
    <label>提交给模型的任务要求<textarea aria-label="任务要求" rows={3} value={note} onChange={(event) => setNote(event.target.value)} /></label>
    <section className="test-standard-editor"><div className="test-run-heading"><h4>通过标准</h4><button className="btn sm" disabled={busy || !group} onClick={() => void suggest()}>起草标准</button></div>
      <p className="hint">每行一条，写明预期结果与核对依据（留空可运行，不作通过判定）。</p>
      <textarea aria-label="通过标准" rows={5} value={criteria} onChange={(event) => setCriteria(event.target.value)} />
      {suggestion && <div className="test-criteria-suggestion"><pre>{suggestion}</pre><div className="actions"><button className="btn sm" onClick={() => { setCriteria(suggestion); setSuggestion(""); }}>使用草稿</button><button className="btn sm" onClick={() => setSuggestion("")}>放弃草稿</button></div></div>}
      <details><summary>参考结果（可选，仅供评价）</summary><textarea aria-label="参考结果" rows={4} value={reference} onChange={(event) => setReference(event.target.value)} /></details>
    </section>
    <label><input type="checkbox" checked={checked} onChange={(event) => setChecked(event.target.checked)} />已核对输入完整、不含参考答案，标准与任务要求一致</label>
    <div className="actions"><button className="btn primary" disabled={busy || !checked || !title.trim() || (!!draft.duplicates?.some((item) => item.review_differs) && !update)} onClick={() => void submit()}>保存用例</button><button className="btn" onClick={close}>取消</button></div>
  </div></div>;
}


function RunReview({ run, refresh, draft, update, retry, retryDisabled }: {
  run: TestRun; refresh: () => void; draft?: ReviewDraft; update: (value: ReviewDraft) => void;
  retry: () => void; retryDisabled: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const latest = run.reviews.find((item) => item.current !== false);
  const effective = currentResult(run);
  const evaluation = run.evaluation;
  const value = draft ?? { decision: latest?.decision ?? "", note: latest?.note ?? "", editing: false };
  const active = isActive(run);
  const canPass = run.status === "completed" && run.delivery_status === "complete";
  async function save() {
    const decision = value.decision;
    if (!decision) return;
    setBusy(true);
    try {
      await reviewTestRun(run.conversation_id, decision, value.note, { evaluation_id: evaluation?.id, evidence_key: run.evidence_key });
      update({ decision, note: value.note, editing: false });
      refresh();
    } catch (error) { toast.error(errorMessage(error)); } finally { setBusy(false); }
  }
  return <section className="test-review" aria-label="人工评价">
    <div className="test-run-heading"><h3>测试评价 <span className={`pill ${reviewTone(run)}`}>{active ? "待完成" : resultLabel(run)}</span></h3>
      {!active && !value.editing && <button className="btn sm" onClick={() => update({ ...value, editing: true })}>{latest ? "修改人工评价" : "人工评价"}</button>}
    </div>
    <ScoreSummary score={effective.score} retest={effective.retest} retry={active ? undefined : retry} disabled={busy || retryDisabled} />
    {effective.note && <p className="test-review-note">{effective.note}<small className="muted">{latest ? `${latest.reviewer} · ${latest.created_at}` : effective.source === "ai" ? "AI 初评，人工评价可选" : ""}</small></p>}
    {!effective.note && !value.editing && <p className="muted">{active ? "测试结束后可填写评价。" : "可直接填写人工评价，不需要等待 AI 初评。"}</p>}
    {!active && value.editing && <div className="test-review-form">
      <label>评价结果 <select aria-label="人工评价" value={value.decision} onChange={(event) => update({ ...value, decision: event.target.value as ReviewDecision | "" })}>
        <option value="" disabled>请选择</option>
        {Object.entries(REVIEW_LABELS).filter(([key]) => key !== "pending").map(([key, text]) => <option key={key} value={key} disabled={key === "pass" && !canPass}>{text}</option>)}
      </select></label>
      {!canPass && <p className="hint">执行或文件交付尚未完成，不能标记为通过。</p>}
      <textarea aria-label="评价说明" rows={3} value={value.note} onChange={(event) => update({ ...value, note: event.target.value })} placeholder="简要说明判断依据。" />
      <div className="actions"><button className="btn primary" disabled={busy || !value.decision || !value.note.trim() || (value.decision === "pass" && !canPass)} onClick={() => void save()}>保存评价</button>
        <button className="btn" disabled={busy} onClick={() => update({ ...value, editing: false })}>取消</button></div>
    </div>}
    {run.reviews.length > 0 && <details><summary>评价历史</summary>{run.reviews.map((review) => <p key={review.id}><strong>{REVIEW_LABELS[review.decision]}</strong> · {review.reviewer} · {review.created_at}<br />{review.note}</p>)}</details>}
  </section>;
}
