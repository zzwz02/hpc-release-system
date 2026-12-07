import {
  cicdCommunityArtifactMetadata,
  cicdPayloadConfigLabels,
  type CicdCommunityArtifact,
} from "../../lib/domainMetadata";
import { formatCicdRepoPath } from "../../lib/git";
import type { CicdRequest, CicdTask } from "../../types";

export const REQ_TYPE_LABEL: Record<string, string> = {
  create: "新建",
  modify: "修改",
  owner_transfer: "负责人变更",
};

export const REQ_STATUS_LABEL: Record<string, string> = {
  pending: "等待 RM 审批",
  approved: "已通过",
  rejected: "已拒绝",
  cancelled: "已取消",
};

export const FIELD_LABEL: Record<string, string> = {
  app_name: "项目名称",
  app_version: "项目版本",
  repo_name: "仓库名",
  branch: "分支",
  doc_target: "类型",
  app_type: "App 类型",
  build_product: "构建产物",
  owner_username: "负责人",
  status: "CICD 状态",
  ...cicdPayloadConfigLabels,
};

export const DELIVERY_STATUS_LABEL: Record<string, string> = {
  pending: "待交付",
  delivered: "已交付",
  returned: "已退回",
};

export interface DiffEntry {
  old: unknown;
  new: unknown;
}

export function allows(req: CicdRequest, action: string): boolean {
  return (req.allowed_actions ?? []).includes(action);
}

export function buildProductStr(arr: string[] | null | undefined): string {
  return (Array.isArray(arr) ? arr : []).join(", ") || "—";
}

export function communityArtifactStr(arr: string[] | null | undefined): string {
  const items = Array.isArray(arr) ? arr : [];
  if (!items.length) return "—";
  return items
    .map((value) => cicdCommunityArtifactMetadata[value as CicdCommunityArtifact]?.label ?? value)
    .join("、");
}

export function jiraIssueUrl(browseUrl: string, issueId: string): string {
  const base = browseUrl.trim();
  const issue = issueId.trim();
  if (!base || !issue) return "";
  return `${base.replace(/\/*$/, "/")}${encodeURIComponent(issue)}`;
}

export function cicdFieldValue(field: string, value: unknown): string {
  if (Array.isArray(value)) return value.join(", ");
  if (field === "repo_name") return formatCicdRepoPath(String(value ?? ""));
  return String(value ?? "");
}

export function payloadContextValue(payload: Record<string, unknown>, field: string): string {
  const value = payload[field];
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const entry = value as DiffEntry;
    return cicdFieldValue(field, entry.old || entry.new || "");
  }
  return cicdFieldValue(field, value);
}

export function requestTaskInfo(req: CicdRequest, tasks: CicdTask[]): [string, string][] {
  const payload = (req.payload ?? {}) as Record<string, unknown>;
  const task = tasks.find((t) => t.id === req.task_id || t.app_id === req.app_id);
  const repoType = task?.repo_type;
  const appName = task?.app_name || req.task_app_name || payloadContextValue(payload, "app_name");
  const appVersion =
    task?.app_version || req.task_app_version || payloadContextValue(payload, "app_version");
  const repoName = formatCicdRepoPath(
    task?.repo_name || req.task_repo_name || payloadContextValue(payload, "repo_name"),
    repoType,
  );
  const branch = task?.branch || req.task_branch || payloadContextValue(payload, "branch");
  return [
    ["项目名称", appName || "—"],
    ["版本", appVersion || "—"],
    ["仓库名", repoName || "—"],
    ["分支", branch || "—"],
  ];
}

export function orderedDiffEntries(payload: Record<string, unknown>): [string, unknown][] {
  const priority = ["repo_name", "branch"];
  const seen = new Set<string>();
  const ordered: [string, unknown][] = [];
  for (const key of priority) {
    if (Object.prototype.hasOwnProperty.call(payload, key)) {
      ordered.push([key, payload[key]]);
      seen.add(key);
    }
  }
  for (const entry of Object.entries(payload)) {
    if (!seen.has(entry[0])) ordered.push(entry);
  }
  return ordered;
}

function diffSide(payload: Record<string, unknown>, field: string, side: "old" | "new"): string {
  const value = payload[field];
  if (!value || typeof value !== "object" || Array.isArray(value)) return "";
  return String((value as DiffEntry)[side] ?? "").trim();
}

export function isStopModifyRequest(req: CicdRequest, payload: Record<string, unknown>): boolean {
  return req.request_type === "modify" && diffSide(payload, "status", "new") === "stopped";
}

export function ownerLabel(task: CicdTask): string {
  return task.owner_display || task.owner_username || "";
}

export function userLabel(username: string, display?: string): string {
  return display && display !== username ? display : username;
}
