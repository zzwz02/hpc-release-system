import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet, apiPost } from "../../../api/http";
import { PlatformConfigPage } from "../PlatformConfigPage";

vi.mock("../../../api/http", () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiFetch: vi.fn() }));
vi.mock("../../../lib/toast", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

const CHANNELS = {
  channels: [
    {
      kind: "scope_request",
      label: "测试范围扩大申请",
      description: "",
      enabled: true,
      configured: true,
      access_token_mask: "****abcd",
      secret_mask: "****wxyz",
      at_user_ids: ["u1"],
      updated_at: "2026-12-01 10:00:00",
      updated_by: "rm",
    },
    {
      kind: "jenkinslib_replacer_changes",
      label: "白牌关键字替换规则变更提醒",
      description: "每天北京时间 09:00 检查 Gerrit hpc_jenkinslib 仓库 master 分支 replacer 目录 commit id",
      enabled: false,
      configured: false,
      access_token_mask: "",
      secret_mask: "",
      at_user_ids: [],
      updated_at: "",
      updated_by: "",
    },
  ],
};

function mount() {
  return render(
    <MemoryRouter initialEntries={["/platform-config?section=notifications"]}>
      <PlatformConfigPage />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(apiGet).mockResolvedValue(CHANNELS);
  vi.mocked(apiPost).mockResolvedValue({ ok: true });
});

it("opens notification settings from platform config nav and renders channels", async () => {
  mount();
  const row = await screen.findByTestId("channel-jenkinslib_replacer_changes");
  expect(screen.getByRole("link", { name: /通知设置/ })).toHaveAttribute("aria-current", "page");
  expect(apiGet).toHaveBeenCalledWith("/api/platform/notifications/channels");
  expect(row).toHaveTextContent("白牌关键字替换规则变更提醒");
  expect(within(row).getByRole("button", { name: "测试" })).toBeDisabled();
});

it("saves a notification channel without resending unchanged secrets and refreshes", async () => {
  mount();
  const row = await screen.findByTestId("channel-scope_request");
  expect(within(row).getByLabelText("ACCESS_TOKEN")).toHaveAttribute("placeholder", "****abcd");
  await userEvent.click(within(row).getByRole("button", { name: "保存" }));
  await waitFor(() =>
    expect(apiPost).toHaveBeenCalledWith("/api/platform/notifications/channels/save", {
      kind: "scope_request",
      enabled: true,
      access_token: null,
      secret: null,
      at_user_ids: ["u1"],
    }),
  );
  await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(2));
});

it("sends test notification when configured", async () => {
  mount();
  const row = await screen.findByTestId("channel-scope_request");
  await userEvent.click(within(row).getByRole("button", { name: "测试" }));
  await waitFor(() =>
    expect(apiPost).toHaveBeenCalledWith("/api/platform/notifications/channels/test", { kind: "scope_request" }),
  );
});

it("shows an error alert on load failure and retries on refresh", async () => {
  vi.mocked(apiGet).mockRejectedValueOnce(new Error("加载通知设置失败"));
  mount();
  expect(await screen.findByRole("alert")).toHaveTextContent("加载通知设置失败");
  await userEvent.click(screen.getByRole("button", { name: "刷新" }));
  expect(await screen.findByTestId("channel-scope_request")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
