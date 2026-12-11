import { useCallback, useEffect, useState, type FormEvent } from "react";
import { RefreshCw } from "lucide-react";
import { apiGet, apiPost } from "../../api/http";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import { toast } from "../../lib/toast";

export interface LlmSettingsData {
  configured: boolean;
  base_url: string;
  model: string;
  has_api_key: boolean;
  api_key_mask: string;
  via_proxy: boolean;
  updated_at: string;
  updated_by: string;
}

export interface LlmTestResult {
  ok: boolean;
  message: string;
  latency_ms: number | null;
  model: string;
  via_proxy: boolean;
}

const API_BASE = "/api/platform/llm";

function normalizeBaseUrl(url: string): string {
  return url.trim().replace(/\/+$/, "");
}

export function LlmSettings() {
  const [saved, setSaved] = useState<LlmSettingsData>();
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [clearApiKey, setClearApiKey] = useState(false);
  const [busy, setBusy] = useState<"" | "load" | "save" | "test">("");
  const [error, setError] = useState("");
  const [testResult, setTestResult] = useState<LlmTestResult>();

  const applyLoaded = useCallback((data: LlmSettingsData) => {
    setSaved(data);
    setBaseUrl(data.base_url);
    setModel(data.model);
    setApiKey("");
    setClearApiKey(false);
    setTestResult(undefined);
  }, []);

  const load = useCallback(async () => {
    setBusy("load");
    setError("");
    try {
      const data = await apiGet<LlmSettingsData>(API_BASE);
      applyLoaded(data);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy("");
    }
  }, [applyLoaded]);

  useEffect(() => {
    let active = true;
    setBusy("load");
    setError("");
    apiGet<LlmSettingsData>(API_BASE)
      .then((data) => {
        if (active) applyLoaded(data);
      })
      .catch((cause) => {
        if (active) setError(errorMessage(cause));
      })
      .finally(() => {
        if (active) setBusy("");
      });
    return () => {
      active = false;
    };
  }, [applyLoaded]);

  const trimmedUrl = baseUrl.trim();
  const trimmedModel = model.trim();
  const sameBaseUrl =
    !!saved?.base_url && normalizeBaseUrl(trimmedUrl) === normalizeBaseUrl(saved.base_url);
  const canReuseStoredKey = !!saved?.has_api_key && sameBaseUrl;
  const canSubmit = !busy && !!trimmedUrl && !!trimmedModel;

  function buildPayload() {
    return {
      base_url: trimmedUrl,
      model: trimmedModel,
      api_key: apiKey.trim() ? apiKey.trim() : null,
      clear_api_key: clearApiKey,
    };
  }

  async function handleSave(event: FormEvent) {
    event.preventDefault();
    if (!canSubmit) return;
    setBusy("save");
    setError("");
    try {
      const updated = await apiPost<LlmSettingsData>(`${API_BASE}/save`, buildPayload());
      applyLoaded(updated);
      toast.success("通用大模型配置已保存");
    } catch (cause) {
      const message = errorMessage(cause);
      setError(message);
      toast.error(message);
    } finally {
      setBusy("");
    }
  }

  async function handleTest() {
    if (!canSubmit) return;
    setBusy("test");
    setError("");
    setTestResult(undefined);
    try {
      const result = await apiPost<LlmTestResult>(`${API_BASE}/test`, buildPayload());
      setTestResult(result);
    } catch (cause) {
      setTestResult({
        ok: false,
        message: errorMessage(cause),
        latency_ms: null,
        model: trimmedModel,
        via_proxy: false,
      });
    } finally {
      setBusy("");
    }
  }

  const badge = saved?.configured
    ? { className: "platform-badge success", label: "已配置" }
    : { className: "platform-badge neutral", label: "未配置" };

  const subtitle = !saved
    ? "正在加载配置…"
    : saved.configured
      ? `已生效 · ${saved.via_proxy ? "经共享代理访问" : "直连"}`
      : "尚未配置，请填写 OpenAI 兼容接口地址与模型名";

  return (
    <>
      <PageHeader
        headingLevel={2}
        title="通用大模型"
        subtitle="QA 分析与周报共用，保存后立即生效"
        className="platform-section-heading"
      />
      {error && <Notice tone="error">{error}</Notice>}
      <form
        className="platform-card"
        data-testid="llm-settings-pane"
        aria-label="通用大模型配置"
        onSubmit={(event) => void handleSave(event)}
      >
        <header className="platform-card-header">
          <div>
            <h3>OpenAI 兼容接口</h3>
            <p>{subtitle}</p>
          </div>
          <div className="platform-footer-actions">
            {saved && <span className={badge.className}>{badge.label}</span>}
            <button
              type="button"
              className="btn sm"
              disabled={!!busy}
              onClick={() => void load()}
            >
              <RefreshCw size={14} />
              刷新
            </button>
          </div>
        </header>

        <div className="platform-card-body">
          <fieldset className="platform-form-fields" disabled={!!busy}>
            <div className="repro-form-field repro-form-wide">
              <label htmlFor="llm-base-url">BASE_URL</label>
              <input
                id="llm-base-url"
                className="input"
                type="url"
                required
                value={baseUrl}
                onChange={(event) => {
                  setBaseUrl(event.target.value);
                  setClearApiKey(false);
                  setTestResult(undefined);
                }}
                placeholder="http://10.x.x.x:8000/v1"
                aria-describedby="llm-base-url-help"
              />
              <small id="llm-base-url-help" className="platform-help">
                通常以 /v1 结尾；内网域名直连，其余地址按 [proxy] 配置走代理。
              </small>
            </div>

            <div className="repro-form-field">
              <label htmlFor="llm-model">MODEL</label>
              <input
                id="llm-model"
                className="input"
                required
                value={model}
                onChange={(event) => {
                  setModel(event.target.value);
                  setTestResult(undefined);
                }}
                placeholder="例如 deepseek-chat 或 qwen-max"
                aria-describedby="llm-model-help"
              />
              <small id="llm-model-help" className="platform-help">
                用于 Chat Completions 请求的模型名。
              </small>
            </div>

            <div className="repro-form-field">
              <label htmlFor="llm-api-key">API_KEY（可选）</label>
              <input
                id="llm-api-key"
                className="input"
                type="password"
                autoComplete="new-password"
                disabled={clearApiKey}
                value={apiKey}
                onChange={(event) => {
                  setApiKey(event.target.value);
                  setTestResult(undefined);
                }}
                placeholder={
                  clearApiKey
                    ? "保存时将清空已保存的 API_KEY"
                    : canReuseStoredKey
                      ? saved?.api_key_mask || "已设置（留空保留原值）"
                      : saved?.has_api_key
                        ? "已更换地址，如需鉴权请重新填写"
                        : "可选，无需鉴权可留空"
                }
                aria-describedby="llm-api-key-help"
              />
              <small id="llm-api-key-help" className="platform-help">
                {canReuseStoredKey
                  ? "留空保留原值，输入新值则替换。"
                  : saved?.has_api_key
                    ? "接口地址已变化，不自动复用原 API_KEY。"
                    : "仅服务端需要 Bearer Token 时填写。"}
              </small>
              {canReuseStoredKey && (
                <label className="platform-checkbox">
                  <input
                    type="checkbox"
                    checked={clearApiKey}
                    onChange={(event) => {
                      setClearApiKey(event.target.checked);
                      if (event.target.checked) setApiKey("");
                      setTestResult(undefined);
                    }}
                  />
                  清空已保存的 API_KEY
                </label>
              )}
            </div>

            {testResult && (
              <Notice
                tone={testResult.ok ? "ok" : "error"}
                className="repro-form-wide m-0"
              >
                {testResult.ok ? testResult.message : `连接测试失败：${testResult.message}`}
              </Notice>
            )}
          </fieldset>
        </div>

        <footer className="platform-card-footer">
          <span className="platform-help num">
            {saved?.updated_at
              ? `最近保存：${saved.updated_by} · ${formatServerTime(saved.updated_at)}`
              : "保存后立即生效"}
          </span>
          <div className="platform-footer-actions">
            <button
              type="button"
              className="btn"
              disabled={!canSubmit}
              onClick={() => void handleTest()}
            >
              {busy === "test" ? "测试中…" : "测试连接"}
            </button>
            <button type="submit" className="btn primary" disabled={!canSubmit}>
              {busy === "save" ? "正在保存…" : "保存"}
            </button>
          </div>
        </footer>
      </form>
    </>
  );
}
