/**
 * WikiPage — 开发 WIKI tab.
 *
 * Roles: RM (read + write), Owner (read only).
 * Modes: "list" | "view" | "edit" | "new".
 * Markdown sole sink: <Markdown> component.
 */

import React, { useState, useRef, useCallback } from "react";
import "./wiki.css";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { EmptyState } from "../../components/EmptyState";
import { Markdown } from "../../components/Markdown";
import { MarkdownOutline } from "../../components/MarkdownOutline";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { RefreshBar } from "../../components/RefreshBar";
import { apiGet, apiPost } from "../../api/http";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { canEditWiki } from "../../lib/roles";
import { errorMessage } from "../../lib/errorMessage";
import { formatServerTime } from "../../lib/time";
import type { MarkdownOutlineItem } from "../../lib/markdown";
import { confirmDialog } from "../../lib/confirm";
import type {
  WikiArticleSummary,
  WikiArticle,
  WikiArticlesResponse,
  WikiArticleResponse,
  WikiSaveResponse,
  WikiPinResponse,
  WikiImage,
  WikiImageUploadResponse,
} from "./types";

// ---------------------------------------------------------------------------
// Fetchers
// ---------------------------------------------------------------------------

async function fetchArticles(): Promise<WikiArticlesResponse> {
  return apiGet<WikiArticlesResponse>("/api/platform/wiki/articles");
}

async function fetchArticle(id: string): Promise<WikiArticleResponse> {
  return apiGet<WikiArticleResponse>(`/api/platform/wiki/articles/${encodeURIComponent(id)}`);
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function wikiTime(value: string | null | undefined): string {
  if (!value) return "";
  return formatServerTime(value);
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () =>
      resolve(String(reader.result ?? "").split(",", 2)[1] ?? "");
    reader.onerror = () =>
      reject(reader.error ?? new Error("读取图片失败"));
    reader.readAsDataURL(file);
  });
}

// ---------------------------------------------------------------------------
// Article card (list view)
// ---------------------------------------------------------------------------

interface ArticleCardProps {
  article: WikiArticleSummary;
  onClick: () => void;
}

function ArticleCard({ article, onClick }: ArticleCardProps) {
  return (
    <article
      className="wiki-card"
      onClick={onClick}
      data-testid={`wiki-card-${article.id}`}
    >
      <div className={`wiki-card-title${article.pinned ? " pinned" : ""}`}>
        {article.pinned && <span className="pill accent">置顶</span>}
        <span>{article.title}</span>
      </div>
      <div className="wiki-card-excerpt">{article.excerpt || "暂无摘要"}</div>
      <div className="wiki-card-meta">
        {article.updated_by || article.created_by} ·{" "}
        {wikiTime(article.updated_at || article.created_at)}
      </div>
    </article>
  );
}

// ---------------------------------------------------------------------------
// Article list pane
// ---------------------------------------------------------------------------

interface ArticleListPaneProps {
  articles: WikiArticleSummary[];
  filter: string;
  onFilterChange: (v: string) => void;
  onSelect: (id: string) => void;
  canEdit: boolean;
  onNew: () => void;
}

function ArticleListPane({
  articles,
  filter,
  onFilterChange,
  onSelect,
  canEdit,
  onNew,
}: ArticleListPaneProps) {
  const q = filter.trim().toLowerCase();
  const rows = q
    ? articles.filter((a) =>
        (a.title || "").toLowerCase().includes(q),
      )
    : articles;

  return (
    <div>
      <div className="wiki-list-head">
        <input
          className="input searchbox"
          placeholder="搜索文章标题…"
          value={filter}
          onChange={(e) => onFilterChange(e.target.value)}
          data-testid="wiki-search"
        />
        {rows.length > 0 && (
          <span className="muted small num">共 {rows.length} 篇</span>
        )}
        {canEdit && (
          <button
            className="btn primary"
            onClick={onNew}
            data-testid="wiki-new-btn"
          >
            + 新建文章
          </button>
        )}
      </div>
      <div className="wiki-list-grid">
        {rows.length > 0 ? (
          rows.map((a) => (
            <ArticleCard key={a.id} article={a} onClick={() => onSelect(a.id)} />
          ))
        ) : (
          <EmptyState className="grid-span-all" title="暂无文章" />
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Article detail pane
// ---------------------------------------------------------------------------

interface ArticleDetailPaneProps {
  article: WikiArticle;
  canEdit: boolean;
  onBack: () => void;
  onEdit: () => void;
  onPin: () => void;
  onDelete: () => void;
  pinning: boolean;
  deleting: boolean;
}

function ArticleDetailPane({
  article,
  canEdit,
  onBack,
  onEdit,
  onPin,
  onDelete,
  pinning,
  deleting,
}: ArticleDetailPaneProps) {
  const [outline, setOutline] = useState<MarkdownOutlineItem[]>([]);

  return (
    <div className="wiki-reader-grid">
      <div className="wiki-reader-main">
        <div className="wiki-detail-head">
          <div>
            <h2 className="wiki-title-line">
              {article.pinned && <span className="pill accent">置顶</span>}
              <span>{article.title}</span>
            </h2>
            <div className="wiki-meta">
              {article.updated_by || article.created_by} ·{" "}
              {wikiTime(article.updated_at || article.created_at)}
            </div>
          </div>
          <div className="wiki-detail-actions flex-row gap-8 wrap">
            <button className="btn sm" onClick={onBack}>
              ← 列表
            </button>
            {canEdit && (
              <>
                <button
                  className="btn sm"
                  onClick={onPin}
                  disabled={pinning}
                  data-testid="wiki-pin-btn"
                >
                  {article.pinned ? "取消置顶" : "置顶"}
                </button>
                <button
                  className="btn sm primary"
                  onClick={onEdit}
                  data-testid="wiki-edit-btn"
                >
                  编辑
                </button>
                <button
                  className="btn sm danger"
                  onClick={onDelete}
                  disabled={deleting}
                  data-testid="wiki-delete-btn"
                >
                  删除
                </button>
              </>
            )}
          </div>
        </div>
        <div className="wiki-detail-body">
          <Markdown
            value={article.body_md}
            className="md-view wiki-md-view"
            withOutline
            onOutline={setOutline}
          />
        </div>
      </div>

      <MarkdownOutline items={outline} emptyText="这篇文章还没有标题。" />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Editor (new + edit article, image paste-upload)
// ---------------------------------------------------------------------------

interface EditorPaneProps {
  article: WikiArticle | null;
  onSaved: (savedArticle: WikiArticle) => void;
  onCancel: () => void;
}

function EditorPane({ article, onSaved, onCancel }: EditorPaneProps) {
  const [title, setTitle] = useState(article?.title ?? "");
  const [body, setBody] = useState(article?.body_md ?? "");
  const [pinned, setPinned] = useState(article?.pinned ?? false);
  const [log, setLog] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const bodyRef = useRef<HTMLTextAreaElement>(null);

  const insertAtCursor = useCallback((text: string) => {
    const el = bodyRef.current;
    if (!el) return;
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? el.value.length;
    const next = el.value.slice(0, start) + text + el.value.slice(end);
    setBody(next);
    requestAnimationFrame(() => {
      if (!bodyRef.current) return;
      const pos = start + text.length;
      bodyRef.current.selectionStart = bodyRef.current.selectionEnd = pos;
      bodyRef.current.focus();
    });
  }, []);

  const handlePaste = useCallback(
    async (ev: React.ClipboardEvent<HTMLTextAreaElement>) => {
      const items = [...(ev.clipboardData?.items ?? [])];
      const images = items
        .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
        .map((item) => item.getAsFile())
        .filter((f): f is File => f !== null);
      if (!images.length) return;
      ev.preventDefault();
      try {
        for (const file of images) {
          setLog({ tone: "info", text: `正在上传图片 ${file.name || ""}...` });
          const content_base64 = await fileToBase64(file);
          const res = await apiPost<WikiImageUploadResponse>(
            "/api/platform/wiki/images/upload",
            {
              filename: file.name || "pasted-image.png",
              content_type: file.type || "image/png",
              content_base64,
            },
          );
          const image: WikiImage = res.image;
          insertAtCursor(
            `\n![${image.filename || "image"}](${image.url})\n`,
          );
        }
        setLog({ tone: "info", text: `已插入 ${images.length} 张图片` });
      } catch (e) {
        setLog({ tone: "error", text: `图片上传失败：${errorMessage(e)}` });
      }
    },
    [insertAtCursor],
  );

  async function handleSave() {
    if (!title.trim()) {
      setLog({ tone: "error", text: "标题不能为空" });
      return;
    }
    setSaving(true);
    setLog({ tone: "info", text: "保存中..." });
    try {
      const res = await apiPost<WikiSaveResponse>("/api/platform/wiki/articles/save", {
        id: article?.id ?? "",
        title: title.trim(),
        body_md: body,
        pinned,
      });
      setLog(null);
      onSaved(res.article);
    } catch (e) {
      setLog({ tone: "error", text: `保存失败：${errorMessage(e)}` });
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex-col-fill">
      <div className="wiki-editor-top">
        <div className="wiki-editor-titlebar">
          <label className="flex-1">
            <span className="small muted">标题</span>
            <input
              className="input w-full mt-4"
              placeholder="文章标题"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              data-testid="wiki-title-input"
            />
          </label>
          <label className="check mb-3">
            <input
              type="checkbox"
              checked={pinned}
              onChange={(e) => setPinned(e.target.checked)}
              data-testid="wiki-pinned-checkbox"
            />
            置顶
          </label>
        </div>
        <div className="flex-row gap-8 mb-3">
          <button
            className="btn primary"
            onClick={() => void handleSave()}
            disabled={saving}
            data-testid="wiki-save-btn"
          >
            保存
          </button>
          <button className="btn" onClick={onCancel} disabled={saving}>
            取消
          </button>
        </div>
      </div>

      {log?.tone === "error" ? (
        <Notice tone="error" className="mb-8">{log.text}</Notice>
      ) : log ? (
        <div className="small muted minh-18 mb-6" role="status">{log.text}</div>
      ) : (
        <div className="minh-18 mb-6" />
      )}

      <div className="wiki-editor-grid wiki-editor-grid2">
        <label className="flex-col-min0">
          <span className="small muted mb-4">
            Markdown 编辑（支持粘贴图片）
          </span>
          <textarea
            ref={bodyRef}
            className="input wiki-editor-body"
            placeholder="用 Markdown 写文章……"
            value={body}
            onChange={(e) => setBody(e.target.value)}
            onPaste={handlePaste}
            data-testid="wiki-body-textarea"
          />
        </label>
        <div className="wiki-editor-preview">
          <span className="small muted mb-4">预览</span>
          <div data-testid="wiki-preview">
            <Markdown value={body} className="md-view wiki-md-view" />
          </div>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// WikiPage
// ---------------------------------------------------------------------------

export function WikiPage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const editable = canEditWiki(user ?? undefined);

  const [mode, setMode] = useState<"list" | "view" | "edit" | "new">("list");
  const [selectedId, setSelectedId] = useState<string>("");
  const [filter, setFilter] = useState<string>("");

  const {
    data: listData,
    isFetching: listFetching,
    dataUpdatedAt,
    refetch: refetchList,
    error: listError,
  } = useQuery({
    queryKey: queryKeys.wiki.articles(user),
    queryFn: fetchArticles,
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  const articles = listData?.articles ?? [];

  const {
    data: articleData,
    isFetching: articleFetching,
    error: articleError,
  } = useQuery({
    queryKey: queryKeys.wiki.article(user, selectedId),
    queryFn: () => fetchArticle(selectedId),
    enabled: mode === "view" && !!selectedId,
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  const article = articleData?.article ?? null;

  const pinMutation = useMutation({
    mutationFn: (vars: { id: string; pinned: boolean }) =>
      apiPost<WikiPinResponse>("/api/platform/wiki/articles/pin", vars),
    onSuccess: (res) => {
      queryClient.setQueryData(queryKeys.wiki.article(user, res.article.id), { article: res.article });
      void queryClient.invalidateQueries({ queryKey: queryKeys.wiki.articles(user) });
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id: string) =>
      apiPost("/api/platform/wiki/articles/delete", { id }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.wiki.articles(user) });
      setMode("list");
      setSelectedId("");
    },
  });

  function handleSelect(id: string) {
    setSelectedId(id);
    setMode("view");
  }

  function handleBack() {
    setMode("list");
    setSelectedId("");
  }

  function handleNew() {
    if (!editable) return;
    setSelectedId("");
    setMode("new");
  }

  function handleEdit() {
    if (!editable || !article) return;
    setMode("edit");
  }

  function handlePin() {
    if (!article) return;
    pinMutation.mutate({ id: article.id, pinned: !article.pinned });
  }

  async function handleDelete() {
    if (!article) return;
    if (!(await confirmDialog({
      body: `确认删除 WIKI 文章「${article.title}」？`,
      danger: true,
      confirmText: "删除",
    }))) return;
    deleteMutation.mutate(article.id);
  }

  function handleSaved(savedArticle: WikiArticle) {
    queryClient.setQueryData(queryKeys.wiki.article(user, savedArticle.id), {
      article: savedArticle,
    });
    void queryClient.invalidateQueries({ queryKey: queryKeys.wiki.articles(user) });
    setSelectedId(savedArticle.id);
    setMode("view");
  }

  function handleCancelEdit() {
    if (mode === "new") {
      setMode("list");
    } else {
      setMode("view");
    }
  }

  const isFetching = listFetching || articleFetching;
  const editingArticle = mode === "edit" ? article : null;

  return (
    <section className="view active">
      <PageHeader
        title="开发 WIKI"
        actions={
          <RefreshBar
            dataUpdatedAt={dataUpdatedAt}
            isFetching={isFetching}
            onRefresh={() => void refetchList()}
          />
        }
      />

      {listError && (
        <Notice tone="error">加载失败：{errorMessage(listError)}</Notice>
      )}
      {articleError && mode === "view" && (
        <Notice tone="error">文章加载失败：{errorMessage(articleError)}</Notice>
      )}
      {pinMutation.error && (
        <Notice tone="error">置顶更新失败：{errorMessage(pinMutation.error)}</Notice>
      )}
      {deleteMutation.error && (
        <Notice tone="error">删除失败：{errorMessage(deleteMutation.error)}</Notice>
      )}

      {(mode === "list" || mode === "view") && (
        <>
          {mode === "list" && (
            <ArticleListPane
              articles={articles}
              filter={filter}
              onFilterChange={setFilter}
              onSelect={handleSelect}
              canEdit={editable}
              onNew={handleNew}
            />
          )}
          {mode === "view" && (
            <>
              {articleFetching && !article && (
                <EmptyState compact title="加载中…" />
              )}
              {article && (
                <ArticleDetailPane
                  article={article}
                  canEdit={editable}
                  onBack={handleBack}
                  onEdit={handleEdit}
                  onPin={handlePin}
                  onDelete={handleDelete}
                  pinning={pinMutation.isPending}
                  deleting={deleteMutation.isPending}
                />
              )}
            </>
          )}
        </>
      )}

      {(mode === "edit" || mode === "new") && (
        <EditorPane
          article={editingArticle}
          onSaved={handleSaved}
          onCancel={handleCancelEdit}
        />
      )}
    </section>
  );
}
