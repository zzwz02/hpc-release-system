import { useEffect, useState } from "react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation, useSearchParams } from "react-router-dom";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Markdown } from "../../components/Markdown";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import {
  getLearningJob, listLearningMaterials, LEARNING_JOB_LABELS, LEARNING_JOB_TONES,
  listLearningJobs, sendLearningMessage,
  learningActive, operateLearningJob,
  type LearningEvent, type LearningProposal, type LearningTurn, type LearningJob,
} from "./jiraLearningApi";
import { LearningHandoff } from "./LearningHandoff";
import { MaterialList } from "./LearningMaterials";
import { LearningRelations, LearningOrigins } from "./LearningRelations";

import { downloadSkillPackage } from "./skillPackagesApi";
import { LearningStart } from "./LearningStart";

const PHASE_LABELS: Record<string, string> = { collecting: "采集材料", connecting: "连接学习服务", starting: "启动学习轮次", running: "整理提案", reading: "正在补充相关材料", validating: "校验提案", recovering: "核对远端状态" };

export function LearningPanel({ focusedIssueKey }: { focusedIssueKey: string }) {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [repositoryOnly, setRepositoryOnly] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [expanded, setExpanded] = useState<Record<string, string>>({});
  const client = useQueryClient();
  const jobs = useInfiniteQuery({
    queryKey: queryKeys.jiraLearning.jobs(user, focusedIssueKey),
    queryFn: ({ pageParam }) => listLearningJobs(focusedIssueKey, pageParam), initialPageParam: 0,
    getNextPageParam: (page, pages) => page.has_more ? pages.reduce((sum, p) => sum + p.jobs.length, 0) : undefined,
    enabled: Boolean(focusedIssueKey),
    refetchInterval: (q) => q.state.data?.pages.some((p) => p.jobs.some((job) => learningActive(job.status))) ? 5000 : false,
  });
  const history = jobs.data?.pages.flatMap((page) => page.jobs) ?? [];
  const id = params.get("learning_job") || "";
  const detail = useQuery({
    queryKey: queryKeys.jiraLearning.job(user, id), queryFn: async () => {
      const previous = client.getQueryData<Awaited<ReturnType<typeof getLearningJob>>>(queryKeys.jiraLearning.job(user, id));
      const result = await getLearningJob(id, previous?.events.at(-1)?.seq || 0);
      return { ...result, events: [...new Map([...(previous?.events || []), ...result.events].map((event) => [event.id, event])).values()].sort((a, b) => a.seq - b.seq) };
    }, enabled: Boolean(id),
    refetchInterval: (q) => q.state.data && (learningActive(q.state.data.job.status) || q.state.data.progress?.pending) ? 2000 : false,
  });
  const current = detail.data?.proposals.filter((p) => !p.superseded_by && p.kind !== "case") ?? [];
  const proposals = current.filter((p) => p.status !== "rejected" && (p.kind === "skill_update" || p.kind === "new_skill"));
  const notes = current.filter((p) => p.kind === "do_not_publish");
  useEffect(() => {
    if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: "nearest" });
  }, [id, detail.data?.job.id, location.hash]);
  function openProposal(value: string) {
    setExpanded((previous) => ({ ...previous, [id]: (previous[id] ?? location.hash.slice(1)) === value ? "" : value }));
  }
  function selectJob(job: LearningJob) {
    setParams((previous) => { const next = new URLSearchParams(previous); next.set("view", "learning"); next.delete("issue"); next.set("learning_list", "jobs"); next.set("learning_job", job.id); next.delete("learning_tab"); return next; });
  }
  async function update() { await client.invalidateQueries({ queryKey: queryKeys.jiraLearning.root(user) }); }
  async function operate(action: "cancel" | "retry") {
    setBusy(true); setError("");
    try { await operateLearningJob(id, action, repositoryOnly); await update(); }
    catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  const job = detail.data?.job;
  const unchanged = job?.status === "completed" && proposals.length === 0 && notes.length > 0;
  return <div className="jira-learning-layout" data-testid="jira-learning-panel">
    {error && <Notice tone="error" className="mb-0">{error}</Notice>}
    <section className="panel"><div className="panel-body">
      <button className="btn sm jira-learning-back" onClick={() => document.querySelector(".jira-agent-sidebar")?.scrollIntoView()}>返回工单列表</button>
      {!id && <>
        <h3>{focusedIssueKey ? `${focusedIssueKey} 参与的学习` : "联合学习"}</h3>
        <p className="muted">从左侧勾选 Jira 发起联合学习，或在“学习任务”查看历史。</p>
        {focusedIssueKey && history.map((item) => <button key={item.id} className="jira-learning-job-link" onClick={() => selectJob(item)}><strong>{item.title || item.issue_key}</strong><span>{(item.issue_keys || [item.issue_key]).join("、")}</span><span className="muted">{item.created_at} · {LEARNING_JOB_LABELS[item.status]}</span></button>)}
        {focusedIssueKey && !jobs.isLoading && !history.length && <EmptyState compact title="尚未参与学习" />}
        {jobs.hasNextPage && <button className="btn sm" onClick={() => void jobs.fetchNextPage()}>加载更早任务</button>}
      </>}
      {id && detail.isLoading && <EmptyState compact title="正在读取学习记录…" />}
      {(detail.isError || jobs.isError) && <Notice tone="error" className="mb-0">{errorMessage(detail.error || jobs.error)}</Notice>}
      {job && detail.data && <>
        <header className="learning-task-header">
          <div className="learning-task-identity"><h3>{job.title || job.issue_key}</h3><span className={`pill ${LEARNING_JOB_TONES[job.status]}`} role="status">{learningActive(job.status) && !["cancelling", "recovering", "queued"].includes(job.status) ? PHASE_LABELS[job.phase || ""] || LEARNING_JOB_LABELS[job.status] : LEARNING_JOB_LABELS[job.status]}</span></div>
          <div className="learning-task-controls">
            {learningActive(job.status) && <button className="learning-quiet-action" disabled={busy || !["queued", "collecting", "running"].includes(job.status)} onClick={() => void operate("cancel")}>取消学习</button>}
            {!job.readonly && ["failed", "cancelled"].includes(job.status) && <button className="btn sm" disabled={busy} onClick={() => void operate("retry")}>重试整理</button>}
            {!job.readonly && !learningActive(job.status) && <LearningStart parentJobId={id} keys={job.issue_keys || [job.issue_key]} onCreated={() => void update()} />}
          </div>
        </header>
        <div className="learning-task-meta"><span>{job.requested_by} · {job.created_at}</span></div>
        {detail.data.progress && detail.data.progress.pending > 0 && <p className="muted" role="status">材料准备：{detail.data.progress.ready} / {detail.data.progress.total} 张已就绪，可边学习边读取。</p>}
        {detail.data.collection_gaps?.filter((gap) => gap.category === "blocking").map((gap, index) => <Notice key={index} tone="warn" className="mt-8 mb-0">{gap.issue_key ? `${gap.issue_key}：` : ""}{gap.reason}</Notice>)}
        {detail.data.knowledge?.repository?.commit && <details className="jira-learning-disclosure"><summary>学习使用的 skill 版本</summary>
          {detail.data.knowledge.repository.source && <p>{[detail.data.knowledge.repository.source.name, detail.data.knowledge.repository.source.branch, detail.data.knowledge.repository.source.directory || (job.baseline_kind === "upload" ? "上传包" : "仓库根目录")].filter(Boolean).join(" · ")}</p>}
          <p>{job.baseline_kind === "upload" ? "上传基线：" : "仓库基线："}<code>{detail.data.knowledge.repository.commit.slice(0,12)}</code></p><p>分析服务参考：{detail.data.knowledge.repository_only ? "本次仅使用基线包" : detail.data.knowledge.analysis?.deployed_commit?.slice(0,12) || "已保存当时内容"}</p>{job.baseline_kind === "upload" && <button className="btn sm" onClick={() => void downloadSkillPackage("jobs", id).catch(failure => setError(errorMessage(failure)))}>下载学习基线</button>}</details>}
        {job.readonly && <p className="muted">材料已重新采集，继续整理请打开新任务。<button className="btn sm" onClick={() => setParams((previous) => { const next = new URLSearchParams(previous); next.set("learning_job", job.successor_id || ""); return next; })}>查看新任务</button></p>}
        {job.status === "failed" && job.baseline_kind !== "upload" && <label className="jira-learning-checkbox"><input type="checkbox" checked={repositoryOnly} onChange={(e) => setRepositoryOnly(e.target.checked)} />重试时仅参考仓库版本</label>}
        {job.error && <Notice tone="error" className="mt-8 mb-0">{job.phase ? `阶段：${PHASE_LABELS[job.phase] || job.phase}。` : ""}{job.error}</Notice>}
        <div className="jira-learning-results">
          <div className="jira-learning-heading"><h3>学习结果</h3>{detail.data.change && <span className="learning-review-summary" aria-label="修改概览">{proposals.length} 个改进点 · {detail.data.change.files.length} 个文件 · {detail.data.change.review.reviewer ? "已审核" : "待审核"}</span>}</div>
          {learningActive(job.status) && proposals.length > 0 && <p className="muted">本轮正在整理，以下是已有提案，新结果会自动更新。</p>}
          {proposals.length > 0 && notes.length > 0 && <details className="jira-learning-disclosure"><summary>未形成修改的内容</summary>{notes.map((item) => <div key={item.id}><p>{item.summary || item.title}</p><MaterialGaps gaps={item.material_gaps} /></div>)}</details>}
          {unchanged && <NoUpdate key={id} jobId={id} proposals={notes} />}
          {!proposals.length && !unchanged && <EmptyState compact title={learningActive(job.status) ? "正在整理，提案将显示在这里" : "暂无可用的 skill 改进"} description={learningActive(job.status) ? "可展开下方学习对话查看实时进度。" : "可查看下方对话或补充学习要求。"} />}
          {proposals.map((proposal) => <ProposalCard key={proposal.id} proposal={proposal} expanded={(expanded[id] ?? location.hash.slice(1)) === proposal.id} onToggle={() => openProposal(proposal.id)} />)}
        </div>
        {!!detail.data.combination?.length && <LearningOrigins sources={detail.data.combination} proposals={proposals} onUpdate={update} />}
        {detail.data.change && <LearningHandoff key={`${id}-${detail.data.change.revision}`} jobId={id} group={job.agent_group} change={detail.data.change} proposals={proposals} disabled={Boolean(job.readonly) || learningActive(job.status)} canMessage={!job.readonly && job.can_message} onRevise={() => document.getElementById(`learning-message-${id}`)?.focus()} onUpdate={update} />}
        <LearningConversation key={`conversation-${id}`} jobId={id} canMessage={job.can_message && !job.readonly} active={learningActive(job.status)} initialOpen={params.get("learning_tab") === "dialogue" || learningActive(job.status) || job.status === "failed"} readonly={Boolean(job.readonly)} turns={detail.data.turns} events={detail.data.events} text={drafts[id] ?? ""} onText={(text) => setDrafts((previous) => ({ ...previous, [id]: text }))} onUpdate={update} />
      </>}
    </div></section>
  </div>;
}

const LEARNING_MESSAGE_MODES: Record<string, string> = {
  initial: "发起学习",
  queued: "已排队，当前轮结束后继续",
  merged: "已合并到排队轮次",
};

function LearningConversation({
  jobId,
  canMessage,
  active,
  initialOpen,
  readonly,
  turns,
  events,
  onUpdate,
  text,
  onText,
}: {
  jobId: string;
  canMessage: boolean;
  active: boolean;
  initialOpen: boolean;
  readonly: boolean;
  turns: LearningTurn[];
  events: LearningEvent[];
  onUpdate: () => Promise<void>;
  text: string;
  onText: (value: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [count, setCount] = useState(100);
  const [open, setOpen] = useState(initialOpen);
  const shown = events.slice(-count);
  const turnsById = new Map(turns.map((turn) => [turn.id, turn]));

  async function send() {
    const message = text.trim();
    if (!message) return;
    setBusy(true);
    setError("");
    try {
      await sendLearningMessage(jobId, message);
      onText("");
      await onUpdate();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="jira-learning-conversation">
      <details className="jira-learning-process" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary>学习对话 <span className="muted">{turns.length} 轮{active ? " · 正在处理" : ""}</span><span className="jira-learning-fold">{open ? "收起" : "展开"}</span></summary>
      <div className="jira-agent-timeline" data-testid="jira-learning-timeline">
        {events.length > count && <button className="btn sm" onClick={() => setCount(count + 100)}>加载更早对话</button>}
        {shown.map((event, index) => {
          const turn = turnsById.get(event.turn_id);
          const previous = shown[index - 1];
          const separator = turn && previous?.turn_id !== event.turn_id;
          const content = (() => {
            const value = typeof event.payload.text === "string" ? event.payload.text : "";
            if (event.kind === "user_message") {
              return (
                <div className="jira-agent-event user">
                  <div className="jira-agent-event-head">
                    <strong>{String(event.payload.author ?? "RM")}</strong>
                    <span className="muted">
                      {LEARNING_MESSAGE_MODES[String(event.payload.mode ?? "")] ?? "补充要求"} · {event.created_at}
                    </span>
                  </div>
                  <div className="jira-agent-pre">{value}</div>
                </div>
              );
            }
            if (event.kind === "agent_message") {
              return (
                <div className="jira-agent-event agent">
                  <div className="jira-agent-event-head">
                    <strong>学习 agent</strong>
                    <span className="muted">{event.created_at}</span>
                  </div>
                  <Markdown value={value} className="md-view jira-agent-md" />
                </div>
              );
            }
            if (event.kind === "reasoning") {
              return (
                <details className="jira-agent-event reasoning">
                  <summary className="muted">关键判断与证据</summary>
                  <div className="jira-agent-pre">{value}</div>
                </details>
              );
            }
            if (event.kind === "tool" && event.payload.type === "learning_material") {
              const materials = event.payload.materials as { id: string; name: string; kind: string; independent: boolean; error?: string }[];
              return <div className="jira-agent-event tool"><div className="jira-agent-event-head"><span>读取材料</span><span className="muted">{event.created_at}</span></div><MaterialList jobId={jobId} sources={materials.filter((item) => !item.error)} />{materials.filter((item) => item.error).map((item) => <p className="muted" key={item.id}>{item.name}：{item.error}</p>)}</div>;
            }
            if (event.kind === "tool") {
              return (
                <details className="jira-agent-event tool">
                  <summary>内部处理：{String(event.payload.type ?? "")}</summary>
                  <pre className="jira-agent-output">{String(event.payload.detail ?? "")}</pre>
                </details>
              );
            }
            return (
              <div className={`jira-agent-event ${event.kind === "error" ? "error" : "status"}`}>
                {value || (event.kind === "error" ? "学习轮次失败" : "状态更新")}
                <span className="muted"> · {event.created_at}</span>
              </div>
            );
          })();
          return (
            <div key={event.id}>
              {separator && (
                <div className="jira-agent-turn-separator">
                  <span>
                    第 {turn.seq} 轮 · {turn.trigger === "initial" ? "首次学习" : "补充要求"}
                    {" · "}{turn.created_by} · {turn.created_at}
                    {turn.status === "queued" && " · 排队中"}
                    {turn.status === "running" && " · 运行中"}
                    {turn.status === "failed" && " · 失败"}
                  </span>
                </div>
              )}
              {content}
            </div>
          );
        })}
        {events.length === 0 && <p className="muted">尚无对话记录</p>}
      </div>
      </details>
      {canMessage ? <div className="jira-learning-composer">
        <label htmlFor={`learning-message-${jobId}`}>继续对话</label>
        <textarea
          id={`learning-message-${jobId}`}
          aria-label="补充学习要求"
          rows={3}
          placeholder={active ? "补充要求将在当前轮结束后继续处理" : "说明要保留、调整或去掉的内容，继续整理这份修改"}
          value={text}
          disabled={!canMessage}
          onChange={(event) => onText(event.target.value)}
        />
        {error && <Notice tone="error" className="mb-0">{error}</Notice>}

        <div className="actions">
          <button
            type="button"
            className="btn primary"
            disabled={busy || !canMessage || !text.trim()}
            onClick={() => void send()}
          >
            {busy ? "发送中…" : "发送"}
          </button>
        </div>
      </div> : <p className="muted">{readonly ? "历史对话只读，请在最新学习记录中继续。" : "当前暂不能继续对话，请等待任务就绪或重试整理。"}</p>}
    </div>
  );
}


function SourceEvidence({ jobId, refs, notes = [] }: { jobId: string; refs: string[]; notes?: LearningProposal["evidence_notes"] }) {
  const { user } = useAuth();
  const source = useQuery({ queryKey: queryKeys.jiraLearning.evidence(user, jobId, refs), queryFn: () => listLearningMaterials(jobId, refs) });
  if (source.isError) return <Notice tone="error" className="mb-0">读取来源失败：{errorMessage(source.error)}</Notice>;
  if (!source.data) return <p className="muted">读取来源…</p>;
  const items = source.data.items.filter(item => refs.includes(item.id));
  const issues = [...new Set(items.map(item => item.issue_key || ""))];
  return <div>
    {refs.some((ref) => !source.data.items.some((item) => item.id === ref)) && <Notice tone="warn" className="mt-6 mb-6">部分引用未找到对应材料，请核对后审核。</Notice>}
    {refs.length === 0 && <p className="muted">未关联来源证据。</p>}
    {issues.map(issue => <section key={issue} className="learning-evidence-group">
      {issue && <h4>{issue}</h4>}
      <MaterialList jobId={jobId} sources={items.filter(item => (item.issue_key || "") === issue)} notes={notes} />
    </section>)}
  </div>;
}

function MaterialGaps({ gaps }: { gaps?: LearningProposal["material_gaps"] }) {
  if (!gaps?.length) return null;
  return (
    <Notice tone="warn" title="影响判断的材料缺失" className="mt-8 mb-8">
      {gaps.map((gap) => <p className="m-4-0-0" key={gap.source_id}><strong>{gap.name}</strong>：{gap.reason}。{gap.impact}</p>)}
    </Notice>
  );
}

function NoUpdate({ jobId, proposals }: { jobId: string; proposals: LearningProposal[] }) {
  const [evidence, setEvidence] = useState(false);
  const reasons = [...new Set(proposals.map((proposal) => proposal.summary.trim() || proposal.title))];
  const refs = [...new Set(proposals.flatMap((proposal) => proposal.evidence_ids))];
  return <div className="jira-learning-no-update" data-testid="jira-learning-no-update">
    <strong>{proposals.some((p) => p.material_gaps?.length) ? "暂不能形成修改" : "无需更新"}</strong>
    <MaterialGaps gaps={proposals.flatMap((p) => p.material_gaps || [])} />
    <p>{reasons.join(" ")}</p>
    {refs.length > 0 && <details className="jira-learning-disclosure" onToggle={(event) => setEvidence(event.currentTarget.open)}>
      <summary>来源依据 <span className="muted">{refs.length} 处引用</span></summary>
      {evidence && <SourceEvidence jobId={jobId} refs={refs} notes={proposals.flatMap(p => p.evidence_notes || [])} />}
    </details>}
  </div>;
}

function ProposalCard({ proposal, expanded, onToggle }: { proposal: LearningProposal; expanded: boolean; onToggle: () => void }) {
  const [evidence, setEvidence] = useState(false);
  return <article className="jira-learning-proposal" id={proposal.id} data-testid="jira-learning-proposal">
    <button className="jira-learning-proposal-toggle" aria-expanded={expanded} aria-controls={`${proposal.id}-body`} onClick={onToggle}>
      <strong className="jira-learning-proposal-title">{proposal.title}</strong>
      <span className="jira-learning-proposal-summary">{proposal.summary}</span>
      <span className="jira-learning-proposal-bottom"><span>{proposal.case_keys?.length ? `${proposal.case_keys.length} 张 Jira · ` : ""}{proposal.evidence_ids.length} 处引用</span><span className="jira-learning-link">{expanded ? "收起说明 ↑" : "展开说明 ↓"}</span></span>
    </button>
    <div id={`${proposal.id}-body`} hidden={!expanded} className="jira-learning-proposal-body">
      <MaterialGaps gaps={proposal.material_gaps} />
      {proposal.proposed_text.trim() && proposal.proposed_text.trim() !== proposal.summary.trim() && <p className="learning-proposal-explanation">{proposal.proposed_text}</p>}
      {proposal.applicability && <p className="learning-proposal-scope"><strong>适用条件：</strong>{proposal.applicability}</p>}
      <details className="jira-learning-disclosure learning-evidence" onToggle={event => setEvidence(event.currentTarget.open)}><summary>来源依据 <span className="muted">{proposal.evidence_ids.length} 处引用</span></summary>{evidence && expanded && <SourceEvidence jobId={proposal.job_id} refs={proposal.evidence_ids} notes={proposal.evidence_notes} />}</details>
      <LearningRelations proposal={proposal} />
      {(proposal.limitations || proposal.validation) && <div className="learning-review-notes">
        {proposal.limitations && <p><strong>需注意：</strong>{proposal.limitations}</p>}
        {proposal.validation && <p><strong>验证说明：</strong>{proposal.validation}</p>}
      </div>}
    </div>
  </article>;
}
