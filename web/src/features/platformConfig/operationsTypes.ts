export const notificationKinds: Record<string, string> = {
  daily_email: "每日邮件", dingtalk: "钉钉个人提醒", release_lock: "构建锁邮件", weekly: "周报邮件",
};
export const deliveryStates: Record<string, string> = {
  pending: "待发送", preparing: "准备中", sending: "发送中", sent: "已提交发送", failed: "发送失败",
  uncertain: "结果待核对", skipped: "已跳过", queued: "排队中", processing: "处理中", completed: "已处理",
  interrupted: "已中断", success: "执行成功", no_records: "无符合条件记录",
};
export const runtimeStates: Record<string, string> = {
  online: "在线", offline: "离线", disabled: "未启用", unknown: "待核实", observed: "已观测执行", warning: "需关注",
};
export interface RuntimeComponent {
  key: string; label: string; state: string; detail: string; version?: string;
  last_seen?: string; last_success?: string; last_result?: string; counts?: Record<string, number>; notification_kind?: string;
  schedule_warning?: string;
}
export interface OperationsStatus {
  checked_at: string; components: RuntimeComponent[]; notification_issues: Record<string, number>; notes: string[];
}
export interface NotificationItem {
  key: string; kind: string; kind_label: string; status: string; version: string;
  created_at: string; updated_at: string; account: string; recipients: string[];
  date_from?: string; date_to?: string; record_count?: number; subject: string; attempt_count: number;
  message_id?: string; delivery_error: string; can_retry: boolean; retry_reason: string; related_failure_ids: number[];
  job_name?: string; build_number?: number;
  retries?: { actor: string; reason: string; status: string; result: string; created_at: string }[];
}
export const operationsApi = "/api/cicd-agent/operations";
export function notificationPath(item: NotificationItem) {
  return `${operationsApi}/notifications/${item.key.split(":").map(encodeURIComponent).join("/")}`;
}
export function shanghaiDay(daysAgo = 0) {
  return new Date(Date.now() + 8 * 3600000 - daysAgo * 86400000).toISOString().slice(0, 10);
}
