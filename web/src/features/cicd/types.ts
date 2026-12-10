export interface CicdTask {
  id: string;
  app_id?: string;
  app_name: string;
  app_version: string;
  repo_type: string;
  repo_name: string;
  branch: string;
  build_product: string[];
  community_artifact: string[];
  build_image: string;
  test_timeout: number;
  owner_username: string;
  status: string;
  notes: string;
  created_at: string;
  updated_at: string;
  has_pending: boolean;
  has_pending_delivery: boolean;
  owner_display: string;
}

export interface CicdTasksResponse {
  tasks: CicdTask[];
}

export interface CicdConfigResponse {
  jira_browse_url: string;
}

export interface CicdTaskHistoryResponse {
  history: CicdRequest[];
}

export interface CicdRequestPayload {
  [key: string]: unknown;
}

export interface CicdRequest {
  id: number;
  task_id: string | null;
  app_id?: string;
  request_type: string; // "create" | "modify" | "owner_transfer"
  payload: CicdRequestPayload;
  submitter: string;
  submitter_display: string;
  submitted_at: string;
  status: string; // "pending" | "approved" | "rejected" | "cancelled"
  reviewer: string;
  reviewed_at: string;
  review_note: string;
  is_self_approved: number; // 0 | 1
  approval_mode: string; // "immediate" | "dispatch_spd"
  delivery_status: string;
  jira_id: string;
  jira_auto_created: number; // 0 | 1
  delivered_by: string;
  delivered_at: string;
  returned_reason: string;
  returned_at: string;
  task_app_name: string;
  task_app_version: string;
  task_repo_name: string;
  task_branch: string;
  task_status: string;
  origin?: string;
  /** Backend-derived lifecycle fields returned with include_allowed_actions=1. */
  is_open?: boolean;
  blocker_kind?: "create" | "jira" | "status" | "modify" | "";
  replaceable?: boolean;
  status_direction?: "start" | "stop" | "";
  /** Contextual actions computed by the backend for the current user. */
  allowed_actions?: string[];
}

export interface CicdRequestsResponse {
  requests: CicdRequest[];
}

/** Delivery rows have the same shape as requests (delivery workflow). */
export type CicdDelivery = CicdRequest;

export interface CicdDeliveriesResponse {
  deliveries: CicdDelivery[];
}

export interface CicdNotificationsResponse {
  count: number;
  last_visited_at: string;
}

export interface CicdSubmitResponse {
  ok: boolean;
  request: CicdRequest;
}

export interface CicdApproveResponse {
  ok: boolean;
  request: CicdRequest;
  /** Set when approval succeeded but the automatic Jira issue was not created. */
  jira_error?: string;
}

export interface CicdRejectResponse {
  ok: boolean;
  request: CicdRequest;
}

export interface CicdCancelResponse {
  ok: boolean;
  request: CicdRequest;
}

export interface CicdDeliverResponse {
  ok: boolean;
  request: CicdRequest;
}

export interface CicdReturnDeliveryResponse {
  ok: boolean;
  request: CicdRequest;
}

export interface CicdReDispatchResponse {
  ok: boolean;
  request: CicdRequest;
}

export interface CicdApplyReturnedResponse {
  ok: boolean;
  request: CicdRequest;
}

export interface CicdMarkVisitedResponse {
  ok: boolean;
}
