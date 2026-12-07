import type { LlmTotals } from "../../lib/llmProgress";

export interface QaLog {
  release_id: string;
  filename: string;
  uploaded_at: string;
  uploaded_by: string;
  size_bytes: number;
  has_analysis: boolean;
  analysis_summary: string;
}

export interface QaAuditDetail {
  app_id?: string;
  field: string;
  label: string;
  old: unknown;
  new: unknown;
}

export interface QaAuditEntry {
  ts: string;
  user: string;
  role: string;
  app_id: string;
  release_id: string;
  event: string;
  message: string;
  detail: QaAuditDetail[];
}

export interface QaReportRowMeta {
  app_id: string;
  /** False for rows shown only because they were signed up in the compared cycle. */
  signed_up: boolean;
}

export interface QaReportTable {
  columns: string[];
  rows: string[][];
  rows_meta?: QaReportRowMeta[];
}

export interface QaReportsResponse {
  release_name: string;
  compare_release_id: string;
  compare_release_name: string;
  release_report: QaReportTable;
  test_cmd: QaReportTable;
  generated_at: string;
}

export interface QaAnalysisJob {
  job_id: string;
  release_id: string;
  status: string; // "running" | "done" | "error"
  started_at: string;
  finished_at: string | null;
  summary: string;
  error: string | null;
  progress: number | null;
  /** Seconds since the job started, worked out by the server. */
  elapsed_seconds?: number;
  /** LLM usage so far, counted like every LLM feature (lib/llmProgress). */
  llm?: LlmTotals | null;
  /** Who started it; every QA editor may watch and stop it. */
  user?: string;
  /** A stop was requested and the job is ending. */
  stopping?: boolean;
}

export interface QaUploadLogResponse {
  ok: boolean;
}

export interface QaStatusBatchResponse {
  ok: boolean;
  updated: number;
}

export type QaAnalyzeLogStartResponse = QaAnalysisJob;
