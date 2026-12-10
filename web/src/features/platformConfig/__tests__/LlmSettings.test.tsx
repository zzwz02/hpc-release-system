import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet, apiPost } from "../../../api/http";
import { PlatformConfigPage } from "../PlatformConfigPage";

vi.mock("../../../api/http", () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiFetch: vi.fn() }));
vi.mock("../../../lib/toast", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

const CONFIGURED = {
  configured: true,
  base_url: "http://llm.metax-tech.com/v1",
  model: "qwen-max",
  has_api_key: true,
  api_key_mask: "********1234",
  via_proxy: false,
  updated_at: "2026-12-09 14:00:00",
  updated_by: "rm",
};

const UPDATED = {
  ...CONFIGURED,
  model: "deepseek-chat",
  updated_at: "2026-12-09 15:00:00",
  updated_by: "rm",
};

function mount() {
  return render(
    <MemoryRouter initialEntries={["/platform-config?section=llm"]}>
      <PlatformConfigPage />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(apiGet).mockResolvedValue(CONFIGURED);
  vi.mocked(apiPost).mockResolvedValue(UPDATED);
});

it("opens LLM settings from platform config nav and renders saved config", async () => {
  mount();
  const pane = await screen.findByTestId("llm-settings-pane");
  expect(screen.getByRole("link", { name: /通用大模型/ })).toHaveAttribute("aria-current", "page");
  expect(apiGet).toHaveBeenCalledWith("/api/platform/llm");
  expect(screen.getByLabelText("BASE_URL")).toHaveValue("http://llm.metax-tech.com/v1");
  expect(screen.getByLabelText("MODEL")).toHaveValue("qwen-max");
  expect(screen.getByLabelText("API_KEY（可选）")).toHaveAttribute("placeholder", "********1234");
  expect(within(pane).getByText("已配置")).toBeInTheDocument();
});

it("saves updated model without resending unchanged API key", async () => {
  mount();
  await screen.findByTestId("llm-settings-pane");
  const modelInput = screen.getByLabelText("MODEL");
  await userEvent.clear(modelInput);
  await userEvent.type(modelInput, "deepseek-chat");
  await userEvent.click(screen.getByRole("button", { name: "保存" }));

  await waitFor(() =>
    expect(apiPost).toHaveBeenCalledWith("/api/platform/llm/save", {
      base_url: "http://llm.metax-tech.com/v1",
      model: "deepseek-chat",
      api_key: null,
      clear_api_key: false,
    }),
  );
  expect(await screen.findByDisplayValue("deepseek-chat")).toBeInTheDocument();
});

it("tests draft connection and clears stale status when edited", async () => {
  vi.mocked(apiPost).mockResolvedValueOnce({
    ok: true,
    message: "连接测试通过（120 ms · 直连）",
    latency_ms: 120,
    model: "qwen-max",
    via_proxy: false,
  });
  mount();
  await screen.findByTestId("llm-settings-pane");
  await userEvent.click(screen.getByRole("button", { name: "测试连接" }));

  expect(await screen.findByRole("status")).toHaveTextContent("连接测试通过（120 ms · 直连）");
  expect(apiPost).toHaveBeenCalledWith("/api/platform/llm/test", {
    base_url: "http://llm.metax-tech.com/v1",
    model: "qwen-max",
    api_key: null,
    clear_api_key: false,
  });

  await userEvent.type(screen.getByLabelText("MODEL"), "-v2");
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
});

it("shows the real backend error message when connection test fails", async () => {
  vi.mocked(apiPost).mockRejectedValueOnce(new Error("LLM HTTP 403: model not available"));
  mount();
  await screen.findByTestId("llm-settings-pane");
  await userEvent.click(screen.getByRole("button", { name: "测试连接" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "连接测试失败：LLM HTTP 403: model not available",
  );
});

it("supports clearing a stored API key", async () => {
  mount();
  await screen.findByTestId("llm-settings-pane");
  await userEvent.click(screen.getByLabelText("清空已保存的 API_KEY"));
  expect(screen.getByLabelText("API_KEY（可选）")).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "保存" }));

  await waitFor(() =>
    expect(apiPost).toHaveBeenCalledWith("/api/platform/llm/save", {
      base_url: "http://llm.metax-tech.com/v1",
      model: "qwen-max",
      api_key: null,
      clear_api_key: true,
    }),
  );
});
