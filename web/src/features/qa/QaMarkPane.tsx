import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { apiPost } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import { DeliveryImages } from "../../components/DeliveryImages";
import { RefreshBar } from "../../components/RefreshBar";
import { TestScopeTable } from "../../components/TestScopeTable";
import { can } from "../../lib/accessControl";
import { recordedImages } from "../../lib/deliveryImages";
import { formatGerritUrl } from "../../lib/git";
import { displayName } from "../../lib/identity";
import { qaStatusLabels, qaStatusOptions } from "../../lib/labels";
import { canEditQa } from "../../lib/roles";
import { formatServerTime } from "../../lib/time";
import { toast } from "../../lib/toast";
import { useUiStore } from "../../store/uiStore";
import type { App, DeliveryImage, Entry, QaStatus, StatePayload } from "../../types";
import { versionTag } from "../appWorkbench/helpers";
import { BuildLockPill } from "../appWorkbench/pills";
import { QaFailureDetails } from "./QaFailureDetails";
import { QaChangeLogPanel, ScopeRequestsPanel } from "./QaMarkPanels";
import type { QaReportData } from "./useQaReport";

interface QaMarkPaneProps {
  payload: StatePayload;
  onStateRefresh: () => void;
  report?: QaReportData;
  isFetching: boolean;
  dataUpdatedAt: number;
}

interface QaForm {
  status: string;
  note: string;
  images: DeliveryImage[];
  revision: string;
}

function qaRows(payload: StatePayload): Array<{ app: App; entry: Entry }> {
  const apps = new Map((payload.apps ?? []).map((app) => [app.id, app]));
  return (payload.release?.entries ?? [])
    .filter((entry) => entry.status === "active" && apps.has(entry.app_id))
    .map((entry) => ({ app: apps.get(entry.app_id)!, entry }))
    .sort((a, b) => displayName(a.app).localeCompare(displayName(b.app), "zh-CN"));
}

function initials(name: string): string {
  const s = String(name || "").replace(/[^a-zA-Z0-9一-龥]/g, "");
  return (s.slice(0, 2) || "··").toUpperCase();
}

function usersLabel(
  usernames: string[] | null | undefined,
  displayNames: Record<string, string>,
): string {
  const items = (usernames ?? [])
    .map((u) => {
      const dn = displayNames[u];
      return dn && dn !== u ? dn : u;
    })
    .filter(Boolean);
  return items.join(",") || "无 owner";
}

export function QaMarkPane({
  payload,
  onStateRefresh,
  report,
  isFetching,
  dataUpdatedAt,
}: QaMarkPaneProps) {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const uiStore = useUiStore();
  const release = payload.release;
  const releaseId = release?.id ?? "";
  const writable = canEditQa(user ?? undefined) && !release?.released_locked;
  const editMode = uiStore.qaEditMode;
  const rows = qaRows(payload);
  const [formState, setFormState] = useState<Record<string, QaForm>>({});
  const [saving, setSaving] = useState(false);
  const [lockingApp, setLockingApp] = useState<string | null>(null);
  const [lockingAll, setLockingAll] = useState<boolean | null>(null);
  const lockBusy = !!lockingApp || lockingAll !== null;
  const editingReleaseRef = useRef<string | null>(null);
  const identityRef = useRef(`${user?.username}:${user?.role}`);
  const saveGeneration = useRef({ value: 0 }).current;
  const identity = `${user?.username}:${user?.role}`;

  useEffect(() => {
    saveGeneration.value++;
    setSaving(false);
    setLockingApp(null);
    setLockingAll(null);
    if (identityRef.current !== identity || uiStore.qaEditReleaseId !== releaseId || !writable) {
      identityRef.current = identity;
      uiStore.setQaEditReleaseId(releaseId);
      uiStore.setQaEditMode(false);
      setFormState({});
      editingReleaseRef.current = null;
    }
    return () => {
      saveGeneration.value++;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [releaseId, identity, writable, saveGeneration]);

  useEffect(() => {
    if (!editMode) {
      editingReleaseRef.current = null;
      return;
    }
    const continuing = editingReleaseRef.current === releaseId;
    editingReleaseRef.current = releaseId;
    setFormState((previous) =>
      Object.fromEntries(
        rows.map(({ app, entry }) => {
          const draft = continuing ? previous[app.id] : undefined;
          return [
            app.id,
            draft ?? {
              status: entry.qa_status || "not_checked",
              note: entry.qa_note || "",
              images: recordedImages(
                entry.deliverable_images,
                entry.deliverable_image,
                entry.deliverable_digest,
              ),
              revision: entry.delivery_revision ?? "",
            },
          ];
        }),
      ),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editMode, releaseId]);

  const summary = {
    data: report?.failure_summary,
    isFetching,
    dataUpdatedAt,
    error: report?.errors.failure_summary ? new Error(report.errors.failure_summary) : null,
  };
  const summaryAvailable = !summary.isFetching && !summary.error && !!summary.data;
  const groups = summaryAvailable ? summary.data?.groups ?? [] : [];
  const failures = new Map(groups.filter((group) => group.app_id).map((group) => [group.app_id!, group.failures]));
  const signedUp = new Set(rows.map(({ app }) => app.id));
  const unmatched = groups.filter((group) => !group.app_id || !signedUp.has(group.app_id));
  const deliveryView = {
    data: report?.delivery_images,
    isFetching,
    error: report?.errors.delivery_images ? new Error(report.errors.delivery_images) : null,
  };
  const displayedImages =
    !deliveryView.isFetching && !deliveryView.error ? deliveryView.data?.entries ?? {} : {};

  function handleCancel() {
    uiStore.setQaEditMode(false);
    setFormState({});
  }

  async function toggleBuildLock(entry: Entry) {
    if (lockBusy || editMode || isFetching || !entry.allowed_actions?.includes("qa.build_lock")) return;
    const generation = saveGeneration.value;
    setLockingApp(entry.app_id);
    try {
      await apiPost("/api/qa/build-lock", {
        release_id: releaseId,
        app_id: entry.app_id,
        locked: !entry.build_locked,
        expected_revision: entry.build_lock_revision,
      });
      if (generation !== saveGeneration.value) return;
      void queryClient.invalidateQueries({ queryKey: queryKeys.state.root(user) });
      onStateRefresh();
      toast.success(entry.build_locked ? "已解锁本 App 在当前版本的构建" : "已锁定本 App 在当前版本的构建");
    } catch (error) {
      if (generation === saveGeneration.value) {
        toast.error(error instanceof Error ? error.message : String(error));
      }
    } finally {
      if (generation === saveGeneration.value) setLockingApp(null);
    }
  }

  async function setAllBuildLocks(locked: boolean) {
    if (
      lockBusy ||
      editMode ||
      isFetching ||
      !rows.length ||
      !rows.every(({ entry }) => entry.allowed_actions?.includes("qa.build_lock"))
    ) {
      return;
    }
    const generation = saveGeneration.value;
    setLockingAll(locked);
    try {
      const result = await apiPost<{ updated: number }>("/api/qa/build-lock-batch", {
        release_id: releaseId,
        locked,
        items: rows.map(({ entry }) => ({
          app_id: entry.app_id,
          expected_revision: entry.build_lock_revision,
        })),
      });
      if (generation !== saveGeneration.value) return;
      void queryClient.invalidateQueries({ queryKey: queryKeys.state.root(user) });
      onStateRefresh();
      toast.success(`已${locked ? "锁定" : "解锁"}本版本 ${result.updated} 个 App 的构建`);
    } catch (error) {
      if (generation === saveGeneration.value) {
        toast.error(error instanceof Error ? error.message : String(error));
      }
    } finally {
      if (generation === saveGeneration.value) setLockingAll(null);
    }
  }

  async function handleSave() {
    if (!writable || saving) return;
    const items = rows.flatMap(({ app, entry }) => {
      const draft = formState[app.id];
      const status = draft?.status ?? (entry.qa_status || "not_checked");
      const note = draft?.note ?? (entry.qa_note || "");
      const images =
        draft?.images ??
        recordedImages(entry.deliverable_images, entry.deliverable_image, entry.deliverable_digest);
      const imagesChanged =
        JSON.stringify(images) !==
        JSON.stringify(
          recordedImages(entry.deliverable_images, entry.deliverable_image, entry.deliverable_digest),
        );
      if (status === entry.qa_status && note === entry.qa_note && !imagesChanged) return [];
      return [
        {
          app_id: app.id,
          status,
          issue_note: note,
          delivery_revision: draft?.revision ?? entry.delivery_revision ?? "",
          ...(imagesChanged ? { deliverable_images: images } : {}),
        },
      ];
    });
    if (!items.length) {
      handleCancel();
      return;
    }
    const generation = ++saveGeneration.value;
    setSaving(true);
    try {
      await apiPost("/api/qa/status-batch", { release_id: releaseId, items });
      if (generation !== saveGeneration.value) return;
      handleCancel();
      onStateRefresh();
      toast.success("QA 状态和 comment 已保存");
    } catch (error) {
      if (generation === saveGeneration.value) {
        toast.error(
          "保存失败，未保存任何改动，请修正后重试：\n\n" +
            (error instanceof Error ? error.message : String(error)),
        );
      }
    } finally {
      if (generation === saveGeneration.value) setSaving(false);
    }
  }

  if (!release) {
    return (
      <div className="panel">
        <div className="panel-body">
          <p className="muted">请选择版本。</p>
        </div>
      </div>
    );
  }
  const qaFieldsWritable = writable && editMode && !saving;
  const batchLocksDisabled =
    lockBusy ||
    editMode ||
    isFetching ||
    !rows.length ||
    !rows.every(({ entry }) => entry.allowed_actions?.includes("qa.build_lock"));
  const actionBar = canEditQa(user ?? undefined) ? (
    <div className="qa-actions">
      {editMode ? (
        <>
          <button className="btn primary qaSaveAll" disabled={!writable || saving} onClick={() => void handleSave()}>
            保存 QA 状态
          </button>
          <button className="btn ghost qaCancel" disabled={saving} onClick={handleCancel}>
            取消编辑
          </button>
        </>
      ) : (
        <button className="btn primary qaEdit" disabled={!writable || lockBusy} onClick={() => uiStore.setQaEditMode(true)}>
          ✎ 修改（填写 QA 结论、交付镜像和 comment）
        </button>
      )}
    </div>
  ) : null;

  return (
    <div id="qaPanel">
      <ScopeRequestsPanel payload={payload} onDecided={onStateRefresh} />
      {actionBar}
      {deliveryView.isFetching && <p className="muted small" role="status">正在补全历史交付镜像的 tag…</p>}
      {deliveryView.error && <p className="lerr" role="alert">交付镜像 tag 读取失败：{deliveryView.error.message}</p>}
      <div className="panel" data-testid="qa-failure-summary">
        <div className="panel-head qa-failure-summary-head">
          <h2>QA log 失败汇总</h2>
          {summaryAvailable && (
            <span className="count">{summary.data?.failed_rows ?? 0} 条失败 / {summary.data?.total_rows ?? 0} 条结果</span>
          )}
          <span className="spacer" />
          {can(user?.role, "qa.build_lock") && (
            <div
              className="qa-build-lock-actions"
              title={
                editMode
                  ? "请先保存或取消 QA 编辑"
                  : release.released_locked
                    ? "版本已发布，不可修改构建锁定状态"
                    : "对当前版本全部有效报名 App 生效"
              }
            >
              <button
                className="btn sm"
                disabled={batchLocksDisabled || rows.every(({ entry }) => !entry.build_locked)}
                onClick={() => void setAllBuildLocks(false)}
              >
                {lockingAll === false ? "解锁中…" : "全部解锁"}
              </button>
              <button
                className="btn sm"
                disabled={batchLocksDisabled || rows.every(({ entry }) => entry.build_locked)}
                onClick={() => void setAllBuildLocks(true)}
              >
                {lockingAll === true ? "锁定中…" : "全部锁定"}
              </button>
            </div>
          )}
          <RefreshBar dataUpdatedAt={summary.dataUpdatedAt} isFetching={summary.isFetching} onRefresh={onStateRefresh} />
        </div>
        <div className="panel-body">
          <p className="hint">
            来自本版本当前 QA log，按 App、分支、GPU 和测试项汇总 fail 结果，保留具体 HPC/App 版本与 QA log 的 QA comment。汇总不自动修改 App 的 QA 结论；每个 App 的手填 QA comment 位于卡片末尾。
          </p>
          {summary.error && <p className="lerr" role="alert">失败汇总加载失败：{summary.error.message}</p>}
          {summary.isFetching && <p className="muted" role="status">正在读取 QA log 失败项…</p>}
          {summaryAvailable && !summary.data?.total_rows && (
            <p className="muted">本版本尚无 QA log 测试结果，请在 QA log 上传 Excel。</p>
          )}
          {summaryAvailable && !!summary.data?.total_rows && !summary.data.failed_rows && (
            <p className="muted">当前 QA log 没有标为 fail 的测试结果。</p>
          )}
          {unmatched.length > 0 && (
            <details open>
              <summary>未关联本期有效报名的失败记录</summary>
              {unmatched.map((group) => (
                <section key={JSON.stringify([group.reported_app_id, group.app_name, group.git_branch])}>
                  <h3>
                    {group.app_name}{" "}
                    <span className="small muted">{[group.reported_app_id, group.git_branch].filter(Boolean).join(" · ")}</span>
                  </h3>
                  <QaFailureDetails failures={group.failures} />
                </section>
              ))}
            </details>
          )}
        </div>
      </div>
      {editMode && <div className="banner warnp mt-14">编辑中 · 刷新前请先保存或取消。QA 状态、交付镜像和手填 comment 在保存后生效。</div>}
      {rows.length === 0 ? (
        <div className="banner mt-14">本版本暂无报名的 App。</div>
      ) : (
        <div className="qa-grid">
          {rows.map(({ app, entry }) => {
            const draft = editMode ? formState[app.id] : undefined;
            const status = (draft?.status ?? entry.qa_status ?? "not_checked") as QaStatus;
            const inScope = entry.scope_tests.filter((test) => !test.excluded);
            const failed = failures.get(app.id) ?? [];
            const imageView = displayedImages[app.id];
            const matchingImages = imageView && imageView.revision === entry.delivery_revision ? imageView.images : null;
            const images =
              !editMode && matchingImages
                ? matchingImages
                : draft?.images ??
                  recordedImages(entry.deliverable_images, entry.deliverable_image, entry.deliverable_digest);
            const builds = entry.delivery_builds ?? [];
            const filledBuilds = builds.filter((build) =>
              images.some(
                (image) =>
                  image.build_key === build.build_key && (image.reference?.trim() || image.image?.trim()),
              ),
            ).length;
            const pillClass =
              status === "qa_passed"
                ? "ok"
                : status === "has_issues"
                  ? "warnp"
                  : status === "cannot_release"
                    ? "bad"
                    : "";
            return (
              <div key={app.id} className="qa-card" data-qa-app={app.id}>
                <div className="qa-card-h">
                  <span className="app-ico">{initials(displayName(app))}</span>
                  <div className="qa-app-heading">
                    <div className="name">
                      {displayName(app)} {entry.target_version && <span className="ver-tag">{versionTag(entry.target_version)}</span>}{" "}
                      {entry.pending_scope_request && <span className="pill warnp">范围扩大待审批</span>}
                    </div>
                    <div className="sub">{usersLabel(app.owners, payload.user_display_names ?? {})}</div>
                  </div>
                  <span className="qa-cur">
                    <span className={`pill ${pillClass}`}>{qaStatusLabels[status] ?? status}</span>
                    <BuildLockPill
                      entry={entry}
                      title={
                        entry.build_lock_updated_at
                          ? `${entry.build_locked ? "构建已锁定" : "构建未锁定"} · ${payload.user_display_names?.[entry.build_lock_updated_by] || entry.build_lock_updated_by} · ${formatServerTime(entry.build_lock_updated_at)}`
                          : undefined
                      }
                    />
                  </span>
                </div>
                <div className="qa-card-b">
                  <div className="qa-status-controls" data-testid={`qa-build-lock-${app.id}`}>
                    <label className="qa-status-select">
                      <span>QA 状态</span>
                      <select
                        className="select"
                        disabled={!qaFieldsWritable}
                        value={status}
                        onChange={(event) =>
                          setFormState((previous) => ({
                            ...previous,
                            [app.id]: { ...previous[app.id], status: event.target.value },
                          }))
                        }
                        data-testid={`qa-status-${app.id}`}
                      >
                        {qaStatusOptions.map((value) => (
                          <option key={value} value={value}>{qaStatusLabels[value]}</option>
                        ))}
                      </select>
                    </label>
                    {entry.allowed_actions?.includes("qa.build_lock") && (
                      <button
                        type="button"
                        className="btn sm"
                        disabled={lockBusy || editMode || isFetching}
                        onClick={() => void toggleBuildLock(entry)}
                        title={editMode ? "请先保存或取消 QA 编辑" : "锁定后，CICD 不再触发本 App 在当前发布版本的构建"}
                      >
                        {lockingApp === app.id ? "保存中…" : entry.build_locked ? "解锁构建" : "锁定构建"}
                      </button>
                    )}
                  </div>
                  {summaryAvailable && (
                    <details className="mt-6 mb-6" data-testid={`qa-app-failures-${app.id}`}>
                      <summary><b>QA log 失败项（{failed.length}）</b></summary>
                      {failed.length ? <QaFailureDetails failures={failed} /> : <p className="muted small">QA log 未记录本 App 的失败项。</p>}
                    </details>
                  )}
                  <details key={releaseId} className="qa-delivery-images" data-testid={`qa-app-delivery-${app.id}`}>
                    <summary title="已填写 / 应交付（按报名 app_info 的 app_build）">
                      <b>交付镜像（{filledBuilds}/{builds.length}）</b>
                    </summary>
                    <DeliveryImages
                      images={images}
                      builds={builds}
                      onChange={
                        qaFieldsWritable
                          ? (nextImages) =>
                              setFormState((previous) => ({
                                ...previous,
                                [app.id]: { ...previous[app.id], images: nextImages },
                              }))
                          : undefined
                      }
                    />
                    {!editMode &&
                      matchingImages
                        ?.filter((image) => image.reference_error)
                        .map((image) => (
                          <p className="lerr small" key={image.build_key}>
                            {image.os || "未指定构建"} · {image.arch} · {image.image_target}：交付镜像 tag 未能补全，
                            {image.reference_error}
                          </p>
                        ))}
                    {!editMode && imageView && !matchingImages && (
                      <p className="muted small">交付镜像记录已变化，请刷新当前页。</p>
                    )}
                  </details>
                  <details className="mt-6">
                    <summary className="small muted">
                      测试范围 {inScope.length} 项{entry.planned_features ? " · 计划 feature" : ""}
                    </summary>
                    {entry.planned_features && <p className="small">{entry.planned_features}</p>}
                    <TestScopeTable tests={inScope} />
                  </details>
                  <p className="small muted">Gerrit: {formatGerritUrl(app.git_url)} {app.git_branch || ""}</p>
                  <label>
                    QA comment (可选)
                    <textarea
                      aria-label={`${app.official_name?.trim() || displayName(app)} QA comment`}
                      disabled={!qaFieldsWritable}
                      placeholder={qaFieldsWritable ? "可填写测试结论或其他说明" : ""}
                      value={draft?.note ?? entry.qa_note ?? ""}
                      onChange={(event) =>
                        setFormState((previous) => ({
                          ...previous,
                          [app.id]: { ...previous[app.id], note: event.target.value },
                        }))
                      }
                    />
                  </label>
                </div>
              </div>
            );
          })}
        </div>
      )}
      {actionBar}
      <QaChangeLogPanel payload={payload} rows={rows} />
    </div>
  );
}
