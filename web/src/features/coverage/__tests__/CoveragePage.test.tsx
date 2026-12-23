import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet } from "../../../api/http";
import CoveragePage from "../CoveragePage";

vi.mock("../../../api/http", () => ({ apiGet: vi.fn() }));
const account = vi.hoisted(() => ({ role: "QA", username: "demo" }));
vi.mock("../../../api/AuthContext", () => ({
  useAuth: () => ({ user: account }),
}));
beforeEach(() => {
  account.role = "QA";
  vi.mocked(apiGet).mockReset();
});

const one = {
  chip: "C500",
  case: "one",
  alias: "ub",
  target: "release",
  platform: "ub20_x86",
  resource: "",
  ecc: "ON",
  mysql: "Failed",
};
const eight = {
  ...one,
  chip: "N300",
  case: "eight",
  resource: "host_1x8",
  mysql: "",
  missing: "未发现启动记录",
};
const attempt = {
  job: "Demo_Release",
  number: 102,
  status: "partial",
  started: "2026-12-19T13:00:00",
  items: [one, eight],
  tasks: [],
  images: [],
  skipped: [],
  ignored: [],
  failures: [{ id: 7, failed_stage: "install maca", chip: "c500" }],
};
const demo = {
  name: "Demo",
  app_id: "demo",
  version: "925",
  project: "maca",
  arch: "x86",
  owners: [],
  status: "partial",
  history: [{ ...attempt, number: 103, status: "skipped", items: [] }, attempt],
  current: 1,
  aliases: ["ub"],
  planned: [],
  ignored: [],
};

function board(rows = [demo], scope = "all") {
  return {
    scope,
    mode: "master",
    versions: ["925"],
    rules: { C500: { enabled: true }, N300: { enabled: true } },
    authorized: true,
    releases: [],
    total_apps: rows.length,
    rows,
  };
}
function mount(rows = [demo], path = "/coverage?day=2026-12-19&q=Demo") {
  vi.mocked(apiGet).mockResolvedValue(board(rows));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <CoveragePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("defaults Owners to their own roster and keeps a chosen scope across build modes", async () => {
  account.role = "Owner";
  vi.mocked(apiGet).mockResolvedValueOnce(board([], "mine"));
  mount();
  expect(await screen.findByText(/暂无你负责的应用/)).toBeVisible();
  expect(screen.getByRole("button", { name: /我的 APP/ })).toHaveTextContent(
    "0",
  );
  expect(apiGet).toHaveBeenCalledWith(expect.stringContaining("scope=mine"));
  await userEvent.click(screen.getByRole("button", { name: "全部应用" }));
  expect(await screen.findByText("#102")).toBeVisible();
  expect(screen.getByRole("button", { name: /全部 APP/ })).toHaveTextContent(
    "1",
  );
  expect(apiGet).toHaveBeenLastCalledWith(expect.stringContaining("scope=all"));
  await userEvent.click(screen.getByRole("button", { name: "Release 构建" }));
  expect(apiGet).toHaveBeenLastCalledWith(
    expect.stringMatching(/scope=all.*mode=release/),
  );
  expect(screen.getByRole("button", { name: "全部应用" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it("opens targeted Jenkins links with the specified scope and query", async () => {
  account.role = "Owner";
  mount([demo], "/coverage?scope=all&q=Demo");
  expect(await screen.findByLabelText("搜索应用")).toHaveValue("Demo");
  expect(apiGet).toHaveBeenCalledWith(expect.stringContaining("scope=all"));
});

it.each(["RM", "QA", "SPD"])("keeps the full roster for %s", async (role) => {
  account.role = role;
  mount([demo], "/coverage?scope=mine");
  expect(
    await screen.findByRole("heading", { name: "CICD覆盖率" }),
  ).toBeVisible();
  expect(await screen.findByText("全部 APP")).toBeVisible();
  expect(screen.queryByRole("group", { name: "应用范围" })).toBeNull();
  expect(apiGet).toHaveBeenCalledWith(expect.stringContaining("scope=all"));
});

it("keeps a successful batch visible after interception and opens its 8-card gaps", async () => {
  mount();
  expect(await screen.findByText("#102")).toBeVisible();
  expect(screen.getByText(/最近 #103/)).toBeVisible();
  expect(screen.getByRole("link", { name: /install maca/ })).toHaveAttribute(
    "href",
    "/jenkins-failures?failure_id=7",
  );
  expect(screen.queryByText("覆盖策略")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /缺少 8 卡结果/ }));
  await userEvent.click(
    screen.getByRole("button", { name: "Demo N300 结果明细" }),
  );
  expect(screen.getByLabelText("构建历史")).toHaveValue("1");
  expect(screen.getByText("eight")).toBeVisible();
  expect(screen.queryByText("one")).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("构建历史"), "0");
  expect(screen.queryByText("eight")).not.toBeInTheDocument();
});

it("limits the denominator to the selected chip and accepts a terminal failure", async () => {
  mount();
  expect(await screen.findByLabelText("搜索应用")).toHaveValue("Demo");
  expect(screen.getByText(/结果覆盖/)).toHaveTextContent("1 / 2");
  await userEvent.selectOptions(screen.getByLabelText("芯片"), "C500");
  expect(screen.getByText(/结果覆盖/)).toHaveTextContent("1 / 1");
  await userEvent.click(screen.getByRole("button", { name: /Demo.*·/ }));
  expect(
    within(screen.getAllByRole("table")[1]).getByText("Failed"),
  ).toBeVisible();
});

it("shows source-specific filters, result badges and no-start status", async () => {
  mount();
  const dbOnly = await screen.findByRole("button", {
    name: /仅测试数据库有记录/,
  });
  expect(dbOnly).toHaveTextContent("1");
  expect(
    screen.getByRole("button", { name: /两端结果冲突/ }),
  ).toHaveTextContent("0");
  expect(
    screen
      .getByRole("button", { name: "Demo C500 结果明细" })
      .querySelector(".cv-ratio"),
  ).toHaveClass("bad");
  await userEvent.click(dbOnly);
  await userEvent.click(screen.getByRole("button", { name: /Demo.*·/ }));
  expect(screen.getByLabelText("明细类型")).toHaveValue("database");
  expect(
    screen.getByRole("columnheader", { name: "测试数据库" }),
  ).toBeVisible();
  expect(screen.getByText("Failed")).toHaveClass("bad");
  expect(screen.queryByText("eight")).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("明细类型"), "missing");
  expect(screen.getByText("无启动记录")).toHaveClass("warn");
});

it("puts complete batches with failures or timeouts before all-passing batches", async () => {
  function complete(name: string, ...results: string[]) {
    const items = results.map((mysql, i) => ({
      ...one,
      case: String(i),
      mysql,
    }));
    return {
      ...demo,
      name,
      app_id: name,
      status: "complete",
      history: [
        demo.history[0],
        { ...attempt, status: "complete", items, failures: [] },
      ],
    };
  }
  mount([
    complete("Demo A", "Passed"),
    complete("Demo Z", "Failed"),
    demo,
    complete("Demo X", "Passed", "Failed"),
    complete("Demo Y", "Timeout"),
  ]);
  const names = () =>
    screen
      .getAllByRole("row")
      .slice(1)
      .map((row) =>
        within(row).getByText(/^Demo/).textContent?.split("·")[0].trim(),
      );
  await screen.findByText("Demo A");
  expect(names()).toEqual(["Demo", "Demo X", "Demo Y", "Demo Z", "Demo A"]);
  await userEvent.click(screen.getByRole("button", { name: /结果完整/ }));
  expect(names()).toEqual(["Demo X", "Demo Y", "Demo Z", "Demo A"]);
});
