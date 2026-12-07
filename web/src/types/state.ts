import type { App } from "../features/appWorkbench/types";
import type { ArtifactMeta } from "../features/artifacts/types";
import type {
  ReleaseDetail,
  ReleaseScheduleEntry,
  ReleaseSummary,
} from "../features/init/types";
import type { QaAuditEntry, QaLog } from "../features/qa/types";
import type { User } from "./common";

/** Full state payload (GET /api/state). */
export interface StatePayload {
  apps: App[];
  app_types?: string[];
  releases: ReleaseSummary[];
  release: ReleaseDetail | null;
  artifacts: ArtifactMeta[];
  user: User;
  user_display_names: Record<string, string>;
  qa_log: QaLog | null;
  qa_audit_logs: Record<string, QaAuditEntry[]>;
  qa_batch_audit_logs?: QaAuditEntry[];
  release_schedule: ReleaseScheduleEntry[];
}
