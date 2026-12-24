import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet, apiPost } from "../../../api/http";
import { ConfirmHost } from "../../../components/ConfirmHost";
import { CoveragePolicy } from "../CoveragePolicy";
import type { Rules } from "../domain";

vi.mock("../../../api/http", () => ({ apiGet: vi.fn(), apiPost: vi.fn() }));

const presets = {
  X201: {
    project: "hpcc",
    enabled: true,
    ecc_off: true,
    apps: ["hpcg", "hpl", "pyfr", "vasp-openacc"],
  },
  X301: { project: "maca", enabled: true, ecc_off: false, apps: [] },
  N300: { project: "maca", enabled: true, ecc_off: false, apps: [] },
  X302: { project: "maca", enabled: false, ecc_off: true, apps: [] },
};
const policy = { mode: "master", revision: 0, rules: presets, presets };
const button = (name: string) => screen.getByRole("button", { name });

beforeEach(async () => {
  vi.resetAllMocks();
  vi.mocked(apiGet).mockResolvedValue(policy);
  vi.mocked(apiPost).mockImplementation(async (_, body) => ({
    ...policy,
    rules: (body as { rules: Rules }).rules,
    revision: 1,
    updated_by: "rm",
    updated_at: "2026-12-24",
  }));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <CoveragePolicy />
      <ConfirmHost />
    </QueryClientProvider>,
  );
  await screen.findByText("X201");
});

it("adds a custom chip with its project, validates its name, and saves all rows including filtered chips", async () => {
  await userEvent.click(screen.getByLabelText(/仅看已启用/));
  expect(screen.queryByText("X302")).toBeNull();
  await userEvent.click(button("新增芯片"));
  const model = screen.getByLabelText("芯片型号");
  await userEvent.type(model, "x201");
  expect(screen.getByRole("alert")).toHaveTextContent("已在列表中");
  expect(button("添加到列表")).toBeDisabled();
  await userEvent.clear(model);
  await userEvent.type(model, "X 1");
  expect(button("添加到列表")).toBeDisabled();
  await userEvent.clear(model);
  await userEvent.type(model, "x401-a");
  await userEvent.selectOptions(screen.getByLabelText("所属项目"), "hpcc");
  await userEvent.click(button("添加到列表"));
  expect(screen.getByLabelText("X401-A 纳入统计")).not.toBeChecked();
  await userEvent.click(screen.getByLabelText("X401-A 纳入统计"));
  await userEvent.type(screen.getByLabelText("X401-A 应用名单"), "PyFR，hpl");
  await userEvent.click(screen.getByLabelText(/仅看已启用/));
  await userEvent.click(button("保存策略"));
  expect(apiPost).toHaveBeenCalledWith("/api/coverage/policy?mode=master", {
    revision: 0,
    rules: {
      ...presets,
      "X401-A": {
        project: "hpcc",
        enabled: true,
        ecc_off: false,
        apps: ["PyFR", "hpl"],
      },
    },
  });
  expect(await screen.findByText(/已保存 · rm/)).toBeVisible();
});

it("allows changing ECC OFF independently of the preset for each enabled chip", async () => {
  expect(screen.getByLabelText("X302 ECC OFF")).toBeDisabled();
  for (const chip of ["X301", "N300"]) {
    const box = screen.getByLabelText(chip + " ECC OFF");
    expect(box).toBeEnabled();
    expect(box).not.toBeChecked();
    await userEvent.click(box);
  }
  await userEvent.click(button("保存策略"));
  expect(await screen.findByText(/已保存 · rm/)).toBeVisible();
  expect(apiPost).toHaveBeenCalledWith("/api/coverage/policy?mode=master", {
    revision: 0,
    rules: {
      ...presets,
      X301: { ...presets.X301, ecc_off: true },
      N300: { ...presets.N300, ecc_off: true },
    },
  });
  await userEvent.click(screen.getByLabelText("X301 ECC OFF"));
  expect(screen.getByLabelText("X301 ECC OFF")).not.toBeChecked();
  expect(screen.getByLabelText("N300 ECC OFF")).toBeChecked();
});

it("confirms removal, persists it only on save, and restores preset constraints when added again", async () => {
  await userEvent.click(button("删除芯片 X201"));
  await userEvent.click(button("取消"));
  expect(screen.getByText("X201")).toBeVisible();
  await userEvent.click(button("删除芯片 X201"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Master");
  await userEvent.click(button("确认删除"));
  expect(screen.queryByText("X201")).toBeNull();
  expect(apiPost).not.toHaveBeenCalled();
  await userEvent.click(button("保存策略"));
  await screen.findByText(/已保存 · rm/);
  expect(screen.queryByText("X201")).toBeNull();
  await userEvent.click(button("新增芯片"));
  await userEvent.type(screen.getByLabelText("芯片型号"), "x201");
  expect(screen.getByLabelText("所属项目")).toHaveValue("hpcc");
  expect(screen.getByLabelText("所属项目")).toBeDisabled();
  await userEvent.click(
    within(screen.getByRole("form")).getByLabelText("纳入统计"),
  );
  await userEvent.click(button("添加到列表"));
  expect(screen.getByLabelText("X201 应用名单")).toHaveValue(
    "hpcg, hpl, pyfr, vasp-openacc",
  );
});

it("keeps edits after a failed save and asks before changing mode", async () => {
  vi.mocked(apiPost).mockRejectedValueOnce(
    new Error("策略已更新，请刷新后重试"),
  );
  await userEvent.click(screen.getByLabelText("X302 纳入统计"));
  await userEvent.click(button("保存策略"));
  expect(await screen.findByRole("alert")).toHaveTextContent("策略已更新");
  expect(screen.getByLabelText("X302 纳入统计")).toBeChecked();
  await userEvent.selectOptions(screen.getByLabelText("策略模式"), "release");
  await userEvent.click(button("取消"));
  expect(screen.getByLabelText("策略模式")).toHaveValue("master");
  await userEvent.selectOptions(screen.getByLabelText("策略模式"), "release");
  await userEvent.click(button("放弃并切换"));
  expect(await screen.findByLabelText("X302 纳入统计")).not.toBeChecked();
  expect(apiGet).toHaveBeenLastCalledWith("/api/coverage/policy?mode=release");
});
