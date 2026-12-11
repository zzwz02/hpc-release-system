import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Pencil, Plus, RefreshCw, Save, Trash2, X } from "lucide-react";
import { apiFetch, apiGet, apiPost } from "../../api/http";
import { queryKeys, type AuthScope } from "../../api/queryKeys";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { confirmDialog, promptDialog } from "../../lib/confirm";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";

interface Version {
  maca_version: string;
  release_id: string;
  release_name: string;
  enabled: boolean;
  note: string;
  revision: number;
  updated_at: string;
  updated_by: string;
  released_locked: boolean;
}

interface Response {
  versions: Version[];
  releases: { id: string; name: string; released_locked: boolean }[];
}

const endpoint = "/api/cicd/release-gate/versions";

export function ReleaseGatePane({ canManage, auth }: { canManage: boolean; auth?: AuthScope | null }) {
  const query = useQuery({
    queryKey: queryKeys.releaseGate.root(auth),
    queryFn: () => apiGet<Response>(endpoint),
  });
  const [editing, setEditing] = useState<Version | null>(null);
  const [version, setVersion] = useState("");
  const [release, setRelease] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  function reset() {
    setEditing(null);
    setVersion("");
    setRelease("");
    setNote("");
  }

  async function save(row?: Version) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await apiPost(endpoint, {
        maca_version: row?.maca_version ?? version,
        release_id: row?.release_id ?? release,
        enabled: row ? !row.enabled : editing ? Boolean(editing.enabled) : true,
        note: row?.note ?? note,
        expected_revision: row?.revision ?? editing?.revision ?? -1,
      });
      if (!row) reset();
      await query.refetch();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function toggle(row: Version) {
    if (
      await confirmDialog({
        body: `${row.enabled ? "停用" : "启用"} ${row.maca_version} 的 Release 构建准入？`,
        danger: Boolean(row.enabled),
        confirmText: row.enabled ? "停用" : "启用",
      })
    ) {
      await save(row);
    }
  }

  async function remove(row: Version) {
    if (busy || !canManage) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const confirmation = await promptDialog({
        title: "删除 Release 构建准入",
        body: `请输入完整版本号 ${row.maca_version} 确认删除。删除后该版本不再允许新的 Release 构建，也会从准入列表移除；发布报名、已有构建记录和操作审计保留。`,
        placeholder: `请输入 ${row.maca_version}`,
        matchText: row.maca_version,
        danger: true,
        confirmText: "确认删除",
      });
      if (confirmation === null) return;
      if (confirmation !== row.maca_version) {
        setError("确认版本不一致，请重新输入完整 MACA_VERSION");
        return;
      }
      await apiFetch(`${endpoint}/${encodeURIComponent(row.maca_version)}`, {
        method: "DELETE",
        body: JSON.stringify({ confirm_version: confirmation, expected_revision: row.revision }),
      });
      if (editing?.maca_version === row.maca_version) reset();
      setMessage(`已删除 ${row.maca_version} 的构建准入`);
      await query.refetch();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const versions = query.data?.versions ?? [];

  return (
    <div className="cicd-pane active release-gate-pane">
      <div className="panel-head">
        <h2>Release 构建准入</h2>
        <div className="cicd-summary-pills">
          <span className="pill neutral num">共 {versions.length} 个版本</span>
          <button
            className="btn sm"
            title="刷新准入版本"
            aria-label="刷新准入版本"
            disabled={query.isFetching || busy}
            onClick={() => void query.refetch()}
          >
            <RefreshCw size={15} />
          </button>
        </div>
      </div>

      {canManage && (
        <form
          className="release-gate-form"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <label>
            MACA_VERSION
            <input
              className="input"
              required
              pattern="[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+"
              maxLength={100}
              placeholder="请输入基础镜像版本"
              value={version}
              disabled={busy || !!editing}
              onChange={(e) => setVersion(e.target.value)}
            />
          </label>
          <label>
            发布版本
            <select
              className="input"
              aria-label="发布版本"
              required
              value={release}
              disabled={busy || !!editing}
              onChange={(e) => setRelease(e.target.value)}
            >
              <option value="">选择发布版本</option>
              {query.data?.releases
                .filter((r) => !r.released_locked || r.id === editing?.release_id)
                .map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
            </select>
          </label>
          <label>
            备注
            <input
              className="input"
              maxLength={1000}
              value={note}
              disabled={busy}
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
          <div className="release-gate-actions">
            <button className="btn primary" disabled={busy || !query.data} type="submit">
              {editing ? <Save size={16} /> : <Plus size={16} />}
              {editing ? "保存" : "新增"}
            </button>
            {editing && (
              <button
                className="btn"
                type="button"
                title="取消编辑"
                aria-label="取消编辑"
                disabled={busy}
                onClick={reset}
              >
                <X size={16} />
              </button>
            )}
          </div>
        </form>
      )}

      <div className="release-gate-content">
        {(error || query.error) && (
          <Notice tone="error">{error || errorMessage(query.error)}</Notice>
        )}
        {message && <Notice tone="ok">{message}</Notice>}

        {query.isLoading ? (
          <div className="muted p-14">加载中...</div>
        ) : (
          <div className="cicd-table-wrap table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>MACA_VERSION</th>
                  <th>发布版本</th>
                  <th>准入状态</th>
                  <th>备注</th>
                  <th>更新人 / 时间</th>
                  {canManage && <th>操作</th>}
                </tr>
              </thead>
              <tbody>
                {versions.map((row) => (
                  <tr key={row.maca_version}>
                    <td className="num">
                      <strong>{row.maca_version}</strong>
                    </td>
                    <td className="num">{row.release_name}</td>
                    <td>
                      <label className="release-gate-toggle">
                        <input
                          type="checkbox"
                          aria-label={`${row.maca_version} 启用准入`}
                          checked={Boolean(row.enabled)}
                          disabled={!canManage || busy || (!row.enabled && !!row.released_locked)}
                          onChange={() => void toggle(row)}
                        />
                        <span
                          className={`pill ${
                            row.released_locked ? "neutral" : row.enabled ? "ok" : "warn"
                          }`}
                        >
                          {row.released_locked ? "版本已封存" : row.enabled ? "已启用" : "已停用"}
                        </span>
                      </label>
                    </td>
                    <td className="release-gate-note-cell">{row.note || "-"}</td>
                    <td>
                      {row.updated_by}
                      <br />
                      <span className="muted small num">{formatServerTime(row.updated_at)}</span>
                    </td>
                    {canManage && (
                      <td>
                        <div className="release-gate-actions">
                          <button
                            className="btn sm"
                            title={`编辑 ${row.maca_version}`}
                            aria-label={`编辑 ${row.maca_version}`}
                            disabled={busy}
                            onClick={() => {
                              setEditing(row);
                              setVersion(row.maca_version);
                              setRelease(row.release_id);
                              setNote(row.note);
                            }}
                          >
                            <Pencil size={15} />
                          </button>
                          <button
                            className="btn sm danger"
                            title={`删除 ${row.maca_version}`}
                            aria-label={`删除 ${row.maca_version}`}
                            disabled={busy}
                            onClick={() => void remove(row)}
                          >
                            <Trash2 size={15} />
                            删除
                          </button>
                        </div>
                      </td>
                    )}
                  </tr>
                ))}
                {!versions.length && (
                  <tr>
                    <td colSpan={canManage ? 6 : 5} className="empty pane-empty">
                      <EmptyState compact title="暂无准入版本" />
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
