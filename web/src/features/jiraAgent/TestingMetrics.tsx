import type { TestMetrics } from "./jiraTestingApi";

import { durationLabel, tokensLabel, tokenNumber as number } from "./testingMetrics";

export function TestingMetrics({ metrics }: { metrics?: TestMetrics }) {
  const usage = metrics?.tokens;
  return <section aria-label="测试用量" className="test-run-config">
    <p><strong>执行耗时：{durationLabel(metrics)} · Token：{tokensLabel(metrics)}</strong></p>
    {usage && <>
      <p>输入：{number(usage.input_tokens)} · 输出：{number(usage.output_tokens)}</p>
      <p>缓存读取：{number(usage.cache_read_tokens)} · 缓存写入：{number(usage.cache_write_tokens)} · 思考：{number(usage.reasoning_tokens)}</p>
    </>}
    <details><summary>统计口径</summary><p className="hint">累计本次测试及继续执行的用量。耗时从出队到执行结束，包含准备与工具运行，不含排队、两次执行间的等待及 AI 初评。
      输入已含缓存，输出已含思考，不重复相加。Token 按执行服务上报记录，不等同于账单。
      {!usage && "历史记录或未上报的 Token 显示为未记录。"}
      {usage?.status === "partial" && "当前仅记录了部分用量，尚未确认本次执行的最终数值。"}</p></details>
  </section>;
}
