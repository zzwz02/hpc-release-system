import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, ArrowUpRight, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { apiGet } from "../../api/http";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import { OperationsStatus as Status, operationsApi, notificationKinds, runtimeStates, deliveryStates } from "./operationsTypes";
import "./operations.css";

const taskStates: Record<string, string> = {
  pending: "待处理",
  retry: "等待重试",
  processing: "处理中",
  success: "处理成功",
  failed: "执行失败",
  queued: "排队中",
  preparing: "准备中",
  reproducing: "复现中",
  diagnosing: "诊断中",
  verifying: "验证中",
  reporting: "整理报告中",
  completed: "已完成",
};

export function CicdOperationsStatus() {
  const [data, setData] = useState<Status>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const generation = useRef(0);

  const load = useCallback(async () => {
    const id = ++generation.current;
    setBusy(true);
    setError("");
    try {
      const result = await apiGet<Status>(`${operationsApi}/status`);
      if (generation.current === id) setData(result);
    } catch (e) {
      if (generation.current === id) setError(errorMessage(e));
    } finally {
      if (generation.current === id) setBusy(false);
    }
  }, []);

  useEffect(() => {
    const gen = generation;
    void load();
    return () => {
      gen.current += 1;
    };
  }, [load]);

  return (
    <div className="cicd-operations">
      <header className="ops-heading ops-module-toolbar">
        {data ? (
          <div className="ops-observed">
            <Activity size={15} aria-hidden="true" />
            <span>最近检查：{formatServerTime(data.checked_at)}（北京时间）</span>
          </div>
        ) : (
          <span />
        )}
        <button className="btn" disabled={busy} onClick={() => void load()}>
          <RefreshCw size={15} />
          {busy ? "刷新中…" : "刷新状态"}
        </button>
      </header>
      {error && (
        <Notice tone="error">
          {error}。{data ? "下方保留上次查询结果。" : "请确认工作台与 backend 服务是否正常。"}
        </Notice>
      )}
      {data && (
        <>
          <div className="ops-grid">
            {data.components.map(c => (
              <article className="platform-card ops-card" key={c.key} aria-label={c.label}>
                <header>
                  <h3>{c.label}</h3>
                  <span className={`ops-badge ${c.state}`}>{runtimeStates[c.state] || c.state}</span>
                </header>
                <p>{c.detail}</p>
                {c.schedule_warning && <p className="ops-error-text">{c.schedule_warning}</p>}
                {(c.version || c.last_seen || c.last_success || c.last_result) && (
                  <dl className="fact-grid">
                    {c.version && <><dt>代码版本</dt><dd className="mono">{c.version}</dd></>}
                    {c.last_seen && <><dt>{c.key === "backend" ? "启动时间" : "最近观测"}</dt><dd>{formatServerTime(c.last_seen)}</dd></>}
                    {c.last_success && <><dt>最近成功</dt><dd>{formatServerTime(c.last_success)}</dd></>}
                    {c.last_result && <><dt>最近结果</dt><dd>{deliveryStates[c.last_result] || c.last_result}</dd></>}
                  </dl>
                )}
                {c.counts && (
                  <div className="ops-counts">
                    {Object.entries(c.counts).map(([k, v]) => (
                      <span key={k}>{(c.key === "release_lock" ? deliveryStates[k] : taskStates[k]) || k} <b>{v}</b></span>
                    ))}
                    {Object.keys(c.counts).length === 0 && <span>暂无任务</span>}
                  </div>
                )}
                {c.notification_kind && (
                  <Link className="ops-link" to={`?section=notification-records&kind=${c.notification_kind}`}>
                    查看通知记录 <ArrowUpRight size={14} />
                  </Link>
                )}
              </article>
            ))}
          </div>
          <article className="platform-card ops-attention">
            <h3>通知待处理 <small>最近 30 天</small></h3>
            {Object.keys(data.notification_issues).length ? (
              <div className="ops-issue-links">
                {Object.entries(data.notification_issues).map(([kind, count]) => (
                  <Link className="btn sm" key={kind} to={`?section=notification-records&kind=${kind}&status=attention`}>
                    {notificationKinds[kind] || kind} · {count} 条需关注 <ArrowUpRight size={14} />
                  </Link>
                ))}
              </div>
            ) : (
              <EmptyState compact title="暂无已记录的失败或结果待核对通知" />
            )}
          </article>
          {data.notes.length > 0 && (
            <ul className="ops-notes">
              {data.notes.map(note => <li key={note}>{note}</li>)}
            </ul>
          )}
        </>
      )}
      {busy && !data && <p className="muted" role="status">正在读取运行状态…</p>}
    </div>
  );
}
