/**
 * MCP — AI助手 sub-tab for the website's MCP server.
 */
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import "./mcp.css";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys, type AuthScope } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { can } from "../../lib/accessControl";
import mcpHarnesses from "../../../../shared/mcp_harnesses.json" with { type: "json" };
import { confirmDialog } from "../../lib/confirm";
import { errorMessage } from "../../lib/errorMessage";
import { toast } from "../../lib/toast";
import { McpPermissionsPane } from "./McpPermissionsPane";
import {
  LOG_PAGE_SIZE,
  createToken,
  getInfo,
  getLogs,
  getStats,
  listTokens,
  revokeToken,
  type LogFilters,
  type McpLog,
  type McpToken,
} from "./mcpApi";

type Pane = "setup" | "stats" | "permissions";
const DAY_OPTIONS = [7, 30, 90, 365];
const STATS_EXCLUDED_USERNAME = "zhawu";
const CONFIRM_MARKS: Record<string, { label: string; pill: string }> = {
  form: { label: "支持域账号验证表单", pill: "ok" },
  none: { label: "不支持 JIRA 评论确认", pill: "bad" },
  unknown: { label: "表单支持待核实", pill: "warn" },
};
const KIND_LABELS: Record<string, string> = { connection: "连接", tool: "工具", download: "下载" };

function shellQuote(value: string): string {
  return "'" + value.replace(/'/g, "'\\''") + "'";
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast.success("已复制");
  } catch {
    toast.error("复制失败，请手动选择复制");
  }
}

function CodeBlock({ text }: { text: string }) {
  return (
    <div className="mcp-code">
      <pre>{text}</pre>
      <button className="btn sm" onClick={() => void copyText(text)}>复制</button>
    </div>
  );
}

export function McpPage() {
  const { user } = useAuth();
  const viewer = `${user?.username ?? ""}:${user?.role ?? ""}`;
  const [pane, setPane] = useState<Pane>("setup");
  const canManagePermissions = can(user?.role, "mcp.permissions.manage");
  const infoQuery = useQuery({ queryKey: queryKeys.mcp.info(user), queryFn: getInfo });

  return (
    <section className="view active mcp-page">
      <PageHeader title="MCP" />
      <div className="subtabs">
        <button className={`subtab${pane === "setup" ? " active" : ""}`} onClick={() => setPane("setup")}>
          接入配置
        </button>
        <button className={`subtab${pane === "stats" ? " active" : ""}`} onClick={() => setPane("stats")}>
          使用统计
        </button>
        {canManagePermissions && (
          <button className={`subtab${pane === "permissions" ? " active" : ""}`} onClick={() => setPane("permissions")}>
            权限配置
          </button>
        )}
      </div>
      {infoQuery.error && pane !== "permissions" && (
        <Notice tone="error">{errorMessage(infoQuery.error)}</Notice>
      )}
      {(pane === "setup" || (pane === "permissions" && !canManagePermissions)) && (
        <SetupPane
          auth={user}
          tools={infoQuery.data?.tools ?? []}
          jiraWriteAll={infoQuery.data?.guest_jira_write_all ?? false}
          accessWarnings={infoQuery.data?.access_warnings ?? []}
        />
      )}
      {pane === "stats" && (
        <StatsPane key={`stats:${viewer}`} auth={user} canViewAll={infoQuery.data?.can_view_all ?? false} />
      )}
      {canManagePermissions && (
        <McpPermissionsPane key={`permissions:${viewer}`} auth={user} active={pane === "permissions"} />
      )}
    </section>
  );
}

// ─────────────────────────────────────────────────────────────
// 接入配置
// ─────────────────────────────────────────────────────────────

function SetupPane({ auth, tools, jiraWriteAll, accessWarnings }: {
  auth: AuthScope | null | undefined;
  tools: { name: string; title: string; category: string; read_only: boolean; description: string }[];
  jiraWriteAll: boolean;
  accessWarnings: string[];
}) {
  const queryClient = useQueryClient();
  const tokensKey = queryKeys.mcp.tokens(auth);
  const tokensQuery = useQuery({ queryKey: tokensKey, queryFn: listTokens });
  const [name, setName] = useState("");
  const [created, setCreated] = useState<McpToken | null>(null);
  const tokenText = created?.token ?? "<你的 token>";
  const origin = new URL(window.location.origin);
  origin.protocol = "http:";
  const base = origin.origin;
  const url = `${base}/mcp`;

  const createMutation = useMutation({
    mutationFn: () => createToken(name),
    onSuccess: (token) => {
      setCreated(token);
      setName("");
      void queryClient.invalidateQueries({ queryKey: tokensKey });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  const revokeMutation = useMutation({
    mutationFn: (id: number) => revokeToken(id),
    onSuccess: () => {
      toast.success("已吊销");
      void queryClient.invalidateQueries({ queryKey: tokensKey });
    },
    onError: (error) => toast.error(errorMessage(error)),
  });

  const active = tokensQuery.data?.active ?? null;
  const history = (tokensQuery.data?.tokens ?? []).filter((token) => token.revoked_at);
  const bashSetupCommand = `bash <(curl -fsSL ${shellQuote(`${base}/api/mcp/setup.sh`)})`;
  const powershellSetupCommand = `irm '${base.replace(/'/g, "''")}/api/mcp/setup.ps1' | iex`;

  async function regenerate() {
    if (active) {
      const ok = await confirmDialog({
        title: "重新生成 token",
        body: `当前 token ${active.token_prefix}… 会立即失效，所有用它配置的机器都需要重新配置。`,
        confirmText: "重新生成",
        danger: true,
      });
      if (!ok) return;
    }
    createMutation.mutate();
  }

  async function revoke(token: McpToken) {
    const ok = await confirmDialog({
      title: "吊销 token",
      body: `吊销 ${token.token_prefix}… 后，所有用它配置的 Claude Code / Codex 都将无法连接。`,
      confirmText: "吊销",
      danger: true,
    });
    if (ok) revokeMutation.mutate(token.id);
  }

  return (
    <div className="mcp-setup">
      <div className="panel">
        <div className="panel-head"><h3>一键配置（推荐，无需登录网站）</h3></div>
        <div className="panel-body">
          <p className="mt-0 mb-8">
            在目标机器终端运行对应命令，按提示输入<strong>域账号用户名和密码</strong>。
          </p>
          <div role="group" aria-labelledby="mcp-setup-bash" className="mcp-setup-group">
            <strong id="mcp-setup-bash" className="mcp-setup-group-label">Linux / macOS / WSL（Bash）</strong>
            <CodeBlock text={bashSetupCommand} />
          </div>
          <div role="group" aria-labelledby="mcp-setup-powershell" className="mcp-setup-group">
            <strong id="mcp-setup-powershell" className="mcp-setup-group-label">Windows（PowerShell）</strong>
            <CodeBlock text={powershellSetupCommand} />
          </div>
          <Notice tone="warn" title="重要提醒（多机共用规则）" className="mcp-token-notice">
            <ul className="mcp-notice-list">
              <li>
                每人仅保留 <strong>1 个有效 Token</strong>，支持多台机器共用；配置新机器时<strong>粘贴已有 Token 即可复用</strong>。
              </li>
              <li>
                若<strong>重新生成 Token</strong>，其他机器上正在使用的旧 Token 将<strong>立即失效</strong>。
              </li>
            </ul>
          </Notice>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><h3>我的 token</h3></div>
        <div className="panel-body">
          {tokensQuery.error && <Notice tone="error">{errorMessage(tokensQuery.error)}</Notice>}
          {active ? (
            <div className="mcp-active-token">
              <code className="mcp-active-prefix">{active.token_prefix}…</code>
              <span className="pill ok">有效</span>
              <span className="muted small num">
                {active.name} · 创建于 {active.created_at} · 最近使用 {active.last_used_at || "未使用"}
                {active.last_client ? ` · ${active.last_client}` : ""}
              </span>
            </div>
          ) : (
            <p className="muted mt-0 mb-0">还没有有效 token。</p>
          )}
          <div className="flex-row gap-8 wrap mt-12">
            <input
              className="input minw-230"
              placeholder="备注（可选）"
              value={name}
              maxLength={60}
              onChange={(event) => setName(event.target.value)}
            />
            <button className="btn primary" disabled={createMutation.isPending} onClick={() => void regenerate()}>
              {active ? "重新生成 token" : "生成 token"}
            </button>
            {active && (
              <button className="btn danger" disabled={revokeMutation.isPending} onClick={() => void revoke(active)}>
                吊销
              </button>
            )}
          </div>
          {created?.token && (
            <Notice
              tone="warn"
              title="新 token（只显示这一次，请立即保存；下方配置已自动填入）："
              className="mcp-new-token"
            >
              <CodeBlock text={created.token} />
            </Notice>
          )}
          {history.length > 0 && (
            <details className="mt-12">
              <summary className="small muted pointer">已失效的 token（{history.length}）</summary>
              <div className="table-wrap mt-10">
                <table>
                  <thead><tr><th>token</th><th>备注</th><th>创建</th><th>最近使用</th><th>失效于</th></tr></thead>
                  <tbody>
                    {history.map((token) => (
                      <tr key={token.id}>
                        <td><code>{token.token_prefix}…</code></td>
                        <td>{token.name}</td>
                        <td className="nowrap num">{token.created_at}</td>
                        <td className="nowrap num">{token.last_used_at || <span className="muted">未使用</span>}</td>
                        <td className="nowrap num">{token.revoked_at}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><h3>手动配置（CLI 与 VS Code 扩展通用）</h3></div>
        <div className="panel-body">
          <p className="hint mt-0 mb-12">
            展开对应客户端，合并配置并重启（VS Code 扩展可执行「Developer: Reload Window」）。
            {!created?.token && <>请将 <code>&lt;你的 token&gt;</code> 替换为已有 Token。</>}
          </p>
          <details className="mcp-manual-details">
            <summary>Claude Code</summary>
            <p className="hint">将 <code>release-system</code> 条目合并到 <code>~/.claude.json</code> 的 <code>mcpServers</code> 中。</p>
            <CodeBlock text={JSON.stringify({
              mcpServers: {
                "release-system": { type: "http", url, headers: { Authorization: `Bearer ${tokenText}` } },
              },
            }, null, 2)} />
          </details>
          <details className="mcp-manual-details">
            <summary>Codex</summary>
            <p className="hint">在 <code>~/.codex/config.toml</code>（或 <code>CODEX_HOME</code> 目录）中添加或替换以下配置段。</p>
            <CodeBlock text={[
              "[mcp_servers.release-system]",
              `url = "${url}"`,
              `http_headers = { "Authorization" = "Bearer ${tokenText}" }`,
              "enabled = true", "startup_timeout_sec = 30",
            ].join("\n")} />
            <p className="hint">
              若 <code>approval_policy = "never"</code> 导致无用户名确认弹窗，可在完全访问下通过细粒度审批允许 MCP 表单。
            </p>
            <details className="mcp-codex-permissions">
              <summary className="small muted">完全访问下保留用户名弹窗</summary>
              <p className="hint">
                在运行 Codex 的机器上修改 <code>~/.codex/config.toml</code>，将以下键放在文件顶层、所有表头之前：
              </p>
              <CodeBlock text={[
                'sandbox_mode = "danger-full-access"',
                'approval_policy = { granular = { sandbox_approval = false, rules = false, mcp_elicitations = true } }',
              ].join("\n")} />
              <p className="hint">
                仅需恢复弹窗时保留原 <code>sandbox_mode</code>；修改后重启 Codex 并避免 <code>--yolo</code> 覆盖。
                不支持细粒度策略时可用 <code>approval_policy = "on-request"</code>。
                <a href="https://developers.openai.com/codex/config-reference/" target="_blank" rel="noreferrer">Codex 官方配置说明</a>
              </p>
            </details>
          </details>
          <details className="mcp-manual-details">
            <summary>Antigravity</summary>
            <p className="hint">
              将 <code>release-system</code> 条目合并到 <code>~/.gemini/config/mcp_config.json</code> 的 <code>mcpServers</code> 中（旧版可通过「Manage MCP Servers → View raw config」查看路径）。
            </p>
            <CodeBlock text={JSON.stringify({
              mcpServers: {
                "release-system": { serverUrl: url, headers: { Authorization: `Bearer ${tokenText}` } },
              },
            }, null, 2)} />
          </details>
          <details className="mcp-manual-details">
            <summary>其他 harness</summary>
            <p className="hint">
              各客户端配置格式不同，请按对应文档添加 HTTP（Streamable HTTP）MCP：
            </p>
            <CodeBlock text={`URL: ${url}\nAuthorization: Bearer ${tokenText}`} />
            <p className="hint">
              每次发评论时，请在表单中填写本人域账号用户名，勾选「确认执行」并提交。
            </p>
            <ul className="mcp-harnesses">
              {mcpHarnesses.harnesses.map((harness) => {
                const mark = CONFIRM_MARKS[harness.confirm] ?? CONFIRM_MARKS.unknown;
                return (
                  <li key={harness.url}>
                    <a href={harness.url} target="_blank" rel="noreferrer">{harness.name}</a>
                    <span className={`pill ${mark.pill} ml-4`}>{mark.label}</span>
                    <div className="muted small">{harness.evidence}（核实 {harness.checked}）</div>
                  </li>
                );
              })}
            </ul>
          </details>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><h3>可用工具</h3></div>
        <div className="panel-body">
          <p className="hint mt-0">JIRA 查询和附件下载按个人 token 所属域账号的浏览权限执行。只有发评论时会弹出表单。</p>
          {jiraWriteAll && <p className="hint mt-0">可在本人有浏览权限的 JIRA 工单上评论和上传附件。</p>}
          {accessWarnings.map((warning) => (
            <Notice tone="warn" key={warning}>{warning}</Notice>
          ))}
          <p className="hint mt-0 mb-12">
            查询只返回工单信息，明确要求下载时才落盘（默认 <code>jira/&lt;KEY&gt;/</code>）。
            {tools.some((tool) => tool.name === "jira_add_comment") && <>可要求「把这个结论评论到 MC3-7672」{!jiraWriteAll && "（需为经办人或 RM）"}，评论以发布系统账号发出并署名。</>}
            {tools.some((tool) => tool.name === "jira_upload_attachment") && <>支持上传附件{!jiraWriteAll && "（需为经办人或 RM）"}。</>}
            涉及 cu-bridge / CUDA 迁移 MACA 时会自动调用 <code>skill_load</code>。
          </p>
          <div className="table-wrap">
            <table>
              <thead><tr><th>工具</th><th>分类</th><th>类型</th><th>说明</th></tr></thead>
              <tbody>
                {tools.map((tool) => (
                  <tr key={tool.name}>
                    <td className="nowrap"><strong>{tool.title}</strong><div className="muted small"><code>{tool.name}</code></div></td>
                    <td>{tool.category}</td>
                    <td>{tool.read_only ? <span className="pill neutral">只读</span> : <span className="pill warn">写入 · 需验证</span>}</td>
                    <td className="small">{tool.description}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────
// 使用统计
// ─────────────────────────────────────────────────────────────

/** Cap each viewport at ten data rows, including rows that wrap onto several lines. */
function StatsRows({ children, className = "table-wrap" }: { children: ReactNode; className?: string }) {
  const container = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const element = container.current;
    if (!element) return;
    function measure() {
      if (!element) return;
      const rows = [...element.querySelectorAll<HTMLElement>("tbody > tr:not(.mcp-log-detail)")].slice(0, 10);
      if (!rows.length) return;
      const rowHeight = rows.reduce((height, row) => height + row.getBoundingClientRect().height, 0);
      if (!rowHeight) return;
      const style = getComputedStyle(element);
      const value = (name: string) => parseFloat(style.getPropertyValue(name)) || 0;
      const header = element.querySelector("thead")?.getBoundingClientRect().height ?? 0;
      const frame = ["padding-top", "padding-bottom", "border-top-width", "border-bottom-width"].reduce((sum, name) => sum + value(name), 0);
      const scrollbar = element.offsetHeight - element.clientHeight - value("border-top-width") - value("border-bottom-width");
      element.style.maxHeight = `${Math.ceil(header + rowHeight * 10 / rows.length + value("row-gap") * 9 + frame + scrollbar)}px`;
    }
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element.firstElementChild ?? element);
    return () => observer.disconnect();
  }, [children]);
  return <div ref={container} className={`${className} mcp-stats-scroll`}>{children}</div>;
}

function tokenPrefix(prefix: string, tokenId: number | null) {
  return prefix ? `${prefix}…` : tokenId === null ? "-" : `#${tokenId}`;
}

function tokenLabel(row: { token_id: number | null; token_name: string; token_prefix: string; username: string; display_name: string }) {
  const name = row.token_name ? ` ${row.token_name}` : "";
  return `${tokenPrefix(row.token_prefix, row.token_id)}${name}（${row.display_name || row.username}）`;
}

function percent(part: number, total: number) {
  return total ? `${Math.round((part / total) * 100)}%` : "-";
}

function StatsPane({ auth, canViewAll }: { auth: AuthScope | null | undefined; canViewAll: boolean }) {
  const [days, setDays] = useState(30);
  const [username, setUsername] = useState("");
  const [token, setToken] = useState<{ id: string; username: string } | null>(null);
  const [includeZhawu, setIncludeZhawu] = useState(false);
  const [offset, setOffset] = useState(0);
  const tokenId = token?.id ?? "";
  const statsQuery = useQuery({
    queryKey: queryKeys.mcp.stats(auth, days, username, tokenId, includeZhawu),
    queryFn: () => getStats(days, username, tokenId, includeZhawu),
  });
  const stats = statsQuery.data;
  const byDay = [...(stats?.by_day ?? [])].sort((a, b) => (b.day > a.day ? 1 : b.day < a.day ? -1 : 0));
  const maxDay = Math.max(1, ...byDay.map((day) => day.calls));

  function filterByUser(value: string) {
    setUsername(value);
    setToken(null);
    setOffset(0);
  }

  function toggleIncludeZhawu(checked: boolean) {
    setIncludeZhawu(checked);
    setOffset(0);
    if (!checked && username.toLowerCase() === STATS_EXCLUDED_USERNAME) setUsername("");
    if (!checked && token?.username.toLowerCase() === STATS_EXCLUDED_USERNAME) setToken(null);
  }

  return (
    <div className="mcp-stats">
      <div className="page-toolbar">
        <label className="small muted" htmlFor="mcp-stats-days">时间范围</label>
        <select id="mcp-stats-days" className="select sm" value={days} onChange={(event) => {
          setDays(Number(event.target.value));
          setOffset(0);
        }}>
          {DAY_OPTIONS.map((value) => <option key={value} value={value}>最近 {value} 天</option>)}
        </select>
        {canViewAll && (
          <>
            <label className="small muted ml-8" htmlFor="mcp-stats-user">用户</label>
            <select id="mcp-stats-user" className="select sm" value={username} onChange={(event) => filterByUser(event.target.value)}>
              <option value="">全部用户</option>
              {(stats?.by_user ?? []).map((row) => (
                <option key={row.username} value={row.username}>{row.display_name || row.username}</option>
              ))}
              {username && !(stats?.by_user ?? []).some((row) => row.username === username) && (
                <option value={username}>{username}</option>
              )}
            </select>
          </>
        )}
        <label className="small muted ml-8" htmlFor="mcp-stats-token">Token</label>
        <select id="mcp-stats-token" className="select sm" value={tokenId} onChange={(event) => {
          const id = event.target.value;
          const selected = stats?.by_token.find((row) => String(row.token_id) === id);
          setToken(selected ? { id, username: selected.username } : null);
          setOffset(0);
        }}>
          <option value="">全部 token</option>
          {(stats?.by_token ?? []).filter((row) => row.token_id !== null).map((row) => (
            <option key={row.token_id} value={String(row.token_id)}>{tokenLabel(row)}</option>
          ))}
          {tokenId && !(stats?.by_token ?? []).some((row) => String(row.token_id) === tokenId) && (
            <option value={tokenId}>#{tokenId}</option>
          )}
        </select>
        <label className="check small ml-8">
          <input type="checkbox" checked={includeZhawu} onChange={(event) => toggleIncludeZhawu(event.target.checked)} />
          包含 {STATS_EXCLUDED_USERNAME}
        </label>
        <span className="spacer" />
        <span className="muted small">{stats?.scope === "mine" ? "仅显示你本人的使用记录" : "全部用户"}</span>
        <button className="btn sm" onClick={() => void statsQuery.refetch()}>刷新</button>
      </div>
      {statsQuery.error && <Notice tone="error">{errorMessage(statsQuery.error)}</Notice>}
      {stats && (
        <>
          <div className="stats">
            <div className="stat accent"><div className="num">{stats.totals.calls}</div><div className="lbl">总调用</div><div className="sub">含工具调用与附件下载</div></div>
            <div className="stat"><div className="num">{stats.totals.tool_calls}</div><div className="lbl">工具调用</div></div>
            <div className="stat"><div className="num">{stats.totals.users}</div><div className="lbl">使用人数</div></div>

            <div className={`stat ${stats.totals.errors ? "warn" : "ok"}`}>
              <div className="num">{stats.totals.errors}</div>
              <div className="lbl">失败</div>
              <div className="sub">失败率 {percent(stats.totals.errors, stats.totals.calls)}</div>
            </div>
          </div>

          <div className="mcp-grid">
            <div className="panel">
              <div className="panel-head"><h3>每日调用</h3></div>
              <div className="panel-body mcp-days mcp-stats-scroll">
                {byDay.length === 0 && <EmptyState compact title="暂无记录" />}
                {byDay.map((day) => (
                  <div key={day.day} className="mcp-day" title={`${day.day}：${day.calls} 次，失败 ${day.errors}，${day.users} 人`}>
                    <span className="mcp-day-label">{day.day.slice(5)}</span>
                    <span className="mcp-day-bar">
                      <span style={{ width: `${(day.calls / maxDay) * 100}%` }} />
                    </span>
                    <span className="mcp-day-num">{day.calls}{day.errors ? <span className="mcp-err"> / {day.errors} 失败</span> : null}</span>
                  </div>
                ))}
              </div>
            </div>

            <div className="panel">
              <div className="panel-head"><h3>按工具</h3></div>
              <div className="table-wrap mcp-stats-scroll">
                <table>
                  <thead><tr><th>分类</th><th>工具</th><th>调用</th><th>失败</th><th>人数</th><th>平均耗时</th></tr></thead>
                  <tbody>
                    {stats.by_tool.map((row) => (
                      <tr key={`${row.kind}:${row.category}:${row.tool}`}>
                        <td>{row.category || KIND_LABELS[row.kind] || row.kind}</td>
                        <td><code>{row.tool}</code></td>
                        <td className="num">{row.calls}</td>
                        <td className={row.errors ? "mcp-err num" : "num"}>{row.errors}</td>
                        <td className="num">{row.users}</td>
                        <td className="nowrap num">{row.avg_ms} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            {canViewAll && (
              <div className="panel">
                <div className="panel-head"><h3>按用户</h3></div>
                <div className="table-wrap mcp-stats-scroll">
                  <table>
                    <thead><tr><th>用户</th><th>调用</th><th>工具调用</th><th>失败</th><th>最近使用</th></tr></thead>
                    <tbody>
                      {stats.by_user.map((row) => (
                        <tr key={row.username}>
                          <td>
                            <button className="link-btn" onClick={() => filterByUser(row.username)}>
                              {row.display_name || row.username}
                            </button>
                            <span className="muted small"> {row.username}</span>
                          </td>
                          <td className="num">{row.calls}</td>
                          <td className="num">{row.tool_calls}</td>
                          <td className={row.errors ? "mcp-err num" : "num"}>{row.errors}</td>
                          <td className="nowrap num">{row.last_at}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        </>
      )}
      <LogsPanel
        auth={auth} days={days} username={username} tokenId={tokenId} includeZhawu={includeZhawu}
        offset={offset} setOffset={setOffset} tools={(stats?.by_tool ?? []).map((row) => row.tool)}
      />
    </div>
  );
}

function LogsPanel({ auth, days, username, tokenId, includeZhawu, offset, setOffset, tools }: {
  auth: AuthScope | null | undefined;
  days: number;
  username: string;
  tokenId: string;
  includeZhawu: boolean;
  offset: number;
  setOffset: (offset: number) => void;
  tools: string[];
}) {
  const [tool, setTool] = useState("");
  const [status, setStatus] = useState("");
  const [target, setTarget] = useState("");
  const [expanded, setExpanded] = useState<number | null>(null);
  const filters: LogFilters = {
    days, username, include_zhawu: includeZhawu, tool, status, target: target.trim().toUpperCase(), token_id: tokenId, offset,
  };
  const logsQuery = useQuery({ queryKey: queryKeys.mcp.logs(auth, filters), queryFn: () => getLogs(filters) });
  const total = logsQuery.data?.total ?? 0;
  const resetting = <T,>(setter: (value: T) => void) => (value: T) => { setter(value); setOffset(0); };

  return (
    <div className="panel mt-12 mcp-logs">
      <div className="panel-head mcp-log-filters">
        <h3>调用日志</h3>
        <span className="spacer" />
        <select className="select sm" aria-label="按工具筛选调用日志" value={tool} onChange={(event) => resetting(setTool)(event.target.value)}>
          <option value="">全部工具</option>
          {[...new Set(tools)].map((name) => <option key={name} value={name}>{name}</option>)}
          {tool && !tools.includes(tool) && <option value={tool}>{tool}</option>}
        </select>
        <select className="select sm" aria-label="按状态筛选调用日志" value={status} onChange={(event) => resetting(setStatus)(event.target.value)}>
          <option value="">全部状态</option>
          <option value="ok">成功</option>
          <option value="error">失败</option>
        </select>
        <input
          className="input"
          placeholder="对象，如 MC3-7672"
          value={target}
          onChange={(event) => resetting(setTarget)(event.target.value)}
        />
      </div>
      {logsQuery.error && <Notice tone="error" className="mt-12 mb-0">{errorMessage(logsQuery.error)}</Notice>}
      <StatsRows className="table-wrap">
        <table>
          <thead>
            <tr><th>时间</th><th>用户</th><th>Token</th><th>客户端</th><th>工具</th><th>对象</th><th>结果</th><th>耗时</th></tr>
          </thead>
          <tbody>
            {(logsQuery.data?.items ?? []).map((log) => (
              <LogRow key={log.id} log={log} open={expanded === log.id} onToggle={() => setExpanded(expanded === log.id ? null : log.id)} />
            ))}
            {logsQuery.data && logsQuery.data.items.length === 0 && (
              <tr><td colSpan={8} className="empty">暂无记录</td></tr>
            )}
          </tbody>
        </table>
      </StatsRows>
      <div className="flex-row gap-8 mcp-pager">
        <span className="muted small">共 {total} 条</span>
        <span className="spacer" />
        <button className="btn sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LOG_PAGE_SIZE))}>上一页</button>
        <span className="small">{total ? Math.floor(offset / LOG_PAGE_SIZE) + 1 : 0} / {Math.ceil(total / LOG_PAGE_SIZE)}</span>
        <button className="btn sm" disabled={offset + LOG_PAGE_SIZE >= total} onClick={() => setOffset(offset + LOG_PAGE_SIZE)}>下一页</button>
      </div>
    </div>
  );
}

function prettyJson(text: string) {
  if (!text) return "";
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

function LogRow({ log, open, onToggle }: { log: McpLog; open: boolean; onToggle: () => void }) {
  return (
    <>
      <tr className="mcp-log-row" onClick={onToggle}>
        <td className="nowrap num">{log.created_at}</td>
        <td className="nowrap">{log.display_name || log.username}</td>
        <td className="nowrap small" title={log.token_name}>
          <code>{tokenPrefix(log.token_prefix, log.token_id)}</code>
          {log.token_name && <div className="muted">{log.token_name}</div>}
        </td>
        <td className="nowrap small">{log.client_name || <span className="muted">未知</span>}</td>
        <td className="nowrap"><span className="muted small">{KIND_LABELS[log.kind] ?? log.kind} </span><code>{log.tool}</code></td>
        <td className="nowrap">{log.target}</td>
        <td>
          {log.status === "ok"
            ? <span className="pill ok">成功</span>
            : <span className="pill bad" title={log.error}>失败</span>}
          <span className="small muted"> {log.status === "ok" ? log.result_summary : log.error}</span>
        </td>
        <td className="nowrap num">{log.duration_ms} ms</td>
      </tr>
      {open && (
        <tr className="mcp-log-detail">
          <td colSpan={8}>
            <div className="mcp-log-detail-grid">
              <div><strong>参数</strong><pre>{prettyJson(log.args_json) || "-"}</pre></div>
              <div><strong>附加信息</strong><pre>{prettyJson(log.extra_json) || "-"}</pre></div>
              {log.error && <div><strong>错误</strong><pre>{log.error}</pre></div>}
              <div className="muted small">
                Token {tokenPrefix(log.token_prefix, log.token_id)}（{log.token_name || "未命名"}）· 客户端版本 {log.client_version || "-"} · 分类 {log.category || "-"}
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}
