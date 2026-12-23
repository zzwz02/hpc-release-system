export type Mode = "master" | "release";
export type Rule = {
  enabled: boolean;
  project: string;
  apps: string[];
  ecc_off: boolean;
};
export type Rules = Record<string, Rule>;
export type Item = {
  chip: string;
  case: string;
  platform: string;
  resource: string;
  alias: string;
  target: string;
  ecc: string;
  missing?: string;
  cicd?: string;
  mysql?: string;
  test_number?: number;
  test_url?: string;
  task_aborted?: boolean;
  report_error?: string;
  test_job?: string;
};
export type Attempt = {
  status: string;
  number: number;
  job: string;
  started: string;
  commit: string;
  reason: string;
  source: string;
  url?: string;
  reference?: { job_name: string; build_number: number; build_url: string };
  items: Item[];
  skipped: Item[];
  ignored: string[];
  failures: {
    id: number;
    failed_stage: string;
    chip: string;
    build_number: number;
    job_name: string;
    record_source: string;
    workbench_origin?: string;
  }[];
  images: { alias: string; target: string; digest: string }[];
  tasks: {
    chip: string;
    job: string;
    number: number;
    resource: string;
    entered: string[][];
    lookup_failed?: boolean;
    task_result?: string;
    task_url?: string;
    report_error?: string;
  }[];
};
export type Row = {
  app_id: string;
  name: string;
  app_name: string;
  app_version: string;
  owners: string[];
  repo: string;
  branch: string;
  project: string;
  version: string;
  arch: string;
  expected_commit?: string;
  locked: boolean;
  status: string;
  history: Attempt[];
  current: number;
  planned: Item[];
  ignored: string[];
  aliases: string[];
};
export type Board = {
  scope: "mine" | "all";
  rows: Row[];
  day: string;
  mode: Mode;
  version: string;
  versions: string[];
  release_id: string;
  ongoing: boolean;
  sealed: boolean;
  authorized: boolean;
  rules: Rules;
  total_apps: number;
  estimated: boolean;
  warning: string;
  snapshot_at?: string;
  database_available?: boolean;
  updated_at: string;
  captured_at: string;
  releases: {
    id: string;
    name: string;
    sealed: boolean;
    versions: { name: string; enabled: boolean }[];
  }[];
};
export const labels: Record<string, string> = {
  complete: "结果完整",
  partial: "部分缺失",
  skipped: "重复构建拦截",
  failure: "构建失败",
  gate: "准入拦截",
  no_tests: "无需测试",
  no_output: "无产物",
  no_images: "无匹配产物",
  no_start: "未发现测试启动记录",
  no_results: "测试已启动，无结果",
  excluded: "策略忽略",
  pending_test: "待测试",
  no_build: "未发现构建记录",
  pending_build: "待构建",
  locked: "构建锁定",
  config: "配置待核实",
  unknown_images: "产物清单待核实",
  history: "有镜像，缺构建成功回执",
  unverified: "报名提交待核实",
  cancelled: "构建取消",
  changed: "报名版本已更新，未检测到新构建",
  not_applicable: "无适用构建",
  unconfirmed: "构建未确认",
  running: "构建中",
  finishing: "正在确认构建",
  started: "已启动，终态未知",
  prep_failed: "测试前异常",
  test_failed: "测试任务失败",
};
export const gaps = [
  "partial",
  "no_start",
  "no_results",
  "test_failed",
  "prep_failed",
  "pending_test",
];
export const tracked = ["complete", ...gaps];
export const current = (row: Row) =>
  row.history[row.current] as Attempt | undefined;
export const count = (items: Item[]) =>
  items.filter((i) => i.cicd || i.mysql).length;
export const missing8 = (row: Row) =>
  tracked.includes(row.status) &&
  current(row)?.items.some((i) => i.resource === "host_1x8" && i.missing);
export const itemKey = (i: Item) =>
  [i.case, i.alias, i.target, i.chip, i.resource, i.ecc].join("|");
export const tone = (s: string) =>
  s === "complete"
    ? "ok"
    : [
          "failure",
          "no_build",
          "no_start",
          "gate",
          "prep_failed",
          "test_failed",
          "no_results",
        ].includes(s)
      ? "bad"
      : [
            "partial",
            "config",
            "unknown_images",
            "unverified",
            "changed",
            "history",
            "no_images",
            "unconfirmed",
          ].includes(s)
        ? "warn"
        : s.startsWith("pending") || s === "running"
          ? "info"
          : "neutral";
export const key = (r: Row) =>
  [r.app_id, r.version, r.project, r.arch].join("|");
export const resource = (value: string) =>
  value === "host_1x8" ? "8 卡" : value || "单卡";

export const sourceLabels = {
  database: "仅测试数据库有记录",
  workbench: "仅工作台有记录",
  conflict: "两端结果冲突",
};
export const comparison = (i: Item, available = true) => {
  if (!available || (!i.cicd && !i.mysql)) return "";
  if (!i.cicd) return "database";
  if (!i.mysql) return "workbench";
  return i.cicd.toLowerCase() === i.mysql.toLowerCase() ? "" : "conflict";
};
const outcomes: Record<string, string> = {
  failed: "失败",
  timeout: "超时",
  exception: "异常",
  aborted: "中止",
  cancel: "取消",
};
export function resultTone(value: string) {
  const v = value.toLowerCase();
  if (v === "passed") return "ok";
  if (v === "cancel" || v === "aborted") return "warn";
  return "bad";
}
export const abnormal = (i: Item) =>
  [i.mysql, i.cicd].some((v) => v && resultTone(v) !== "ok");

export function summary(items: Item[]) {
  const results = count(items);
  const errors = items.filter(abnormal);
  const severity = items.some((i) =>
    [i.mysql, i.cicd].some((v) => v && resultTone(v) === "bad"),
  )
    ? "bad"
    : errors.length || results < items.length
      ? "warn"
      : "ok";
  const details = new Map<string, number>();
  for (const i of errors) {
    const status =
      comparison(i) === "conflict"
        ? "结果冲突"
        : outcomes[(i.cicd || i.mysql || "").toLowerCase()] || "异常";
    const text = resource(i.resource) + status;
    details.set(text, (details.get(text) || 0) + 1);
  }
  const notes = [...details].map(([label, n]) =>
    n === 1 ? label : label + " " + n + " 项",
  );
  const missing = items.filter((i) => !i.cicd && !i.mysql);
  if (missing.length) {
    const eight = missing.some((i) => i.resource === "host_1x8");
    const noStart = missing.every((i) => i.missing === "未发现启动记录");
    if (missing.every((i) => i.task_aborted))
      notes.push((eight ? "8 卡" : "") + "任务中止");
    else if (missing.every((i) => i.missing === "待测试"))
      notes.push(eight ? "8 卡待测试" : "待测试");
    else if (eight)
      notes.push(
        missing.every((i) => i.resource === "host_1x8")
          ? "缺 8 卡"
          : "缺结果（含 8 卡）",
      );
    else if (noStart) notes.push("无启动记录");
    else notes.push("缺 " + missing.length + " 项结果");
  }
  return { severity, results, errors: errors.length, notes };
}

export const caseMatches = (item: Item, filter: string, available: boolean) => {
  if (!filter) return true;
  if (filter === "missing") return !item.mysql && !item.cicd;
  if (filter === "abnormal") return abnormal(item);
  if (filter === "host_1x8") return item.resource === filter;
  return comparison(item, available) === filter;
};
