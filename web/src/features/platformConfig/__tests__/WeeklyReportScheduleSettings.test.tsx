import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet, apiPost } from "../../../api/http";
import { PlatformConfigPage } from "../PlatformConfigPage";

vi.mock("../../../api/http", () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiFetch: vi.fn() }));
vi.mock("../../../lib/toast", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

const SCHEDULE = {
  enabled: true,
  jira_group: "pde_hpc",
  weekday: 6,
  weekday_label: "周日",
  hour: 3,
  minute: 0,
  last_scheduled_report_date: "2026-12-04",
  last_triggered_at: "2026-12-06 03:00:02",
  last_job_id: "job-1",
  last_status: "completed",
  last_error: "",
  updated_at: "2026-12-06 03:00:02",
  updated_by: "rm",
  next_run_at: "2026-12-13 03:00",
  next_report_date: "2026-12-11",
  next_window_since: "2026-12-06 00:00",
  next_window_until: "2026-12-13 03:00",
};

const UPDATED = {
  ...SCHEDULE,
  enabled: false,
  jira_group: "sw_hpc",
  weekday: 5,
  weekday_label: "周六",
  hour: 4,
  minute: 30,
  next_run_at: "",
  next_report_date: "",
  next_window_since: "",
  next_window_until: "",
  updated_at: "2026-12-10 12:45:00",
  updated_by: "rm",
};

function mount() {
  return render(
    <MemoryRouter initialEntries={["/platform-config?section=weekly-report"]}>
      <PlatformConfigPage />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(apiGet).mockResolvedValue(SCHEDULE);
  vi.mocked(apiPost).mockResolvedValue(UPDATED);
});

it("loads and renders weekly report schedule settings in platform config", async () => {
  mount();
  const pane = await screen.findByTestId("weekly-report-schedule-pane");
  const nav = screen.getByRole("navigation", { name: "平台配置分类" });
  expect(within(nav).getByRole("link", { name: /自动周报/ })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(apiGet).toHaveBeenCalledWith("/api/weekly-report/auto/schedule");
  expect(within(pane).getByText("已启用")).toBeInTheDocument();
  expect(screen.getByLabelText("JIRA 组")).toHaveValue("pde_hpc");
  expect(screen.getByLabelText("每周执行日")).toHaveValue("6");
  expect(screen.getByLabelText("执行时间（北京时间）")).toHaveValue("03:00");
  expect(screen.getByRole("status")).toHaveTextContent(
    "下次预计执行：2026-12-13 03:00 · 周报日期 2026-12-11 · 统计窗口 2026-12-06 00:00 ～ 2026-12-13 03:00",
  );
  expect(pane).toHaveTextContent("最近一次触发");
  expect(pane).toHaveTextContent("状态 已完成");
});

it("edits and saves weekly report schedule settings", async () => {
  mount();
  await screen.findByTestId("weekly-report-schedule-pane");
  await userEvent.click(screen.getByLabelText("启用每周定时自动生成周报"));
  const groupInput = screen.getByLabelText("JIRA 组");
  await userEvent.clear(groupInput);
  await userEvent.type(groupInput, "sw_hpc");
  await userEvent.selectOptions(screen.getByLabelText("每周执行日"), "5");
  fireEvent.change(screen.getByLabelText("执行时间（北京时间）"), { target: { value: "04:30" } });
  await userEvent.click(screen.getByRole("button", { name: "保存" }));

  await waitFor(() =>
    expect(apiPost).toHaveBeenCalledWith("/api/weekly-report/auto/schedule/save", {
      enabled: false,
      jira_group: "sw_hpc",
      weekday: 5,
      hour: 4,
      minute: 30,
    }),
  );
  expect(await screen.findByText("已停用")).toBeInTheDocument();
});
