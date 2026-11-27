import type { TestMetrics } from "./jiraTestingApi";

export const tokenNumber = (value: number | null | undefined) => value == null ? "未记录" : value.toLocaleString("zh-CN");

export function durationLabel(metrics?: TestMetrics) {
  if (metrics?.duration_seconds == null) return "—";
  const seconds = Math.floor(metrics.duration_seconds);
  const label = seconds >= 3600 ? `${Math.floor(seconds / 3600)} 小时 ${Math.floor(seconds % 3600 / 60)} 分 ${seconds % 60} 秒`
    : seconds >= 60 ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒` : `${seconds} 秒`;
  return label + (metrics.running ? "（进行中）" : metrics.duration_partial ? "（部分）" : "");
}

export function tokensLabel(metrics?: TestMetrics) {
  const usage = metrics?.tokens;
  return tokenNumber(usage?.total_tokens) + (usage?.status === "partial" ? "（部分）" : "");
}

