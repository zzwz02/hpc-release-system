import React from "react";
import { cicdStatusLabel } from "../../lib/domainMetadata";
import {
  DELIVERY_STATUS_LABEL,
  FIELD_LABEL,
  REQ_STATUS_LABEL,
  cicdFieldValue,
  orderedDiffEntries,
  type DiffEntry,
} from "./cicdFormatters";

export function OriginBadge({ origin }: { origin?: string }) {
  if (origin !== "release_decision_sync") return null;
  return (
    <span
      className="pill accent ml-4"
      title="旧发布模型中由 App 发布决策自动联动创建的历史申请"
    >
      决策联动（历史）
    </span>
  );
}

export function StatusPill({ status }: { status: string }) {
  const norm = status.toLowerCase();
  const tone = norm === "running" ? "ok" : norm === "stopped" ? "warn" : "neutral";
  return <span className={`pill ${tone}`}>{cicdStatusLabel(status)}</span>;
}

const REQ_STATUS_TONE: Record<string, string> = {
  approved: "ok",
  pending: "warn",
  rejected: "bad",
  cancelled: "neutral",
};

export function ReqStatusSpan({ status }: { status: string }) {
  const tone = REQ_STATUS_TONE[status] ?? "neutral";
  return (
    <span className={`pill ${tone} cicd-req-status-${status}`}>
      {REQ_STATUS_LABEL[status] ?? status}
    </span>
  );
}

const DELIVERY_STATUS_TONE: Record<string, string> = {
  delivered: "ok",
  pending: "warn",
  returned: "bad",
};

export function DeliveryStatusSpan({ status }: { status: string }) {
  const tone = DELIVERY_STATUS_TONE[status] ?? "neutral";
  return (
    <span className={`pill ${tone} cicd-delivery-status-${status}`}>
      {DELIVERY_STATUS_LABEL[status] ?? status}
    </span>
  );
}

export function DiffSummary({
  payload,
  reqType,
}: {
  payload: Record<string, unknown>;
  reqType: string;
}): React.ReactNode {
  if (reqType === "create") {
    const name = (payload?.app_name as string) || "";
    return (
      <>
        新建任务：<b>{name}</b>
      </>
    );
  }
  if (reqType === "owner_transfer") {
    const ch = (payload?.owner_username as DiffEntry) || { old: "", new: "" };
    return (
      <>
        负责人：{String(ch.old ?? "")} → {String(ch.new ?? "")}
      </>
    );
  }
  if (!payload || !Object.keys(payload).length) return "—";
  return Object.keys(payload)
    .map((field) => FIELD_LABEL[field] ?? field)
    .join(", ");
}

export function DiffTable({
  payload,
  reqType,
}: {
  payload: Record<string, unknown>;
  reqType: string;
}) {
  if (reqType === "create") {
    const rows = Object.entries(payload ?? {}).filter(([k]) => FIELD_LABEL[k]);
    return (
      <div className="table-wrap">
        <table className="cicd-diff-table">
          <thead>
            <tr>
              <th>字段</th>
              <th colSpan={2}>值</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([k, v]) => {
              const val = cicdFieldValue(k, v);
              return (
                <tr key={k}>
                  <td>{FIELD_LABEL[k] ?? k}</td>
                  <td colSpan={2} className="cicd-diff-new">
                    {val}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  }
  return (
    <div className="table-wrap">
      <table className="cicd-diff-table">
        <thead>
          <tr>
            <th>字段</th>
            <th>原值</th>
            <th>新值</th>
          </tr>
        </thead>
        <tbody>
          {orderedDiffEntries(payload ?? {}).map(([field, ch]) => {
            const entry = ch as DiffEntry;
            const oldV = cicdFieldValue(field, entry?.old);
            const newV = cicdFieldValue(field, entry?.new);
            return (
              <tr key={field}>
                <td>{FIELD_LABEL[field] ?? field}</td>
                <td className="cicd-diff-old">{oldV || <em>(空)</em>}</td>
                <td className="cicd-diff-new">{newV || <em>(空)</em>}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
