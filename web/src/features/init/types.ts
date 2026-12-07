import type { ReleasePhase as SharedReleasePhase } from "../../lib/domainMetadata";
import type { DeliveryBuild, DeliveryImage } from "../../types/common";
import type { AppInfoTest, AppInfoVersion, QaStatus } from "../appWorkbench/types";
import type { ArtifactMeta } from "../artifacts/types";

export type ReleasePhase = SharedReleasePhase;

export interface ReleaseSummary {
  id: string;
  name: string;
  signup_deadline: string;
  qa_deadline: string;
  release_date: string;
  released_locked: boolean;
  released_locked_at: string;
  released_locked_by: string;
  created_at: string;
  created_by: string;
  phase: ReleasePhase;
  entry_count: number;
  released_count: number;
}

export interface EnvironmentRow {
  id?: number;
  component: string;
  version: string;
  note: string;
}

export interface BaseImage {
  id: number;
  release_id: string;
  name: string;
  image: string;
  digest: string;
  note: string;
}

export type EntryResult = "" | "released" | "failed";

export interface ScopeTest extends AppInfoTest {
  excluded: boolean;
}

export interface ScopeRequest {
  id: number;
  entry_id: number;
  app_id?: string;
  app_name?: string;
  release_id?: string;
  base_version_id: number;
  target_version_id: number;
  additions: string[];
  status: "pending" | "approved" | "rejected" | "superseded" | "closed";
  created_at: string;
  decided_by: string;
  decided_at: string;
  decision_note: string;
}

export interface Entry {
  id: number;
  release_id: string;
  app_id: string;
  status: "active" | "withdrawn";
  base_image_id: number | null;
  target_version: string;
  planned_features: string;
  actual_delivery: string;
  known_issues: string;
  locked_version_id: number | null;
  excluded_tests: string[];
  qa_status: QaStatus;
  qa_note: string;
  build_locked: boolean;
  build_lock_revision: number;
  build_lock_updated_at: string;
  build_lock_updated_by: string;
  allowed_actions?: string[];
  deliverable_image: string;
  deliverable_digest: string;
  deliverable_commit: string;
  deliverable_images?: DeliveryImage[];
  delivery_builds?: DeliveryBuild[];
  delivery_revision?: string;
  result: EntryResult;
  created_at: string;
  created_by: string;
  updated_at: string;
  updated_by: string;
  locked_app_info: AppInfoVersion | null;
  scope_tests: ScopeTest[];
  pending_scope_request: ScopeRequest | null;
  behind_latest: boolean;
}

export interface ReleaseDetail extends ReleaseSummary {
  environment: EnvironmentRow[];
  base_images: BaseImage[];
  entries: Entry[];
  scope_requests: ScopeRequest[];
}

export interface ReleaseScheduleEntry {
  id: string;
  version: string;
  branch_cut_at: string;
  release_at: string;
  note: string;
  created_at: string;
  created_by: string;
  updated_at: string;
  updated_by: string;
}

export interface ImportInitialResponse {
  release_id: string;
}

export interface CreateReleaseResponse {
  release_id: string;
}

export interface UpdateDeadlinesResponse {
  release: ReleaseDetail;
}

export interface FinalLockResponse {
  artifacts: ArtifactMeta[];
}

export interface FinalUnlockResponse {
  ok: boolean;
}

export interface ScheduleUpsertResponse {
  entry: ReleaseScheduleEntry;
}

export interface ScheduleDeleteResponse {
  ok: boolean;
}
