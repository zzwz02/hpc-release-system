import type { Score, Retest } from "./jiraTestingApi";
import { retryAction, scoreLabel } from "./testingScoringUtils";

export function ScoreSummary({ score, retest, retry, disabled }: { score?: Score; retest?: Retest; retry?: () => void; disabled?: boolean }) {
  return <div className="test-score-summary">
    {score && <strong>AI 得分：{scoreLabel(score)}</strong>}
    {retryAction(retest) && retry && <button className="btn sm" disabled={disabled} onClick={retry}>{retryAction(retest)}</button>}
    {retryAction(retest) && !!retest?.reasons.length && <details className="test-retest"><summary>查看原因</summary>
      {retest?.reasons.map((item, index) => <p key={index}>{item.reason}<br /><span className="muted">恢复条件：{item.condition}</span></p>)}
    </details>}
  </div>;
}
