/**
 * 周期管理 — RM only.
 *
 * Sub-panes:
 *   发布周期       — new monthly version, dates, environment, base images,
 *                    publish / unlock, cycle list
 *   app_info 同步  — per-App sync state and signup-period bulk sync
 */
import { useEffect, useState } from "react";
import "./init.css";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { stripDockerPullPrefix } from "../../lib/containerImage";
import { DateInput } from "../../components/DateInput";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { RefreshBar } from "../../components/RefreshBar";
import { ReleaseSelector } from "../../components/ReleaseSelector";
import { apiGet, apiPost } from "../../api/http";
import { fetchState } from "../../api/state";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { useUiStore } from "../../store/uiStore";
import { errorMessage } from "../../lib/errorMessage";
import { formatDateValue, formatServerTime } from "../../lib/time";
import { releasePhaseLabel, signupOpen } from "../../lib/phase";
import { cicdStatusLabel } from "../../lib/domainMetadata";
import type { BaseImage, EnvironmentRow, ReleaseDetail, ReleasePhase, ReleaseSummary } from "./types";
import { toast } from "../../lib/toast";
import { confirmDialog, promptDialog } from "../../lib/confirm";

interface CycleDates {
  signup_deadline: string;
  qa_deadline: string;
  release_date: string;
}

/** The month a new version is usually created for: next month after the 1st. */
function defaultMonth(): string {
  const now = new Date();
  const target = now.getDate() > 1 ? new Date(now.getFullYear(), now.getMonth() + 1, 1) : now;
  return `${target.getFullYear()}-${String(target.getMonth() + 1).padStart(2, "0")}`;
}

function phasePillTone(phase: ReleasePhase): string {
  if (phase === "signup") return "accent";
  if (phase === "in_progress") return "warn";
  if (phase === "qa_closed") return "ok";
  return "neutral";
}

// ---------------------------------------------------------------------------
// Cycle list
// ---------------------------------------------------------------------------

function ReleasesTable({ releases }: { releases: ReleaseSummary[] }) {
  if (!releases.length) return <EmptyState compact title="暂无版本。" />;
  return (
    <div className="table-wrap" data-testid="releases-table">
      <table>
        <thead>
          <tr><th>版本</th><th>阶段</th><th>报名截止</th><th>QA 截止</th><th>发布日</th><th>报名</th><th>发布</th></tr>
        </thead>
        <tbody>
          {[...releases].reverse().map((r) => (
            <tr key={r.id}>
              <td className="fw-600">{r.name}</td>
              <td><span className={`pill ${phasePillTone(r.phase)}`}>{releasePhaseLabel(r.phase)}</span></td>
              <td className="num">{formatDateValue(r.signup_deadline) || "—"}</td>
              <td className="num">{formatDateValue(r.qa_deadline) || "—"}</td>
              <td className="num">{r.release_date || "—"}</td>
              <td className="num">{r.entry_count}</td>
              <td className="num">{r.released_locked ? `已发布 ${r.released_count} 个（${formatServerTime(r.released_locked_at)}）` : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------
// New cycle
// ---------------------------------------------------------------------------

function NewCyclePanel({ onCreated }: { onCreated: (id: string) => void }) {
  const [month, setMonth] = useState(defaultMonth());
  const [name, setName] = useState("");
  const [dates, setDates] = useState<CycleDates>({ signup_deadline: "", qa_deadline: "", release_date: "" });
  const [creating, setCreating] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (!/^\d{4}-\d{2}$/.test(month)) return;
    apiGet<CycleDates>(`/api/releases/defaults?month=${month}`)
      .then((d) => setDates({
        signup_deadline: formatDateValue(d.signup_deadline),
        qa_deadline: formatDateValue(d.qa_deadline),
        release_date: d.release_date,
      }))
      .catch((e) => setErr(errorMessage(e)));
  }, [month]);

  async function handleCreate() {
    if (!name.trim()) return setErr("请填写版本名");
    setErr("");
    setCreating(true);
    try {
      const r = await apiPost<{ release_id: string }>("/api/releases/create", { name: name.trim(), ...dates });
      setName("");
      onCreated(r.release_id);
      toast.success(`版本「${name.trim()}」已创建`);
    } catch (e) {
      setErr(errorMessage(e, "创建失败"));
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="panel init-panel">
      <div className="panel-head"><h2>新建版本</h2></div>
      <div className="panel-body">
        <div className="form form-compact">
          <label>版本名 <span className="required" />
            <input className="input" value={name} onChange={(e) => setName(e.target.value)}
              placeholder="例如 2026.12" data-testid="new-release-name" />
          </label>
          <label>月份
            <input className="input" type="month" value={month} onChange={(e) => setMonth(e.target.value)}
              data-testid="new-release-month" />
          </label>
          <label>报名截止
            <DateInput value={dates.signup_deadline} onChange={(v) => setDates((d) => ({ ...d, signup_deadline: v }))}
              testId="new-signup-deadline" ariaLabel="报名截止" />
          </label>
          <label>QA 截止
            <DateInput value={dates.qa_deadline} onChange={(v) => setDates((d) => ({ ...d, qa_deadline: v }))}
              testId="new-qa-deadline" ariaLabel="QA 截止" />
          </label>
          <label>发布日
            <DateInput value={dates.release_date} onChange={(v) => setDates((d) => ({ ...d, release_date: v }))}
              testId="new-release-date" ariaLabel="发布日" />
          </label>
        </div>
        <div className="row mt-13">
          <button className="btn primary" onClick={() => void handleCreate()} disabled={creating} data-testid="create-release-btn">
            {creating ? "创建中…" : "新建版本"}
          </button>
          {err && <span className="action-err" role="alert" data-testid="create-err">{err}</span>}
        </div>
        <p className="hint init-form-hint">
          默认日期按所选月份自动填充并可修改；创建时继承上版本环境，Owner 报名后生成条目。
        </p>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Current cycle settings
// ---------------------------------------------------------------------------

function CycleSettingsPanel({ release, onMutated }: { release: ReleaseDetail; onMutated: () => void }) {
  const [name, setName] = useState(release.name);
  const [dates, setDates] = useState<CycleDates>({
    signup_deadline: formatDateValue(release.signup_deadline),
    qa_deadline: formatDateValue(release.qa_deadline),
    release_date: release.release_date,
  });
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  const locked = release.released_locked;

  useEffect(() => {
    setName(release.name);
    setDates({
      signup_deadline: formatDateValue(release.signup_deadline),
      qa_deadline: formatDateValue(release.qa_deadline),
      release_date: release.release_date,
    });
    setErr("");
  }, [release.id, release.name, release.signup_deadline, release.qa_deadline, release.release_date]);

  async function handleSave() {
    setSaving(true);
    setErr("");
    try {
      await apiPost("/api/releases/update", { release_id: release.id, name: name.trim(), ...dates });
      toast.success("版本设置已更新");
      onMutated();
    } catch (e) {
      setErr(errorMessage(e, "保存失败"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="panel init-panel">
      <div className="panel-head">
        <h2>当前版本设置</h2>
        <span className={`pill ${phasePillTone(release.phase)}`}>{releasePhaseLabel(release.phase)}</span>
      </div>
      <div className="panel-body">
        <div className="form form-compact">
          <label>版本名
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} disabled={locked}
              data-testid="edit-release-name" />
          </label>
          <label>报名截止
            <DateInput value={dates.signup_deadline} onChange={(v) => setDates((d) => ({ ...d, signup_deadline: v }))}
              testId="edit-signup-deadline" ariaLabel="当前版本报名截止" />
          </label>
          <label>QA 截止
            <DateInput value={dates.qa_deadline} onChange={(v) => setDates((d) => ({ ...d, qa_deadline: v }))}
              testId="edit-qa-deadline" ariaLabel="当前版本 QA 截止" />
          </label>
          <label>发布日
            <DateInput value={dates.release_date} onChange={(v) => setDates((d) => ({ ...d, release_date: v }))}
              testId="edit-release-date" ariaLabel="当前版本发布日" />
          </label>
        </div>
        <div className="row mt-13">
          <button className="btn" onClick={() => void handleSave()} disabled={saving || locked} data-testid="save-deadlines-btn">
            {saving ? "保存中…" : "保存版本设置"}
          </button>
          <button className="btn primary" data-testid="export-csv-btn"
            onClick={() => window.open(`/api/artifacts/test-scope.csv?release_id=${encodeURIComponent(release.id)}`, "_blank")}>
            导出测试范围 CSV
          </button>
          {err && <span className="action-err" role="alert">{err}</span>}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Environment
// ---------------------------------------------------------------------------

function EnvironmentPanel({ release, onMutated }: { release: ReleaseDetail; onMutated: () => void }) {
  const editable = release.phase === "signup";
  const [rows, setRows] = useState<EnvironmentRow[]>(release.environment);
  const [saving, setSaving] = useState(false);

  useEffect(() => setRows(release.environment), [release.id, release.environment]);

  function patchRow(index: number, key: keyof EnvironmentRow, value: string) {
    setRows((current) => current.map((row, i) => (i === index ? { ...row, [key]: value } : row)));
  }

  async function handleSave() {
    setSaving(true);
    try {
      await apiPost("/api/releases/environment", { release_id: release.id, rows });
      toast.success("当月环境已保存");
      onMutated();
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="panel init-panel">
      <div className="panel-head">
        <h2>当月环境</h2>
        <span className="count">{rows.length}</span>
      </div>
      <div className="panel-body">
        {!editable && <Notice tone="info">报名截止后环境已冻结（只读）。</Notice>}
        <div className="table-wrap init-env-table" data-testid="environment-table">
          <table>
            <thead><tr><th>组件</th><th>版本</th><th>说明</th>{editable && <th />}</tr></thead>
            <tbody>
              {rows.length === 0 && (
                <tr><td colSpan={editable ? 4 : 3}><EmptyState compact title="尚未填写" /></td></tr>
              )}
              {rows.map((row, i) => (
                <tr key={i}>
                  <td><input className="input sm" value={row.component} disabled={!editable}
                    onChange={(e) => patchRow(i, "component", e.target.value)} aria-label="组件" /></td>
                  <td><input className="input sm" value={row.version} disabled={!editable}
                    onChange={(e) => patchRow(i, "version", e.target.value)} aria-label="版本" /></td>
                  <td><input className="input sm" value={row.note} disabled={!editable}
                    onChange={(e) => patchRow(i, "note", e.target.value)} aria-label="说明" /></td>
                  {editable && (
                    <td className="ta-r">
                      <button className="btn ghost sm" onClick={() => setRows((r) => r.filter((_, j) => j !== i))}>删除</button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {editable && (
          <div className="row mt-11">
            <button className="btn sm" onClick={() => setRows((r) => [...r, { component: "", version: "", note: "" }])}>
              + 添加组件
            </button>
            <button className="btn primary sm" onClick={() => void handleSave()} disabled={saving} data-testid="save-environment-btn">
              保存当月环境
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Base images
// ---------------------------------------------------------------------------

const EMPTY_IMAGE = { reference: "", note: "" };

function baseImageReference(image: BaseImage): string {
  const address = image.image || image.name;
  return image.digest && !address.includes("@") ? `${address}@${image.digest}` : address;
}

function BaseImagesPanel({ release, onMutated }: { release: ReleaseDetail; onMutated: () => void }) {
  const editable = !release.released_locked;
  const [draft, setDraft] = useState<{ id?: number; reference: string; note: string }>(EMPTY_IMAGE);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function save() {
    setSaving(true);
    setError("");
    try {
      await apiPost("/api/releases/base-image", {
        release_id: release.id, image: { ...draft, reference: stripDockerPullPrefix(draft.reference).trim() },
      });
      setDraft(EMPTY_IMAGE);
      toast.success("基础镜像已保存");
      onMutated();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  async function remove(image: BaseImage) {
    if (!(await confirmDialog({ title: "删除基础镜像", body: `删除「${image.name}」？`, danger: true, confirmText: "删除" }))) return;
    try {
      await apiPost("/api/releases/base-image/delete", { release_id: release.id, image_id: image.id });
      if (draft.id === image.id) { setDraft(EMPTY_IMAGE); setError(""); }
      onMutated();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }

  return (
    <div className="panel init-panel">
      <div className="panel-head">
        <h2>基础镜像</h2>
        <span className="count">{release.base_images.length}</span>
      </div>
      <div className="panel-body">
        <p className="hint init-panel-hint">填写完整镜像引用与说明，保存时自动解析名称与 digest。</p>
        <div className="table-wrap base-images-table" data-testid="base-images-table">
          <table>
            <thead><tr><th>完整镜像引用</th><th>说明</th>{editable && <th />}</tr></thead>
            <tbody>
              {release.base_images.map((image) => (
                <tr key={image.id}>
                  <td className="mono small cell-wrap">{baseImageReference(image)}</td>
                  <td>{image.note || "—"}</td>
                  {editable && (
                    <td className="nowrap ta-r">
                      <div className="cell-actions">
                        <button className="btn ghost sm" disabled={saving} onClick={() => {
                          setDraft({ id: image.id, reference: baseImageReference(image), note: image.note }); setError("");
                        }}>编辑</button>
                        <button className="btn ghost sm" disabled={saving} onClick={() => void remove(image)}>删除</button>
                      </div>
                    </td>
                  )}
                </tr>
              ))}
              {editable && (
                <tr>
                  <td><input className="input sm mono" placeholder="harbor.sh.mxcr.io/hpc-release/amgx-maca@sha256:…" value={draft.reference}
                    disabled={saving} onChange={(e) => setDraft((d) => ({ ...d, reference: stripDockerPullPrefix(e.target.value) }))} aria-label="完整镜像引用" /></td>
                  <td><input className="input sm" placeholder="说明" value={draft.note} disabled={saving}
                    onChange={(e) => setDraft((d) => ({ ...d, note: e.target.value }))} aria-label="说明" /></td>
                  <td className="nowrap ta-r">
                    <div className="cell-actions">
                      <button className="btn primary sm" disabled={saving || !draft.reference.trim()}
                        onClick={() => void save()} data-testid="save-base-image-btn">
                        {draft.id ? "保存" : "添加"}
                      </button>
                      {(draft.id || draft.reference || draft.note) && <button className="btn ghost sm" disabled={saving}
                        onClick={() => { setDraft(EMPTY_IMAGE); setError(""); }}>取消</button>}
                    </div>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        {error && <Notice tone="error" className="mt-10 mb-0">{error}</Notice>}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Publish / unlock
// ---------------------------------------------------------------------------

function PublishPanel({ release, releases, onMutated }: {
  release: ReleaseDetail;
  releases: ReleaseSummary[];
  onMutated: () => void;
}) {
  const active = release.entries.filter((e) => e.status === "active");
  const releasable = active.filter((e) => ["qa_passed", "has_issues"].includes(e.qa_status));
  const pendingScope = release.scope_requests.filter((r) => r.status === "pending").length;

  async function handlePublish() {
    if (!(await confirmDialog({
      title: `发布「${release.name}」`,
      body: `将发布 ${releasable.length} 个 App（QA 通过 / 存在问题），${active.length - releasable.length} 个记为本期发布失败并保持原正式版。`
        + (pendingScope ? `\n还有 ${pendingScope} 条范围扩大申请未处理，发布后将自动关闭。` : "")
        + "\n发布后写入正式版、生成 final 文档并锁定。",
      danger: true,
      confirmText: "发布",
    }))) return;
    try {
      const r = await apiPost<{ released: string[]; failed: string[] }>("/api/releases/publish", { release_id: release.id });
      toast.success(`已发布：${r.released.length} 个，发布失败 ${r.failed.length} 个`);
      onMutated();
    } catch (e) {
      toast.error(`发布失败：${errorMessage(e)}`);
    }
  }

  async function handleUnlock() {
    const reason = await promptDialog({
      title: `解锁「${release.name}」`,
      body: "解锁后本期的发布结果和正式版记录会撤销，final 文档被清除，更正后需重新发布。请填写原因（记入审计）。",
      confirmText: "解锁",
    });
    if (reason === null) return;
    try {
      await apiPost("/api/releases/unlock", { release_id: release.id, reason });
      toast.success("已解锁");
      onMutated();
    } catch (e) {
      toast.error(`解锁失败：${errorMessage(e)}`);
    }
  }

  return (
    <div className="panel init-panel">
      <div className="panel-head">
        <h2>发布</h2>
        <span className="count">{releases.length} 个周期</span>
      </div>
      <div className="panel-body">
        <p className="hint init-panel-hint">
          QA 截止后核对并发布：通过/存在问题的 App 写入正式版，未测试/不可发布记为本期失败并保留原正式版。
        </p>
        <div className="init-publish-bar">
          <div className="pill-group">
            <span className="pill neutral">本期报名 {active.length} 个</span>
            <span className="pill ok">可发布 {releasable.length} 个</span>
            {pendingScope > 0 && <span className="pill warn">待审范围 {pendingScope} 条</span>}
          </div>
          {!release.released_locked ? (
            <button className="btn danger" onClick={() => void handlePublish()} disabled={release.phase !== "qa_closed"}
              title={release.phase !== "qa_closed" ? "QA 截止后才能发布" : undefined} data-testid="final-lock-btn">
              发布并锁定
            </button>
          ) : (
            <button className="btn warn" onClick={() => void handleUnlock()} data-testid="final-unlock-btn">
              解锁以更正
            </button>
          )}
        </div>
        <ReleasesTable releases={releases} />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// app_info sync status
// ---------------------------------------------------------------------------

interface SyncStatusResponse {
  apps: Array<{
    app_id: string;
    name: string;
    cicd_status: string;
    git_url: string;
    git_branch: string;
    head_commit: string;
    checked_at: string;
    error: string;
  }>;
  job: { running: boolean; release_name?: string; started_at: string; started_by: string; finished_at: string;
    summary: { checked?: number; updated?: number; failed?: number; error?: string } | null };
}

function SyncStatusPane({ release }: { release: ReleaseDetail | null }) {
  const { user } = useAuth();
  const [onlyErrors, setOnlyErrors] = useState(true);
  const [starting, setStarting] = useState(false);
  const { data, refetch, isFetching, error } = useQuery({
    queryKey: queryKeys.appWorkbench.syncStatus(user),
    queryFn: () => apiGet<SyncStatusResponse>("/api/apps/app-info/sync-status"),
    refetchInterval: (query) => (query.state.data?.job.running ? 3000 : false),
  });

  async function syncAll() {
    if (!release || !signupOpen(release)) return;
    setStarting(true);
    try {
      await apiPost("/api/apps/app-info/sync-all", { release_id: release.id });
      void refetch();
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setStarting(false);
    }
  }

  async function syncOne(appId: string) {
    try {
      const r = await apiPost<{ status: string; error?: string }>("/api/apps/app-info/sync", { app_id: appId, force: true });
      if (r.status === "error") toast.error(`同步失败：${r.error ?? ""}`);
      else toast.success(r.status === "updated" ? "已更新" : "没有变化");
      void refetch();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }

  const rows = (data?.apps ?? []).filter((row) => !onlyErrors || row.error);
  const errorCount = (data?.apps ?? []).filter((row) => row.error).length;
  const job = data?.job;
  return (
    <div className="panel init-panel" data-testid="sync-status-pane">
      <div className="panel-head">
        <h2>app_info 同步状态</h2>
        {errorCount > 0 && <span className="pill bad">失败 {errorCount}</span>}
      </div>
      <div className="panel-body">
        <p className="hint init-panel-hint">
          已取消 app_info 每日自动同步；仅可在报名截止前对运行中 App 全量同步，截止后停止保存新结果，单 App 仍可手动同步。
        </p>
        {!signupOpen(release) && (
          <Notice tone="warn">
            {release ? `${release.name} 已过报名截止时间或已发布，不允许全量同步 app_info。` : "请先选择发布周期。"}
          </Notice>
        )}
        {error && <Notice tone="error">{errorMessage(error)}</Notice>}
        <div className="init-sync-bar">
          <label className="check"><input type="checkbox" checked={onlyErrors} onChange={(e) => setOnlyErrors(e.target.checked)} />
            只看失败（{errorCount}）</label>
          <span className="spacer" />
          {job?.running && (
            <span className="init-sync-summary">
              同步中（{job.release_name} · {job.started_by} · {formatServerTime(job.started_at)} 开始）…
            </span>
          )}
          {!job?.running && job?.summary && (
            <span className="init-sync-summary">
              上次手动同步{job.release_name ? `（${job.release_name}）` : ""}：检查 {job.summary.checked ?? 0}，更新 {job.summary.updated ?? 0}，失败 {job.summary.failed ?? 0}
              {job.summary.error ? `，错误：${job.summary.error}` : ""}
            </span>
          )}
          <button className="btn sm" onClick={() => void refetch()} disabled={isFetching}>刷新</button>
          <button className="btn primary sm" onClick={() => void syncAll()} disabled={starting || job?.running || !signupOpen(release)} title="仅可在所选周期报名截止前全量同步 app_info">立即同步全部</button>
        </div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>App</th><th>CICD</th><th>Gerrit</th><th>分支头</th><th>最近检查</th><th>错误</th><th /></tr></thead>
            <tbody>
              {rows.length === 0 && (
                <tr><td colSpan={7}><EmptyState compact title={onlyErrors ? "没有同步失败的 App" : "无数据"} /></td></tr>
              )}
              {rows.map((row) => (
                <tr key={row.app_id}>
                  <td><span className="fw-600">{row.name}</span><div className="small muted">{row.app_id}</div></td>
                  <td><span className={`pill ${row.cicd_status === "running" ? "ok" : "neutral"}`}>{cicdStatusLabel(row.cicd_status)}</span></td>
                  <td className="small cell-wrap">{row.git_url}@{row.git_branch}</td>
                  <td className="mono small num">{row.head_commit.slice(0, 12)}</td>
                  <td className="num">{formatServerTime(row.checked_at) || "—"}</td>
                  <td className="small danger-text cell-wrap">{row.error}</td>
                  <td className="ta-r"><button className="btn ghost sm" onClick={() => void syncOne(row.app_id)}>同步</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

type SubPane = "cycle" | "sync";

export function ReleaseCyclePage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const [subPane, setSubPane] = useState<SubPane>("cycle");
  const selectedReleaseId = useUiStore((s) => s.selectedReleaseId) || undefined;
  const setSelectedReleaseId = useUiStore((s) => s.setSelectedReleaseId);

  const { data, isFetching, dataUpdatedAt, refetch, error } = useQuery({
    queryKey: queryKeys.state.summary(user, selectedReleaseId),
    queryFn: () => fetchState(selectedReleaseId),
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  useEffect(() => {
    if (data?.release?.id && !selectedReleaseId) {
      queryClient.setQueryData(queryKeys.state.summary(user, data.release.id), data);
      setSelectedReleaseId(data.release.id);
    }
  }, [data, selectedReleaseId, setSelectedReleaseId, queryClient, user]);

  const releases = data?.releases ?? [];
  const release = data?.release ?? null;

  function handleMutated(newReleaseId?: string) {
    if (newReleaseId && newReleaseId !== selectedReleaseId) {
      setSelectedReleaseId(newReleaseId);
      void queryClient.invalidateQueries({ queryKey: queryKeys.state.summary(user, newReleaseId) });
    } else {
      void refetch();
    }
  }

  if (error) {
    return (
      <section className="view active" data-testid="release-cycle-page">
        <PageHeader
          title="周期管理"
          actions={<RefreshBar dataUpdatedAt={dataUpdatedAt} isFetching={isFetching} onRefresh={() => void refetch()} />}
        />
        <Notice tone="error">加载失败：{errorMessage(error)}</Notice>
      </section>
    );
  }

  return (
    <section className="view active" data-testid="release-cycle-page">
      <PageHeader
        title="周期管理"
        meta={releases.length > 0 ? (
          <ReleaseSelector
            releases={releases}
            value={selectedReleaseId ?? release?.id ?? ""}
            onChange={(id) => setSelectedReleaseId(id)}
            ariaLabel="选择版本"
          />
        ) : undefined}
        actions={<RefreshBar dataUpdatedAt={dataUpdatedAt} isFetching={isFetching} onRefresh={() => void refetch()} />}
      />

      <div className="subtabs">
        <button className={`subtab${subPane === "cycle" ? " active" : ""}`} onClick={() => setSubPane("cycle")} data-testid="subtab-cycle">
          发布周期
        </button>
        <button className={`subtab${subPane === "sync" ? " active" : ""}`} onClick={() => setSubPane("sync")} data-testid="subtab-sync">
          app_info 同步状态
        </button>
      </div>

      {subPane === "cycle" && (
        isFetching && !data ? (
          <EmptyState compact title="加载中…" />
        ) : (
          <div className="init-stack" data-testid="release-cycle-pane">
            <div className="init-cycle-grid">
              <NewCyclePanel onCreated={(id) => handleMutated(id)} />
              {release && <CycleSettingsPanel release={release} onMutated={() => handleMutated()} />}
            </div>
            {release && (
              <>
                <EnvironmentPanel release={release} onMutated={() => handleMutated()} />
                <BaseImagesPanel key={release.id} release={release} onMutated={() => handleMutated()} />
                <PublishPanel release={release} releases={releases} onMutated={() => handleMutated()} />
              </>
            )}
          </div>
        )
      )}
      {subPane === "sync" && <SyncStatusPane release={release} />}
    </section>
  );
}
