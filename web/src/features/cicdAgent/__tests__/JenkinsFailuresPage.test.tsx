import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAuth } from "../../../api/AuthContext";
import { apiGet, apiPost } from "../../../api/http";
import { JenkinsFailuresPage } from "../JenkinsFailuresPage";
import type { FailureRecordDetail } from "../cicdAgentApi";

vi.mock("../../../api/http", () => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}));

vi.mock("../../../api/AuthContext", () => ({
  useAuth: vi.fn(),
}));

const failureRecord = {
  id: 101,
  job_name: "Hpc_App_Release",
  build_number: 88,
  build_url: "http://jenkins.example/job/Hpc_App_Release/88/",
  failed_stage: "build",
  normalized_stage: "build_image",
  job_type: "release",
  maca_project: "mxgpu",
  maca_version: "maca-3.1",
  chip: "C500",
  owner_role: "DevOps",
  code_owner: "alice",
  owner_account: "bob",
  official_name: "HPCG",
  app_version: "1.0",
  git_url: "hpc/hpcg",
  git_branch: "main",
  matched_rule_id: "BUILD_IMAGE_PUSH",
  reason_summary: "镜像推送失败",
  key_error_snippet: "denied: requested access to the resource is denied",
  action_suggestion: "检查镜像仓库权限",
  route_reason: "命中 build image push 规则",
  final_owner_account: null,
  final_owner_role: null,
  final_reason_summary: null,
  final_action_suggestion: null,
  responsibility_status: "ai_suggested",
  responsibility_status_label: "AI建议",
  responsibility_updated_by: null,
  responsibility_updated_at: null,
  responsibility_note: null,
  effective_owner_account: "bob",
  effective_owner_role: "DevOps",
  effective_reason_summary: "镜像推送失败",
  effective_action_suggestion: "检查镜像仓库权限",
  responsibility_events: [],
  created_at: "2026-09-04T12:00:00",
};

function renderPage(route = "/jenkins-failures", role = "RM") {
  vi.mocked(useAuth).mockReturnValue({
    user: { username: "alice", display_name: "Alice", role },
    ldapStatus: { enabled: false, uri: "" },
    login: vi.fn(),
    logout: vi.fn(),
    clearUser: vi.fn(),
  } as unknown as ReturnType<typeof useAuth>);

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[route]}>
        <JenkinsFailuresPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("JenkinsFailuresPage", () => {
  let currentRecord: typeof failureRecord & Pick<FailureRecordDetail, "repro_review_state" | "pending_rm_review" | "record_source" | "test_summary" | "build_type"> = failureRecord;

  function latestQuery(endpoint = "/api/cicd-agent/failures") {
    const calls = vi.mocked(apiGet).mock.calls.filter(([path]) => path.startsWith(`${endpoint}?`));
    return new URL(calls[calls.length - 1]?.[0] ?? "/", "http://localhost").searchParams;
  }

  afterEach(() => vi.useRealTimers());

  it.each([
    ["master", "day", "2026-09-04"],
    ["release", "version", "maca-3.1"],
  ])("links %s failures to the app across all owners", async (mode, field, value) => {
    currentRecord = { ...failureRecord, build_type: mode, code_owner: "someone_else" };
    renderPage("/jenkins-failures", "Owner");
    await userEvent.click(await screen.findByRole("button", { name: "查看详情" }));
    const link = await screen.findByRole("link", { name: "查看 CICD覆盖率" });
    const url = new URL((link as HTMLAnchorElement).href);
    expect(url.pathname).toBe("/coverage");
    expect(Object.fromEntries(url.searchParams)).toEqual({ mode, scope: "all", q: "HPCG", [field]: value });
  });

  it("lets the build Code Owner select a record and report JIRA from details", async () => {
    currentRecord = { ...failureRecord, record_source: "pipeline_diagnosis" };
    renderPage("/jenkins-failures", "Owner");
    const checkbox = await screen.findByRole("checkbox", { name: "选择记录 #101" });
    expect(checkbox).toBeEnabled();
    await userEvent.click(checkbox);
    expect(screen.getByRole("button", { name: "上报 JIRA 故障 / 我的规则" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "查看详情" }));
    expect(within(screen.getByRole("dialog")).getByRole("button", { name: "上报 JIRA 故障" })).toBeEnabled();
  });

  it.each([
    [{ code_owner: "someone_else" }, "仅当前记录的 Code Owner 可上报 JIRA 故障"],
    [{ record_source: "release_gate" as const }, "Release 准入记录不支持上报 JIRA 故障"],
  ])("explains why owner JIRA selection is disabled: %o", async (changes, reason) => {
    currentRecord = { ...failureRecord, record_source: "pipeline_diagnosis", ...changes };
    renderPage("/jenkins-failures", "Owner");
    const checkbox = await screen.findByRole("checkbox", { name: "选择记录 #101" });
    expect(checkbox).toBeDisabled();
    expect(checkbox.closest("td")).toHaveAttribute("title", reason);
    await userEvent.click(screen.getByRole("button", { name: "查看详情" }));
    expect(within(screen.getByRole("dialog")).queryByRole("button", { name: "上报 JIRA 故障" })).not.toBeInTheDocument();
  });

  it("release gate records use rule labels and cannot start a repro", async () => {
    currentRecord = { ...failureRecord, record_source: "release_gate", normalized_stage: "release admission" };
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "查看详情" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("发布准入规则分配")).toBeInTheDocument();
    expect(within(dialog).queryByText("AI建议")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "失败分析" })).not.toBeInTheDocument();
  });

  it("shows a single build with ECC case groups and rule-assigned responsibility", async () => {
    currentRecord = {...failureRecord, record_source: "test_case_result", normalized_stage: "test case results",
      test_summary: {total: 2, counts: {Failed: 1, Timeout: 1}, expected_ecc_states: ["ON", "OFF"],
        reported_ecc_states: ["ON", "OFF"], groups: ["ON", "OFF"].map(ecc_state => ({
          ecc_state, chip: "c500", arch: "amd64", platform: "ub24_x86", image_alias: "default",
          maca_version: "20261103-883", total: 1, counts: {Passed: 0, Failed: 1, Timeout: 0, Aborted: 0, CANCEL: 0},
          cases: [{name: `unit-${ecc_state}`, status: "Failed", duration: "00:00:10", image: "registry/app:version", image_digest: "sha256:example"}],
        }))}};
    renderPage();
    await userEvent.click(await screen.findByRole("button", {name: "查看详情"}));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("测试结果规则分配")).toBeInTheDocument();
    expect(within(dialog).queryByText("AI建议")).not.toBeInTheDocument();
    await userEvent.click(within(dialog).getByText("ECC ON · c500 · ub24_x86 · default"));
    expect(within(dialog).getByText("unit-ON")).toBeVisible();
    expect(within(dialog).queryByRole("button", {name: "失败分析"})).not.toBeInTheDocument();
    expect(within(dialog).getByText("MACA_VERSION（镜像版本）")).toBeInTheDocument();
    const saved = {
      status: "analyzed", summary: "用例进程发生段错误", uncertainty: "尚无调用栈",
      archive_status: "complete", evidence_source: "archive", archived_at: "2026-12-10T12:47:08",
      analyzed_at: "2026-12-14T09:00:00",
      binding: { platform: "ub24_x86", ecc_state: "ON", agent_host: "test-5", step_id: "613",
        step_log_url: "https://jenkins.example/step/613" },
      evidence: [{ line: 12, text: "Segmentation fault" }], log_excerpt: [],
    };
    vi.mocked(apiPost).mockImplementationOnce(async () => {
      const summary = currentRecord.test_summary!;
      currentRecord = { ...currentRecord, test_summary: { ...summary, groups: summary.groups.map((group) =>
        group.ecc_state === "ON"
          ? { ...group, cases: group.cases.map((testCase) => ({ ...testCase, analyzed_at: saved.analyzed_at })) }
          : group,
      ) } };
      return saved;
    });
    const failedRow = within(dialog).getByRole("row", { name: /unit-ON/ });
    await userEvent.click(within(failedRow).getByRole("button", { name: "分析此用例" }));
    const analysis = await within(dialog).findByRole("region", { name: "用例日志分析" });
    expect(await within(analysis).findByText("用例进程发生段错误")).toBeVisible();
    expect(within(analysis).getByText(/已归档/)).toBeVisible();
    expect(within(analysis).getByText(/Segmentation fault/)).toBeVisible();
    expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/failures/101/test-case-analysis", {
      name: "unit-ON", ecc_state: "ON", chip: "c500", arch: "amd64",
      platform: "ub24_x86", image_alias: "default", image: "registry/app:version",
    });
    expect(within(analysis).getByText(/分析于 2026-12-14 09:00:00/)).toBeVisible();
    await userEvent.click(within(dialog).getByRole("button", { name: /^关闭$/ }));
    await userEvent.click(await screen.findByRole("button", { name: "查看详情" }));
    const reopened = screen.getByRole("dialog");
    await userEvent.click(within(reopened).getByText("ECC ON · c500 · ub24_x86 · default"));
    const oldRow = within(reopened).getByRole("row", { name: /unit-ON/ });
    vi.mocked(apiPost).mockResolvedValueOnce({ ...saved, has_new_evidence: true });
    await userEvent.click(within(oldRow).getByRole("button", { name: "查看分析" }));
    expect(await within(reopened).findByText("有新证据，可重新分析。当前显示上次结论。")).toBeVisible();
    expect(vi.mocked(apiPost).mock.calls.at(-1)?.[1]).not.toHaveProperty("reanalyze");

    vi.mocked(apiPost).mockResolvedValueOnce({ ...saved, summary: "新证据确认了段错误" });
    await userEvent.click(within(reopened).getByRole("button", { name: "重新分析" }));
    expect(await within(reopened).findByText("新证据确认了段错误")).toBeVisible();
    expect(vi.mocked(apiPost).mock.calls.at(-1)?.[1]).toHaveProperty("reanalyze", true);
  });

  beforeEach(() => {
    vi.clearAllMocks();
    currentRecord = failureRecord;
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path === "/api/cicd-agent/failure-notifications/preferences") {
        return { account: "alice", enabled: false, send_time: "09:45", timezone: "Asia/Shanghai" };
      }
      if (path === "/api/state") {
        return {
          user_display_names: {
            alice: "Alice",
            bob: "Bob",
            m00930: "SPD Config",
          },
        };
      }
      if (path.startsWith("/api/cicd-agent/failures/filter-options")) {
        return {
          job_types: ["release"],
          stages: ["build_image"],
          owner_roles: ["DevOps"],
          owners: [{ code_owner: "alice" }],
          owner_accounts: ["bob"],
          git_urls: ["hpc/hpcg"],
          git_branches: ["main"],
          maca_projects: ["mxgpu"],
          maca_versions: ["maca-3.1"],
          arches: [],
          chips: ["C500"],
          failure_categories: [],
          matched_rule_ids: ["BUILD_IMAGE_PUSH"],
          notification_statuses: [],
          confidences: [],
          responsibility_statuses: ["ai_suggested", "disputed", "corrected"],
          job_names: ["Hpc_App_Release"],
        };
      }
      if (path.startsWith("/api/cicd-agent/failures/summary")) {
        return {
          group_by: "owner_role",
          total_records: 1,
          groups: [
            {
              group: "DevOps",
              failure_count: 1,
              job_count: 1,
              project_count: 1,
              human_review_count: 0,
            },
          ],
        };
      }
      if (path === "/api/cicd-agent/failures/101/repro-tasks") {
        return { tasks: [], enabled: true, worker_online: true };
      }
      if (path === "/api/cicd-agent/failures/101") {
        return currentRecord;
      }
      if (path.startsWith("/api/cicd-agent/failures")) {
        return {
          page: 1,
          page_size: 20,
          total: 1,
          total_pages: 1,
          pending_rm_review_count: 3,
          pending_repro_update_count: 2,
          records: [currentRecord],
        };
      }
      throw new Error(`Unhandled apiGet path: ${path}`);
    });
    vi.mocked(apiPost).mockImplementation(async (path: string, body: unknown) => {
      if (path === "/api/cicd-agent/failures/101/repro-tasks") {
        return { id: "a".repeat(32), status: "queued" };
      }
      if (path === "/api/cicd-agent/failures/101/responsibility-feedback") {
        return {
          record: {
            ...failureRecord,
            responsibility_status: "disputed",
            responsibility_status_label: "有争议",
            responsibility_note: (body as { reason?: string }).reason,
          },
        };
      }
      if (path === "/api/cicd-agent/failures/101/responsibility-resolution") {
        const payload = body as {
          final_owner_account?: string;
          final_owner_role?: string;
          final_reason_summary?: string;
          final_action_suggestion?: string;
        };
        return {
          record: {
            ...failureRecord,
            responsibility_status: "corrected",
            responsibility_status_label: "已修正",
            final_owner_account: payload.final_owner_account,
            final_owner_role: payload.final_owner_role,
            final_reason_summary: payload.final_reason_summary,
            final_action_suggestion: payload.final_action_suggestion,
            effective_owner_account: payload.final_owner_account,
            effective_owner_role: payload.final_owner_role,
            effective_reason_summary: payload.final_reason_summary,
            effective_action_suggestion: payload.final_action_suggestion,
          },
        };
      }
      throw new Error(`Unhandled apiPost path: ${path}`);
    });
  });

  it.each([
    [2026, 10, 26, "2026-10-20", "2026-10-26"],
    [2026, 1, 3, "2025-12-28", "2026-01-03"],
    [2024, 3, 2, "2024-02-25", "2024-03-02"],
  ])("defaults to seven calendar days through %s-%s-%s and the logged-in Code Owner", async (year, month, day, from, to) => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(year, month - 1, day, 12));
    renderPage("/jenkins-failures", "Owner");

    expect(screen.getByLabelText("开始时间")).toHaveValue(from);
    expect(screen.getByLabelText("结束时间")).toHaveValue(to);
    expect(screen.getByRole("checkbox", { name: "只看我的" })).toBeChecked();
    await waitFor(() => {
      for (const endpoint of ["/api/cicd-agent/failures", "/api/cicd-agent/failures/summary"]) {
        const query = latestQuery(endpoint);
        expect(query.get("date_from")).toBe(from);
        expect(query.get("date_to")).toBe(to);
        expect(query.get("code_owner")).toBe("alice");
      }
    });
  });

  it.each(["RM", "SPD"])("defaults %s to all owners and allows selecting only mine", async role => {
    renderPage("/jenkins-failures", role);
    const toggle = screen.getByRole("checkbox", { name: "只看我的" });
    expect(toggle).not.toBeChecked();
    await screen.findByRole("table");
    for (const endpoint of ["/api/cicd-agent/failures", "/api/cicd-agent/failures/summary"]) {
      expect(latestQuery(endpoint).has("code_owner")).toBe(false);
    }
    await userEvent.click(toggle);
    await waitFor(() => expect(latestQuery().get("code_owner")).toBe("alice"));
  });

  it("resets SPD to all owners in the latest seven days", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 10, 3, 12));
    renderPage("/jenkins-failures?date_from=2026-10-01&date_to=2026-10-23&code_owner=alice", "SPD");
    const toggle = screen.getByRole("checkbox", { name: "只看我的" });
    expect(toggle).toBeChecked();
    await screen.findByRole("table");
    await userEvent.click(screen.getByRole("button", { name: "重置" }));
    expect(toggle).not.toBeChecked();
    expect(screen.getByLabelText("开始时间")).toHaveValue("2026-10-28");
    expect(screen.getByLabelText("结束时间")).toHaveValue("2026-11-03");
    await waitFor(() => {
      for (const endpoint of ["/api/cicd-agent/failures", "/api/cicd-agent/failures/summary"]) {
        expect(latestQuery(endpoint).has("code_owner")).toBe(false);
        expect(latestQuery(endpoint).get("date_from")).toBe("2026-10-28");
        expect(latestQuery(endpoint).get("date_to")).toBe("2026-11-03");
      }
    });
  });

  it("reapplies defaults when the same account changes from Owner to SPD", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const tree = () => <QueryClientProvider client={client}><MemoryRouter>
      <JenkinsFailuresPage />
    </MemoryRouter></QueryClientProvider>;
    const auth = { user: { username: "alice", role: "Owner" } } as ReturnType<typeof useAuth>;
    vi.mocked(useAuth).mockReturnValue(auth);
    const view = render(tree());
    await waitFor(() => expect(latestQuery().get("code_owner")).toBe("alice"));
    vi.mocked(useAuth).mockReturnValue({ ...auth, user: { ...auth.user!, role: "SPD" } });
    view.rerender(tree());
    await waitFor(() => {
      expect(screen.getByRole("checkbox", { name: "只看我的" })).not.toBeChecked();
      expect(latestQuery().has("code_owner")).toBe(false);
    });
  });

  it("keeps the personal filter off after unchecking and refreshing", async () => {
    renderPage("/jenkins-failures?date_from=2026-10-01&date_to=2026-10-23", "Owner");
    const toggle = screen.getByRole("checkbox", { name: "只看我的" });
    await screen.findByRole("table");
    await userEvent.click(toggle);
    await userEvent.click(screen.getByRole("button", { name: "刷新" }));

    await waitFor(() => {
      expect(toggle).not.toBeChecked();
      for (const endpoint of ["/api/cicd-agent/failures", "/api/cicd-agent/failures/summary"]) {
        const query = latestQuery(endpoint);
        expect(query.has("code_owner")).toBe(false);
        expect(query.get("date_from")).toBe("2026-10-01");
        expect(query.get("date_to")).toBe("2026-10-23");
      }
    });
  });

  it("resets a linked RM review to the all-owner seven-day defaults", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 9, 26, 12));
    renderPage("/jenkins-failures?date_from=2026-10-01&date_to=2026-10-23&pending_rm_review=true");
    await screen.findByRole("table");
    await userEvent.click(screen.getByRole("button", { name: "重置" }));

    expect(screen.getByLabelText("开始时间")).toHaveValue("2026-10-20");
    expect(screen.getByLabelText("结束时间")).toHaveValue("2026-10-26");
    expect(screen.getByRole("checkbox", { name: "只看我的" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: /只看有构建分析记录/ })).not.toBeChecked();
    expect(screen.queryByRole("button", { name: "取消待更新筛选" })).not.toBeInTheDocument();
    await waitFor(() => {
      expect(latestQuery().has("code_owner")).toBe(false);
      expect(latestQuery().has("pending_rm_review")).toBe(false);
    });
  });

  it.each([
    ["RM", "code_owner"], ["RM", "owner_account"], ["SPD", "code_owner"], ["SPD", "owner_account"],
  ])("respects an explicit link for %s with %s instead of adding the personal default", async (role, field) => {
    renderPage(`/jenkins-failures?${field}=bob`, role);
    expect(screen.getByRole("checkbox", { name: "只看我的" })).not.toBeChecked();
    await waitFor(() => {
      expect(latestQuery().get(field)).toBe("bob");
      if (field === "owner_account") expect(latestQuery().has("code_owner")).toBe(false);
    });
  });

  it("filters all repro records while preserving my owner, dates and summary scope", async () => {
    renderPage("/jenkins-failures?date_from=2026-10-01&date_to=2026-10-23");
    const toggle = await screen.findByRole("checkbox", { name: /只看有构建分析记录/ });
    await userEvent.click(screen.getByRole("checkbox", { name: "只看我的" }));
    expect(screen.getByRole("checkbox", { name: "只看我的" })).toBeChecked();
    await waitFor(() => expect(toggle.closest("label")).toHaveTextContent("只看有构建分析记录（待更新 2）"));
    expect(screen.queryByRole("button", { name: /待更新 2/ })).not.toBeInTheDocument();
    await userEvent.click(toggle);
    expect(screen.getByRole("checkbox", { name: "只看我的" })).toBeChecked();
    await waitFor(() => {
      for (const endpoint of ["/api/cicd-agent/failures", "/api/cicd-agent/failures/summary"]) {
        const query = latestQuery(endpoint);
        expect(query.get("has_repro")).toBe("true");
        expect(query.get("code_owner")).toBe("alice");
        expect(query.get("date_from")).toBe("2026-10-01");
        expect(query.get("date_to")).toBe("2026-10-23");
        expect(query.has("pending_rm_review")).toBe(false);
      }
    });
    await userEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "刷新" }));
    await waitFor(() => expect(latestQuery().has("has_repro")).toBe(false));
    expect(apiPost).not.toHaveBeenCalled();
  });

  it.each(["Owner", "SPD", "RM"])("restores all repro history from a link for %s", async role => {
    renderPage("/jenkins-failures?has_repro=true", role);
    expect(screen.getByRole("checkbox", { name: /只看有构建分析记录/ })).toBeChecked();
    await waitFor(() => {
      expect(latestQuery().get("has_repro")).toBe("true");
      expect(latestQuery().get("code_owner")).toBe(role === "Owner" ? "alice" : null);
    });
    await userEvent.click(screen.getByRole("button", { name: "重置" }));
    expect(screen.getByRole("checkbox", { name: /只看有构建分析记录/ })).not.toBeChecked();
  });

  it("preserves old pending links with a removable filter, without pretending they show all repros", async () => {
    renderPage("/jenkins-failures?pending_rm_review=true");
    expect(screen.getByRole("checkbox", { name: /只看有构建分析记录/ })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "只看我的" })).not.toBeChecked();
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith(expect.stringMatching(/failures\?.*pending_rm_review=true/)));
    await userEvent.click(screen.getByRole("button", { name: "取消待更新筛选" }));
    await waitFor(() => expect(latestQuery().has("pending_rm_review")).toBe(false));
  });

  it("allows SPD to query its backend-scoped pending work from a copied URL", async () => {
    renderPage("/jenkins-failures?pending_rm_review=true", "SPD");
    await screen.findByRole("table");
    expect(screen.getByRole("button", { name: "取消待更新筛选" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "只看我的" })).not.toBeChecked();
    expect(latestQuery().has("code_owner")).toBe(false);
    expect(latestQuery().get("pending_rm_review")).toBe("true");
  });

  it("keeps feedback-only disputes accessible through responsibility status", async () => {
    renderPage();
    await screen.findByRole("option", { name: "有争议" });
    await userEvent.selectOptions(screen.getByLabelText("认定状态"), "disputed");
    await waitFor(() => {
      expect(latestQuery().get("responsibility_status")).toBe("disputed");
      expect(latestQuery().has("has_repro")).toBe(false);
    });
  });

  it.each([
    ["none", "失败分析"], ["running", "分析中"], ["pending_review", "待更新责任"],
    ["reviewed", "已处理"], ["exception", "分析异常"], ["stale", "历史分析"], ["cancelled", "分析已取消"],
  ] as const)("uses the latest %s state on the existing action button", async (state, label) => {
    currentRecord = { ...failureRecord, repro_review_state: state };
    renderPage();
    const button = await screen.findByRole("button", { name: label });
    expect(button).toHaveClass(`review-${state}`);
    expect(button).toHaveAttribute("title");
    await userEvent.click(button);
    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    expect(within(dialog).getByRole("region", { name: "失败分析" })).toBeInTheDocument();
    expect(apiPost).not.toHaveBeenCalled();
  });

  it("opens existing feedback without starting a new feedback form", async () => {
    currentRecord = { ...failureRecord, responsibility_status: "disputed", repro_review_state: "pending_review" };
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "有争议" }));
    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    expect(dialog).toHaveTextContent("反馈建议责任人");
    expect(dialog).toHaveTextContent("命中 build image push 规则");
    expect(within(dialog).queryByLabelText("反馈原因")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("region", { name: "失败分析" })).not.toBeInTheDocument();
    expect(apiPost).not.toHaveBeenCalled();
  });

  it.each([
    ["Code Owner", "build_image", "build", "ai_suggested"],
    ["DevOps", "build image", "build", "ai_suggested"],
    ["DevOps", "build_image", "build", "confirmed"],
    ["DevOps", "", "build_image", "corrected"],
    ["Unresolved", "build image", "build", "unresolved"],
  ])("shows both reconsideration entries for %s / %s / %s / %s", async (owner_role, normalized_stage, failed_stage, responsibility_status) => {
    currentRecord = { ...failureRecord, owner_role, normalized_stage, failed_stage, responsibility_status };
    renderPage();
    const table = await screen.findByRole("table");
    expect(await within(table).findByRole("button", { name: "失败分析" })).toBeInTheDocument();
    await userEvent.click(within(table).getByRole("button", { name: "查看详情" }));
    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    await userEvent.click(within(dialog).getByRole("button", { name: "失败分析" }));
    expect(await within(dialog).findByLabelText("分析原因")).toBeInTheDocument();
    expect(apiPost).not.toHaveBeenCalled();
  });

  it("lets SPD submit reconsideration for a DevOps record without RM actions", async () => {
    renderPage("/jenkins-failures", "SPD");
    await userEvent.click(await screen.findByRole("button", { name: "失败分析" }));
    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    await userEvent.type(await within(dialog).findByLabelText("分析原因"), "请复核是否为业务依赖问题");
    await userEvent.click(within(dialog).getByRole("button", { name: "提交分析" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(
      "/api/cicd-agent/failures/101/repro-tasks", { reason: "请复核是否为业务依赖问题" },
    ));
    expect(apiPost).toHaveBeenCalledTimes(1);
    expect(within(dialog).queryByRole("button", { name: "处理责任" })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "带入责任处理" })).not.toBeInTheDocument();
  });

  it.each(["Owner", "SPD"])("does not grant unrelated %s users reconsideration permission", async (role) => {
    currentRecord = { ...failureRecord, code_owner: "other", owner_account: "bob", effective_owner_account: "bob" };
    renderPage("/jenkins-failures", role);
    const table = await screen.findByRole("table");
    const details = await within(table).findByRole("button", { name: "查看详情" });
    expect(within(table).queryByRole("button", { name: "失败分析" })).not.toBeInTheDocument();
    await userEvent.click(details);
    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    await userEvent.click(within(dialog).getByRole("button", { name: "失败分析" }));
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith("/api/cicd-agent/failures/101/repro-tasks"));
    expect(within(dialog).queryByLabelText("分析原因")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "带入责任处理" })).not.toBeInTheDocument();
  });

  it.each(["Owner", "SPD"])("lets a related %s user adopt the report without unrestricted manual resolution", async (role) => {
    if (role === "SPD") currentRecord = { ...failureRecord, code_owner: "other", owner_account: "alice", effective_owner_account: "alice" };
    const original = vi.mocked(apiGet).getMockImplementation()!;
    vi.mocked(apiGet).mockImplementation(async (path) => path.endsWith("/repro-tasks") ? {
      enabled: true, tasks: [{ id: "a".repeat(32), failure_id: 101, requested_by: "alice", reason: "复核",
        created_at: "2026-11-16T10:00:00", status: "completed", stale: false, resolved_by: null, adoptable: true,
        history: [], report: { outcome: "historical_log_confirmed", builds: [], patches: [],
          suggested_owner_account: "m00930", diagnosis: { suggested_role: "DevOps", summary: "代理超时",
            responsibility_reason: "失败步骤的代理无响应", action_suggestion: "恢复代理连通性", limitations: [] } } }],
    } : original(path));
    renderPage("/jenkins-failures", role);
    await userEvent.click(await screen.findByRole("button", { name: "失败分析" }));
    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    expect(within(dialog).queryByRole("button", { name: "处理责任" })).not.toBeInTheDocument();
    await userEvent.click(await within(dialog).findByRole("button", { name: "带入责任处理" }));
    expect(within(dialog).getByLabelText("处理方式")).toBeDisabled();
    expect(within(dialog).getByLabelText("最终责任归属")).toBeDisabled();
    expect(within(dialog).getByLabelText("最终原因摘要")).toHaveAttribute("readonly");
    await userEvent.click(within(dialog).getByRole("button", { name: "保存处理" }));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/failures/101/responsibility-resolution",
      expect.objectContaining({ action: "correct", source_repro_task_id: "a".repeat(32),
        final_owner_role: "DevOps", final_owner_account: "m00930", final_reason_summary: "代理超时" })));
  });

  it("does not offer reconsideration for other stages", async () => {
    currentRecord = { ...failureRecord, normalized_stage: "install maca" };
    renderPage();
    const table = await screen.findByRole("table");
    expect(within(table).queryByRole("button", { name: "失败分析" })).not.toBeInTheDocument();
    await userEvent.click(await within(table).findByRole("button", { name: "查看详情" }));
    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    expect(within(dialog).queryByRole("button", { name: "失败分析" })).not.toBeInTheDocument();
    expect(apiPost).not.toHaveBeenCalled();
  });

  it("uses date filters from email link query params", async () => {
    renderPage("/jenkins-failures?date_from=2026-08-31&date_to=2026-09-06", "Owner");

    expect(screen.getByLabelText("开始时间")).toHaveValue("2026-08-31");
    expect(screen.getByLabelText("结束时间")).toHaveValue("2026-09-06");
    expect(screen.getByRole("checkbox", { name: "只看我的" })).toBeChecked();

    await waitFor(() => {
      expect(apiGet).toHaveBeenCalledWith(
        expect.stringContaining("/api/cicd-agent/failures?date_from=2026-08-31&date_to=2026-09-06"),
      );
      expect(apiGet).toHaveBeenCalledWith(
        expect.stringContaining(
          "/api/cicd-agent/failures/filter-options?date_from=2026-08-31&date_to=2026-09-06",
        ),
      );
    });
  });

  it("opens the failure linked from a personal notification without the personal Code Owner filter", async () => {
    renderPage("/jenkins-failures?date_from=2026-10-25&date_to=2026-10-25&owner_account=bob&owner_role=Code%20Owner&failure_id=101");
    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    await waitFor(() => expect(dialog).toHaveTextContent("Hpc_App_Release #88"));
    expect(screen.getByRole("checkbox", { name: "只看我的" })).not.toBeChecked();
    await waitFor(() => {
      expect(latestQuery().get("owner_account")).toBe("bob");
      expect(latestQuery().get("owner_role")).toBe("Code Owner");
      expect(latestQuery().has("code_owner")).toBe(false);
    });
    await userEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("dialog", { name: "记录详情" })).not.toBeInTheDocument();
  });

  it("opens failure detail in a dialog and closes it", async () => {
    renderPage();

    const table = await screen.findByRole("table");
    expect(within(table).queryByText("AI建议")).not.toBeInTheDocument();

    await userEvent.click(await screen.findByRole("button", { name: "查看详情" }));

    const dialog = await screen.findByRole("dialog", { name: "记录详情" });
    expect(dialog).toHaveTextContent("AI建议");
    expect(dialog).toHaveTextContent("Hpc_App_Release #88");
    expect(dialog).toHaveTextContent("镜像推送失败");
    expect(dialog).not.toHaveTextContent("命中 build image push 规则");

    await userEvent.click(screen.getByRole("button", { name: "责任链" }));

    expect(dialog).toHaveTextContent("命中 build image push 规则");

    await userEvent.click(screen.getByRole("button", { name: "关闭" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "记录详情" })).not.toBeInTheDocument();
    });
  });

  it("submits responsibility feedback from the detail dialog", async () => {
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "查看详情" }));
    await userEvent.click(screen.getByRole("button", { name: "责任反馈" }));
    await userEvent.selectOptions(screen.getByLabelText("建议责任归属"), "Code Owner");
    await userEvent.type(screen.getByLabelText("反馈原因"), "不是我的责任，日志指向业务脚本");
    await userEvent.type(screen.getByLabelText("证据/补充日志"), "make app failed");
    await userEvent.click(screen.getByRole("button", { name: "提交反馈" }));

    await waitFor(() => {
      expect(apiPost).toHaveBeenCalledWith(
        "/api/cicd-agent/failures/101/responsibility-feedback",
        expect.objectContaining({
          feedback_type: "owner_wrong",
          reason: "不是我的责任，日志指向业务脚本",
          suggested_owner_account: "alice",
          suggested_owner_role: "Code Owner",
          evidence: "make app failed",
        }),
      );
    });
  });

  it("lets RM correct the final owner from the detail dialog", async () => {
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "查看详情" }));
    await userEvent.click(screen.getByRole("button", { name: "处理责任" }));
    await userEvent.selectOptions(screen.getByLabelText("处理方式"), "correct");
    await userEvent.selectOptions(screen.getByLabelText("最终责任归属"), "Code Owner");
    await userEvent.type(screen.getByLabelText("最终原因摘要"), "业务脚本编译失败");
    await userEvent.type(screen.getByLabelText("最终处理建议"), "修复编译脚本");
    await userEvent.type(screen.getByLabelText("处理备注"), "RM 已确认");
    await userEvent.click(screen.getByRole("button", { name: "保存处理" }));

    await waitFor(() => {
      expect(apiPost).toHaveBeenCalledWith(
        "/api/cicd-agent/failures/101/responsibility-resolution",
        expect.objectContaining({
          action: "correct",
          final_owner_account: "alice",
          final_owner_role: "Code Owner",
          final_reason_summary: "业务脚本编译失败",
          final_action_suggestion: "修复编译脚本",
          note: "RM 已确认",
        }),
      );
    });
  });

  it("defaults RM resolution to the latest feedback suggestion", async () => {
    const disputedRecord = {
      ...failureRecord,
      responsibility_status: "disputed",
      responsibility_status_label: "有争议",
      responsibility_events: [
        {
          id: 1,
          failure_id: 101,
          event_type: "feedback_submitted",
          actor: "bob",
          actor_role: "Owner",
          from_status: "ai_suggested",
          to_status: "disputed",
          previous_owner_account: "bob",
          previous_owner_role: "DevOps",
          new_owner_account: "m00930",
          new_owner_role: "DevOps",
          feedback_type: "owner_wrong",
          suggested_owner_account: "m00930",
          suggested_owner_role: "DevOps",
          reason: "应该由 DevOps 处理",
          evidence: "",
          created_at: "2026-09-04T12:30:00",
        },
      ],
    };
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path === "/api/state") {
        return {
          user_display_names: {
            alice: "Alice",
            bob: "Bob",
            m00930: "SPD Config",
          },
        };
      }
      if (path.startsWith("/api/cicd-agent/failures/filter-options")) {
        return {
          job_types: ["release"],
          stages: ["build_image"],
          owner_roles: ["DevOps"],
          owners: [{ code_owner: "alice" }],
          owner_accounts: ["bob", "m00930"],
          git_urls: ["hpc/hpcg"],
          git_branches: ["main"],
          maca_projects: ["mxgpu"],
          maca_versions: ["maca-3.1"],
          arches: [],
          chips: ["C500"],
          failure_categories: [],
          matched_rule_ids: ["BUILD_IMAGE_PUSH"],
          notification_statuses: [],
          confidences: [],
          responsibility_statuses: ["ai_suggested", "disputed", "corrected"],
          job_names: ["Hpc_App_Release"],
        };
      }
      if (path.startsWith("/api/cicd-agent/failures/summary")) {
        return {
          group_by: "owner_role",
          total_records: 1,
          groups: [],
        };
      }
      if (path === "/api/cicd-agent/failures/101") {
        return disputedRecord;
      }
      if (path.startsWith("/api/cicd-agent/failures")) {
        return {
          page: 1,
          page_size: 20,
          total: 1,
          total_pages: 1,
          records: [disputedRecord],
        };
      }
      throw new Error(`Unhandled apiGet path: ${path}`);
    });

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "查看详情" }));
    await userEvent.click(screen.getByRole("button", { name: "处理责任" }));
    expect(screen.getByLabelText("处理方式")).toHaveValue("correct");
    expect(screen.getByLabelText("最终责任归属")).toHaveValue("DevOps");
    await userEvent.click(screen.getByRole("button", { name: "保存处理" }));

    await waitFor(() => {
      expect(apiPost).toHaveBeenCalledWith(
        "/api/cicd-agent/failures/101/responsibility-resolution",
        expect.objectContaining({
          action: "correct",
          final_owner_account: "m00930",
          final_owner_role: "DevOps",
        }),
      );
    });
  });
});
