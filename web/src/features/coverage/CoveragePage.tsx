import { Fragment, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import {
  ChevronRight,
  RefreshCw,
  SlidersHorizontal,
  Layers3,
  ExternalLink,
} from "lucide-react";
import { useAuth } from "../../api/AuthContext";
import { apiGet } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import { errorMessage } from "../../lib/errorMessage";
import { isOwner } from "../../lib/roles";
import { shanghaiDay } from "../platformConfig/operationsTypes";
import {
  count,
  current,
  gaps,
  itemKey,
  key,
  labels,
  missing8,
  abnormal,
  caseMatches,
  comparison,
  sourceLabels,
  summary,
  resultTone,
  resource,
  tone,
  tracked,
} from "./domain";
import type { Board, Row, Item, Attempt } from "./domain";
import "./coverage.css";

function Badge({ status, items = [] }: { status: string; items?: Item[] }) {
  if (status === "complete" && items.length) {
    const { severity, errors } = summary(items);
    const failed = items.filter(
      (i) =>
        comparison(i) !== "conflict" &&
        (i.mysql || i.cicd)?.toLowerCase() === "failed",
    ).length;
    const label = !errors
      ? "全部通过"
      : failed === items.length
        ? "全部失败"
        : "结果已齐 · " + errors + " 项异常";
    return <span className={"cv-status " + severity}>{label}</span>;
  }
  return (
    <span className={"cv-status " + tone(status)}>
      {labels[status] || status}
    </span>
  );
}
function BuildLink({ url, number }: { url?: string; number: number }) {
  return url && /^https?:\/\//i.test(url) ? (
    <a href={url} target="_blank" rel="noreferrer">
      #{number} <ExternalLink size={11} />
    </a>
  ) : (
    <>#{number}</>
  );
}
function Result({ value }: { value?: string }) {
  if (!value) return <span className="muted">无记录</span>;
  return (
    <span className={"cv-status cv-pill " + resultTone(value)}>{value}</span>
  );
}

function CaseResults({ item, available }: { item: Item; available: boolean }) {
  const source = comparison(item, available);
  const reason = item.missing;
  const pending = reason === "待测试";
  const taskLink = item.test_number && (
    <span title={item.test_job}>
      <BuildLink number={item.test_number} url={item.test_url} />{" "}
    </span>
  );
  const missingLabel = item.task_aborted
    ? "任务中止"
    : reason === "未发现启动记录"
      ? "无启动记录"
      : pending
        ? "待测试"
        : "无测试结果";
  if (!item.cicd && !item.mysql)
    return (
      <>
        <td colSpan={2}>
          <span className={"cv-status cv-pill " + (pending ? "info" : "warn")}>
            {missingLabel}
          </span>
        </td>
        <td>
          {taskLink}
          {!available
            ? "测试数据库暂不可用，结果待核实"
            : reason === "未发现启动记录"
              ? "未查到任务启动回执"
              : reason || "—"}
        </td>
      </>
    );
  return (
    <>
      <td>
        <Result value={item.cicd} />
      </td>
      <td>{available ? <Result value={item.mysql} /> : "暂不可用"}</td>
      <td>
        {taskLink}
        {item.report_error && (
          <span className="cv-warn">工作台上报失败（{item.report_error}）</span>
        )}
        {source && !item.report_error && (
          <span className={source === "conflict" ? "cv-bad" : "cv-source"}>
            {sourceLabels[source]}
          </span>
        )}
      </td>
    </>
  );
}
function Failures({ attempt }: { attempt?: Attempt }) {
  return (
    <>
      {attempt?.failures.map((f) => (
        <a
          key={f.id}
          className="cv-failure"
          href={
            (f.workbench_origin && /^https?:\/\//i.test(f.workbench_origin)
              ? f.workbench_origin
              : "") +
            "/jenkins-failures?failure_id=" +
            f.id
          }
          title={f.workbench_origin ? "在来源工作台查看该失败记录" : undefined}
          target="_blank"
          rel="noreferrer"
        >
          {f.chip && f.chip !== "all" ? f.chip.toUpperCase() + " " : ""}
          {f.failed_stage} #{f.id}{" "}
          {f.workbench_origin && <ExternalLink size={10} />}
        </a>
      ))}
    </>
  );
}
function Cases({
  items,
  plan,
  chip,
  available,
  initialFilter,
}: {
  items: Item[];
  plan: boolean;
  chip: string;
  available: boolean;
  initialFilter: string;
}) {
  const [filter, setFilter] = useState(plan ? "" : initialFilter);
  const [scope, setScope] = useState(chip);
  const [query, search] = useState("");
  const cases = items.filter(
    (i) =>
      (!scope || i.chip === scope) &&
      caseMatches(i, filter, available) &&
      [i.case, i.platform, i.alias, i.ecc]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  return (
    <>
      <div className="cv-bar cv-casebar">
        <strong>
          {plan ? "配置中的应测项" : "用例结果"} · {cases.length}
        </strong>
        <select
          aria-label="明细芯片"
          value={scope}
          onChange={(e) => setScope(e.target.value)}
        >
          <option value="">全部 CHIP</option>
          {[...new Set(items.map((i) => i.chip))].map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
        <select
          aria-label="明细类型"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        >
          <option value="">全部用例</option>
          {!plan && <option value="missing">仅缺结果</option>}
          <option value="host_1x8">仅 8 卡</option>
          {!plan && <option value="abnormal">仅异常结果</option>}
          {!plan &&
            available &&
            Object.entries(sourceLabels).map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
        </select>
        <input
          placeholder="搜索用例、平台、ECC"
          value={query}
          onChange={(e) => search(e.target.value)}
        />
      </div>
      <div className="cv-scroll cv-cases">
        <table>
          <thead>
            <tr>
              <th>CHIP / 资源</th>
              <th>平台 / 镜像别名</th>
              <th>Case</th>
              <th>ECC</th>
              {!plan && (
                <>
                  <th>工作台</th>
                  <th>测试数据库</th>
                  <th>测试任务 / 记录说明</th>
                </>
              )}
            </tr>
          </thead>
          <tbody>
            {cases.map((i) => (
              <tr key={itemKey(i)}>
                <td>
                  {i.chip}
                  <small>{resource(i.resource)}</small>
                </td>
                <td>
                  {i.platform}
                  <small>
                    {i.alias} · {i.target}
                  </small>
                </td>
                <td>{i.case}</td>
                <td>{i.ecc}</td>
                {!plan && <CaseResults item={i} available={available} />}
              </tr>
            ))}
            {!cases.length && (
              <tr>
                <td colSpan={7}>没有匹配的用例</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}
function Detail({
  row,
  chip,
  available,
  focus,
}: {
  row: Row;
  chip: string;
  available: boolean;
  focus: string;
}) {
  const [index, select] = useState(row.current);
  const h = row.history[index] as Attempt | undefined;
  const plan = !h?.items.length;
  const items = plan ? row.planned : h.items;
  return (
    <div className="cv-detail">
      <div className="cv-bar">
        <strong>
          {row.repo} · {row.branch}
        </strong>
        <span>Owner　{row.owners.join("、") || "—"}</span>
        <span>工作台提交　{row.expected_commit?.slice(0, 12) || "—"}</span>
        {!!row.history.length && (
          <select
            aria-label="构建历史"
            value={index}
            onChange={(e) => select(Number(e.target.value))}
          >
            {row.current < 0 && <option value="-1">当前报名版本</option>}
            {row.history.map((a, i) => (
              <option key={a.job + a.number} value={i}>
                {i === row.current ? "当前 · " : ""}#{a.number} ·{" "}
                {a.started.slice(0, 16).replace("T", " ")} ·{" "}
                {labels[a.status] || a.status}
              </option>
            ))}
          </select>
        )}
      </div>
      {h && (
        <>
          <div className="cv-bar">
            <Badge status={h.status} items={h.items} />
            <span>
              {h.job} <BuildLink number={h.number} url={h.url} />
            </span>
            <span>构建提交　{h.commit?.slice(0, 12) || "—"}</span>
            <span>{h.source}</span>
            {h.reference && (
              <span>
                关联构建{" "}
                <BuildLink
                  number={h.reference.build_number}
                  url={h.reference.build_url}
                />
              </span>
            )}
            {h.status === "skipped" && <span>{h.reason}</span>}
            <Failures attempt={h} />
          </div>
          {h.status === "history" && (
            <div className="cv-note">
              已查到镜像，但工作台缺少整次 Jenkins
              构建成功并发布的回执。可能是数据未同步或回执缺失，以下明细仅供核对，不计入覆盖率。
            </div>
          )}
          {!!h.images.length && (
            <details>
              <summary>构建产物 · {h.images.length}</summary>
              {h.images.map((img) => (
                <div className="cv-image" key={img.alias + img.target}>
                  {img.alias} · {img.target}　
                  <code>{img.digest || "摘要不可用"}</code>
                </div>
              ))}
            </details>
          )}
          {!!h.tasks.length && (
            <details>
              <summary>已启动的测试任务 · {h.tasks.length}</summary>
              {h.tasks.map((t) => (
                <div key={t.job + t.number}>
                  {t.job} <BuildLink number={t.number} url={t.task_url} /> ·{" "}
                  {t.chip} · {resource(t.resource)} ·{" "}
                  {t.task_result
                    ? "Jenkins " + t.task_result
                    : t.lookup_failed
                      ? "镜像查询失败"
                      : t.entered.map((x) => x.join(" ")).join("、") ||
                        "未见测试入口"}
                  {t.report_error && (
                    <span className="cv-warn">
                      {" "}
                      · 工作台上报失败（{t.report_error}）
                    </span>
                  )}
                </div>
              ))}
            </details>
          )}
          {!!h.skipped.length && (
            <details>
              <summary>缺少匹配产物，未计入应测 · {h.skipped.length}</summary>
              {h.skipped.map((i) => (
                <div key={itemKey(i)}>
                  {i.chip} · {i.alias} · {i.target} · {i.case} · {i.ecc}
                </div>
              ))}
            </details>
          )}
        </>
      )}
      {row.aliases.length > 0 && <div>配置镜像　{row.aliases.join("、")}</div>}
      {(h?.ignored || row.ignored).length > 0 && (
        <div>策略忽略　{(h?.ignored || row.ignored).join("、")}</div>
      )}
      {plan && items.length > 0 && (
        <div className="cv-note">
          以下为工作台配置预览，不计入本次测试覆盖率。
        </div>
      )}
      {items.length > 0 && (
        <Cases
          key={index + chip + focus}
          items={items}
          plan={plan}
          chip={chip}
          available={available}
          initialFilter={
            index === row.current &&
            items.some(
              (i) =>
                (!chip || i.chip === chip) && caseMatches(i, focus, available),
            )
              ? focus
              : ""
          }
        />
      )}
    </div>
  );
}
function Cell({
  row,
  chip,
  open,
}: {
  row: Row;
  chip: string;
  open: () => void;
}) {
  const attempt = current(row);
  const items = attempt?.items.filter((i) => i.chip === chip) || [];
  if (!items.length)
    return (
      <span className="muted">
        {(attempt?.ignored || row.ignored).includes(chip) ? "忽略" : "—"}
      </span>
    );
  const { results, severity, notes } = summary(items);
  const explanation = notes.length ? notes.join(" · ") : "全部通过";
  return (
    <button
      type="button"
      className="cv-cell"
      onClick={open}
      aria-label={row.name + " " + chip + " 结果明细"}
      title={results + " 项有结果，共 " + items.length + " 项 · " + explanation}
    >
      <span className={"cv-status cv-pill cv-ratio " + severity}>
        {results} / {items.length}
      </span>
      {notes.map((note) => (
        <small
          key={note}
          className={
            severity === "bad" && !/缺|待测试|中止|无启动记录/.test(note)
              ? "cv-bad"
              : "cv-warn"
          }
        >
          {note}
        </small>
      ))}
    </button>
  );
}

const unique = (rows: Row[]) => new Set(rows.map((r) => r.app_id)).size;
function BoardView({ data, initial }: { data: Board; initial: string }) {
  const [focus, setFocus] = useState("");
  const [query, setQuery] = useState(initial);
  const [status, setStatus] = useState("");
  const [proj, setProj] = useState("");
  const [chip, setChip] = useState("");
  const [expanded, expand] = useState({ key: "", chip: "" });
  const [page, go] = useState(1);
  const available = data.database_available !== false;
  const chips = Object.keys(data.rules).filter((c) => data.rules[c].enabled);
  const stats: [string, string, (r: Row) => boolean][] = [
    ["", data.scope === "mine" ? "我的 APP" : "全部 APP", () => true],
    [
      "build",
      data.ongoing ? "待构建" : "未发现构建",
      (r) => ["no_build", "pending_build", "changed"].includes(r.status),
    ],
    [
      "failed",
      "构建 / 准入失败",
      (r) => ["failure", "gate", "cancelled"].includes(r.status),
    ],
    ["skip", "重复拦截", (r) => r.status === "skipped"],
    ["checked", "有应测项", (r) => tracked.includes(r.status)],
    [
      "gap",
      data.ongoing ? "待补齐" : "测试有缺口",
      (r) => gaps.includes(r.status),
    ],
    ["done", "结果完整", (r) => r.status === "complete"],
  ];
  const quick: [string, string, (r: Row) => boolean][] = [
    [
      "none",
      "成功构建无结果",
      (r) => gaps.includes(r.status) && !count(current(r)?.items || []),
    ],
    ["eight", "缺少 8 卡结果", (r) => !!missing8(r)],
    [
      "some",
      "部分芯片无结果",
      (r) =>
        r.status === "partial" &&
        chips.some((c) => {
          const list = current(r)?.items.filter((i) => i.chip === c) || [];
          return list.length > 0 && !count(list);
        }),
    ],
    ["abnormal", "含异常结果", (r) => !!current(r)?.items.some(abnormal)],
  ];
  if (available) {
    for (const [id, title] of Object.entries(sourceLabels)) {
      quick.push([
        id,
        title,
        (r) => !!current(r)?.items.some((i) => comparison(i) === id),
      ]);
    }
  }
  const completedWithErrors = new Set(
    data.rows.filter(
      (r) => r.status === "complete" && current(r)?.items.some(abnormal),
    ),
  );
  const historyCount = data.rows.filter((r) => r.status === "history").length;
  if (historyCount)
    quick.push(["history", "缺构建成功回执", (r) => r.status === "history"]);
  const filter = [...stats, ...quick].find((f) => f[0] === focus)![2];
  const order = (r: Row) =>
    ["bad", "warn", "info", "ok", "neutral"].indexOf(tone(r.status));
  const rows = data.rows
    .filter(
      (r) =>
        filter(r) &&
        (!proj || r.project === proj) &&
        (!status || r.status === status) &&
        (!chip ||
          [...(current(r)?.items || []), ...r.planned].some(
            (i) => i.chip === chip,
          )) &&
        [r.name, r.app_name, r.repo, r.branch, ...r.owners]
          .join(" ")
          .toLowerCase()
          .includes(query.trim().toLowerCase()),
    )
    .sort(
      (a, b) =>
        order(a) - order(b) ||
        Number(completedWithErrors.has(b)) -
          Number(completedWithErrors.has(a)) ||
        a.name.localeCompare(b.name) ||
        a.project.localeCompare(b.project),
    );
  const limit = 25,
    pages = Math.max(1, Math.ceil(rows.length / limit)),
    p = Math.min(page, pages);
  const items = rows
    .filter((r) => tracked.includes(r.status))
    .flatMap((r) => current(r)?.items || [])
    .filter((i) => !chip || i.chip === chip);
  const open = (r: Row, c = chip) =>
    expand({
      key: expanded.key === key(r) && expanded.chip === c ? "" : key(r),
      chip: c,
    });
  function pick(id: string) {
    setFocus(id === focus ? "" : id);
    setStatus("");
    setChip("");
    setProj("");
    setQuery("");
    go(1);
  }
  return (
    <>
      <div className="cv-stats">
        {stats.map(([id, text, f]) => (
          <button
            type="button"
            key={id}
            aria-pressed={id === focus}
            onClick={() => pick(id)}
          >
            <span>{text}</span>
            <strong>{id ? data.rows.filter(f).length : data.total_apps}</strong>
            <small>{id ? "项目" : "应用"}</small>
            {id === "done" && completedWithErrors.size > 0 && (
              <small className="cv-bad">
                其中 {completedWithErrors.size} 个含异常
              </small>
            )}
          </button>
        ))}
      </div>
      <div className="cv-panel cv-list">
        <div className="cv-bar cv-tools">
          <input
            type="search"
            aria-label="搜索应用"
            value={query}
            placeholder="应用、仓库、分支、Owner"
            onChange={(e) => {
              setQuery(e.target.value);
              go(1);
            }}
          />
          <select
            value={proj}
            aria-label="项目"
            onChange={(e) => {
              setProj(e.target.value);
              go(1);
            }}
          >
            <option value="">全部 Project</option>
            {[...new Set(data.rows.map((r) => r.project).filter(Boolean))]
              .sort()
              .map((v) => (
                <option key={v}>{v}</option>
              ))}
          </select>
          <select
            aria-label="芯片"
            value={chip}
            onChange={(e) => {
              setChip(e.target.value);
              expand({ key: "", chip: "" });
              go(1);
            }}
          >
            <option value="">全部 CHIP</option>
            {chips.map((v) => (
              <option key={v}>{v}</option>
            ))}
          </select>
          <select
            aria-label="状态"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              setFocus("");
              go(1);
            }}
          >
            <option value="">全部状态</option>
            {[...new Set(data.rows.map((r) => r.status))].map((v) => (
              <option key={v} value={v}>
                {labels[v] || v}
              </option>
            ))}
          </select>
          <button className="btn ghost sm" onClick={() => pick("")}>
            重置
          </button>
        </div>
        <div className="cv-bar cv-quick">
          {quick.map(([id, text, f]) => (
            <button
              key={id}
              type="button"
              className={"btn sm " + (id === focus ? "active" : "")}
              aria-pressed={focus === id}
              onClick={() => pick(id)}
            >
              {text} <b>{data.rows.filter(f).length}</b>
            </button>
          ))}
          <span className="cv-push">
            {unique(rows)} 个 APP · {rows.length} 个项目
          </span>
          <strong>
            结果覆盖　
            {items.length
              ? count(items) +
                " / " +
                items.length +
                "（" +
                ((100 * count(items)) / items.length).toFixed(1) +
                "%）"
              : "—"}
          </strong>
        </div>
        <div className="cv-legend">
          <span>芯片数字为有结果项 / 应测项</span>
          <span className="ok">全部通过</span>
          <span className="bad">失败、超时或异常</span>
          <span className="warn">缺结果或中止</span>
          <span>任一来源有结果即计入覆盖，结果完整仍可能有失败。</span>
        </div>
        {historyCount > 0 && (
          <div className="cv-explain">
            有 {historyCount}{" "}
            个项目已查到镜像，但未查到整次构建成功并发布的回执。请核对工作台数据同步和构建上报，这些项目暂不计入覆盖率。
          </div>
        )}
        {focus in sourceLabels && (
          <div className="cv-explain">
            {focus === "conflict"
              ? "同一应测项在工作台和测试数据库中都有记录，但状态不同。"
              : "只有一端匹配到该应测项的结果，可能与同步进度、上报或镜像匹配有关。"}{" "}
            展开项目可直接查看相关用例。
          </div>
        )}
        <div className="cv-scroll">
          <table className="cv-main">
            <thead>
              <tr>
                <th>应用 / 分支</th>
                <th>Project</th>
                <th>构建批次</th>
                <th>当前状态</th>
                {chips.map((c) => (
                  <th key={c}>{c}</th>
                ))}
                <th>关联记录</th>
              </tr>
            </thead>
            <tbody>
              {rows.slice((p - 1) * limit, p * limit).map((r) => {
                const h = current(r),
                  isOpen = expanded.key === key(r),
                  latest = r.history[0];
                return (
                  <Fragment key={key(r)}>
                    <tr className={isOpen ? "cv-selected" : ""}>
                      <td>
                        <button
                          className="cv-expand"
                          type="button"
                          aria-expanded={isOpen}
                          onClick={() => open(r)}
                        >
                          <ChevronRight size={14} />
                          <span>
                            {r.name}
                            <small>
                              {r.branch} · {r.app_version}
                            </small>
                          </span>
                        </button>
                      </td>
                      <td>
                        {r.project || "—"}
                        <small>{r.arch}</small>
                      </td>
                      <td>
                        {h ? (
                          <BuildLink url={h.url} number={h.number} />
                        ) : (
                          <>—</>
                        )}
                        <small>{r.version || "—"}</small>
                        {latest && latest !== h && (
                          <small>
                            最近 #{latest.number} ·{" "}
                            {labels[latest.status] || latest.status}
                          </small>
                        )}
                      </td>
                      <td>
                        <Badge status={r.status} items={h?.items} />
                        {r.locked && r.status !== "locked" && (
                          <small>已锁定</small>
                        )}
                        {h &&
                          r.status !== "complete" &&
                          h.items.some(abnormal) && (
                            <small className="cv-bad">
                              {h.items.filter(abnormal).length} 项异常
                            </small>
                          )}
                        {h &&
                          available &&
                          Object.entries(sourceLabels).map(([id, label]) => {
                            const n = h.items.filter(
                              (i) => comparison(i) === id,
                            ).length;
                            return n ? (
                              <small
                                key={id}
                                className={
                                  id === "conflict" ? "cv-bad" : "cv-source"
                                }
                              >
                                {label} {n} 项
                              </small>
                            ) : null;
                          })}
                      </td>
                      {chips.map((c) => (
                        <td key={c}>
                          <Cell row={r} chip={c} open={() => open(r, c)} />
                        </td>
                      ))}
                      <td>
                        <Failures attempt={h} />
                        {h?.reference && (
                          <span>
                            关联{" "}
                            <BuildLink
                              number={h.reference.build_number}
                              url={h.reference.build_url}
                            />
                          </span>
                        )}
                        {!h?.failures.length && !h?.reference && (
                          <span className="muted">—</span>
                        )}
                      </td>
                    </tr>
                    {isOpen && (
                      <tr>
                        <td className="cv-wide" colSpan={chips.length + 5}>
                          <Detail
                            key={
                              expanded.chip + "|" + (current(r)?.number ?? "")
                            }
                            row={r}
                            chip={expanded.chip}
                            available={available}
                            focus={focus}
                          />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
              {!rows.length && (
                <tr>
                  <td colSpan={chips.length + 5} className="cv-empty">
                    {data.scope === "mine" && data.total_apps === 0
                      ? "当前范围内暂无你负责的应用，可切换到“全部应用”查看。"
                      : "当前范围没有匹配的应用"}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <div className="cv-bar cv-pages">
          <span>
            各项目按最新成功构建核对，重复拦截不新增应测项。失败、超时和中止均计为有结果。
          </span>
          <button
            className="btn sm cv-push"
            disabled={p === 1}
            onClick={() => go(p - 1)}
          >
            上一页
          </button>
          {p} / {pages}
          <button
            className="btn sm"
            disabled={p === pages}
            onClick={() => go(p + 1)}
          >
            下一页
          </button>
        </div>
      </div>
    </>
  );
}

export default function CoveragePage() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const owner = isOwner(user);
  const scope = owner && params.get("scope") !== "all" ? "mine" : "all";
  const mode = params.get("mode") === "release" ? "release" : "master";
  const day = params.get("day") || shanghaiDay(1);
  const version = params.get("version") || "",
    releaseId = params.get("release_id") || "";
  const query = new URLSearchParams({
    scope,
    mode,
    day,
    version,
    release_id: releaseId,
  }).toString();
  const q = useQuery({
    queryKey: [...queryKeys.coverage.root(user), query],
    queryFn: () => apiGet<Board>("/api/coverage/board?" + query),
    retry: false,
  });
  const data = q.data;
  const release = data?.releases.find((v) => v.id === data.release_id);
  const choose = (patch: Record<string, string>) =>
    setParams({ ...Object.fromEntries(params), ...patch });
  return (
    <section className="view active cv">
      <div className="cv-bar cv-heading">
        <Layers3 size={22} color="var(--accent)" />
        <h1>CICD覆盖率</h1>
        {data && (
          <span className="cv-time">
            {data.ongoing ? "统计进行中" : data.sealed ? "已封存" : "已结束"} ·{" "}
            {data.updated_at} 更新
          </span>
        )}
        <span className="cv-push" />
        {owner && (
          <div className="cv-switch" role="group" aria-label="应用范围">
            {(["mine", "all"] as const).map((value) => (
              <button
                key={value}
                aria-pressed={scope === value}
                onClick={() => choose({ scope: value })}
              >
                {value === "mine" ? "我负责的" : "全部应用"}
              </button>
            ))}
          </div>
        )}
        {user?.role === "RM" && (
          <Link className="btn sm" to="/platform-config?section=coverage">
            <SlidersHorizontal size={14} />
            覆盖策略
          </Link>
        )}
        <button
          className="btn sm"
          disabled={q.isFetching}
          onClick={() => void q.refetch()}
        >
          <RefreshCw size={14} />
          刷新
        </button>
      </div>
      <div className="cv-bar cv-range">
        <div className="cv-switch">
          {(["master", "release"] as const).map((m) => (
            <button
              key={m}
              aria-pressed={mode === m}
              onClick={() =>
                setParams(owner ? { mode: m, scope } : { mode: m })
              }
            >
              {m === "master" ? "Master 日常构建" : "Release 构建"}
            </button>
          ))}
        </div>
        {mode === "master" ? (
          <>
            <input
              aria-label="统计日期"
              type="date"
              value={day}
              max={shanghaiDay()}
              onChange={(e) => {
                if (e.target.value)
                  choose({ day: e.target.value, version: "" });
              }}
            />
            <button
              className="btn sm"
              onClick={() => choose({ day: shanghaiDay(1), version: "" })}
            >
              昨天
            </button>
            <button
              className="btn sm"
              onClick={() => choose({ day: shanghaiDay(), version: "" })}
            >
              今天
            </button>
          </>
        ) : (
          <select
            aria-label="发布周期"
            value={data?.release_id || releaseId}
            onChange={(e) =>
              choose({ release_id: e.target.value, version: "" })
            }
          >
            {data?.releases.map((v) => (
              <option key={v.id} value={v.id}>
                {v.name}
                {v.sealed ? " · 已封存" : ""}
              </option>
            ))}
          </select>
        )}
        <select
          aria-label="MACA_VERSION"
          value={data?.version || version}
          onChange={(e) => choose({ version: e.target.value })}
        >
          {mode === "master" ? (
            <>
              <option value="">全部 MACA_VERSION</option>
              {data?.versions.map((v) => (
                <option key={v}>{v}</option>
              ))}
            </>
          ) : release?.versions.length ? (
            release.versions.map((v) => (
              <option key={v.name} value={v.name}>
                {v.name}
                {v.enabled ? "" : " · 准入已关闭"}
              </option>
            ))
          ) : (
            <option value="">尚未登记准入版本</option>
          )}
        </select>
        <span className="cv-push cv-time">
          {mode === "master"
            ? "北京时间 00:00 至次日 00:00"
            : "按本期有效报名累计，封存后保留历史"}
        </span>
      </div>
      {q.error ? (
        <div role="alert" className="cv-note">
          {errorMessage(q.error)}{" "}
          <button className="btn sm" onClick={() => setParams({ mode })}>
            返回默认范围
          </button>
        </div>
      ) : !data ? (
        <p className="cv-panel">正在核对构建、产物和测试结果…</p>
      ) : (
        <>
          {data.snapshot_at && (
            <div className="cv-note">
              工作台记录由只读快照补充，快照时间为 {data.snapshot_at}
              （北京时间）。测试数据库实时查询，刷新页面不会更新快照。
            </div>
          )}
          {data.estimated && (
            <div className="cv-note">
              历史回查 ·
              当天未保存名册，按现有应用状态和历史配置还原。仅有产物、无成功回执的批次不计入覆盖率。
            </div>
          )}
          {!data.authorized && (
            <div className="cv-note">
              当前周期暂无已启用的对应准入版本，已保留报名清单和历史记录。
            </div>
          )}
          {data.warning && <div className="cv-note">{data.warning}</div>}
          <BoardView
            key={query + "|" + params.get("q")}
            data={data}
            initial={params.get("q") || ""}
          />
        </>
      )}
    </section>
  );
}
