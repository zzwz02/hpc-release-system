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
  autoCheckpoints, autoDefaults, autoJobs, autoMemberReport, autoReport, autoReports, autoWeeklySchedule,
  autoWeekKey, autoWeekLabel, cancelAutoJob, cancelAutoPersonalJob, clearAutoCheckpoint,
  downloadAutoMemberReport, downloadAutoReport, formatAutoWeek, generateAutoMemberReport,
  generateReport, previewWindowForReportDate, resumeAutoCheckpoint, saveAutoMemberReport,
  saveAutoReport, watchAutoJob, watchAutoPersonalJob,
  type AutoCheckpoint, type AutoCheckpointProgress, type AutoGenerateInput, type AutoJob,
  type AutoMemberReport, type AutoMemberRosterItem, type AutoOptions, type AutoPersonalJob,
  type AutoReport, type AutoReportSummary,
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
  const weekParam = (params.get("week") || "").trim();
  const reportParam = (params.get("report") || "").trim();
  const selected = (() => {
    const list = reports.data;
    if (list) {
      if (weekParam) {
        const byWeek = list.find(item => autoWeekKey(item) === weekParam);
        if (byWeek) return byWeek.id;
      }
      if (reportParam) {
        const byId = list.find(item => item.id === reportParam || item.legacy_id === reportParam);
        if (byId) return byId.id;
      }
      return list[0]?.id || "";
    }
    if (reportParam) return reportParam;
    if (weekParam) return weekParam;
    return "";
  })();
  const selectedMember = (params.get("member") || "").trim().toLowerCase();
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
        if (next.status === "failed" || next.status === "cancelled") {
          // A scheduled job can still have saved some reports.
          void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.root(user) });
        }
        if (next.status === "completed") {
          const wk = formatAutoWeek(next.options.report_date).weekKey;
          void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.reports(user) });
          void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.report(user, next.report_id) });
          if (!useUiStore.getState().autoWeeklyReportDirty) {
            setParams(current => {
              current.set("tab", "auto");
              if (wk) current.set("week", wk);
              current.delete("report");
              current.delete("member");
              return current;
            });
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

  const [personalBusy, setPersonalBusy] = useState(false);
  const [personalJobId, setPersonalJobId] = useState("");
  const [personalJob, setPersonalJob] = useState<AutoPersonalJob | null>(null);
  const [personalRetry, setPersonalRetry] = useState(0);
  const [personalMode, setPersonalMode] = useState(!canRun);
  const [memberInput, setMemberInput] = useState("");
  const personalRunning = Boolean(personalJobId);
  const ownUsername = defaults.data?.self_username || user?.username || "";
  const targetMember = (canRun ? memberInput : ownUsername).trim().toLowerCase();

  useEffect(() => {
    if (!personalJobId) return;
    const controller = new AbortController();
    let terminal = false;
    void watchAutoPersonalJob(personalJobId, next => {
      if (!alive.current || controller.signal.aborted) return;
      setPersonalJob(next);
      if (next.status !== "running") {
        terminal = true;
        setPersonalJobId("");
        if (next.status === "completed") {
          void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.report(user, next.report_id) });
          void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.reports(user) });
          if (!useUiStore.getState().autoWeeklyReportDirty) {
            setParams({ tab: "auto", week: next.report_id, member: next.member_username });
          }
          toast.success("个人周报已生成");
        }
      }
    }, controller.signal).then(() => {
      if (!terminal && !controller.signal.aborted) setError("个人周报进度连接已断开，请刷新查看最新结果。");
    }).catch(err => {
      if (!controller.signal.aborted && alive.current) setError(errorMessage(err));
    });
    return () => controller.abort();
  }, [personalJobId, client, user, setParams, personalRetry]);

  async function stopPersonal() {
    if (!personalJobId) return;
    try { setPersonalJob(await cancelAutoPersonalJob(personalJobId)); }
    catch (err) { if (alive.current) setError(errorMessage(err)); }
  }

  async function startPersonalGenerate(input: AutoGenerateInput, username: string, revision?: number) {
    if (!username || dirty) return;
    setPersonalBusy(true);
    setError("");
    try {
      if (revision === undefined) {
        const week = reports.data?.find(item => item.report_date === input.report_date);
        const target = week && (week.id === report.data?.id ? report.data : await autoReport(week.id));
        revision = target?.member_reports?.find(item => item.member_username === username)?.revision ?? 0;
      }
      if (!alive.current || useUiStore.getState().autoWeeklyReportDirty) return;
      if (revision && !(await confirmDialog({
        body: `重新生成 ${input.report_date} 的 ${username} 个人周报会覆盖已保存的手工修改，确认继续？`,
        confirmText: "重新生成个人周报", danger: true,
      }))) return;
      const next = await generateAutoMemberReport({ ...input, username, revision });
      if (!alive.current) return;
      setPersonalJob(next);
      setPersonalJobId(next.id);
    } catch (err) { if (alive.current) setError(errorMessage(err)); }
    finally { if (alive.current) setPersonalBusy(false); }
  }

  const resumableCheckpoints = (checkpoints.data ?? []).filter(item => !item.running);

  async function select(item: AutoReportSummary) {
    if (useUiStore.getState().autoWeeklyReportDirty && !(await confirmDialog({ body: "有未保存的周报修改，确认放弃？", confirmText: "放弃修改", danger: true }))) return;
    const wk = autoWeekKey(item);
    setParams(current => {
      current.set("tab", "auto");
      if (wk) current.set("week", wk);
      else current.delete("week");
      current.delete("report");
      return current;
    });
  }
  async function selectMember(username: string) {
    if (useUiStore.getState().autoWeeklyReportDirty && !(await confirmDialog({ body: "有未保存的周报修改，确认放弃？", confirmText: "放弃修改", danger: true }))) return;
    const activeReport = report.data ?? reports.data?.find(item => item.id === selected);
    const wk = activeReport ? autoWeekKey(activeReport) : weekParam;
    setParams(current => {
      current.set("tab", "auto");
      if (wk) current.set("week", wk);
      current.delete("report");
      if (username) current.set("member", username);
      else current.delete("member");
      return current;
    });
  }
  async function regenerateOverall(target: AutoReport) {
    if (resumableCheckpoints.some(item => item.report_date === target.report_date)) {
      const ok = await confirmDialog({
        body: `${target.report_date} 存在未完成进度，重新生成整体周报会清除旧进度并从头开始；已有个人周报保留不受影响。`,
        confirmText: "重新开始",
        danger: true,
      });
      if (!ok) return;
    }
    await startFresh({ group: target.jira_group, report_date: target.report_date });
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
    if (personalMode) {
      return startPersonalGenerate({ group: target.group, report_date: target.report_date }, targetMember);
    }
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
      defaults.refetch(), reports.refetch(),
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
  const generating = personalMode ? personalBusy || personalRunning : busy || running;
  const jobTone = job?.status === "completed" ? "is-completed" : job?.status === "running" ? "is-running" : "is-failed";
  return (
    <div className="weekly-report-pane" data-testid="auto-weekly-report">
      <PageHeader
        title="自动周报"
        subtitle="按 JIRA 更新生成本周要点、客户项目与 Epic 分类周报（北京时间）。"
        actions={<button type="button" className="btn" onClick={() => void refresh()}>刷新</button>}
      />
      {form && (
        <div className="panel panel-body auto-weekly-form">
          <label className="weekly-report-field">
            <span>周报类型</span>
            <select className="input" value={personalMode ? "personal" : "overall"}
              onChange={e => setPersonalMode(e.target.value === "personal")} disabled={!canRun}>
              {canRun && <option value="overall">整体周报</option>}
              <option value="personal">个人周报</option>
            </select>
          </label>
          {personalMode && (
            <label className="weekly-report-field">
              <span>成员</span>
              <input className="input" aria-label="成员" list="auto-weekly-members"
                placeholder="选择或输入 JIRA 账号" disabled={!canRun}
                value={canRun ? memberInput : ownUsername} onChange={e => setMemberInput(e.target.value)} />
              <datalist id="auto-weekly-members">
                {defaults.data?.members?.map(item =>
                  <option key={item.username} value={item.username}>{item.display_name}</option>)}
              </datalist>
            </label>
          )}
          <label className="weekly-report-field">
            <span>JIRA 组</span>
            <input className="input" aria-label="JIRA 组" value={form.group} onChange={e => set("group", e.target.value)} disabled={!personalMode && running} />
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
          <button type="button" className="btn primary" disabled={dirty || generating || Boolean(windowPreview?.error) || (personalMode && !targetMember)} onClick={() => void generate()}>
            {(personalMode ? personalBusy : busy) ? "提交中…" : personalMode ? "生成个人周报" : "生成周报"}
          </button>
          <div className="auto-weekly-form-footer">
            <p className="hint">统计范围为上周日 00:00 至本周日 03:00，未到截止时间时统计到当前。{personalMode ? "每次生成都会重新查询 JIRA，定时任务会跳过已保存的个人周报。" : "手动生成只更新整体周报，保留已有个人周报。"}</p>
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
      {personalJob && (
        <div
          className={`panel panel-body auto-weekly-job-card ${personalJob.status === "completed" ? "is-completed" : personalJob.status === "running" ? "is-running" : "is-failed"}`}
          role="status"
        >
          <div className="auto-weekly-job-info">
            <strong>{personalJob.message}</strong>
            <p className="hint">{personalJob.user} · {personalJob.report_id} · {personalJob.member_username} · {formatLlmProgress(personalJob.elapsed_seconds, personalJob.llm)}</p>
          </div>
          {personalRunning && (
            <div className="auto-weekly-job-actions">
              <button type="button" className="btn sm danger" disabled={personalJob.stopping} onClick={() => void stopPersonal()}>
                {personalJob.stopping ? "正在中止…" : "中止生成"}
              </button>
              {error && <button type="button" className="btn sm" onClick={() => { setError(""); setPersonalRetry(n => n + 1); }}>重新连接进度</button>}
            </div>
          )}
        </div>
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
              <button key={item.id} className={`weekly-report-week weekly-report-week--stacked${item.id === selected ? " active" : ""}`} onClick={() => void select(item)}>
                <span>{autoWeekLabel(item)}</span>
                <small className="muted">{item.has_overall === false ? "仅个人周报 · " : ""}{item.jira_group} · {item.created_by} · {item.created_at}</small>
              </button>
            ))}
          </div>
          {reports.data?.length === 0 && (
            <EmptyState
              compact
              title="还没有自动周报"
              description="选择周五日期即可生成周报。"
            />
          )}
        </aside>
        <div className="weekly-report-main">
          {report.isError ? <Notice tone="error">{errorMessage(report.error)}</Notice> : report.data ?
            <ReportView
              key={`${viewer}:${selected}:${refreshKey}`}
              report={report.data}
              canRun={canRun}
              selectedMember={selectedMember}
              overallRunning={running || busy}
              personalRunning={personalRunning}
              personalBusy={personalBusy}
              onGenerateMember={startPersonalGenerate}
              onSelectMember={selectMember}
              onRegenerateOverall={regenerateOverall}
              onSaved={next => {
                client.setQueryData(queryKeys.autoWeeklyReport.report(user, selected), next);
                void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.reports(user) });
              }}
              onMemberSaved={(username, next) => {
                client.setQueryData(queryKeys.autoWeeklyReport.memberReport(user, selected, username), next);
                void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.report(user, selected) });
                void client.invalidateQueries({ queryKey: queryKeys.autoWeeklyReport.reports(user) });
              }}
            /> : (
              <div className="panel">
                <EmptyState title={selected ? "加载中…" : "从左侧选择自动周报"} />
              </div>
            )}
        </div>
      </div>
    </div>
  );
}

interface ReportDraft {
  target: "overall" | "member";
  memberUsername?: string;
  markdown: string;
  notes: string;
  revision: number;
}

function formatRosterLabel(item: AutoMemberRosterItem): string {
  const tags: string[] = [];
  if (item.is_self) tags.push("我");
  if (item.active_count > 0) tags.push(`${item.active_count} 单`);
  else if (item.assigned_only_count > 0) tags.push(`名下 ${item.assigned_only_count} 单`);
  if (!item.has_report) tags.push("未生成");
  return tags.length ? `${item.display_name}（${tags.join(" · ")}）` : item.display_name;
}

function ReportView({
  report,
  canRun,
  selectedMember,
  overallRunning, personalRunning, personalBusy, onGenerateMember,
  onSelectMember,
  onRegenerateOverall,
  onSaved,
  onMemberSaved,
}: {
  report: AutoReport;
  canRun: boolean;
  selectedMember: string;
  overallRunning: boolean;
  personalRunning: boolean;
  personalBusy: boolean;
  onGenerateMember: (input: AutoGenerateInput, username: string, revision: number) => Promise<void>;
  onSelectMember: (username: string) => Promise<void>;
  onRegenerateOverall: (report: AutoReport) => Promise<void>;
  onSaved: (next: AutoReport) => void;
  onMemberSaved: (username: string, next: AutoMemberReport) => void;
}) {
  const { user } = useAuth();
  const roster = report.member_roster ?? [];
  const hasOverall = report.has_overall !== false;
  const activeMember = roster.find(item => item.username === selectedMember)
    ?? (hasOverall ? null : roster.find(item => item.is_self) ?? roster[0]);
  const viewingPersonal = Boolean(activeMember);
  const memberQuery = useQuery({
    queryKey: queryKeys.autoWeeklyReport.memberReport(user, report.id, activeMember?.username ?? ""),
    queryFn: () => autoMemberReport(report.id, activeMember!.username),
    enabled: Boolean(activeMember?.has_report),
    refetchOnMount: "always",
  });
  const [draft, setDraft] = useState<ReportDraft | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    setDraft(null);
    setError("");
  }, [activeMember?.username]);

  const currentDoc = viewingPersonal ? memberQuery.data : report;
  const dirty = Boolean(
    draft && currentDoc && (draft.markdown !== currentDoc.markdown || draft.notes !== currentDoc.notes),
  );
  const setDirty = useUiStore(state => state.setAutoWeeklyReportDirty);
  useEffect(() => { setDirty(dirty); return () => setDirty(false); }, [dirty, setDirty]);
  useBeforeUnloadGuard(dirty);

  const canEditCurrent = viewingPersonal
    ? Boolean(activeMember?.can_manage && memberQuery.data)
    : canRun;

  async function save() {
    if (!draft) return;
    setSaving(true); setError("");
    try {
      if (draft.target === "member" && draft.memberUsername) {
        const next = await saveAutoMemberReport(
          report.id, draft.memberUsername, draft.markdown, draft.notes, draft.revision,
        );
        if (!alive.current) return;
        onMemberSaved(draft.memberUsername, next);
        setDraft(null);
        toast.success("个人周报已保存");
      } else {
        const next = await saveAutoReport(report.id, draft.markdown, draft.notes, draft.revision);
        if (!alive.current) return;
        onSaved(next); setDraft(null); toast.success("周报已保存，后续周报将参考这一版分类");
      }
    } catch (err) { if (alive.current) setError(errorMessage(err)); }
    finally { if (alive.current) setSaving(false); }
  }
  async function discard() {
    if (dirty && !(await confirmDialog({ body: "确认放弃未保存的周报修改？", confirmText: "放弃修改", danger: true }))) return;
    setDraft(null); setError("");
  }
  const weekLabel = autoWeekLabel(report);
  const headerTitle = activeMember
    ? `${weekLabel} · ${activeMember.display_name} 个人周报`
    : `${weekLabel} · ${report.jira_group}`;
  const docIssues = currentDoc?.evidence?.issues ?? [];
  const browseUrl = currentDoc?.jira_browse_url || report.jira_browse_url;

  return <div className="panel">
    <div className="panel-head">
      <strong>{headerTitle}</strong>
      {roster.length > 0 && (
        <select
          className="input auto-weekly-scope-select"
          aria-label="周报视角"
          value={activeMember?.username ?? ""}
          disabled={personalRunning || saving}
          onChange={e => void onSelectMember(e.target.value)}
        >
          {hasOverall && <option value="">整体周报</option>}
          {roster.map(item => (
            <option key={item.username} value={item.username}>{formatRosterLabel(item)}</option>
          ))}
        </select>
      )}
      <div className="spacer" />
      <div className="actions">
        {!draft && !viewingPersonal && canRun && (
          <button type="button" className="btn sm" disabled={overallRunning || dirty} onClick={() => void onRegenerateOverall(report)}>
            重新生成整体周报
          </button>
        )}
        {!draft && viewingPersonal && activeMember?.can_manage && (
          <button
            type="button"
            className="btn sm primary"
            disabled={personalBusy || personalRunning || dirty || (activeMember.has_report && !memberQuery.data)}
            onClick={() => void onGenerateMember(
              { group: memberQuery.data?.jira_group ?? report.jira_group, report_date: report.report_date },
              activeMember.username, memberQuery.data?.revision ?? 0,
            )}
          >
            {personalBusy ? "提交中…" : activeMember.has_report ? "重新生成个人周报" : "生成个人周报"}
          </button>
        )}
        {!draft && canEditCurrent && currentDoc && (
          <button
            type="button"
            className="btn sm"
            disabled={personalRunning}
            onClick={() => setDraft({
              target: viewingPersonal ? "member" : "overall",
              memberUsername: activeMember?.username,
              markdown: currentDoc.markdown,
              notes: currentDoc.notes,
              revision: currentDoc.revision,
            })}
          >
            编辑周报
          </button>
        )}
        {!draft && (!viewingPersonal || memberQuery.data) && (
          <button
            type="button"
            className="btn sm"
            onClick={() => {
              const promise = viewingPersonal && memberQuery.data
                ? downloadAutoMemberReport(memberQuery.data)
                : downloadAutoReport(report);
              void promise.catch(err => setError(errorMessage(err)));
            }}
          >
            下载 Markdown
          </button>
        )}
        {draft && (
          <>
            <button type="button" className="btn sm primary" disabled={saving || !dirty} onClick={() => void save()}>保存</button>
            <button type="button" className="btn sm" disabled={saving} onClick={() => void discard()}>取消</button>
          </>
        )}
      </div>
    </div>
    <div className="panel-body">
      {error && <Notice tone="error">{error}</Notice>}
      {viewingPersonal && !activeMember?.has_report ? (
        <EmptyState
          compact
          title={`${activeMember?.display_name} 的本周个人周报尚未生成`}
          description={
            activeMember?.can_manage
              ? "点击右上角「生成个人周报」，系统将基于该成员在当周工单中的评论与变更生成个人工作周报。"
              : "暂无可查看的个人周报内容。"
          }
        />
      ) : viewingPersonal && memberQuery.isLoading ? (
        <EmptyState compact title="加载个人周报中…" />
      ) : viewingPersonal && memberQuery.isError ? (
        <Notice tone="error">{errorMessage(memberQuery.error)}</Notice>
      ) : currentDoc ? (
        <>
          <div className="auto-weekly-meta">
            <p className="hint">
              统计窗口：{currentDoc.since} ～ {currentDoc.until}（终点不含） ·{" "}
              {"updated_at" in currentDoc && currentDoc.updated_at
                ? `${currentDoc.updated_by || currentDoc.created_by} · ${currentDoc.updated_at}`
                : `${currentDoc.created_by} · ${currentDoc.created_at}`}
            </p>
            {currentDoc.llm && <p className="hint">{formatLlmProgress(undefined, currentDoc.llm)}</p>}
          </div>
          {draft ? <>
            <label className="weekly-report-field"><span>周报正文</span><textarea className="input auto-weekly-editor" aria-label="周报正文" value={draft.markdown} onChange={e => setDraft({ ...draft, markdown: e.target.value })} /></label>
            <label className="weekly-report-field"><span>交付说明</span><textarea className="input auto-weekly-editor auto-weekly-editor--notes" aria-label="交付说明" value={draft.notes} onChange={e => setDraft({ ...draft, notes: e.target.value })} /></label>
          </> : <>
            <div className="auto-weekly-markdown"><Markdown value={currentDoc.markdown} /></div>
            <details className="auto-weekly-sources">
              <summary>交付说明与来源</summary>
              <div className="auto-weekly-sources-body">
                <Markdown value={currentDoc.notes} />
                {docIssues.length > 0 && (
                  <div className="auto-weekly-issue-list">
                    <strong>来源工单</strong>
                    <ul>
                      {docIssues.map(issue => (
                        <li key={issue.key}>
                          {browseUrl && /^https?:\/\//.test(browseUrl)
                            ? <a className="weekly-report-jira-link" href={`${browseUrl}${encodeURIComponent(issue.key)}`} target="_blank" rel="noreferrer">{issue.key}</a>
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
        </>
      ) : null}
    </div>
  </div>;
}
