import { useEffect, useRef, useState } from "react";
import "./weeklyReport.css";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { DateInput } from "../../components/DateInput";
import { EmptyState } from "../../components/EmptyState";
import { Markdown } from "../../components/Markdown";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { can } from "../../lib/accessControl";
import { confirmDialog } from "../../lib/confirm";
import { errorMessage } from "../../lib/errorMessage";
import { formatLlmProgress } from "../../lib/llmProgress";
import { toast } from "../../lib/toast";
import { useBeforeUnloadGuard } from "../../lib/useBeforeUnloadGuard";
import { useUiStore } from "../../store/uiStore";
import {
  autoCheckpoints, autoDefaults, autoJobs, autoReport, autoReports, autoWeeklySchedule,
  cancelAutoJob, clearAutoCheckpoint, downloadAutoReport, generateReport, previewWindowForReportDate,
  resumeAutoCheckpoint, saveAutoReport, watchAutoJob,
  type AutoCheckpoint, type AutoCheckpointProgress, type AutoGenerateInput, type AutoJob,
  type AutoOptions, type AutoReport,
} from "./autoWeeklyReportApi";

const CHECKPOINT_STATUS_LABEL: Record<AutoCheckpoint["status"], string> = {
  running: "运行中",
  failed: "已失败",
  cancelled: "已中止",
  interrupted: "已中断",
};

function formatCheckpointProgress(progress: AutoCheckpointProgress): string {
  const parts = [
    `证据 ${progress.total_chunks} 片`,
    `提炼 ${progress.facts_done}/${progress.total_chunks}`,
    `初稿 ${progress.draft_ready ? "已完成" : progress.draft_generated ? "待校验" : "未开始"}`,
    `独立复核 ${progress.reviews_done}/${progress.total_chunks}`,
  ];
  if (progress.revision_generated) parts.push("评审修改 待校验");
  return parts.join(" · ");
}

export function AutoWeeklyReportPane() {
  const { user } = useAuth();
  const viewer = `${user?.username}:${user?.role}`;
  const canRun = can(user?.role, "weekly-report.run");
  const dirty = useUiStore(state => state.autoWeeklyReportDirty);
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [options, setOptions] = useState<AutoOptions | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [jobId, setJobId] = useState("");
  const [job, setJob] = useState<AutoJob | null>(null);
  const [retry, setRetry] = useState(0);
  const alive = useRef(true);
  const picked = useRef(new Set<string>());
  const defaults = useQuery({ queryKey: queryKeys.autoWeeklyReport.defaults(user), queryFn: autoDefaults, refetchOnMount: "always" });
  const reports = useQuery({ queryKey: queryKeys.autoWeeklyReport.reports(user), queryFn: autoReports, refetchOnMount: "always" });
  const jobs = useQuery({ queryKey: queryKeys.autoWeeklyReport.jobs(user), queryFn: autoJobs, enabled: canRun, refetchOnMount: "always" });
  const checkpoints = useQuery({ queryKey: queryKeys.autoWeeklyReport.checkpoints(user), queryFn: autoCheckpoints, enabled: canRun, refetchOnMount: "always" });
  const schedule = useQuery({ queryKey: queryKeys.autoWeeklyReport.schedule(user), queryFn: autoWeeklySchedule, enabled: canRun, refetchOnMount: "always" });
  const selected = params.get("report") || reports.data?.[0]?.id || "";
  const report = useQuery({ queryKey: queryKeys.autoWeeklyReport.report(user, selected), queryFn: () => autoReport(selected), enabled: Boolean(selected), refetchOnMount: "always" });
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    const next = jobs.data?.find(item => !picked.current.has(item.id));
    if (!jobId && next) { picked.current.add(next.id); setJob(next); setJobId(next.id); }
  }, [jobs.data, jobId]);
  useEffect(() => {
    if (!jobId || !canRun) return;
    const controller = new AbortController();
    let terminal = false;
    void watchAutoJob(jobId, next => {
      if (!alive.current || controller.signal.aborted) return;
      setJob(next);
      if (next.status !== "running") {
        terminal = true;
        setJobId("");
        void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.jobs(user) });
        void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.checkpoints(user) });
        if (next.status === "completed") {
          void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.reports(user) });
          void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.report(user, next.report_id) });
          if (!useUiStore.getState().autoWeeklyReportDirty) {
            setParams(current => { current.set("report", next.report_id); return current; });
          }
          toast.success("自动周报已生成");
        }
      }
    }, controller.signal).then(() => {
      if (!terminal && !controller.signal.aborted) setError("进度连接已断开，任务仍在后台运行，请重新连接进度。");
    }).catch(err => {
      if (!controller.signal.aborted && alive.current) setError(errorMessage(err));
    });
    return () => controller.abort();
  }, [jobId, canRun, retry, client, viewer, setParams, user]);

  const resumableCheckpoints = (checkpoints.data ?? []).filter(item => !item.running);

  async function select(id: string) {
    if (useUiStore.getState().autoWeeklyReportDirty && !(await confirmDialog({ body: "有未保存的周报修改，确认放弃？", confirmText: "放弃修改", danger: true }))) return;
    setParams(current => { current.set("report", id); return current; });
  }
  async function startFresh(target: AutoGenerateInput) {
    setBusy(true); setError("");
    try {
      const next = await generateReport(target);
      if (!alive.current) return;
      picked.current.add(next.id); setJob(next); setJobId(next.id);
      void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.checkpoints(user) });
    } catch (err) { if (alive.current) setError(errorMessage(err)); }
    finally { if (alive.current) setBusy(false); }
  }
  async function generate() {
    const target = options ?? defaults.data;
    if (!target) return;
    if (resumableCheckpoints.some(item => item.report_date === target.report_date)) {
      const ok = await confirmDialog({
        body: `${target.report_date} 存在未完成进度，重新生成会清除旧进度并从头开始；如需接着跑请点击下方「继续生成」。`,
        confirmText: "重新开始",
        danger: true,
      });
      if (!ok) return;
    }
    await startFresh({ group: target.group, report_date: target.report_date });
  }
  async function resumeCheckpoint(cp: AutoCheckpoint) {
    setBusy(true); setError("");
    try {
      const next = await resumeAutoCheckpoint(cp.report_date);
      if (!alive.current) return;
      picked.current.add(next.id); setJob(next); setJobId(next.id);
      void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.checkpoints(user) });
    } catch (err) { if (alive.current) setError(errorMessage(err)); }
    finally { if (alive.current) setBusy(false); }
  }
  async function restartCheckpoint(cp: AutoCheckpoint) {
    const ok = await confirmDialog({
      body: `确认放弃 ${cp.report_date} 已保存的进度，重新从头生成？`,
      confirmText: "重新开始",
      danger: true,
    });
    if (!ok) return;
    await startFresh({ group: cp.options.group, report_date: cp.options.report_date });
  }
  async function clearCheckpoint(cp: AutoCheckpoint) {
    const ok = await confirmDialog({
      body: `确认清除 ${cp.report_date} 的未完成进度？已发布的周报不受影响。`,
      confirmText: "清除进度",
      danger: true,
    });
    if (!ok) return;
    setBusy(true); setError("");
    try {
      await clearAutoCheckpoint(cp.report_date);
      if (!alive.current) return;
      setJob(current => current && current.status !== "running" && current.options.report_date === cp.report_date ? null : current);
      void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.checkpoints(user) });
      toast.success("已清除未完成进度");
    } catch (err) { if (alive.current) setError(errorMessage(err)); }
    finally { if (alive.current) setBusy(false); }
  }
  async function stop() {
    try { if (jobId) setJob(await cancelAutoJob(jobId)); }
    catch (err) { if (alive.current) setError(errorMessage(err)); }
  }
  async function refresh() {
    if (useUiStore.getState().autoWeeklyReportDirty && !(await confirmDialog({ body: "有未保存的周报修改，确认放弃并刷新？", confirmText: "放弃修改", danger: true }))) return;
    useUiStore.getState().setAutoWeeklyReportDirty(false);
    setRefreshKey(value => value + 1);
    await Promise.all([
      reports.refetch(),
      ...(selected ? [report.refetch()] : []),
      ...(canRun ? [jobs.refetch(), checkpoints.refetch(), schedule.refetch()] : []),
    ]);
  }
  const [refreshKey, setRefreshKey] = useState(0);
  const form = options ?? defaults.data;
  const running = Boolean(jobId);
  const set = (key: keyof AutoOptions, value: string) => { if (form) setOptions({ ...form, [key]: value }); };
  const windowPreview = !form
    ? null
    : form.report_date === defaults.data?.report_date && defaults.data.since && defaults.data.until
      ? { since: defaults.data.since, until: defaults.data.until }
      : previewWindowForReportDate(form.report_date);
  const jobTone = job?.status === "completed" ? "is-completed" : job?.status === "running" ? "is-running" : "is-failed";
  return (
    <div className="weekly-report-pane" data-testid="auto-weekly-report">
      <PageHeader
        title="自动周报"
        subtitle="按 JIRA 更新生成本周要点、客户项目与 Epic 分类周报（北京时间）。"
        actions={<button type="button" className="btn" onClick={() => void refresh()}>刷新</button>}
      />
      {canRun && form && (
        <div className="panel panel-body auto-weekly-form">
          <label className="weekly-report-field">
            <span>JIRA 组</span>
            <input className="input" aria-label="JIRA 组" value={form.group} onChange={e => set("group", e.target.value)} disabled={running} />
          </label>
          <div className="weekly-report-field">
            <span>周报日期（周五）</span>
            <DateInput value={form.report_date} onChange={value => set("report_date", value)} testId="auto-weekly-date" ariaLabel="周报日期" />
          </div>
          <div className="weekly-report-field auto-weekly-window">
            <span>统计窗口（自动，不含终点）</span>
            <div className="input auto-weekly-window-value" aria-live="polite">
              {windowPreview?.error ? <span className="muted">{windowPreview.error}</span> : windowPreview ? `${windowPreview.since} ～ ${windowPreview.until}` : "—"}
            </div>
          </div>
          <button type="button" className="btn primary" disabled={busy || running || dirty || Boolean(windowPreview?.error)} onClick={() => void generate()}>
            {busy ? "提交中…" : "生成周报"}
          </button>
          <div className="auto-weekly-form-footer">
            <p className="hint">统计窗口为上周日 00:00 至本周日 03:00（未到截止当前）；每周一份，成功后覆盖本周报告，失败或中止保留进度且不影响已有周报。</p>
            {schedule.data && (
              <p className="hint auto-weekly-schedule-line">
                定时生成：<span className={`pill ${schedule.data.enabled ? "ok" : "neutral"}`}>{schedule.data.enabled ? "已启用" : "已停用"}</span>
                {schedule.data.enabled && (
                  <>{" "}每周{schedule.data.weekday_label} {String(schedule.data.hour).padStart(2, "0")}:{String(schedule.data.minute).padStart(2, "0")} 执行，失败后 4 小时内自动重试（下次：{schedule.data.next_run_at || "待计算"}）</>
                )}
                {" · "}<Link to="/platform-config?section=weekly-report">在「平台配置 → 自动周报」修改定时设置</Link>
              </p>
            )}
          </div>
        </div>
      )}
      {(error || defaults.isError || reports.isError || jobs.isError || checkpoints.isError || schedule.isError) && (
        <Notice tone="error">
          {error || errorMessage(defaults.error || reports.error || jobs.error || checkpoints.error || schedule.error)}
        </Notice>
      )}
      {job && (
        <div className={`panel panel-body auto-weekly-job-card ${jobTone}`} role="status">
          <div className="auto-weekly-job-info">
            <strong>{job.message}</strong>
            <p className="hint">{job.user} · {job.options.group} · {job.options.report_date} · {formatLlmProgress(job.elapsed_seconds, job.llm)}</p>
          </div>
          {running && (
            <div className="auto-weekly-job-actions">
              <button type="button" className="btn sm danger" disabled={job.stopping} onClick={() => void stop()}>{job.stopping ? "正在中止…" : "中止生成"}</button>
              {error && <button type="button" className="btn sm" onClick={() => { setError(""); setRetry(n => n + 1); }}>重新连接进度</button>}
            </div>
          )}
        </div>
      )}
      {canRun && resumableCheckpoints.length > 0 && (
        <div className="panel auto-weekly-checkpoints" data-testid="auto-weekly-checkpoints">
          <div className="panel-head auto-weekly-checkpoints-head">
            <strong>未完成进度</strong>
            <span className="count">{resumableCheckpoints.length}</span>
          </div>
          {resumableCheckpoints.map(cp => (
            <div key={cp.report_date} className="auto-weekly-checkpoint-item">
              <div className="auto-weekly-checkpoint-meta">
                <strong>
                  {cp.report_date} · {cp.options.group} ·{" "}
                  <span className={`pill ${cp.status === "failed" ? "bad" : cp.status === "running" ? "accent" : "warn"}`}>
                    {CHECKPOINT_STATUS_LABEL[cp.status]}
                  </span>
                </strong>
                <p className="hint">{cp.options.since} ～ {cp.options.until} · {formatCheckpointProgress(cp.progress)}</p>
                {(cp.error || cp.stage) && (
                  <p className={`hint${cp.error ? " auto-weekly-checkpoint-error" : ""}`}>{cp.error || `停在：${cp.stage}`}</p>
                )}
                <p className="hint">{formatLlmProgress(cp.elapsed_seconds, cp.llm)}</p>
              </div>
              <div className="auto-weekly-checkpoint-actions">
                <button className="btn sm primary" disabled={busy || running || dirty} onClick={() => void resumeCheckpoint(cp)}>继续生成</button>
                <button className="btn sm" disabled={busy || running || dirty} onClick={() => void restartCheckpoint(cp)}>重新开始</button>
                <button className="btn sm" disabled={busy || running || dirty} onClick={() => void clearCheckpoint(cp)}>清除进度</button>
              </div>
            </div>
          ))}
        </div>
      )}
      <div className="weekly-report-layout">
        <aside className="panel weekly-report-sidebar">
          <div className="panel-head"><strong>自动周报记录</strong></div>
          <div className="weekly-report-weeks">
            {reports.data?.map(item => (
              <button key={item.id} className={`weekly-report-week weekly-report-week--stacked${item.id === selected ? " active" : ""}`} onClick={() => void select(item.id)}>
                <span>{item.report_date} · {item.jira_group}</span>
                <small className="muted">{item.created_by} · {item.created_at}</small>
              </button>
            ))}
          </div>
          {reports.data?.length === 0 && (
            <EmptyState
              compact
              title="还没有自动周报"
              description={canRun ? "选择时间范围后生成。" : "RM 生成后会显示在这里。"}
            />
          )}
        </aside>
        <div className="weekly-report-main">
          {report.isError ? <Notice tone="error">{errorMessage(report.error)}</Notice> : report.data ?
            <ReportView key={`${viewer}:${selected}:${refreshKey}`} report={report.data} canRun={canRun} onSaved={next => {
              client.setQueryData(queryKeys.autoWeeklyReport.report(user, selected), next);
              void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.reports(user) });
            }} /> : (
              <div className="panel">
                <EmptyState title={selected ? "加载中…" : "从左侧选择自动周报"} />
              </div>
            )}
        </div>
      </div>
    </div>
  );
}

function ReportView({ report, canRun, onSaved }: { report: AutoReport; canRun: boolean; onSaved: (next: AutoReport) => void }) {
  const [draft, setDraft] = useState<{ markdown: string; notes: string; revision: number } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const dirty = Boolean(draft && (draft.markdown !== report.markdown || draft.notes !== report.notes));
  const setDirty = useUiStore(state => state.setAutoWeeklyReportDirty);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { setDirty(dirty); return () => setDirty(false); }, [dirty, setDirty]);
  useBeforeUnloadGuard(dirty);
  async function save() {
    if (!draft) return;
    setSaving(true); setError("");
    try {
      const next = await saveAutoReport(report.id, draft.markdown, draft.notes, draft.revision);
      if (!alive.current) return;
      onSaved(next); setDraft(null); toast.success("周报已保存，后续周报将参考这一版分类");
    } catch (err) { if (alive.current) setError(errorMessage(err)); }
    finally { if (alive.current) setSaving(false); }
  }
  async function discard() {
    if (dirty && !(await confirmDialog({ body: "确认放弃未保存的周报修改？", confirmText: "放弃修改", danger: true }))) return;
    setDraft(null); setError("");
  }
  return <div className="panel">
    <div className="panel-head"><strong>{report.report_date} · {report.jira_group}</strong><div className="spacer" />
      <div className="actions">
        {!draft && canRun && <button type="button" className="btn sm" onClick={() => setDraft({ markdown: report.markdown, notes: report.notes, revision: report.revision })}>编辑周报</button>}
        {!draft && <button type="button" className="btn sm" onClick={() => void downloadAutoReport(report).catch(err => setError(errorMessage(err)))}>下载 Markdown</button>}
        {draft && <><button type="button" className="btn sm primary" disabled={saving || !dirty} onClick={() => void save()}>保存</button><button type="button" className="btn sm" disabled={saving} onClick={() => void discard()}>取消</button></>}
      </div>
    </div>
    <div className="panel-body">
      <div className="auto-weekly-meta">
        <p className="hint">统计窗口：{report.since} ～ {report.until}（终点不含） · {report.created_by} · {report.created_at}</p>
        {report.llm && <p className="hint">{formatLlmProgress(undefined, report.llm)}</p>}
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {draft ? <>
        <label className="weekly-report-field"><span>周报正文</span><textarea className="input auto-weekly-editor" aria-label="周报正文" value={draft.markdown} onChange={e => setDraft({ ...draft, markdown: e.target.value })} /></label>
        <label className="weekly-report-field"><span>交付说明</span><textarea className="input auto-weekly-editor auto-weekly-editor--notes" aria-label="交付说明" value={draft.notes} onChange={e => setDraft({ ...draft, notes: e.target.value })} /></label>
      </> : <>
        <div className="auto-weekly-markdown"><Markdown value={report.markdown} /></div>
        <details className="auto-weekly-sources">
          <summary>交付说明与来源</summary>
          <div className="auto-weekly-sources-body">
            <Markdown value={report.notes} />
            {report.evidence.issues?.length > 0 && (
              <div className="auto-weekly-issue-list">
                <strong>来源工单</strong>
                <ul>
                  {report.evidence.issues.map(issue => (
                    <li key={issue.key}>
                      {report.jira_browse_url && /^https?:\/\//.test(report.jira_browse_url)
                        ? <a className="weekly-report-jira-link" href={`${report.jira_browse_url}${encodeURIComponent(issue.key)}`} target="_blank" rel="noreferrer">{issue.key}</a>
                        : <span className="weekly-report-jira-link">{issue.key}</span>}
                      {" "}{issue.summary}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </details>
      </>}
    </div>
  </div>;
}
