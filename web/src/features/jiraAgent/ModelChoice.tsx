import { useEffect, type ReactNode } from "react";
import "./jiraAgent.css";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { errorMessage } from "../../lib/errorMessage";
import { isRM } from "../../lib/roles";
import { getAgentDefaultModel, listAgentExecutors, listAgentModels, listReviewModels } from "./jiraAgentApi";

export interface ModelSelection { executor_backend?: string; model_provider?: string; model?: string; effort?: string }

export function ModelChoice({ group, value, onChange, disabled = false, lockProvider = false, conversationId = "", hint, resolveDefaults = false, connectionId, executorControl, review = false }: {
  group: string; value: ModelSelection; onChange: (value: ModelSelection) => void;
  disabled?: boolean; lockProvider?: boolean; conversationId?: string; hint?: string; resolveDefaults?: boolean;
  connectionId?: string; executorControl?: ReactNode; review?: boolean;
}) {
  const { user } = useAuth();
  const rm = isRM(user);
  const executors = useQuery({
    queryKey: queryKeys.jiraAgent.executors(user, group),
    queryFn: () => listAgentExecutors(group),
    enabled: rm && Boolean(group) && !disabled && !lockProvider && !executorControl,
    staleTime: 0, refetchOnMount: "always",
  });
  const backend = value.executor_backend || (lockProvider ? "codex" : executors.data?.default_executor) || "";
  useEffect(() => {
    if (!executorControl && !lockProvider && !disabled && !value.executor_backend && executors.data?.default_executor)
      onChange({ ...value, executor_backend: executors.data.default_executor });
  }, [executorControl, lockProvider, disabled, value, executors.data, onChange]);
  const query = useQuery({
    queryKey: queryKeys.jiraAgent.models(user, group, backend, conversationId, connectionId ?? "", review),
    queryFn: () => review ? listReviewModels(group, connectionId || "") : listAgentModels(group, backend, conversationId, connectionId),
    enabled: rm && Boolean(group) && !disabled,
    staleTime: 0, refetchOnMount: "always",
  });
  const legacy = lockProvider && !value.model_provider;
  const providerId = legacy ? "" : value.model_provider || query.data?.default_provider || "";
  const provider = query.data?.providers.find((item) => item.id === providerId);
  const models = query.data?.models.filter((model) => model.provider === providerId) ?? [];
  const selected = models.find((model) => model.model === (value.model || provider?.default_model));
  const defaultEffort = value.model ? selected?.defaultReasoningEffort : provider?.default_effort;
  useEffect(() => {
    if (resolveDefaults && !disabled && backend && provider && selected && defaultEffort
        && (!value.model_provider || !value.model || !value.effort)) {
      onChange({ executor_backend: backend, model_provider: providerId,
        model: value.model || provider.default_model, effort: value.effort || defaultEffort });
    }
  }, [resolveDefaults, disabled, backend, provider, selected, defaultEffort, value, providerId, onChange]);
  if (!rm) return lockProvider
    ? <span className="muted">本对话模型：{value.model || "沿用原配置"}{value.effort ? ` · ${value.effort}` : ""}</span>
    : <DefaultModel group={group} />;
  return (
    <div className="jira-agent-model-choice">
      {executorControl || <label>执行后端 <select aria-label="执行后端" value={backend} disabled={disabled || lockProvider || !executors.data}
        onChange={(event) => onChange({ executor_backend: event.target.value, model_provider: "", model: "", effort: "" })}>
        {lockProvider ? <option value={backend}>{backend === "opencode" ? "OpenCode" : "Codex"}</option> : <>
          {!executors.data && <option value="">加载中…</option>}
          {executors.data?.executors.map(item => <option key={item.id} value={item.id}>{item.name}{item.id === executors.data.default_executor ? "（默认）" : ""}</option>)}
        </>}
      </select></label>}
      <label>服务商 <select aria-label="服务商" value={providerId} disabled={disabled || lockProvider || !query.data}
        onChange={(event) => onChange({ executor_backend: backend, model_provider: event.target.value, model: "", effort: "" })}>
        {!provider && <option value={providerId}>{providerId || (legacy ? "原对话服务商待确认" : "加载中…")}</option>}
        {query.data?.providers.map((item) => <option key={item.id} value={item.id}>
          {item.name}{item.id === query.data.default_provider ? " (default)" : ""}
        </option>)}
      </select></label>
      <label>模型 <select aria-label="模型" value={value.model || ""} disabled={disabled || legacy || !provider}
        onChange={(event) => onChange({ executor_backend: backend, model_provider: providerId, model: event.target.value, effort: "" })}>
        <option value="">{provider?.default_model ? `${provider.default_model} (default)` : query.isError ? "未能读取默认模型" : "加载中…"}</option>
        {value.model && !selected && <option value={value.model}>{value.model}</option>}
        {models.map((model) => <option key={model.model} value={model.model}>{model.displayName}</option>)}
      </select></label>
      <label>{resolveDefaults ? "思考深度" : "effort"} <select aria-label={resolveDefaults ? "思考深度" : "effort"} value={value.effort || ""} disabled={disabled || legacy || !selected}
        onChange={(event) => onChange({ ...value, model_provider: providerId, effort: event.target.value })}>
        <option value="">{defaultEffort ? `${defaultEffort} (default)` : query.isError ? "未能读取默认 effort" : "加载中…"}</option>
        {value.effort && !selected?.supportedReasoningEfforts.some((e) => e.reasoningEffort === value.effort) && <option value={value.effort}>{value.effort}</option>}
        {selected?.supportedReasoningEfforts.map((effort) => (
          <option key={effort.reasoningEffort} value={effort.reasoningEffort}>{effort.reasoningEffort}</option>
        ))}
      </select></label>
      <span className="muted">{hint ?? (legacy ? "旧对话的服务商将在续办时确认" : lockProvider ? "切换执行后端或服务商需新建对话" : "执行后端和服务商在本对话内固定")}</span>
      <button type="button" className="btn" disabled={query.isFetching} onClick={() => { void query.refetch(); if (!lockProvider && !executorControl) void executors.refetch(); }}>刷新模型</button>
      {executors.isError && <span className="error">执行后端列表加载失败：{errorMessage(executors.error)}</span>}
      {query.isError && <span className="error">模型列表加载失败：{errorMessage(query.error)}</span>}
      {query.data?.errors.map((error) => <span className="error" key={error.provider}>{error.provider}：{error.message}</span>)}
    </div>
  );
}

function DefaultModel({ group }: { group: string }) {
  const { user } = useAuth();
  const query = useQuery({ queryKey: queryKeys.jiraAgent.defaultModel(user, group),
    queryFn: () => getAgentDefaultModel(group), enabled: Boolean(group), staleTime: 0, refetchOnMount: "always" });
  return <span className={query.isError ? "error" : "muted"}>
    {query.data ? `默认模型：${query.data.model} · ${query.data.effort}`
      : query.isError ? `默认模型读取失败：${errorMessage(query.error)}` : "正在读取默认模型…"}
  </span>;
}
