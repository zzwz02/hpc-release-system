import type { Score, Retest } from "./jiraTestingApi";

export const levelLabel = (level?: number | null) => level == null ? "待判定" : ({ 0: "未完成", 25: "少量完成", 50: "完成一部分", 75: "基本完成", 100: "完全完成" }[level] ?? "待判定");
export const scoreLabel = (score?: Score) => !score ? "未计分" : `${score.earned}/${score.total}`;
export const retryAction = (value?: Retest) => value?.action === "retest" ? "重新测试" : value?.action === "reevaluate" ? "重新初评" : "";

export function ScoreSummary({ score, retest, retry, disabled }: { score?: Score; retest?: Retest; retry?: () => void; disabled?: boolean }) {
  return <div className="test-score-summary">
    {score && <strong>AI 得分：{scoreLabel(score)}</strong>}
    {retryAction(retest) && retry && <button className="btn sm" disabled={disabled} onClick={retry}>{retryAction(retest)}</button>}
    {retryAction(retest) && !!retest?.reasons.length && <details className="test-retest"><summary>查看原因</summary>
      {retest?.reasons.map((item, index) => <p key={index}>{item.reason}<br /><span className="muted">恢复条件：{item.condition}</span></p>)}
    </details>}
  </div>;
}
