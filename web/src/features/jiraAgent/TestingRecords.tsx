import type { ReactNode } from "react";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { scoreLabel, retryAction } from "./testingScoringUtils";
import { durationLabel, tokensLabel } from "./testingMetrics";
import { currentResult, resultLabel, suiteSummary, SUITE_LABELS, type TestBatch, type TestRun, type TestSuite } from "./jiraTestingApi";

const scoreSummary = (suite: TestSuite) => suite.scores ? `AI 均分 ${suite.scores.average ?? "—"}` : "";
const STATUS: Record<string, string> = { queued: "排队中", running: "执行中", completed: "已完成", failed: "执行失败", cancelled: "已取消", interrupted: "已中断" };
const configuration = (config?: TestBatch["config"]) => config ? `${config.model || "未记录"} · ${config.effort || "未记录"}` : "—";
const suiteConfiguration = (suite: TestSuite) => configuration(suite.entries.find((item) => item.batch)?.batch?.config);
const backendLabel = (backend?: string) => backend === "opencode" ? "OpenCode" : backend === "codex" ? "Codex" : backend || "未记录";
const suiteBackend = (suite: TestSuite) => suite.executor_backend || suite.entries.find((item) => item.batch)?.batch?.config.executor_backend;

export function TestingRecords({ records, caseId, suite, selected, selectSuite, selectRun, action, rerun, retry, occupied, busy, children }: {
  records: TestSuite[]; caseId: string; suite?: TestSuite; selected: string;
  selectSuite: (id: string) => void; selectRun: (id: string) => void;
  action: (action: "stop" | "retry") => void; rerun: (ids: string[]) => void; busy: boolean; children: ReactNode;
  retry: (caseId: string, run: TestRun) => void; occupied: ReadonlySet<string>;
}) {
  const entries = (caseId ? records : suite ? [suite] : []).flatMap((record) => record.entries.filter((item) => !caseId || item.case_id === caseId).map((item) => ({ ...item, record })));
  if (caseId || suite) return <section id="test-batch-detail" className="test-batch-detail" aria-label={caseId ? "用例测试记录" : "批次详情"}>
    {!caseId && suite && <div className="test-suite-summary">
      <div className="test-run-heading"><div><h3>{suite.created_at}</h3>
        <p className="test-suite-config">执行后端：{backendLabel(suiteBackend(suite))} · 测试配置：{suiteConfiguration(suite)}</p>
        <p className="test-suite-meta">{suite.total} 个用例 · {SUITE_LABELS[suite.phase] ?? suite.phase}{suite.reviewed > 0 && ` · 人工评价 ${suite.reviewed} 个`}</p>
      </div><div className="actions">
        {!suite.active && <button className="btn sm" disabled={busy} onClick={() => rerun(suite.entries.map((item) => item.case_id))}>再次运行本批</button>}
        {!suite.id.startsWith("legacy:") && (suite.status === "preparing" || suite.entries.some((item) => item.batch?.runs.some((run) => run.status === "queued"))) && <button className="btn sm" onClick={() => action("stop")}>停止后续测试</button>}
        {suite.status === "failed" && <button className="btn sm" onClick={() => action("retry")}>重试准备</button>}
      </div></div>
      <p className="test-counts">{suiteSummary(suite)}</p><p className="test-score-meta">{scoreSummary(suite)}</p>
      {suite.active && <p className="test-progress">分析结束 {suite.finished}/{suite.total} · 初评结束 {suite.evaluated}/{suite.total}</p>}
      {suite.phase === "preparing" && <p role="status">正在准备本批测试。</p>}
      {suite.status === "stopped" && <p className="hint">后续测试已停止，已启动的任务继续执行。</p>}
      {suite.error && <Notice tone="error" className="mt-8 mb-0">{suite.error}</Notice>}
    </div>}
    {!entries.length ? <EmptyState title="尚无测试记录" description="勾选左侧用例后开始测试。" /> : <div className="table-wrap test-table-wrap"><table className="test-runs-table test-case-runs" aria-label="测试记录">
      <thead><tr><th>{caseId ? "测试时间" : "用例"}</th><th>执行后端</th>{caseId && <th>测试配置</th>}<th>执行</th><th>执行耗时</th><th>Token</th><th>AI 得分</th><th>评价</th><th>详情</th></tr></thead>
      <tbody>{entries.flatMap((item) => item.batch ? item.batch.runs.map((run) => {
        const active = ["queued", "running"].includes(run.status) || run.delivery_status === "collecting";
        const result = currentResult(run);
        const evaluating = run.evaluation?.status === "running";
        return <tr key={run.conversation_id} className={selected === run.conversation_id ? "selected" : ""}>
          <td className={caseId ? "" : "test-run-name"}>{caseId ? item.record.created_at : <strong>{item.title}</strong>}</td>
          <td>{backendLabel(item.batch?.config.executor_backend || suiteBackend(item.record))}</td>
          {caseId && <td>{configuration(item.batch?.config)}</td>}
          <td><span className={`test-run-status ${active ? "test-running" : run.status === "failed" ? "test-failed" : "muted"}`}>{STATUS[run.status] ?? run.status}{run.delivery_status === "collecting" ? " · 回收文件中" : run.delivery_status === "incomplete" ? " · 交付不完整" : ""}</span></td>
          <td>{durationLabel(run.metrics)}</td><td>{tokensLabel(run.metrics)}</td>
          <td className="test-score-cell">{active ? "—" : scoreLabel(result.score)}</td>
          <td className="test-run-verdict"><div className="test-verdict-actions"><span className={`test-run-review pill ${{ pass: "ok", fail: "bad", partial: "warn" }[result.decision] ?? ""}`}>{active ? "—" : result.source === "system" && evaluating ? "初评中" : resultLabel(run)}</span>{!active && retryAction(result.retest) && <button className="btn sm" disabled={busy || (result.retest?.action === "retest" && occupied.has(item.case_id))} onClick={() => retry(item.case_id, run)}>{retryAction(result.retest)}</button>}</div></td>
          <td><button className="test-text-button" aria-expanded={selected === run.conversation_id} aria-controls="test-run-detail" onClick={() => selectRun(selected === run.conversation_id ? "" : run.conversation_id)}>{selected === run.conversation_id ? "收起" : "展开"}</button></td>
        </tr>;
      }) : [<tr key={`${item.record.id}:${item.case_id}`}><td className={caseId ? "" : "test-run-name"}>{caseId ? item.record.created_at : item.title}</td><td>{backendLabel(suiteBackend(item.record))}</td>{caseId && <td>{suiteConfiguration(item.record)}</td>}<td>{item.record.status === "stopped" ? "已取消" : item.record.status === "failed" ? "准备失败" : "准备中"}</td><td>—</td><td>未记录</td><td>—</td><td>—</td><td>—</td></tr>])}</tbody>
    </table></div>}
    {children}
  </section>;

  if (!records.length) return <EmptyState title="尚无测试记录" description="勾选左侧用例后开始测试。" />;
  return <div className="table-wrap test-table-wrap"><table className="test-runs-table test-suite-table" aria-label="批次记录">
    <thead><tr><th>测试时间</th><th>用例</th><th>执行后端</th><th>测试配置</th><th>状态</th><th>结果汇总</th><th>详情</th></tr></thead>
    <tbody>{records.map((item) => <tr key={item.id}>
      <td>{item.created_at}</td><td className="test-run-name">{item.entries.length === 1 ? item.entries[0].title : `${item.total} 个用例`}</td>
      <td>{backendLabel(suiteBackend(item))}</td>
      <td>{suiteConfiguration(item)}</td>
      <td><span className={item.active ? "test-running" : "muted"}>{SUITE_LABELS[item.phase] ?? item.phase}</span></td>
      <td className="test-batch-result">{suiteSummary(item)}<small className="test-score-meta">{scoreSummary(item)}</small></td><td><button className="test-text-button" onClick={() => selectSuite(item.id)}>查看</button></td>
    </tr>)}</tbody>
  </table></div>;
}
