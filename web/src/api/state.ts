import { apiGet } from "./http";
import type { StatePayload } from "../types/state";

export type StateFetchOptions = {
  includeAllowedActions?: boolean;
};

/**
 * Fetch application state snapshot (GET /api/state).
 *
 * Defaults to summary mode (`includeAllowedActions = false`) to stay aligned
 * with `queryKeys.state.summary`. Pass `{ includeAllowedActions: true }` only
 * when consuming `queryKeys.state.withActions`.
 */
export function fetchState<T = StatePayload>(
  releaseId?: string,
  opts: StateFetchOptions = {},
): Promise<T> {
  const params = new URLSearchParams();
  if (releaseId) params.set("release_id", releaseId);
  if (opts.includeAllowedActions) params.set("include_allowed_actions", "1");
  const qs = params.toString();
  return apiGet<T>(qs ? `/api/state?${qs}` : "/api/state");
}
