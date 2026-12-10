import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "../AuthContext";
import { queryKeys } from "../queryKeys";
import * as authApi from "../auth";
import { useUiStore } from "../../store/uiStore";

vi.mock("../auth", () => ({
  fetchMe: vi.fn(),
  fetchLdapStatus: vi.fn(),
  loginLocal: vi.fn(),
  loginLdap: vi.fn(),
  logoutApi: vi.fn(),
}));

describe("queryKeys & AuthContext cache isolation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useUiStore.getState().resetForAccountChange();
    vi.mocked(authApi.fetchLdapStatus).mockResolvedValue({ enabled: false, uri: "" });
  });

  it("includes username and role on every authenticated query key and separates state variants", () => {
    const alice = { username: "alice", role: "Owner" };
    const bob = { username: "bob", role: "RM" };

    expect(queryKeys.state.summary(alice, "r1")).toEqual(["state", "alice", "Owner", "summary", "r1"]);
    expect(queryKeys.state.withActions(alice, "r1")).toEqual(["state", "alice", "Owner", "with-actions", "r1"]);
    expect(queryKeys.state.summary(alice, "r1")).not.toEqual(queryKeys.state.withActions(alice, "r1"));
    expect(queryKeys.state.summary(alice, "r1")).not.toEqual(queryKeys.state.summary(bob, "r1"));

    expect(queryKeys.qaReport.detail(alice, "r1")).toEqual(["qa-report", "alice", "Owner", "r1"]);
    expect(queryKeys.qaReports.list(alice, "r1", "r0")).toEqual(["qa-reports", "alice", "Owner", "r1", "r0"]);
    expect(queryKeys.qaTestCommands.byQuery(alice, "r1", "latest")).toEqual([
      "qa-test-commands",
      "alice",
      "Owner",
      "r1",
      "latest",
    ]);
    expect(queryKeys.qaTestResults.list(alice, "r1", "", {}, "all")).toEqual([
      "qa-test-results",
      "alice",
      "Owner",
      "r1",
      "",
      {},
      "all",
    ]);
    expect(queryKeys.dependencies.development(alice)).toEqual(["dependencies", "alice", "Owner", "development"]);
    expect(queryKeys.lookup.releases(alice)).toEqual(["lookup", "alice", "Owner", "releases"]);
    expect(queryKeys.cicd.tasks(alice)).toEqual(["cicd", "alice", "Owner", "tasks"]);
    expect(queryKeys.releaseGate.root(alice)).toEqual(["release-gate", "alice", "Owner"]);
    expect(queryKeys.cicdAgent.failureDetail(alice, 42, "active")).toEqual([
      "cicd-agent",
      "alice",
      "Owner",
      "failure-detail",
      42,
      "active",
    ]);
    expect(queryKeys.jiraAgent.conversation(alice, "jac_1")).toEqual([
      "jira-agent",
      "alice",
      "Owner",
      "conversation",
      "jac_1",
    ]);
    expect(queryKeys.jiraLearning.jobs(alice, "MC3-1")).toEqual([
      "jira-learning",
      "alice",
      "Owner",
      "jobs",
      "MC3-1",
    ]);
    expect(queryKeys.jiraTesting.cases(alice)).toEqual(["jira-testing", "alice", "Owner", "cases"]);
    expect(queryKeys.mcp.info(alice)).toEqual(["mcp", "alice", "Owner", "info"]);
    expect(queryKeys.weeklyReport.weeks(alice)).toEqual(["weekly-report", "alice", "Owner", "weeks"]);
    expect(queryKeys.autoWeeklyReport.reports(alice)).toEqual(["auto-weekly", "alice", "Owner", "reports"]);
    expect(queryKeys.wiki.articles(alice)).toEqual(["wiki", "alice", "Owner", "articles"]);
    expect(queryKeys.admin.users(alice)).toEqual(["admin", "alice", "Owner", "users"]);
    expect(queryKeys.notifications.cicd(alice)).toEqual(["notifications", "alice", "Owner", "cicd"]);
  });

  it("clears all cached queries and resets uiStore on login() and clearUser() (401)", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    vi.mocked(authApi.fetchMe)
      .mockResolvedValueOnce({ username: "alice", role: "Owner", display_name: "Alice" })
      .mockResolvedValueOnce({ username: "bob", role: "RM", display_name: "Bob" });
    vi.mocked(authApi.loginLocal).mockResolvedValueOnce(undefined);

    let ctx!: ReturnType<typeof useAuth>;
    function Probe() {
      ctx = useAuth();
      return null;
    }

    render(
      <QueryClientProvider client={client}>
        <AuthProvider>
          <Probe />
        </AuthProvider>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(ctx.user?.username).toBe("alice"));

    client.setQueryData(queryKeys.state.summary({ username: "alice", role: "Owner" }, "r1"), { ok: true });
    client.setQueryData(queryKeys.jiraAgent.handledIssues({ username: "alice", role: "Owner" }), { items: [] });
    useUiStore.getState().setSelectedReleaseId("r1");
    useUiStore.getState().setAppDetailDirty(true);
    useUiStore.getState().setWikiUi({ selectedId: "w1", mode: "edit" });

    await act(async () => {
      await ctx.login("bob", "secret", "local");
    });

    expect(ctx.user?.username).toBe("bob");
    expect(client.getQueryCache().getAll()).toHaveLength(0);
    expect(useUiStore.getState().selectedReleaseId).toBe("");
    expect(useUiStore.getState().appDetailDirty).toBe(false);
    expect(useUiStore.getState().wikiUi).toEqual({ selectedId: "", filter: "", mode: "list" });

    client.setQueryData(queryKeys.state.withActions({ username: "bob", role: "RM" }, "r2"), { ok: true });
    useUiStore.getState().setSelectedReleaseId("r2");
    useUiStore.getState().setQaEditMode(true);

    act(() => {
      ctx.clearUser();
    });

    expect(ctx.user).toBeUndefined();
    expect(client.getQueryCache().getAll()).toHaveLength(0);
    expect(useUiStore.getState().selectedReleaseId).toBe("");
    expect(useUiStore.getState().qaEditMode).toBe(false);
  });
});
