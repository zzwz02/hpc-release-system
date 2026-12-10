import type {
  DocTarget as SharedDocTarget,
  QaStatus as SharedQaStatus,
} from "../../lib/domainMetadata";
import type { DeliveryImage } from "../../types/common";

export type CicdStatus = "running" | "stopped";

export interface AppDoc {
  intro?: string;
  image_usage?: string;
  binary_usage?: string;
  env_setup?: string;
  limitations?: string;
}

export interface AppCommunity {
  menu_level1?: string;
  doc_url?: string;
  description?: string;
  python_version?: string;
  framework_version?: string;
}

export interface AppSanity {
  arm_kylin?: boolean;
  ubuntu?: boolean;
}

export interface AppTestDoc {
  path: string;
  dataset?: string;
  content?: string;
  result_view?: string;
  pass_criteria?: string;
}

export interface TestPlatform {
  build: string;
  os: string;
  arch: string;
  chips: string[];
  python_label: string;
  pytorch_label: string;
}

export interface AppInfoTest {
  path: string;
  command: string;
  supported_chips: string[];
  arch_list: string[];
  platforms: TestPlatform[];
}

/** Summary of one stored app_info version. */
export interface AppInfoVersion {
  id: number;
  commit_id: string;
  fetched_at: string;
  source: string;
  app_version: string;
  x86_chips: string[];
  arm_chips: string[];
  build_os: string[];
  build_arches: string[];
  python_labels: string[];
  pytorch_labels: string[];
  tests: AppInfoTest[];
  community: { release_status?: string; image_count?: number; pkg_count?: number };
  /** null = the app_info has no app_dependency field. */
  dependencies: string[] | null;
}

export interface OfficialVersion {
  release_id: string;
  release_name: string;
  version: string;
  image: string;
  digest: string;
  images?: DeliveryImage[];
  released_at: string;
}

export interface App {
  id: string;
  name: string;
  git_url: string;
  git_branch: string;
  aliases: string[];
  created_by: string;
  created_at: string;
  cicd_repo_type?: string;
  cicd_community_artifact?: string;
  cicd_build_image?: string;
  cicd_test_timeout?: string;
  cicd_notes?: string;
  cicd_status: CicdStatus;
  official_name: string;
  type: string;
  official_url: string;
  description: string;
  doc_target: DocTarget;
  owners: string[];
  doc: AppDoc;
  community: AppCommunity;
  sanity: AppSanity;
  test_docs: AppTestDoc[];
  sync_head_commit: string;
  sync_checked_at: string;
  sync_error: string;
  latest_app_info: AppInfoVersion | null;
  dependencies: string[];
  dependency_declared: boolean;
  official: OfficialVersion | null;
  open_status_request: { id: number; target_status: CicdStatus } | null;
  /** Unpublished cycles where the App has an active signup (blocks stopping CICD). */
  open_signups: string[];
  /** Contextual actions computed by the backend for the current user. */
  allowed_actions?: string[];
}

export type QaStatus = SharedQaStatus;

export type DocTarget = SharedDocTarget;

export interface AppAuditEntry {
  ts: string;
  user: string;
  role: string;
  app_id: string;
  release_id: string;
  event: string;
  message: string;
  detail: Array<{ field: string; label: string; old: unknown; new: unknown }>;
}

export interface AppAuditResponse {
  entries: AppAuditEntry[];
}

export interface AppsNewResponse {
  app_id: string;
}

export interface AppsUpdateResponse {
  ok: boolean;
}

export interface AppInfoResponse {
  ok: boolean;
}
