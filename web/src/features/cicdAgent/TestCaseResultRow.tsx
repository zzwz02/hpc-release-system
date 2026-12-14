import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { analyzeFailureTestCase, type FailureRecordDetail, type TestCaseAnalysis } from "./cicdAgentApi";
import { formatDateTime } from "./failureFormatters";

type TestGroup = NonNullable<FailureRecordDetail["test_summary"]>["groups"][number];
type TestCase = TestGroup["cases"][number];

const caseStatusLabels: Record<string, string> = {
  Passed: "通过",
  Failed: "失败",
  Timeout: "超时",
  Aborted: "中止",
  CANCEL: "取消",
  Exception: "执行异常",
};

const archiveLabels = {
  not_archived: "",
  pending: "等待归档",
  capturing: "正在采集归档",
  retry: "归档待重试",
  complete: "已归档",
  partial: "已归档部分证据",
  unavailable: "日志不可用",
  expired: "归档已过期",
};

const timeoutTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium", hour12: false,
});

function pullDuration(ms: number) {
  const seconds = Math.round(ms / 1000);
  return seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
}

interface Props {
  recordId: number;
  group: TestGroup;
  testCase: TestCase;
  readOnly: boolean;
}

export function TestCaseResultRow({ recordId, group, testCase, readOnly }: Props) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<TestCaseAnalysis>();
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const analysisId = useId();
  const analysis = useMutation({
    mutationFn: (reanalyze: boolean) => analyzeFailureTestCase(recordId, {
      ecc_state: group.ecc_state,
      chip: group.chip,
      arch: group.arch,
      platform: group.platform,
      image_alias: group.image_alias,
      name: testCase.name,
      image: testCase.image,
      ...(reanalyze ? { reanalyze: true } : {}),
    }),
    onSuccess: (next) => {
      setResult(next);
      if (next.analyzed_at && next.analyzed_at !== testCase.analyzed_at) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.cicdAgent.failureDetail(user, recordId, "active") });
      }
    },
  });
  const abnormal = ["Failed", "Timeout", "Exception"].includes(testCase.status);
  const canAnalyze = !readOnly && abnormal;
  const pullTiming = result?.image_pull_timing;
  const saved = Boolean(testCase.analyzed_at || result?.status === "analyzed");
  const running = result?.status === "analyzing" || result?.analysis_in_progress;
  const canRetry = result && result.archive_status !== "expired" && result.archive_status !== "unavailable";

  function toggleAnalysis() {
    if (!open && !analysis.isPending && (!result || saved || running)) analysis.mutate(false);
    setOpen(!open);
  }

  return <>
    <tr>
      <td>{testCase.name}</td>
      <td className={abnormal ? "case-result-failed" : undefined}>{caseStatusLabels[testCase.status] || testCase.status}</td>
      <td>{testCase.duration || "N/A"}</td>
      <td>{testCase.image}</td>
      {!readOnly && <td>{canAnalyze && (
        <button type="button" className="btn sm" aria-expanded={open} aria-controls={analysisId} onClick={toggleAnalysis}>
          {open ? "收起分析" : saved ? "查看分析" : "分析此用例"}
        </button>
      )}</td>}
    </tr>
    {canAnalyze && open && (
      <tr className="case-analysis-row">
        <td colSpan={5}>
          <section id={analysisId} className="case-analysis" aria-label="用例日志分析">
            <h5>用例日志分析</h5>
            {analysis.isPending && (analysis.variables || !result) && <p role="status">
              {analysis.variables ? "正在重新分析…" : saved ? "正在读取已保存的分析…" : "正在读取用例证据并分析日志…"}
            </p>}
            {analysis.isError && <Notice tone="error">{errorMessage(analysis.error)}</Notice>}
            {result && <>
              <p className="muted">
                {[result.binding.platform, `ECC ${result.binding.ecc_state}`, result.binding.agent_host,
                  result.binding.step_id && `Jenkins 步骤 ${result.binding.step_id}`,
                  result.archive_status && archiveLabels[result.archive_status],
                  result.archived_at && result.evidence_source === "archive" && formatDateTime(result.archived_at),
                  result.analyzed_at && `分析于 ${formatDateTime(result.analyzed_at)}`
                ].filter(Boolean).join(" · ")}
              </p>
              <p><strong>{result.summary}</strong></p>
              {result.has_new_evidence && <p className="muted">有新证据，可重新分析。当前显示上次结论。</p>}
              {result.analysis_in_progress && <p role="status">正在重新分析，当前显示上次结论。</p>}
              {result.refresh_error && <Notice tone="error">重新分析未完成。{result.refresh_error}</Notice>}
              {pullTiming && <p className="muted">
                同阶段镜像拉取累计 {pullDuration(pullTiming.total_ms)}，最长单次 {pullDuration(pullTiming.longest_ms)}
                {pullTiming.budget_percent !== null && `，占超时预算 ${pullTiming.budget_percent}%`}
                {pullTiming.severity === "high" && "。拉取严重占用测试时间。"}
                {pullTiming.severity === "noticeable" && "。拉取明显占用测试时间。"}
              </p>}
              {result.uncertainty && <p>{result.uncertainty}</p>}
              {result.capture_note && result.capture_note !== result.summary && <p>{result.capture_note}</p>}
              {!!result.evidence.length && <>
                <h6>关键日志</h6>
                <pre>{result.evidence.map(({ line, text }) => `${line}  ${text}`).join("\n")}</pre>
              </>}
              {!!result.log_excerpt.length && (
                <details>
                  <summary>{result.truncated ? "查看步骤日志末尾" : "查看步骤日志原文"}</summary>
                  <pre>{result.log_excerpt.map(({ line, text }) => `${line}  ${text}`).join("\n")}</pre>
                </details>
              )}
              {!!result.timeout_events?.length && <>
                <h6>Jenkins 超时记录（北京时间）</h6>
                <pre>{result.timeout_events.map(({ step_id, timestamp_ms, text }) =>
                  `${timeoutTime.format(timestamp_ms)}  步骤 ${step_id}  ${text}`
                ).join("\n")}</pre>
              </>}
              <a href={result.binding.step_log_url || result.binding.console_url} target="_blank" rel="noreferrer">
                {result.binding.step_log_url ? "在 Jenkins 查看步骤日志" : "在 Jenkins 查看控制台"}
              </a>
            </>}
            {!analysis.isPending && (running || analysis.isError || canRetry) && (
              <button type="button" className="btn sm" onClick={() => analysis.mutate(!running)}>
                {running ? "查看进度" : "重新分析"}
              </button>
            )}
          </section>
        </td>
      </tr>
    )}
  </>;
}
