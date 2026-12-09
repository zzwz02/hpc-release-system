import { useSyncExternalStore } from "react";

export interface GerritConfig {
  ssh_base_url: string;
  hpc_project: string;
  manifest_project: string;
  manifest_branch: string;
}

export interface ResolvedGerritConfig extends GerritConfig {
  hpc_base: string;
  manifest_repo_url: string;
}

const DEFAULT_GERRIT_CONFIG: GerritConfig = {
  ssh_base_url: "ssh://gerrit.local:29418",
  hpc_project: "PDE/HPC",
  manifest_project: "manifest",
  manifest_branch: "master",
};

function resolveConfig(input: Partial<GerritConfig> | null | undefined): ResolvedGerritConfig {
  const ssh_base_url = (input?.ssh_base_url ?? DEFAULT_GERRIT_CONFIG.ssh_base_url)
    .trim()
    .replace(/\/+$/, "");
  const hpc_project = (input?.hpc_project ?? DEFAULT_GERRIT_CONFIG.hpc_project)
    .trim()
    .replace(/^\/+|\/+$/g, "");
  const manifest_project = (input?.manifest_project ?? DEFAULT_GERRIT_CONFIG.manifest_project)
    .trim()
    .replace(/^\/+|\/+$/g, "");
  const manifest_branch = (input?.manifest_branch ?? DEFAULT_GERRIT_CONFIG.manifest_branch).trim();
  if (!ssh_base_url || !hpc_project || !manifest_project || !manifest_branch) {
    throw new Error("Gerrit configuration values must be non-empty");
  }
  const hpc_base = `${ssh_base_url}/${hpc_project}`;
  const manifest_repo_url = `${hpc_base}/${manifest_project}`;
  return {
    ssh_base_url,
    hpc_project,
    manifest_project,
    manifest_branch,
    hpc_base,
    manifest_repo_url,
  };
}

let currentConfig: ResolvedGerritConfig = resolveConfig(DEFAULT_GERRIT_CONFIG);
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getGerritConfig(): ResolvedGerritConfig {
  return currentConfig;
}

export function setGerritConfig(config: Partial<GerritConfig> | null | undefined): ResolvedGerritConfig {
  if (!config) return currentConfig;
  const next = resolveConfig({ ...currentConfig, ...config });
  if (
    next.ssh_base_url === currentConfig.ssh_base_url &&
    next.hpc_project === currentConfig.hpc_project &&
    next.manifest_project === currentConfig.manifest_project &&
    next.manifest_branch === currentConfig.manifest_branch
  ) {
    return currentConfig;
  }
  currentConfig = next;
  listeners.forEach((listener) => listener());
  return currentConfig;
}

export function resetGerritConfig(): void {
  currentConfig = resolveConfig(DEFAULT_GERRIT_CONFIG);
  listeners.forEach((listener) => listener());
}

export function useGerritConfig(): ResolvedGerritConfig {
  return useSyncExternalStore(subscribe, getGerritConfig, getGerritConfig);
}

// Initial default exports for non-reactive helpers and unit tests.
export const GERRIT_SSH_BASE_URL = currentConfig.ssh_base_url;
export const GERRIT_HPC_PROJECT = currentConfig.hpc_project;
export const GERRIT_MANIFEST_PROJECT = currentConfig.manifest_project;
export const GERRIT_MANIFEST_BRANCH = currentConfig.manifest_branch;
export const GERRIT_HPC_BASE = currentConfig.hpc_base;
export const GERRIT_MANIFEST_REPO_URL = currentConfig.manifest_repo_url;

function stripKnownPrefix(value: string, prefix: string): string | null {
  if (value === prefix) return "";
  const withSlash = `${prefix}/`;
  if (value.startsWith(withSlash)) return value.slice(withSlash.length);
  return null;
}

function stripLeadingSlash(value: string): string {
  return value.replace(/^\/+/, "");
}

export function formatGerritUrl(url: string | null | undefined): string {
  const value = (url ?? "").trim();
  if (!value) return "";
  const marker = `/${currentConfig.hpc_project}/`;
  const index = value.indexOf(marker);
  if (index < 0) return value;
  return value.slice(index + marker.length) || value;
}

export function formatCicdRepoPath(
  url: string | null | undefined,
  repoType?: string | null,
): string {
  const value = (url ?? "").trim();
  if (!value) return "";

  const manifestRelative = stripKnownPrefix(value, currentConfig.manifest_repo_url);
  if (manifestRelative !== null) return stripLeadingSlash(manifestRelative);

  const hpcPath = formatGerritUrl(value);
  const manifestPrefix = `${currentConfig.manifest_project}/`;
  if (
    (repoType === "repo" || hpcPath.endsWith(".xml")) &&
    hpcPath.startsWith(manifestPrefix)
  ) {
    return hpcPath.slice(manifestPrefix.length);
  }
  return hpcPath;
}

/** Display the same commit prefix in App, QA, and digest command tables. */
export function shortCommit(commit: string | null | undefined): string {
  return (commit ?? "").slice(0, 12);
}
