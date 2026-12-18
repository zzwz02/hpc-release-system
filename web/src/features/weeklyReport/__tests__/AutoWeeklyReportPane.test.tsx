import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useAuth } from "../../../api/AuthContext";
import { apiFetch, apiGet, apiGetText, apiPost, apiPostNdjson } from "../../../api/http";
import { confirmDialog } from "../../../lib/confirm";
import { AutoWeeklyReportPane } from "../AutoWeeklyReportPane";

vi.mock("../../../api/http", () => ({
  apiFetch: vi.fn(),
  apiGet: vi.fn(),
  apiGetText: vi.fn(),
  apiPost: vi.fn(),
  apiPostNdjson: vi.fn(),
}));

vi.mock("../../../api/AuthContext", () => ({
  useAuth: vi.fn(),
}));

vi.mock("../../../lib/confirm", () => ({
  confirmDialog: vi.fn(),
}));

const defaults = {
  group: "pde_hpc",
  since: "2026-12-06 00:00",
  until: "2026-12-10 12:40",
  report_date: "2026-12-11",
};

const schedule = {
  enabled: true,
  jira_group: "pde_hpc",
  weekday: 6,
  weekday_label: "周日",
  hour: 3,
  minute: 0,
  last_scheduled_report_date: "",
  last_triggered_at: "",
  last_job_id: "",
  last_status: "",
  last_error: "",
  updated_at: "",
  updated_by: "",
  next_run_at: "2026-12-13 03:00",
  next_report_date: "2026-12-11",
  next_window_since: "2026-12-06 00:00",
  next_window_until: "2026-12-13 03:00",
};

const checkpoint = {
  report_date: "2026-12-04",
  options: {
    group: "pde_hpc",
    since: "2026-11-29 00:00",
    until: "2026-12-06 03:00",
    report_date: "2026-12-04",
  },
  running: false,
  status: "failed" as const,
  stage: "正在按客户和 Epic 编写初稿",
  error: "在「正在按客户和 Epic 编写初稿」阶段失败：LLM 调用超过 300 秒，已断开连接",
  created_by: "zhawu",
  updated_by: "zhawu",
  created_at: "2026-12-09 18:00:00",
  updated_at: "2026-12-09 18:22:00",
  elapsed_seconds: 1320,
  llm: {
    calls: 135, finished: 134, sent_chars: 1700000, sent_tokens_est: 566666,
    received: 9591, reasoning: 47717, prompt_tokens: 592385, completion_tokens: 154523, usage_calls: 134,
  },
  progress: {
    evidence_ready: true,
    total_chunks: 60,
    facts_done: 60,
    draft_ready: false,
    draft_generated: false,
    reviews_done: 0,
    revision_generated: false,
  },
};

function LocationEcho() {
  const { search } = useLocation();
  return <span data-testid="router-search" hidden>{search}</span>;
}

function renderPane(initialEntry = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <AutoWeeklyReportPane />
        <LocationEcho />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AutoWeeklyReportPane checkpoints & auto window", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(useAuth).mockReturnValue({
      user: { username: "zhawu", role: "RM" },
    } as unknown as ReturnType<typeof useAuth>);
    vi.mocked(confirmDialog).mockResolvedValue(true);
    vi.mocked(apiGetText).mockResolvedValue({ text: "", headers: new Headers() });
  });

  it("derives the statistical window automatically without manual start/end inputs and manages checkpoints", async () => {
    const user = userEvent.setup();
    let currentCheckpoints = [checkpoint];
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path === "/api/weekly-report/auto/defaults") return defaults;
      if (path === "/api/weekly-report/auto/reports") return { reports: [] };
      if (path === "/api/weekly-report/auto/jobs") return { jobs: [] };
      if (path === "/api/weekly-report/auto/checkpoints") return { checkpoints: currentCheckpoints };
      if (path === "/api/weekly-report/auto/schedule") return schedule;
      throw new Error(`unexpected GET ${path}`);
    });
    const resumedJob = {
      id: "job-resumed",
      status: "running",
      stopping: false,
      resumed: true,
      message: "恢复上次进度，检查模型服务连接",
      error: "",
      user: "zhawu",
      options: checkpoint.options,
      report_id: "",
      elapsed_seconds: 1320,
      llm: checkpoint.llm,
    };
    vi.mocked(apiPost).mockResolvedValue(resumedJob);
    vi.mocked(apiPostNdjson).mockImplementation(async (_path, _body, onItem) => {
      (onItem as (item: typeof resumedJob) => void)({
        ...resumedJob,
        status: "completed",
        message: "自动周报已生成",
        report_id: "rep-1",
      });
    });

    renderPane();

    expect(await screen.findByText("2026-12-06 00:00 ～ 2026-12-10 12:40")).toBeInTheDocument();
    expect(screen.queryByLabelText("统计起点")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("统计终点（不含）")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "在「平台配置 → 自动周报」修改定时设置" })).toHaveAttribute(
      "href",
      "/platform-config?section=weekly-report",
    );

    const box = await screen.findByTestId("auto-weekly-checkpoints");
    expect(box).toHaveTextContent("2026-12-04 · pde_hpc · 已失败");
    expect(box).toHaveTextContent("证据 60 片 · 提炼 60/60 · 初稿 未开始 · 独立复核 0/60");
    expect(box).toHaveTextContent("在「正在按客户和 Epic 编写初稿」阶段失败");

    // Manual generate submits only group + report_date.
    await user.click(screen.getByRole("button", { name: "生成周报" }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith("/api/weekly-report/auto/generate", {
        group: "pde_hpc",
        report_date: "2026-12-11",
      }),
    );

    await user.click(screen.getByRole("button", { name: "继续生成" }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith("/api/weekly-report/auto/checkpoints/2026-12-04/resume", {}),
    );
    expect(await screen.findByRole("status")).toHaveTextContent("自动周报已生成");

    // Restart from checkpoint options asks confirmation and submits only group + report_date.
    vi.mocked(apiPost).mockResolvedValueOnce({ ...resumedJob, id: "job-fresh", resumed: false });
    await user.click(screen.getByRole("button", { name: "重新开始" }));
    expect(confirmDialog).toHaveBeenCalledWith(expect.objectContaining({ confirmText: "重新开始", danger: true }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith("/api/weekly-report/auto/generate", {
        group: "pde_hpc",
        report_date: "2026-12-04",
      }),
    );

    // Clear checkpoint asks confirmation and calls DELETE.
    currentCheckpoints = [];
    vi.mocked(apiFetch).mockResolvedValue({ deleted: true, report_date: "2026-12-04" });
    await user.click(screen.getByRole("button", { name: "清除进度" }));
    expect(confirmDialog).toHaveBeenCalledWith(expect.objectContaining({ confirmText: "清除进度", danger: true }));
    await waitFor(() =>
      expect(apiFetch).toHaveBeenCalledWith("/api/weekly-report/auto/checkpoints/2026-12-04", {
        method: "DELETE",
      }),
    );
    await waitFor(() => expect(screen.queryByTestId("auto-weekly-checkpoints")).not.toBeInTheDocument());
  });

  it("lets Owner generate for the mapped JIRA account without an overall report", async () => {
    vi.mocked(useAuth).mockReturnValue({
      user: { username: "owner1", role: "Owner" },
    } as unknown as ReturnType<typeof useAuth>);
    const user = userEvent.setup();
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path === "/api/weekly-report/auto/defaults") return { ...defaults, self_username: "alice" };
      if (path === "/api/weekly-report/auto/reports") return { reports: [] };
      throw new Error(`unexpected GET ${path}`);
    });
    vi.mocked(apiPost).mockResolvedValue({ id: "job-personal", status: "running" });
    vi.mocked(apiPostNdjson).mockImplementation(async (_path, _body, onItem) => {
      (onItem as (item: unknown) => void)({ id: "job-personal", status: "failed", message: "没有参与的工单" });
    });
    renderPane();
    expect(await screen.findByLabelText("成员")).toHaveValue("alice");
    expect(screen.getByLabelText("成员")).toBeDisabled();
    expect(screen.getByLabelText("周报类型")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "生成个人周报" }));
    expect(apiPost).toHaveBeenCalledWith("/api/weekly-report/auto/personal-generate", {
      group: "pde_hpc", report_date: defaults.report_date, username: "alice", revision: 0,
    });
    expect(await screen.findByRole("status")).toHaveTextContent("没有参与的工单");
    expect(apiGet).not.toHaveBeenCalledWith("/api/weekly-report/auto/checkpoints");
    expect(apiGet).not.toHaveBeenCalledWith("/api/weekly-report/auto/schedule");
    expect(screen.queryByTestId("auto-weekly-checkpoints")).not.toBeInTheDocument();
  });

  it("switches between overall and personal reports with Owner self-edit and RM regenerate", async () => {
    const user = userEvent.setup();
    const overallReport = {
      id: "rep-1",
      jira_group: "pde_hpc",
      since: "2026-12-06 00:00",
      until: "2026-12-13 03:00",
      report_date: "2026-12-11",
      created_by: "scheduler",
      created_at: "2026-12-13 03:10:00",
      revision: 1,
      markdown: "# 整体周报",
      notes: "整体说明",
      llm: {},
      evidence: { warnings: [], issues: [{ key: "PHS-1", summary: "主单" }], skipped: [], validation_warnings: [] },
      member_roster: [
        {
          username: "owner1",
          display_name: "张三",
          active_count: 2,
          assigned_only_count: 0,
          has_report: true,
          updated_at: "2026-12-13 03:12:00",
          can_manage: true,
          is_self: true,
        },
        {
          username: "bob",
          display_name: "李四",
          active_count: 1,
          assigned_only_count: 0,
          has_report: true,
          updated_at: "2026-12-13 03:12:00",
          can_manage: false,
          is_self: false,
        },
      ],
    };
    const ownerPersonalReport = {
      id: "mem-1",
      report_id: "rep-1",
      report_date: "2026-12-11",
      jira_group: "pde_hpc",
      member_username: "owner1",
      member_display_name: "张三",
      since: "2026-12-06 00:00",
      until: "2026-12-13 03:00",
      markdown: "# 个人周报 2026-12-11 · 张三",
      notes: "张三说明",
      llm: {},
      evidence: { issues: [{ key: "PHS-1", summary: "主单", involvement: "active" }] },
      created_by: "scheduler",
      created_at: "2026-12-13 03:12:00",
      updated_by: "scheduler",
      updated_at: "2026-12-13 03:12:00",
      revision: 1,
      can_manage: true,
      is_self: true,
    };
    const bobPersonalReport = {
      ...ownerPersonalReport,
      id: "mem-2",
      member_username: "bob",
      member_display_name: "李四",
      markdown: "# 个人周报 2026-12-11 · 李四",
      can_manage: false,
      is_self: false,
    };

    vi.mocked(useAuth).mockReturnValue({
      user: { username: "owner1", role: "Owner" },
    } as unknown as ReturnType<typeof useAuth>);
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path === "/api/weekly-report/auto/defaults") return defaults;
      if (path === "/api/weekly-report/auto/reports") {
        return {
          reports: [
            {
              id: "rep-1",
              jira_group: "pde_hpc",
              since: "2026-12-06 00:00",
              until: "2026-12-13 03:00",
              report_date: "2026-12-11",
              created_by: "scheduler",
              created_at: "2026-12-13 03:10:00",
              revision: 1,
            },
          ],
        };
      }
      if (path === "/api/weekly-report/auto/reports/rep-1") return overallReport;
      if (path === "/api/weekly-report/auto/reports/rep-1/members/owner1") return ownerPersonalReport;
      if (path === "/api/weekly-report/auto/reports/rep-1/members/bob") return bobPersonalReport;
      throw new Error(`unexpected GET ${path}`);
    });

    renderPane("/weekly-report?tab=auto&week=2026-W50");
    expect(await screen.findByText("整体周报", { selector: "h1" })).toBeInTheDocument();
    expect(screen.getByText("2026 W50（12月7日-12月13日）")).toBeInTheDocument();
    expect(screen.getByText("2026 W50（12月7日-12月13日） · pde_hpc")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "编辑周报" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "重新生成整体周报" })).not.toBeInTheDocument();

    const selector = screen.getByLabelText("周报视角");
    await user.selectOptions(selector, "owner1");
    expect(await screen.findByText("个人周报 2026-12-11 · 张三")).toBeInTheDocument();
    expect(screen.getByText("2026 W50（12月7日-12月13日） · 张三 个人周报")).toBeInTheDocument();
    expect(screen.getByTestId("router-search")).toHaveTextContent("?tab=auto&week=2026-W50&member=owner1");
    expect(screen.getByRole("button", { name: "重新生成个人周报" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "编辑周报" })).toBeInTheDocument();

    await user.selectOptions(selector, "bob");
    expect(await screen.findByText("个人周报 2026-12-11 · 李四")).toBeInTheDocument();
    expect(screen.getByTestId("router-search")).toHaveTextContent("?tab=auto&week=2026-W50&member=bob");
    expect(screen.queryByRole("button", { name: "重新生成个人周报" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "编辑周报" })).not.toBeInTheDocument();
  });
});
