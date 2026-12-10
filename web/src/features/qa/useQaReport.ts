import { useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation } from "react-router-dom";
import { useAuth } from "../../api/AuthContext";
import { apiGet } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import { useUiStore } from "../../store/uiStore";
import type { DeliveryImage, QaReportsResponse, StatePayload } from "../../types";
import type { QaFailureSummary } from "./QaFailureDetails";
import { qaPaneFromSearch } from "./qaNavigation";

export interface QaDeliveryImages {
  entries: Record<
    string,
    { revision: string; images: Array<DeliveryImage & { reference_error?: string }> }
  >;
}

export interface QaReportData {
  failure_summary: QaFailureSummary | null;
  delivery_images: QaDeliveryImages | null;
  errors: { failure_summary?: string; delivery_images?: string };
}

export type QaReportPayload = StatePayload & { qa_report?: QaReportData };

export async function fetchState(releaseId: string): Promise<StatePayload> {
  return apiGet<StatePayload>(`/api/state?release_id=${encodeURIComponent(releaseId)}`);
}

export async function fetchQaReports(
  releaseId: string,
  compareId: string,
): Promise<QaReportsResponse> {
  const cmp = compareId ? `&compare_release_id=${encodeURIComponent(compareId)}` : "";
  return apiGet<QaReportsResponse>(
    `/api/qa/release-report?release_id=${encodeURIComponent(releaseId)}${cmp}`,
  );
}

export function useQaReport() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const selectedReleaseId = useUiStore((s) => s.selectedReleaseId);
  const setSelectedReleaseId = useUiStore((s) => s.setSelectedReleaseId);
  const { search } = useLocation();
  const subtab = qaPaneFromSearch(search);

  const { data, isFetching, dataUpdatedAt, refetch, error } = useQuery<QaReportPayload>({
    queryKey:
      subtab === "mark"
        ? queryKeys.qaReport.detail(user, selectedReleaseId)
        : queryKeys.state.summary(user, selectedReleaseId),
    queryFn: () =>
      subtab === "mark"
        ? apiGet<QaReportPayload>(
            `/api/qa/report?release_id=${encodeURIComponent(selectedReleaseId)}`,
          )
        : fetchState(selectedReleaseId),
    enabled: !!user && (subtab === "mark" || !!selectedReleaseId),
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: "always",
  });

  useEffect(() => {
    if (data?.release?.id && !selectedReleaseId) {
      if (subtab === "mark") {
        queryClient.setQueryData(queryKeys.qaReport.detail(user, data.release.id), data);
      }
      setSelectedReleaseId(data.release.id);
    }
    if (data?.release?.id && subtab !== "mark") {
      queryClient.setQueryData(queryKeys.state.summary(user, data.release.id), data);
    }
  }, [data, selectedReleaseId, setSelectedReleaseId, queryClient, subtab, user]);

  function handleRefresh() {
    void refetch();
    if (subtab === "mark") {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.state.summary(user, selectedReleaseId),
        refetchType: "none",
      });
    }
    if (subtab === "report") {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.qaTestResults.root(user, selectedReleaseId),
      });
    }
  }

  return {
    user,
    subtab,
    selectedReleaseId,
    setSelectedReleaseId,
    data,
    isFetching,
    dataUpdatedAt,
    refetch,
    error,
    handleRefresh,
  };
}
