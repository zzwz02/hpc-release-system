import "./qa.css";
import { RefreshBar } from "../../components/RefreshBar";
import { canViewQa } from "../../lib/roles";
import type { StatePayload } from "../../types";
import { QaCommunityPane } from "./QaCommunityPane";
import { QaMarkPane } from "./QaMarkPane";
import { QaReleaseListPane } from "./QaReleaseListPane";
import { QaResultsPane } from "./QaResultsPane";
import { QaTabs } from "./QaTabs";
import { QaTestCommandsPane } from "./QaTestCommandsPane";
import { useQaReport } from "./useQaReport";

export function QaPage() {
  const {
    user,
    subtab,
    selectedReleaseId,
    setSelectedReleaseId,
    data,
    isFetching,
    dataUpdatedAt,
    error,
    handleRefresh,
  } = useQaReport();

  if (!canViewQa(user ?? undefined)) {
    return (
      <section className="view active">
        <div className="page-toolbar">
          <h2>QA</h2>
        </div>
        <p className="muted p-1r">无权限访问此页面。</p>
      </section>
    );
  }

  return (
    <section className="view active">
      <div className="page-toolbar">
        <h2>QA</h2>
        {data && (
          <ReleaseSelector
            releases={data.releases ?? []}
            selectedId={selectedReleaseId || data.release?.id || null}
            onChange={(id) => {
              setSelectedReleaseId(id);
            }}
          />
        )}
        <span className="spacer" />
        <RefreshBar
          dataUpdatedAt={dataUpdatedAt}
          onRefresh={handleRefresh}
          isFetching={isFetching}
        />
      </div>

      <QaTabs />
      {subtab === "report" && (
        <QaResultsPane
          key={`${user?.username}:${user?.role}:${selectedReleaseId}`}
          releaseId={selectedReleaseId || data?.release?.id || ""}
          releaseName={
            data?.releases.find((release) => release.id === selectedReleaseId)?.name ||
            data?.release?.name ||
            ""
          }
        />
      )}

      {error && (
        <div className="lerr p-12-16">
          加载失败：{error instanceof Error ? error.message : String(error)}
        </div>
      )}

      {subtab !== "report" && !data && isFetching && (
        <div className="muted p-1r">加载中…</div>
      )}

      {data && (
        <>
          {subtab === "mark" && (
            <div id="qaMarkPane" className="qa-pane active">
              <QaMarkPane
                payload={data}
                report={error ? undefined : data.qa_report}
                onStateRefresh={handleRefresh}
                isFetching={isFetching}
                dataUpdatedAt={dataUpdatedAt}
              />
            </div>
          )}
          {subtab === "release" && (
            <div id="qaReleaseReportPane" className="qa-pane active">
              <QaReleaseListPane
                releaseId={selectedReleaseId || data.release?.id || ""}
                kind="release"
                title="本期发布app"
                hint="本版本报名 App 的发布信息汇总（列结构参考 release_report.csv，系统未跟踪的列留空）。"
                releases={data.releases ?? []}
              />
            </div>
          )}
          {subtab === "test" && (
            <div id="qaTestCmdPane" className="qa-pane active">
              <QaTestCommandsPane releaseId={selectedReleaseId || data.release?.id || ""} />
            </div>
          )}
          {subtab === "community" && (
            <div id="qaCommunityArtifactsPane" className="qa-pane active">
              <QaCommunityPane
                defaultSdkversion={
                  data.release?.environment.find((row) => /maca|sdk/i.test(row.component))?.version ?? ""
                }
              />
            </div>
          )}
        </>
      )}
    </section>
  );
}

interface ReleaseSelectorProps {
  releases: StatePayload["releases"];
  selectedId: string | null;
  onChange: (id: string) => void;
}

function ReleaseSelector({ releases, selectedId, onChange }: ReleaseSelectorProps) {
  if (!releases.length) return <span className="muted small">暂无版本</span>;
  return (
    <select
      className="input select-inline"
      value={selectedId ?? ""}
      onChange={(e) => onChange(e.target.value)}
      aria-label="选择 release"
    >
      {releases.map((r) => (
        <option key={r.id} value={r.id}>
          {r.name}
        </option>
      ))}
    </select>
  );
}
