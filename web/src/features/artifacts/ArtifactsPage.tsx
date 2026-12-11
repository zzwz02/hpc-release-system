/**
 * ArtifactsPage — 发布文档 tab.
 *
 * Five artifact kinds:
 *   release_note   — Markdown   → source/render toggle + outline
 *   manual         — Markdown   → source/render toggle + outline
 *   ai4sci         — Markdown   → source/render toggle + outline
 *   data           — plain text → source only
 *   manager_review — CSV        → source/table toggle
 *
 * R2: staleTime:Infinity, no polling. Explicit refetch only.
 */

import { useState, useCallback, useEffect, type ReactNode } from "react";
import "./artifacts.css";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Cpu, Database, FileText, FolderOpen, Table2 } from "lucide-react";
import { useAuth } from "../../api/AuthContext";
import { fetchState } from "../../api/state";
import { queryKeys } from "../../api/queryKeys";
import { useUiStore } from "../../store/uiStore";
import { EmptyState } from "../../components/EmptyState";
import { Markdown } from "../../components/Markdown";
import { MarkdownOutline } from "../../components/MarkdownOutline";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { RefreshBar } from "../../components/RefreshBar";
import { ReleaseSelector } from "../../components/ReleaseSelector";
import { errorMessage } from "../../lib/errorMessage";
import type { MarkdownOutlineItem } from "../../lib/markdown";
import { formatServerTime } from "../../lib/time";
import { canGenerateMarkdown } from "../../lib/roles";
import { can } from "../../lib/accessControl";
import { downloadCsvText, parseCsvRows } from "../../lib/csv";
import { toast } from "../../lib/toast";
import { MANAGER_REVIEW_FIELD_OPTIONS } from "../../lib/domainMetadata";
import type { ArtifactKind } from "./types";
import {
  fetchArtifact,
  fetchTestScopeCsv,
  generateArtifacts,
  generateManagerReview,
  type ArtifactResult,
} from "./artifactsApi";

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const MARKDOWN_KINDS = new Set<ArtifactKind>(["release_note", "manual", "ai4sci"]);
const CSV_KINDS = new Set<ArtifactKind>(["manager_review"]);

const KIND_LABELS: Record<ArtifactKind, string> = {
  release_note: "Release Note",
  manual: "HPC Manual",
  ai4sci: "AI4Sci Manual",
  data: "release-data",
  manager_review: "Manager Review CSV",
};

const KIND_DESC: Record<ArtifactKind, { icon: ReactNode; desc: string }> = {
  release_note: {
    icon: <FileText size={18} />,
    desc: "本轮发布整体说明，支持渲染与大纲导航。",
  },
  manual: {
    icon: <BookOpen size={18} />,
    desc: "HPC 应用使用手册，按 App 聚合。",
  },
  ai4sci: {
    icon: <Cpu size={18} />,
    desc: "AI4Sci 类型应用的使用文档。",
  },
  data: {
    icon: <Database size={18} />,
    desc: "结构化 release-data 原始文本。",
  },
  manager_review: {
    icon: <Table2 size={18} />,
    desc: "自选字段生成可下载的管理评审 CSV。",
  },
};

// ---------------------------------------------------------------------------
// CsvTable — renders a parsed CSV as an HTML table
// ---------------------------------------------------------------------------

function CsvTable({ text }: { text: string }) {
  const rows = parseCsvRows(text).filter((r) => r.some((c) => c.trim()));
  if (!rows.length) {
    return (
      <EmptyState compact title="暂无 CSV 内容，请点击刷新生成。" />
    );
  }
  const [header, ...body] = rows;
  return (
    <div className="table-wrap scroll-x">
      <table className="report-table artifact-csv-report">
        <thead>
          <tr>
            {header.map((h, i) => (
              <th key={i}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {body.map((row, ri) => (
            <tr key={ri}>
              {header.map((_, ci) => (
                <td key={ci}>{row[ci] ?? ""}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------
// ArtifactViewer — source/render/table toggle for one kind
// ---------------------------------------------------------------------------

interface ArtifactViewerProps {
  kind: ArtifactKind;
  result: ArtifactResult;
}

function ArtifactViewer({ kind, result }: ArtifactViewerProps) {
  const isMarkdown = MARKDOWN_KINDS.has(kind);
  const isCsv = CSV_KINDS.has(kind);
  const renderable = isMarkdown || isCsv;

  const [mode, setMode] = useState<"source" | "render">(renderable ? "render" : "source");
  const [outline, setOutline] = useState<MarkdownOutlineItem[]>([]);

  useEffect(() => {
    setMode(renderable ? "render" : "source");
  }, [kind, renderable]);

  const sourceMode = mode === "source";
  const modeText = isMarkdown
    ? sourceMode ? "Markdown 源码" : "Markdown 渲染预览"
    : isCsv
      ? sourceMode ? "CSV 源码" : "CSV 表格预览"
      : "源码";

  const metaText = result.generatedAt
    ? `${modeText} · 存档于 ${formatServerTime(result.generatedAt)}`
    : modeText;

  return (
    <div className="artifact-shell">
      <div className="artifact-bar">
        <div>
          <div className="artifact-title">{KIND_LABELS[kind]}</div>
          <div className="small muted">{metaText}</div>
        </div>
        <span className="spacer" />
        {renderable && (
          <button
            className="btn sm"
            onClick={() => setMode(sourceMode ? "render" : "source")}
          >
            {sourceMode ? (isCsv ? "查看表格" : "查看渲染") : "查看源码"}
          </button>
        )}
      </div>

      {sourceMode && (
        <textarea
          className="artifact block"
          readOnly
          value={result.text}
        />
      )}

      {!sourceMode && isMarkdown && (
        <div className="artifact-reader-grid">
          <div className="artifact-reader-main">
            <Markdown
              value={result.text}
              className="md-view wiki-md-view"
              withOutline
              onOutline={setOutline}
            />
          </div>
          <MarkdownOutline items={outline} data-testid="artifact-outline" />
        </div>
      )}

      {!sourceMode && isCsv && <CsvTable text={result.text} />}
    </div>
  );
}

// ---------------------------------------------------------------------------
// ManagerReviewPane — field picker + generate + download
// ---------------------------------------------------------------------------

interface ManagerReviewPaneProps {
  releaseId: string;
  onGenerated: () => void;
}

function ManagerReviewPane({ releaseId, onGenerated }: ManagerReviewPaneProps) {
  const [checkedFields, setCheckedFields] = useState<Set<string>>(
    () => new Set(MANAGER_REVIEW_FIELD_OPTIONS.filter((f) => f.defaultChecked).map((f) => f.key)),
  );
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState("");

  function toggleField(key: string) {
    setCheckedFields((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  async function handleGenerate() {
    const fields = [...checkedFields];
    if (!fields.length) {
      setError("请至少选择一个输出字段");
      return;
    }
    setGenerating(true);
    setError("");
    try {
      await generateManagerReview(releaseId, fields);
      onGenerated();
    } catch (e) {
      setError(`生成失败：${errorMessage(e)}`);
    } finally {
      setGenerating(false);
    }
  }

  return (
    <div className="manager-review-pane">
      <p className="hint mt-0 mb-0">
        包含当前版本所有报名 App，请选择需要输出的字段。
      </p>
      <div className="manager-review-fields">
        {MANAGER_REVIEW_FIELD_OPTIONS.map((f) => (
          <label key={f.key} className="check">
            <input
              type="checkbox"
              checked={checkedFields.has(f.key)}
              onChange={() => toggleField(f.key)}
            />
            {f.label}
          </label>
        ))}
      </div>
      <div className="row mt-13">
        <button
          className="btn primary"
          onClick={() => void handleGenerate()}
          disabled={generating}
        >
          {generating ? "生成中…" : "生成并刷新 CSV"}
        </button>
      </div>
      {error && (
        <Notice tone="error" className="mt-12 mb-0">
          {error}
        </Notice>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// ArtifactsPage
// ---------------------------------------------------------------------------

type ViewKind = ArtifactKind | null;

export function ArtifactsPage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const selectedReleaseId = useUiStore((s) => s.selectedReleaseId);
  const setSelectedReleaseId = useUiStore((s) => s.setSelectedReleaseId);

  const releaseId = selectedReleaseId;

  const { data: stateData } = useQuery({
    queryKey: queryKeys.state.summary(user, releaseId || undefined),
    queryFn: () => fetchState(releaseId || undefined),
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  useEffect(() => {
    if (stateData?.release?.id && !releaseId && typeof setSelectedReleaseId === "function") {
      queryClient.setQueryData(queryKeys.state.summary(user, stateData.release.id), stateData);
      setSelectedReleaseId(stateData.release.id);
    }
  }, [stateData, releaseId, setSelectedReleaseId, queryClient, user]);
  const releases = stateData?.releases ?? [];
  const canGenerate = canGenerateMarkdown(user);
  const canManagerReview = can(user?.role, "artifact.generate.manager_review");
  const canExportTestScope = can(user?.role, "artifact.export.test_scope");

  const [activeKind, setActiveKind] = useState<ViewKind>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState("");

  const {
    data: artifactResult,
    isFetching: artifactFetching,
    dataUpdatedAt,
    refetch: refetchArtifact,
    error: artifactError,
  } = useQuery({
    queryKey: activeKind ? queryKeys.artifacts.byKind(user, releaseId, activeKind) : queryKeys.artifacts.none(user),
    queryFn: () => fetchArtifact(releaseId, activeKind!),
    enabled: !!releaseId && !!activeKind,
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  const { refetch: refetchTestScope } = useQuery({
    queryKey: queryKeys.artifacts.testScope(user, releaseId),
    queryFn: () => fetchTestScopeCsv(releaseId),
    enabled: false,
    staleTime: 0,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchInterval: false,
  });

  useEffect(() => {
    try { window.scrollTo({ top: 0 }); } catch { /* no-op in test env */ }
  }, [activeKind]);

  function handleSelectKind(kind: ArtifactKind) {
    setActiveKind(kind);
  }

  function handleBackToPicker() {
    setActiveKind(null);
  }

  const handleRefresh = useCallback(async () => {
    if (!releaseId) return;
    setRefreshing(true);
    setRefreshError("");
    try {
      if (canGenerate) {
        await generateArtifacts(releaseId);
      }
      await queryClient.invalidateQueries({ queryKey: queryKeys.artifacts.root(user, releaseId) });
      if (activeKind) {
        await refetchArtifact();
      }
    } catch (e) {
      setRefreshError(`刷新失败：${errorMessage(e)}`);
    } finally {
      setRefreshing(false);
    }
  }, [releaseId, canGenerate, queryClient, activeKind, refetchArtifact, user]);

  async function handleManagerGenerated() {
    await queryClient.invalidateQueries({
      queryKey: queryKeys.artifacts.byKind(user, releaseId, "manager_review"),
    });
    if (activeKind === "manager_review") {
      await refetchArtifact();
    } else {
      setActiveKind("manager_review");
    }
  }

  async function handleDownloadTestScope() {
    if (!releaseId) return;
    try {
      const res = await refetchTestScope();
      const text = res.data ?? "";
      downloadCsvText(`test-scope-${releaseId}.csv`, text);
    } catch (e) {
      toast.error(`下载失败：${errorMessage(e)}`);
    }
  }

  function handleDownloadManagerCsv() {
    if (!artifactResult?.text) return;
    downloadCsvText(artifactResult.name || "manager_review.csv", artifactResult.text);
  }

  const isFetching = artifactFetching || refreshing;

  return (
    <section className="view active">
      <PageHeader
        title="发布文档"
        meta={
          releases.length > 0 ? (
            <ReleaseSelector
              releases={releases}
              value={releaseId || ""}
              onChange={setSelectedReleaseId}
              ariaLabel="选择 release"
            />
          ) : undefined
        }
        actions={
          <>
            {releaseId && canExportTestScope && (
              <button
                className="btn sm"
                onClick={() => void handleDownloadTestScope()}
              >
                下载 test-scope.csv
              </button>
            )}
            <RefreshBar
              dataUpdatedAt={dataUpdatedAt}
              onRefresh={() => void handleRefresh()}
              isFetching={isFetching}
            />
          </>
        }
      />

      {refreshError && (
        <Notice tone="error">{refreshError}</Notice>
      )}

      <div className="panel">
        <div className="panel-head">
          <h2>发布文档 / release-data</h2>
        </div>
        <div className="panel-body">
          {!releaseId && (
            <EmptyState compact title="请先在顶部选择一个 Release。" />
          )}

          {releaseId && (
            <>
              {!activeKind && (
                <div className="artifact-empty" data-testid="artifact-empty">
                  <div className="artifact-empty-head">
                    <span className="artifact-empty-ic" aria-hidden="true">
                      <FolderOpen size={20} />
                    </span>
                    <div>
                      <h3>选择一份发布文档查看</h3>
                      <p className="muted small">点击下方卡片直接查看或导出。</p>
                    </div>
                  </div>
                  <div className="artifact-kind-grid">
                    {(["release_note", "manual", "ai4sci", "data"] as ArtifactKind[]).map((kind) => (
                      <button
                        key={kind}
                        type="button"
                        className="artifact-kind-card"
                        onClick={() => handleSelectKind(kind)}
                      >
                        <span className="ak-ic" aria-hidden="true">{KIND_DESC[kind].icon}</span>
                        <span className="ak-title">{KIND_LABELS[kind]}</span>
                        <span className="ak-desc muted small">{KIND_DESC[kind].desc}</span>
                      </button>
                    ))}
                    {canManagerReview && (
                      <button
                        type="button"
                        className="artifact-kind-card"
                        onClick={() => handleSelectKind("manager_review")}
                      >
                        <span className="ak-ic" aria-hidden="true">{KIND_DESC.manager_review.icon}</span>
                        <span className="ak-title">管理评审导出</span>
                        <span className="ak-desc muted small">{KIND_DESC.manager_review.desc}</span>
                      </button>
                    )}
                  </div>
                </div>
              )}

              {activeKind && (
                <>
                  <div className="artifact-context-bar">
                    <button className="btn sm" onClick={handleBackToPicker}>
                      ← 文档列表
                    </button>
                    <span className="artifact-context-title">{KIND_LABELS[activeKind]}</span>
                    <span className="spacer" />
                    {(canGenerate || canManagerReview) && (
                      <button
                        className="btn sm primary"
                        onClick={() => void handleRefresh()}
                        disabled={refreshing || !releaseId}
                      >
                        {refreshing ? "刷新中…" : "刷新"}
                      </button>
                    )}
                    {activeKind === "manager_review" && artifactResult?.text && (
                      <button className="btn sm" onClick={handleDownloadManagerCsv}>
                        下载 CSV
                      </button>
                    )}
                  </div>

                  {activeKind === "manager_review" && canManagerReview && (
                    <ManagerReviewPane
                      releaseId={releaseId}
                      onGenerated={() => void handleManagerGenerated()}
                    />
                  )}

                  <div id="artifactViewer">
                    {artifactError ? (
                      <Notice tone="error" className="mt-12 mb-0">
                        加载失败：{errorMessage(artifactError)}
                      </Notice>
                    ) : artifactFetching ? (
                      <EmptyState compact title="加载中…" />
                    ) : artifactResult ? (
                      <ArtifactViewer kind={activeKind} result={artifactResult} />
                    ) : null}
                  </div>
                </>
              )}
            </>
          )}
        </div>
      </div>
    </section>
  );
}
