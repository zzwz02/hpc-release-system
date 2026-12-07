import type { Retest, Score } from "./jiraTestingApi";

export const levelLabel = (level?: number | null) =>
  level == null
    ? "待判定"
    : ({ 0: "未完成", 25: "少量完成", 50: "完成一部分", 75: "基本完成", 100: "完全完成" }[level] ?? "待判定");

export const scoreLabel = (score?: Score) =>
  !score ? "未计分" : `${score.earned}/${score.total}`;

export const retryAction = (value?: Retest) =>
  value?.action === "retest" ? "重新测试" : value?.action === "reevaluate" ? "重新初评" : "";
