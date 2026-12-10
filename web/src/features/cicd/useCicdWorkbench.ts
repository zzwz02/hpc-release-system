import { useCallback, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "../../api/AuthContext";
import { queryKeys } from "../../api/queryKeys";
import { can } from "../../lib/accessControl";
import type { CicdRequest } from "../../types";
import {
  fetchCicdConfig,
  fetchCicdDeliveries,
  fetchCicdNotifications,
  fetchCicdRequests,
  fetchCicdTasks,
  markCicdVisited,
} from "./cicdApi";

export type SubPane =
  | "info"
  | "recent"
  | "pending"
  | "delivery"
  | "release-gate"
  | "known-faults"
  | "delivered";

export function useCicdWorkbench() {
  const { user } = useAuth();
  const queryClient = useQueryClient();

  const role = user?.role ?? "";
  const username = user?.username ?? "";

  const canApprove = can(role, "cicd.request.approve");
  const canDelivery = can(role, "cicd.delivery.confirm");

  const isSPD = can(role, "cicd.delivery.return") && !canApprove;
  const availablePanes: SubPane[] =
    role === "Owner"
      ? ["recent"]
      : isSPD
        ? ["info", "delivery", "delivered", "release-gate"]
        : canDelivery
          ? ["info", "recent", "pending", "delivery", "delivered", "release-gate"]
          : ["info", "recent", "pending", "release-gate"];
  if (["RM", "Owner", "SPD"].includes(role)) availablePanes.push("known-faults");

  const defaultPane = isSPD ? "delivery" : availablePanes[0];
  const [selectedPane, setActivePane] = useState<SubPane>(defaultPane);
  const activePane = availablePanes.includes(selectedPane) ? selectedPane : defaultPane;

  const [approveReq, setApproveReq] = useState<CicdRequest | null>(null);
  const [historyTaskId, setHistoryTaskId] = useState<string | null>(null);
  const [detailReq, setDetailReq] = useState<CicdRequest | null>(null);
  const [recentSinceDays, setRecentSinceDays] = useState(30);
  const [recentOnlyMine, setRecentOnlyMine] = useState(role === "Owner");
  const [pendingBadge, setPendingBadge] = useState(0);
  const [deliveryBadge, setDeliveryBadge] = useState(0);

  const { data: configData } = useQuery({
    queryKey: queryKeys.cicd.config(user),
    queryFn: fetchCicdConfig,
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  const {
    data: tasksData,
    isLoading: tasksLoading,
    isFetching,
    error: tasksError,
    dataUpdatedAt,
    refetch: refetchTasks,
  } = useQuery({
    queryKey: queryKeys.cicd.tasks(user),
    queryFn: () => fetchCicdTasks(),
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  const recentRequests = useQuery({
    queryKey: queryKeys.cicd.recentRequests(user, recentSinceDays, recentOnlyMine),
    queryFn: () => fetchCicdRequests({ sinceDays: recentSinceDays, onlyMine: recentOnlyMine }),
    enabled: activePane === "recent",
    staleTime: 0,
    refetchOnMount: true,
  });
  const { refetch: refetchRecentRequests } = recentRequests;

  const { data: notifData, refetch: refetchNotif } = useQuery({
    queryKey: queryKeys.notifications.cicd(user),
    queryFn: fetchCicdNotifications,
    staleTime: Infinity,
    refetchInterval: 1000,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchOnMount: true,
  });

  const { data: pendingCountData } = useQuery({
    queryKey: queryKeys.cicd.pendingRequestsCount(user),
    queryFn: () => fetchCicdRequests({ status: "pending" }),
    enabled: availablePanes.includes("pending"),
    staleTime: 0,
    refetchInterval: 1000,
    refetchOnMount: true,
  });

  const { data: deliveryCountData } = useQuery({
    queryKey: queryKeys.cicd.deliveriesPendingCount(user),
    queryFn: () => fetchCicdDeliveries(isSPD ? "pending" : "pending_or_returned"),
    enabled: availablePanes.includes("delivery"),
    staleTime: 0,
    refetchInterval: 1000,
    refetchOnMount: true,
  });

  useEffect(() => {
    void markCicdVisited();
    void queryClient.invalidateQueries({ queryKey: queryKeys.notifications.cicd(user) });
  }, [queryClient, user]);

  const tasks = tasksData?.tasks ?? [];
  const jiraBrowseUrl = configData?.jira_browse_url ?? "";
  const notifCount = notifData?.count ?? 0;

  useEffect(() => {
    const pending = pendingCountData?.requests ?? [];
    setPendingBadge(
      canApprove ? pending.length : pending.filter((r) => r.submitter === username).length,
    );
  }, [pendingCountData, canApprove, username]);

  useEffect(() => {
    setDeliveryBadge((deliveryCountData?.deliveries ?? []).length);
  }, [deliveryCountData]);

  const handleRefresh = useCallback(() => {
    if (activePane === "recent") void refetchRecentRequests();
    void refetchTasks();
    void refetchNotif();
  }, [activePane, refetchRecentRequests, refetchTasks, refetchNotif]);

  function handleMutated() {
    void refetchTasks();
    void refetchNotif();
    void queryClient.invalidateQueries({ queryKey: queryKeys.cicd.requestsRoot(user) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.cicd.deliveriesRoot(user) });
  }

  return {
    user,
    role,
    username,
    canApprove,
    availablePanes,
    activePane,
    setActivePane,
    approveReq,
    setApproveReq,
    historyTaskId,
    setHistoryTaskId,
    detailReq,
    setDetailReq,
    recentSinceDays,
    setRecentSinceDays,
    recentOnlyMine,
    setRecentOnlyMine,
    pendingBadge,
    setPendingBadge,
    deliveryBadge,
    setDeliveryBadge,
    tasks,
    tasksLoading,
    isFetching,
    tasksError,
    dataUpdatedAt,
    recentRequests,
    jiraBrowseUrl,
    notifCount,
    handleRefresh,
    handleMutated,
  };
}
