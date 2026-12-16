import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { RefreshCw, X } from "lucide-react";
import { apiGet, apiPost } from "../../api/http";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import { NotificationItem, notificationKinds, deliveryStates, operationsApi, notificationPath, shanghaiDay } from "./operationsTypes";
import "./operations.css";

interface Records {
  items: NotificationItem[];
  total: number;
  page: number;
  page_size: number;
  note: string;
}

export function NotificationRecords({embedded = false}: {embedded?: boolean}) {
  const [params, setParams] = useSearchParams();
  const kind = params.get("kind") || "";
  const query = new URLSearchParams({
    date_from: params.get("date_from") || shanghaiDay(29),
    date_to: params.get("date_to") || shanghaiDay(),
    kind: Object.keys(notificationKinds).includes(kind) ? kind : "",
    status: params.get("status") || "",
    account: params.get("account") || "",
    page: params.get("page") || "1",
  }).toString();

  const [filters, setFilters] = useState(() => Object.fromEntries(new URLSearchParams(query)));
  const [data, setData] = useState<Records>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [detail, setDetail] = useState<NotificationItem>();
  const [detailBusy, setDetailBusy] = useState(false);
  const [reason, setReason] = useState("");
  const [retrying, setRetrying] = useState(false);
  const [notice, setNotice] = useState("");
  const sequence = useRef(0);
  const detailSequence = useRef(0);
  const detailRef = useRef<HTMLElement>(null);

  const load = useCallback(async () => {
    const id = ++sequence.current;
    setBusy(true);
    setError("");
    try {
      const result = await apiGet<Records>(`${operationsApi}/notifications?${query}`);
      if (sequence.current === id) setData(result);
    } catch (e) {
      if (sequence.current === id) {
        setError(errorMessage(e));
        setData(undefined);
      }
    } finally {
      if (sequence.current === id) setBusy(false);
    }
  }, [query]);

  useEffect(() => {
    const seq = sequence;
    setFilters(Object.fromEntries(new URLSearchParams(query)));
    void load();
    return () => {
      seq.current += 1;
    };
  }, [load, query]);

  useEffect(() => {
    const detailSeq = detailSequence;
    return () => {
      detailSeq.current += 1;
    };
  }, []);

  function apply(event: FormEvent) {
    event.preventDefault();
    setDetail(undefined);
    setDetailBusy(false);
    setNotice("");
    detailSequence.current++;
    setParams({ section: "notification-records", ...filters, page: "1" });
  }

  async function open(item: NotificationItem) {
    const id = ++detailSequence.current;
    setDetail(undefined);
    setReason("");
    setDetailBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await apiGet<NotificationItem>(notificationPath(item));
      if (detailSequence.current === id) {
        setDetail(result);
        requestAnimationFrame(() => detailRef.current?.focus());
      }
    } catch (e) {
      if (detailSequence.current === id) setError(errorMessage(e));
    } finally {
      if (detailSequence.current === id) setDetailBusy(false);
    }
  }

  async function retry(event: FormEvent) {
    event.preventDefault();
    if (!detail || !reason.trim() || retrying) return;
    setRetrying(true);
    setError("");
    try {
      const result = await apiPost<{ message: string }>(`${notificationPath(detail)}/retry`, {
        expected_version: detail.version,
        reason: reason.trim(),
      });
      setNotice(result.message);
      setDetail({ ...detail, can_retry: false, retry_reason: "补发已排队，请稍后刷新回执" });
      await load();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setRetrying(false);
    }
  }

  function page(number: number) {
    const next = new URLSearchParams(params);
    next.set("page", String(number));
    setParams(next);
  }

  const change = (key: string, value: string) => setFilters(old => ({ ...old, [key]: value }));

  return (
    <div className="cicd-operations">
      <PageHeader
        headingLevel={2}
        title={embedded ? "发送回执" : "通知记录"}
        subtitle="查询发送回执、失败原因与补发历史"
        className="platform-section-heading"
        actions={
          <button
            className="btn"
            disabled={busy || retrying}
            onClick={() => {
              void load();
              if (detail) void open(detail);
            }}
          >
            <RefreshCw size={15} />
            刷新记录
          </button>
        }
      />

      <form className="platform-card ops-filters" onSubmit={apply}>
        <label>
          创建开始日期
          <input className="input" type="date" required value={filters.date_from} onChange={e => change("date_from", e.target.value)} />
        </label>
        <label>
          创建结束日期
          <input className="input" type="date" required min={filters.date_from} value={filters.date_to} onChange={e => change("date_to", e.target.value)} />
        </label>
        <label>
          通知类型
          <select className="input" value={filters.kind} onChange={e => change("kind", e.target.value)}>
            <option value="">全部类型</option>
            {Object.entries(notificationKinds).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label>
          发送状态
          <select className="input" value={filters.status} onChange={e => change("status", e.target.value)}>
            <option value="">全部状态</option>
            <option value="attention">需关注（失败 / 待核对）</option>
            {["pending", "preparing", "sending", "sent", "failed", "uncertain", "skipped"].map(k => (
              <option key={k} value={k}>{deliveryStates[k]}</option>
            ))}
          </select>
        </label>
        <label>
          域账号
          <input className="input" placeholder="个人提醒 / 构建锁账号" value={filters.account} maxLength={255} onChange={e => change("account", e.target.value)} />
        </label>
        <button className="btn primary" type="submit" disabled={busy || retrying}>查询</button>
      </form>

      {error && <Notice tone="error">{error}</Notice>}
      {notice && <Notice tone="ok">{notice}</Notice>}
      {detailBusy && <p className="muted" role="status">正在读取通知详情…</p>}

      {detail && (
        <section className="platform-card ops-detail" aria-label="通知详情" ref={detailRef} tabIndex={-1}>
          <header className="ops-heading">
            <h3>{detail.kind_label}{detail.subject !== detail.kind_label && ` · ${detail.subject}`}</h3>
            <button
              className="btn ghost sm"
              disabled={retrying}
              aria-label="关闭通知详情"
              onClick={() => {
                setDetail(undefined);
                detailSequence.current++;
              }}
            >
              <X size={16} />
              关闭
            </button>
          </header>
          <dl className="fact-grid">
            <dt>状态</dt>
            <dd><span className={`ops-badge ${detail.status}`}>{deliveryStates[detail.status] || detail.status}</span></dd>
            <dt>域账号</dt>
            <dd>{detail.account || "—"}</dd>
            <dt>收件人</dt>
            <dd>{detail.recipients.join("、") || "尚未解析 / 无回执"}</dd>
            <dt>统计范围</dt>
            <dd>{detail.date_from ? `${detail.date_from} ～ ${detail.date_to}` : "单次构建拦截"}</dd>
            {detail.job_name && <><dt>Jenkins</dt><dd>{detail.job_name} #{detail.build_number}</dd></>}
            <dt>本轮尝试次数</dt>
            <dd>{detail.attempt_count}</dd>
            <dt>更新时间</dt>
            <dd>{formatServerTime(detail.updated_at)}</dd>
            <dt>回执标识</dt>
            <dd className="mono">{detail.message_id || "—"}</dd>
            {detail.delivery_error && <><dt>异常原因</dt><dd className="ops-error-text">{detail.delivery_error}</dd></>}
          </dl>
          {!!detail.related_failure_ids.length && (
            <div className="ops-related">
              <span className="muted">关联失败记录：</span>
              {detail.related_failure_ids.map(id => (
                <Link key={id} to={`/jenkins-failures?failure_id=${id}`} target="_blank">#{id}</Link>
              ))}
            </div>
          )}
          {detail.can_retry ? (
            <form className="ops-retry" onSubmit={retry}>
              <p>补发会重新核对当前订阅与有效责任，仅发送仍符合条件的记录。</p>
              <label>
                补发原因
                <input
                  className="input"
                  required
                  maxLength={500}
                  placeholder="例如：邮箱配置已修复"
                  value={reason}
                  onChange={e => setReason(e.target.value)}
                  disabled={retrying}
                />
              </label>
              <button className="btn primary" type="submit" disabled={retrying || !reason.trim()}>
                {retrying ? "提交中…" : "确认补发"}
              </button>
            </form>
          ) : (
            <p className="muted">{detail.retry_reason}</p>
          )}
          {!!detail.retries?.length && (
            <div className="ops-history">
              <h4>补发操作记录</h4>
              {detail.retries.map((r, i) => (
                <p key={i}>
                  {formatServerTime(r.created_at)} · {r.actor} · {deliveryStates[r.status] || r.status}
                  <br />
                  {r.reason}
                  {r.result && <><br />{r.result}</>}
                </p>
              ))}
            </div>
          )}
        </section>
      )}

      <article className="platform-card ops-records">
        <header className="platform-card-header">
          <h3>发送回执 <small>{data ? `${data.total} 条` : ""}</small></h3>
          <span className="muted small">北京时间 · 按创建时间筛选</span>
        </header>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>类型 / 内容</th>
                <th>账号 / 收件人</th>
                <th>统计范围</th>
                <th>状态</th>
                <th>创建时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {data?.items.map(item => (
                <tr key={item.key}>
                  <td>
                    <b>{item.kind_label}</b>
                    {item.subject !== item.kind_label && <small>{item.subject}</small>}
                  </td>
                  <td>
                    {item.account || "—"}
                    <small>{item.recipients.join("、") || "尚无收件回执"}</small>
                  </td>
                  <td className="num">
                    {item.date_from ? <>{item.date_from}<small>至 {item.date_to}</small></> : "单次构建"}
                    {item.record_count != null && <small>{item.record_count} 条失败记录</small>}
                  </td>
                  <td><span className={`ops-badge ${item.status}`}>{deliveryStates[item.status] || item.status}</span></td>
                  <td className="num">{formatServerTime(item.created_at)}</td>
                  <td>
                    <button className="btn sm" disabled={detailBusy || retrying} onClick={() => void open(item)}>
                      {item.can_retry ? "查看 / 补发" : "查看详情"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {busy && <p className="muted p-14" role="status">正在读取通知记录…</p>}
        {!busy && data?.total === 0 && (
          <EmptyState
            compact
            title={kind === "weekly" ? "当前筛选范围没有周报发送回执" : "当前筛选范围没有通知记录"}
            description={
              kind === "weekly"
                ? "仅新版发送环境实际发送的周报会记录在此（历史旧版未保存回执）。"
                : "无符合条件的个人失败记录时可能不产生发送回执。"
            }
          />
        )}
        {data && (
          <footer className="ops-pagination">
            <button className="btn sm" disabled={busy || data.page <= 1} onClick={() => page(data.page - 1)}>上一页</button>
            <span>{data.page} / {Math.max(1, Math.ceil(data.total / data.page_size))}</span>
            <button className="btn sm" disabled={busy || data.page * data.page_size >= data.total} onClick={() => page(data.page + 1)}>下一页</button>
          </footer>
        )}
      </article>
      {data?.note && <p className="ops-notes">{data.note}</p>}
    </div>
  );
}
