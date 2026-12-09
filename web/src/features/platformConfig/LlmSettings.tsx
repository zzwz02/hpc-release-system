import { useCallback, useEffect, useState, type FormEvent } from "react";
import { apiGet, apiPost } from "../../api/http";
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
      setError(cause instanceof Error ? cause.message : String(cause));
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
        if (active) setError(cause instanceof Error ? cause.message : String(cause));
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
      const message = cause instanceof Error ? cause.message : String(cause);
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
        message: cause instanceof Error ? cause.message : String(cause),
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
      : "尚未配置，请在下方填写 OpenAI 兼容接口地址与模型名";

  return (
    <>
      <div className="platform-section-heading">
        <h2>通用大模型</h2>
        <p>
          QA AI 分析、周报等所有调用通用大模型的功能共用此配置。保存后立即生效，无需重启网站。
        </p>
      </div>
      {error && (
        <p role="alert" className="repro-config-error">
          {error}
        </p>
      )}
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
              className="btn"
              disabled={!!busy}
              onClick={() => void load()}
            >
              刷新
            </button>
          </div>
        </header>

        <fieldset className="platform-card-body platform-form-fields" disabled={!!busy}>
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
              OpenAI 兼容接口地址（通常以 /v1 结尾）。公司内网域名直连，其余地址按 [proxy] 配置走代理。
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
              调用 Chat Completions 时传递的模型名称。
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
                ? "留空保留当前已保存的 API_KEY；输入新值则替换。"
                : saved?.has_api_key
                  ? "接口地址已变化，不会自动复用原 API_KEY；如需鉴权请填写新 Key。"
                  : "可选，仅在服务端需要 Bearer Token 时填写。"}
            </small>
            {canReuseStoredKey && (
              <label className="platform-help" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <input
                  type="checkbox"
                  style={{ width: "auto" }}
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
            <p
              className={`repro-form-wide repro-node-check ${testResult.ok ? "ok" : "failed"}`}
              role={testResult.ok ? "status" : "alert"}
            >
              {testResult.ok ? `✓ ${testResult.message}` : `连接测试失败：${testResult.message}`}
            </p>
          )}
        </fieldset>

        <footer className="platform-card-footer">
          <span className="platform-help">
            {saved?.updated_at
              ? `最近保存：${saved.updated_by} · ${formatServerTime(saved.updated_at)}`
              : "保存后立即生效，无需重启网站。"}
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
