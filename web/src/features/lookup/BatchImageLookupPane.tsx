import { useEffect, useRef, useState } from "react";
import { useAuth } from "../../api/AuthContext";
import { apiPost } from "../../api/http";
import { FlatCommandTable, type CommandRow } from "../../components/FlatCommandTable";
import { Notice } from "../../components/Notice";
import { stripDockerPullPrefix } from "../../lib/containerImage";
import { parseCsvRows } from "../../lib/csv";
import { errorMessage } from "../../lib/errorMessage";

interface ImageSource {
  image: string;
  commit_id: string;
  hpc_version: string;
  git_url: string;
  app_id: string;
  app_version: string;
  tags: string[];
}
interface BatchResult {
  images: ImageSource[];
  errors: { image: string; error: string }[];
  duplicate_count: number;
  columns: string[];
  rows: CommandRow[];
}

export function BatchImageLookupPane() {
  const { user } = useAuth();
  const [input, setInput] = useState("");
  const [result, setResult] = useState<BatchResult | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const request = useRef({ value: 0 }).current;
  useEffect(() => {
    request.value++;
    setResult(null);
    setInput("");
    setError("");
    setBusy(false);
    return () => {
      request.value++;
    };
  }, [user?.username, user?.role, request]);

  async function search() {
    if (busy) return;
    const id = ++request.value;
    setBusy(true);
    setError("");
    setResult(null);
    const images = input.split(/\r?\n/).map((line) => stripDockerPullPrefix(line).trim()).filter(Boolean);
    try {
      const data = await apiPost<BatchResult>("/api/qa/lookup/images", { images });
      if (id === request.value) setResult(data);
    } catch (e) {
      if (id === request.value) setError(errorMessage(e));
    } finally {
      if (id === request.value) setBusy(false);
    }
  }

  async function readFile(file: File) {
    const id = ++request.value;
    setResult(null);
    setError("");
    try {
      const text = await file.text();
      let lines: string[];
      if (file.name.toLowerCase().endsWith(".csv")) {
        const rows = parseCsvRows(text);
        const headers = ["镜像@digest", "image@digest", "image_reference", "reference", "image"];
        const column = headers
          .map((header) => rows[0]?.findIndex((cell) => cell.trim().toLowerCase() === header) ?? -1)
          .find((index) => index >= 0);
        lines =
          column === undefined
            ? rows.flat().filter((cell) => /^\S+@sha256:[^\s]+$/.test(stripDockerPullPrefix(cell).trim()))
            : rows.slice(1).map((row) => row[column] ?? "");
      } else {
        lines = text.replace(/^\uFEFF/, "").split(/\r?\n/);
      }
      if (!lines.some((line) => line.trim())) throw new Error("清单中没有完整镜像@digest 引用");
      if (id === request.value) setInput(lines.map((line) => stripDockerPullPrefix(line).trim()).filter(Boolean).join("\n"));
    } catch (e) {
      if (id === request.value) setError(errorMessage(e));
    }
  }

  return (
    <div className="panel lookup-result-panel">
      <div className="panel-body lookup-digest-form">
        <label htmlFor="lookup-images" className="lookup-digest-label">
          完整镜像名（每行一个，最多 500 个）
        </label>
        <textarea
          id="lookup-images"
          className="input mono lookup-image-input"
          value={input}
          disabled={busy}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && input.trim()) {
              e.preventDefault();
              void search();
            }
          }}
          onChange={(e) => setInput(e.target.value.split(/\r?\n/).map(stripDockerPullPrefix).join("\n"))}
          placeholder="harbor.sh.mxcr.io/hpc-release/镜像名@sha256:…"
          aria-label="完整镜像名"
          data-testid="lookup-image-input"
        />
        <div className="lookup-digest-actions">
          <label className="lookup-upload-field">
            上传镜像清单{" "}
            <input
              type="file"
              accept=".txt,.csv"
              aria-label="上传镜像清单"
              disabled={busy}
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void readFile(file);
              }}
            />
          </label>
          <button
            type="button"
            className="btn primary"
            disabled={busy || !input.trim()}
            data-testid="lookup-search"
            onClick={() => void search()}
          >
            {busy ? "查询中…" : "查询"}
          </button>
        </div>
        <p className="hint m-0">
          实时解析 Harbor tags → commit → Gerrit app_info 并展开测试命令（Ctrl/Cmd + Enter 查询）；历史结果按构建与平台维度匹配，无匹配时结果列留空。
        </p>
        {busy && (
          <p className="muted m-0" role="status">
            正在批量读取镜像和历史配置…
          </p>
        )}
        {error && (
          <Notice tone="error" className="mb-0">
            {error}
          </Notice>
        )}
        {result && result.errors.length > 0 && (
          <Notice tone="error" title="以下镜像未生成命令：" className="mb-0">
            {result.errors.map((item, i) => (
              <div key={i} className="small break">
                {item.image}：{item.error}
              </div>
            ))}
          </Notice>
        )}
        {!!result?.duplicate_count && (
          <Notice tone="info" className="mb-0">
            已合并 {result.duplicate_count} 个重复镜像。
          </Notice>
        )}
      </div>
      {result && result.images.length > 0 && (
        <div data-testid="lookup-image-result">
          <FlatCommandTable
            columns={result.columns}
            rows={result.rows}
            filename="digest_test_commands.csv"
            label="测试命令"
            onRefresh={() => void search()}
          />
          <div className="panel-body lookup-source-section">
            <p className="hint m-0" data-testid="lookup-image-source">
              根据镜像历史配置实时生成
            </p>
            <div className="lookup-source-list">
              {result.images.map((source) => (
                <details key={source.image} className="lookup-source-item">
                  <summary>
                    {source.app_id || "未能唯一确定 app_id"} {source.app_version} · HPC {source.hpc_version || "未找到版本 tag"} · Commit {source.commit_id}
                  </summary>
                  <div className="lookup-source-meta">
                    <div className="mono small break">{source.image}</div>
                    <div>
                      <a
                        href={`/api/qa/lookup/app-info?${new URLSearchParams({ image: source.image, commit_id: source.commit_id })}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid="app-info-source-link"
                      >
                        {source.git_url} @ {source.commit_id}
                      </a>
                    </div>
                    {source.tags.length > 0 && (
                      <div className="lookup-tag-list">
                        {source.tags.map((tag) => (
                          <span className="pill mono" key={tag}>
                            {tag}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                </details>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
