import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { Notice } from "../../components/Notice";
import { errorMessage } from "../../lib/errorMessage";
import { useBeforeUnloadGuard } from "../../lib/useBeforeUnloadGuard";
import { ModelChoice, type ModelSelection } from "../jiraAgent/ModelChoice";
import { getReviewSettings, listAgentConnections, saveReviewSettings, type ReviewSettings } from "../jiraAgent/jiraAgentApi";
import { AgentConnections } from "./AgentConnections";

export function ReviewDefaults({ group, purpose, onDirty }: {
  group: string;
  purpose: "learning" | "evaluation";
  onDirty: (dirty: boolean) => void;
}) {
  const { user } = useAuth();
  const [notice, setNotice] = useState("");
  const [version, setVersion] = useState(0);
  const query = useQuery({
    queryKey: queryKeys.jiraAgent.reviewDefaults(user, group, purpose),
    queryFn: () => getReviewSettings(group, purpose),
    staleTime: 0,
    refetchOnMount: "always",
  });

  return (
    <>
      {notice && <Notice tone="ok">{notice}</Notice>}
      {query.isPending && <p className="muted">正在读取配置…</p>}
      {query.isError && (
        <Notice tone="error" actions={<button className="btn sm" onClick={() => void query.refetch()}>重试</button>}>
          {errorMessage(query.error)}
        </Notice>
      )}
      {query.data && (
        <ReviewForm
          key={`${group}:${purpose}:${query.data.revision}:${version}`}
          group={group}
          purpose={purpose}
          saved={query.data}
          onDirty={onDirty}
          onReload={async () => {
            const result = await query.refetch();
            if (result.error) throw result.error;
            setNotice("");
            setVersion(value => value + 1);
          }}
          onSaved={async () => {
            await query.refetch();
            setNotice("已保存，新启动的任务将使用此配置。");
          }}
        />
      )}
    </>
  );
}

function ReviewForm({ group, purpose, saved, onSaved, onReload, onDirty }: {
  group: string;
  purpose: string;
  saved: ReviewSettings;
  onSaved: () => Promise<unknown>;
  onReload: () => Promise<unknown>;
  onDirty: (dirty: boolean) => void;
}) {
  const { user } = useAuth();
  const cache = useQueryClient();
  const connections = useQuery({
    queryKey: queryKeys.jiraAgent.connections(user, group, "review"),
    queryFn: () => listAgentConnections(group, "review"),
    staleTime: 0,
    refetchOnMount: "always",
  });
  const [draft, setDraft] = useState(saved);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    onDirty(dirty);
    return () => onDirty(false);
  }, [dirty, onDirty]);

  useBeforeUnloadGuard(dirty);

  function update(value: Partial<ReviewSettings>) {
    setDraft(previous => ({ ...previous, ...value }));
  }

  async function save() {
    setBusy(true);
    setError("");
    try {
      await saveReviewSettings(group, purpose, draft);
      setDirty(false);
      await onSaved();
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  async function reload() {
    if (dirty && !window.confirm("放弃未保存的设置？")) return;
    setBusy(true);
    setError("");
    try {
      await onReload();
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  const selection: ModelSelection = {
    executor_backend: draft.backend,
    model_provider: draft.model_provider,
    model: draft.model,
    effort: draft.effort,
  };

  return (
    <>
      <form
        className="platform-card jira-defaults"
        aria-label={`${purpose === "learning" ? "知识学习" : "AI 初评"}默认设置`}
        onChange={() => setDirty(true)}
        onSubmit={event => {
          event.preventDefault();
          void save();
        }}
      >
        <header className="platform-card-header">
          <div>
            <h3>{purpose === "learning" ? "知识学习" : "AI 初评"}</h3>
            <p>已有任务保留原服务和模型。</p>
          </div>
        </header>
        <div className="platform-card-body">
          {(error || draft.error) && <Notice tone="error">{error || draft.error}</Notice>}
          {connections.isError && <Notice tone="error">连接读取失败：{errorMessage(connections.error)}</Notice>}
          <ModelChoice
            review
            group={group}
            connectionId={draft.connection_id}
            resolveDefaults
            hint=""
            value={selection}
            disabled={busy || !draft.connection_id}
            onChange={value => update({ model_provider: value.model_provider || "", model: value.model || "", effort: value.effort || "" })}
            executorControl={
              <label>
                执行服务
                <select
                  aria-label="执行服务"
                  disabled={busy || !connections.data}
                  value={draft.connection_id}
                  onChange={event => {
                    const connection = connections.data?.connections.find(row => row.connection_id === event.target.value);
                    if (connection) {
                      update({
                        connection_id: connection.connection_id,
                        backend: connection.executor_backend,
                        model_provider: "",
                        model: "",
                        effort: "",
                        error: "",
                      });
                    }
                  }}
                >
                  <option value="">请选择服务</option>
                  {connections.data?.connections.map(row => (
                    <option key={row.id} value={row.connection_id}>{row.name}</option>
                  ))}
                </select>
              </label>
            }
          />
          <details className="jira-review-advanced">
            <summary>高级设置</summary>
            <label>
              任务超时（分钟）
              <input
                aria-label="任务超时（分钟）"
                type="number"
                min={1}
                max={2400}
                required
                value={draft.timeout / 60}
                onChange={event => update({ timeout: Number(event.target.value) * 60 })}
              />
            </label>
          </details>
        </div>
        <footer className="platform-card-footer">
          <span className="platform-help">保存后立即对新任务生效。</span>
          <div className="platform-footer-actions">
            <button type="button" className="btn" disabled={busy} onClick={() => void reload()}>重新读取</button>
            <button
              type="submit"
              className="btn primary"
              disabled={busy || !draft.connection_id || !draft.model || !draft.effort}
            >
              {busy ? "正在保存…" : "保存"}
            </button>
          </div>
        </footer>
      </form>
      <AgentConnections
        purpose="review"
        group={group}
        rows={connections.data?.connections || []}
        defaultBackend={saved.backend}
        defaultConnection={saved.connection_id}
        onSaved={async () => {
          await cache.invalidateQueries({ queryKey: queryKeys.jiraAgent.connections(user, group, "review") });
          await cache.invalidateQueries({ queryKey: queryKeys.jiraAgent.modelsRoot(user, group) });
        }}
      />
    </>
  );
}
