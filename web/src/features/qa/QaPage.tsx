import "./qa.css";
import { EmptyState } from "../../components/EmptyState";
import { Notice } from "../../components/Notice";
import { PageHeader } from "../../components/PageHeader";
import { RefreshBar } from "../../components/RefreshBar";
import { ReleaseSelector } from "../../components/ReleaseSelector";
import { errorMessage } from "../../lib/errorMessage";
import { canViewQa } from "../../lib/roles";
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
        <PageHeader title="QA" />
        <div className="panel">
          <div className="panel-body">
            <EmptyState compact title="无权限访问此页面。" />
          </div>
        </div>
      </section>
    );
  }

  return (
    <section className="view active">
      <PageHeader
        title="QA"
        meta={
          data && (
            <ReleaseSelector
              releases={data.releases ?? []}
              value={selectedReleaseId || data.release?.id || ""}
              onChange={setSelectedReleaseId}
              ariaLabel="选择 release"
            />
          )
        }
        actions={
          <RefreshBar
            dataUpdatedAt={dataUpdatedAt}
            onRefresh={handleRefresh}
            isFetching={isFetching}
          />
        }
      />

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
        <Notice tone="error">加载失败：{errorMessage(error)}</Notice>
      )}

      {subtab !== "report" && !data && isFetching && (
        <EmptyState compact title="加载中…" />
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
                hint="汇总本版本已报名 App 的发布信息（未跟踪列留空）。"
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
