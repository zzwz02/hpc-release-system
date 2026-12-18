import { apiFetch, apiGet, apiGetText, apiPost, apiPostNdjson } from "../../api/http";
import { triggerBlobDownload } from "../../lib/csv";
import type { LlmTotals } from "../../lib/llmProgress";

const BASE = "/api/weekly-report/auto";
export interface AutoOptions { group: string; since: string; until: string; report_date: string }
export interface AutoDefaults extends AutoOptions {
  self_username: string;
  members: { username: string; display_name: string }[];
}
export interface AutoGenerateInput { group: string; report_date: string }
export interface AutoWeeklySchedule {
  enabled: boolean;
  jira_group: string;
  weekday: number;
  weekday_label: string;
  hour: number;
  minute: number;
  last_scheduled_report_date: string;
  last_triggered_at: string;
  last_job_id: string;
  last_status: string;
  last_error: string;
  updated_at: string;
  updated_by: string;
  next_run_at: string;
  next_report_date: string;
  next_window_since: string;
  next_window_until: string;
}
export interface AutoWeeklyScheduleSaveInput {
  enabled: boolean;
  jira_group: string;
  weekday: number;
  hour: number;
  minute: number;
}
export interface AutoReportSummary {
  has_overall?: boolean;
  legacy_id?: string | null;
  id: string; jira_group: string; since: string; until: string; report_date: string;
  week_key?: string; week_label?: string;
  created_by: string; created_at: string; revision: number;
}
export interface AutoMemberRosterItem {
  username: string;
  display_name: string;
  active_count: number;
  assigned_only_count: number;
  has_report: boolean;
  updated_at: string;
  can_manage: boolean;
  is_self: boolean;
}
export interface AutoMemberReportSummary {
  id: string;
  report_id: string;
  report_date: string;
  week_key?: string;
  week_label?: string;
  jira_group: string;
  member_username: string;
  member_display_name: string;
  since: string;
  until: string;
  created_by: string;
  created_at: string;
  updated_by: string;
  updated_at: string;
  revision: number;
}
export interface AutoMemberReport extends AutoMemberReportSummary {
  markdown: string;
  notes: string;
  llm: LlmTotals;
  jira_browse_url?: string;
  can_manage: boolean;
  is_self: boolean;
  evidence: {
    issues: { key: string; summary: string; involvement?: string }[];
    validation_warnings?: string[];
  };
}
export interface AutoPersonalJob {
  id: string;
  status: "running" | "completed" | "failed" | "cancelled";
  stopping: boolean;
  message: string;
  error: string;
  report_id: string;
  member_username: string;
  user: string;
  elapsed_seconds: number;
  llm: LlmTotals;
}
export interface AutoReport extends AutoReportSummary {
  markdown: string; notes: string; llm: LlmTotals;
  jira_browse_url?: string;
  evidence: { warnings: string[]; issues: { key: string; summary: string }[]; skipped: string[]; validation_warnings?: string[] };
  member_roster?: AutoMemberRosterItem[];
  member_reports?: AutoMemberReportSummary[];
}
export interface AutoJob {
  id: string; status: "running" | "completed" | "failed" | "cancelled";
  stopping: boolean; resumed?: boolean; message: string; error: string; user: string; options: AutoOptions;
  report_id: string; elapsed_seconds: number; llm: LlmTotals;
}
export interface AutoCheckpointProgress {
  evidence_ready: boolean; total_chunks: number; facts_done: number;
  draft_ready: boolean; draft_generated: boolean; reviews_done: number; revision_generated: boolean;
}
export interface AutoCheckpoint {
  report_date: string; week_key?: string; week_label?: string; options: AutoOptions; running: boolean;
  status: "running" | "failed" | "cancelled" | "interrupted";
  stage: string; error: string; created_by: string; updated_by: string;
  created_at: string; updated_at: string; elapsed_seconds: number; llm: LlmTotals;
  progress: AutoCheckpointProgress;
}

export function formatAutoWeek(reportDate: string): { weekKey: string; label: string } {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(reportDate.trim());
  if (!match) return { weekKey: "", label: reportDate };
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const utc = new Date(Date.UTC(year, month - 1, day));
  if (
    utc.getUTCFullYear() !== year
    || utc.getUTCMonth() !== month - 1
    || utc.getUTCDate() !== day
  ) {
    return { weekKey: "", label: reportDate };
  }
  const isoWeekday = utc.getUTCDay() === 0 ? 7 : utc.getUTCDay();
  const monday = new Date(utc.getTime() - (isoWeekday - 1) * 86_400_000);
  const sunday = new Date(monday.getTime() + 6 * 86_400_000);
  const thursday = new Date(monday.getTime() + 3 * 86_400_000);
  const isoYear = thursday.getUTCFullYear();
  const jan4 = new Date(Date.UTC(isoYear, 0, 4));
  const jan4IsoWeekday = jan4.getUTCDay() === 0 ? 7 : jan4.getUTCDay();
  const week1Monday = new Date(jan4.getTime() - (jan4IsoWeekday - 1) * 86_400_000);
  const weekNo = Math.round((monday.getTime() - week1Monday.getTime()) / (7 * 86_400_000)) + 1;
  const weekCode = `W${String(weekNo).padStart(2, "0")}`;
  return {
    weekKey: `${isoYear}-${weekCode}`,
    label: `${isoYear} ${weekCode}（${monday.getUTCMonth() + 1}月${monday.getUTCDate()}日-${sunday.getUTCMonth() + 1}月${sunday.getUTCDate()}日）`,
  };
}

export function autoWeekKey(item: { report_date: string; week_key?: string }): string {
  return item.week_key || formatAutoWeek(item.report_date).weekKey;
}

export function autoWeekLabel(item: { report_date: string; week_label?: string }): string {
  return item.week_label || formatAutoWeek(item.report_date).label;
}

function formatBeijingUtcMs(ms: number): string {
  const d = new Date(ms);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
}

export function previewWindowForReportDate(
  reportDate: string,
  now: Date = new Date(),
): { since: string; until: string; error?: undefined } | { error: string; since?: undefined; until?: undefined } {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(reportDate.trim());
  if (!match) return { error: "请选择有效的周五周报日期" };
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const fridayUtc = new Date(Date.UTC(year, month - 1, day));
  if (
    fridayUtc.getUTCFullYear() !== year
    || fridayUtc.getUTCMonth() !== month - 1
    || fridayUtc.getUTCDate() !== day
  ) {
    return { error: "请选择有效的周五周报日期" };
  }
  if (fridayUtc.getUTCDay() !== 5) return { error: "周报日期必须是周五" };
  const startDay = new Date(fridayUtc.getTime() - 5 * 86_400_000);
  const nominalEndDay = new Date(fridayUtc.getTime() + 2 * 86_400_000);
  const startMs = Date.UTC(startDay.getUTCFullYear(), startDay.getUTCMonth(), startDay.getUTCDate(), 0, 0, 0);
  const nominalEndMs = Date.UTC(nominalEndDay.getUTCFullYear(), nominalEndDay.getUTCMonth(), nominalEndDay.getUTCDate(), 3, 0, 0);
  const currentBeijingMinuteMs = Math.floor((now.getTime() + 8 * 3600_000) / 60_000) * 60_000;
  const endMs = Math.min(nominalEndMs, currentBeijingMinuteMs);
  if (endMs <= startMs) return { error: "该周统计窗口尚未开始，请选择本周或历史周五" };
  return { since: formatBeijingUtcMs(startMs), until: formatBeijingUtcMs(endMs) };
}

export const autoDefaults = () => apiGet<AutoDefaults>(`${BASE}/defaults`);
export const autoWeeklySchedule = () => apiGet<AutoWeeklySchedule>(`${BASE}/schedule`);
export const saveAutoWeeklySchedule = (payload: AutoWeeklyScheduleSaveInput) =>
  apiPost<AutoWeeklySchedule>(`${BASE}/schedule/save`, payload);
export const autoReports = async () => (await apiGet<{ reports: AutoReportSummary[] }>(`${BASE}/reports`)).reports;
export const autoReport = (id: string) => apiGet<AutoReport>(`${BASE}/reports/${encodeURIComponent(id)}`);
export const generateReport = (options: AutoGenerateInput) => apiPost<AutoJob>(`${BASE}/generate`, options);
export const autoJobs = async () => (await apiGet<{ jobs: AutoJob[] }>(`${BASE}/jobs`)).jobs;
export const autoCheckpoints = async () => (await apiGet<{ checkpoints: AutoCheckpoint[] }>(`${BASE}/checkpoints`)).checkpoints;
export const resumeAutoCheckpoint = (reportDate: string) =>
  apiPost<AutoJob>(`${BASE}/checkpoints/${encodeURIComponent(reportDate)}/resume`, {});
export const clearAutoCheckpoint = (reportDate: string) =>
  apiFetch<{ deleted: boolean; report_date: string }>(`${BASE}/checkpoints/${encodeURIComponent(reportDate)}`, { method: "DELETE" });
export const cancelAutoJob = (id: string) => apiPost<AutoJob>(`${BASE}/jobs/${encodeURIComponent(id)}/cancel`, {});
export const watchAutoJob = (id: string, onItem: (job: AutoJob) => void, signal: AbortSignal) =>
  apiPostNdjson<AutoJob>(`${BASE}/jobs/${encodeURIComponent(id)}/watch`, {}, onItem, { signal });
export const saveAutoReport = (id: string, markdown: string, notes: string, revision: number) =>
  apiFetch<AutoReport>(`${BASE}/reports/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify({ markdown, notes, revision }) });
export async function downloadAutoReport(report: AutoReport) {
  const { text } = await apiGetText(`${BASE}/reports/${encodeURIComponent(report.id)}/export`);
  triggerBlobDownload(`周报_${report.report_date}_简洁版.md`, new Blob([text], { type: "text/markdown;charset=utf-8" }));
}
export const autoMemberReport = (reportId: string, username: string) =>
  apiGet<AutoMemberReport>(`${BASE}/reports/${encodeURIComponent(reportId)}/members/${encodeURIComponent(username)}`);
export const saveAutoMemberReport = (
  reportId: string,
  username: string,
  markdown: string,
  notes: string,
  revision: number,
) =>
  apiFetch<AutoMemberReport>(`${BASE}/reports/${encodeURIComponent(reportId)}/members/${encodeURIComponent(username)}`, {
    method: "PUT",
    body: JSON.stringify({ markdown, notes, revision }),
  });
export async function downloadAutoMemberReport(report: AutoMemberReport) {
  const { text } = await apiGetText(
    `${BASE}/reports/${encodeURIComponent(report.report_id)}/members/${encodeURIComponent(report.member_username)}/export`,
  );
  const label = report.member_display_name || report.member_username;
  triggerBlobDownload(`个人周报_${report.report_date}_${label}.md`, new Blob([text], { type: "text/markdown;charset=utf-8" }));
}
export const generateAutoMemberReport = (input: AutoGenerateInput & { username: string; revision: number }) =>
  apiPost<AutoPersonalJob>(`${BASE}/personal-generate`, input);
export const watchAutoPersonalJob = (id: string, onItem: (job: AutoPersonalJob) => void, signal: AbortSignal) =>
  apiPostNdjson<AutoPersonalJob>(`${BASE}/personal-jobs/${encodeURIComponent(id)}/watch`, {}, onItem, { signal });
export const cancelAutoPersonalJob = (id: string) =>
  apiPost<AutoPersonalJob>(`${BASE}/personal-jobs/${encodeURIComponent(id)}/cancel`, {});
