import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet, apiPost } from "../../../api/http";
import { RecordTabs } from "../RecordTabs";

vi.mock("../../../api/http", () => ({apiGet:vi.fn(),apiPost:vi.fn()}));
const retention={revision:0,success_days:365,interception_days:90,baseline_count:10,interception_count:21};
const rows={total:21,page:1,page_size:20,items:[{id:1,official_name:"HPCG",created_at:"2026-12-16T10:00:00",
  message:"相同参数及源码已有成功构建",reason:"already_succeeded",
  inputs:{maca_version:"906",arch:"x86",product:"maca",build_type:"master",git_url:"ssh://git.invalid/hpcg",git_branch:"maca",source_kind:"git",source_revision:"a".repeat(40)},
  build:{job_name:"Hpc_Hpcg_Release",build_number:2,build_url:"https://jenkins.invalid/job/test/2/"},
  reference:{job_name:"Hpc_Hpcg_Release",build_number:1,build_url:"https://jenkins.invalid/job/test/1/"}}]};
beforeEach(()=>{
  vi.resetAllMocks();
  vi.mocked(apiGet).mockImplementation(async path=>String(path).endsWith("/build-retention") ? retention
    : String(path).includes("/build-interceptions?") ? rows : {items:[],total:0,page:1,page_size:20,note:""});
});
function mount(query="tab=interceptions"){
  render(<MemoryRouter initialEntries={[`/platform-config?section=notification-records&${query}`]}><RecordTabs/></MemoryRouter>);
}
it("keeps independent notification and interception tabs, total is not the page length",async()=>{
  mount();
  expect(screen.getByRole("tab",{name:"构建拦截记录"})).toHaveAttribute("aria-selected","true");
  expect(await screen.findByText("查询范围内：共拦截 21 次")).toBeVisible();
  expect(screen.getByRole("link",{name:"Hpc_Hpcg_Release #1"})).toHaveAttribute("href",rows.items[0].reference.build_url);
  expect(apiGet).not.toHaveBeenCalledWith(expect.stringContaining("/notifications?"));
  await userEvent.click(screen.getByRole("button",{name:"下一页"}));
  await waitFor(()=>expect(apiGet).toHaveBeenLastCalledWith(expect.stringContaining("page=2")));
  await userEvent.click(screen.getByRole("tab",{name:"通知记录"}));
  expect(await screen.findByLabelText("通知类型")).toBeVisible();
  expect(screen.queryByLabelText("拦截原因")).not.toBeInTheDocument();
});
it("saves both retention values only on submit, with the current revision",async()=>{
  mount();await screen.findByText("查询范围内：共拦截 21 次");
  await userEvent.click(screen.getByText("数据保留设置"));
  expect(screen.getByLabelText("成功基线保留天数")).toHaveValue(365);
  expect(screen.getByLabelText("拦截记录保留天数")).toHaveValue(90);
  await userEvent.clear(screen.getByLabelText("成功基线保留天数"));
  await userEvent.type(screen.getByLabelText("成功基线保留天数"),"180");
  expect(apiPost).not.toHaveBeenCalled();
  vi.mocked(apiPost).mockResolvedValue({...retention,revision:1,success_days:180});
  await userEvent.click(screen.getByRole("button",{name:"保存保留期限"}));
  expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/operations/build-retention",{expected_revision:0,success_days:180,interception_days:90});
  expect(await screen.findByText("保留期限已保存，后台将自动分批清理到期记录。")).toBeVisible();
});
it("filters preserve the interception tab and clear stale counts on errors",async()=>{
  mount();await screen.findByText("查询范围内：共拦截 21 次");
  await userEvent.type(screen.getByLabelText("应用"),"HPCG");
  await userEvent.click(screen.getByRole("button",{name:"查询"}));
  await waitFor(()=>expect(apiGet).toHaveBeenLastCalledWith(expect.stringContaining("app=HPCG")));
  expect(screen.getByRole("tab",{name:"构建拦截记录"})).toHaveAttribute("aria-selected","true");
  vi.mocked(apiGet).mockRejectedValue(new Error("服务不可用"));
  await userEvent.click(screen.getByRole("button",{name:"刷新记录"}));
  expect(within(await screen.findByRole("alert")).getByText("服务不可用")).toBeVisible();
  expect(screen.queryByText("查询范围内：共拦截 21 次")).not.toBeInTheDocument();
});
it("opens existing notification deep links without requesting build records",async()=>{
  mount("kind=weekly");
  expect(screen.getByRole("tab",{name:"通知记录"})).toHaveAttribute("aria-selected","true");
  await waitFor(()=>expect(apiGet).toHaveBeenCalledWith(expect.stringContaining("kind=weekly")));
  expect(apiGet).not.toHaveBeenCalledWith(expect.stringContaining("build-interceptions"));
});
