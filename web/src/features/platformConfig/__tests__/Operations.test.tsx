import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet, apiPost } from "../../../api/http";
import { PlatformConfigPage } from "../PlatformConfigPage";
import { NotificationItem } from "../operationsTypes";

vi.mock("../../../api/http", () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiFetch: vi.fn() }));
const item: NotificationItem = { key:"daily_email:1", kind:"daily_email", kind_label:"每日邮件", status:"failed",
  version:"a".repeat(64), created_at:"2026-12-09T09:45:00", updated_at:"2026-12-09T09:45:01", account:"hajiang",
  recipients:["test@example.invalid"], date_from:"2026-12-08", date_to:"2026-12-08", record_count:1,
  subject:"每日邮件", attempt_count:1, delivery_error:"LDAP lookup failed", can_retry:true, retry_reason:"", related_failure_ids:[3155] };
const rows = {items:[item],total:1,page:1,page_size:20,note:"已提交发送不代表已读"};
beforeEach(() => vi.resetAllMocks());
function mount(section:string) { render(<MemoryRouter initialEntries={[`/platform-config?section=${section}`]}><PlatformConfigPage /></MemoryRouter>); }

it("shows unknown schedule distinctly, preserves old data on refresh failure and links to filtered notifications", async () => {
  vi.mocked(apiGet).mockResolvedValue({checked_at:"2026-12-09T10:00:00", components:[
    {key:"daily_email",label:"每日邮件调度",state:"unknown",detail:"没有执行记录"},
    {key:"backend",label:"CICD backend",state:"online",detail:"数据库正常",version:"123abcd"},
  ], notification_issues:{daily_email:2},notes:["不会自动发送"]});
  mount("operations");
  expect(within(await screen.findByRole("article",{name:"每日邮件调度"})).getByText("待核实")).toBeVisible();
  expect(screen.getByRole("link",{name:/每日邮件 · 2 条需关注/})).toHaveAttribute("href","/platform-config?section=notification-records&kind=daily_email&status=attention");
  expect(apiPost).not.toHaveBeenCalled();
  vi.mocked(apiGet).mockRejectedValue(new Error("连接失败"));
  await userEvent.click(screen.getByRole("button",{name:"刷新状态"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("保留上次查询结果");
  expect(screen.getByText("123abcd")).toBeVisible();
});

it("requires a reason and explicit retry, then prevents repeated clicks", async () => {
  vi.mocked(apiGet).mockImplementation(async path => String(path).includes("/notifications?") ? rows : {...item,retries:[]});
  vi.mocked(apiPost).mockResolvedValue({message:"补发已排队"});
  mount("notification-records");
  await userEvent.click(await screen.findByRole("button",{name:"查看 / 补发"}));
  const detail = await screen.findByRole("region",{name:"通知详情"});
  expect(within(detail).getByRole("button",{name:"确认补发"})).toBeDisabled();
  expect(apiPost).not.toHaveBeenCalled();
  expect(within(detail).getByRole("link",{name:"#3155"})).toHaveAttribute("href","/jenkins-failures?failure_id=3155");
  await userEvent.type(screen.getByLabelText("补发原因"),"邮箱已修复");
  await userEvent.click(screen.getByRole("button",{name:"确认补发"}));
  await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(1));
  expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/operations/notifications/daily_email/1/retry",{expected_version:item.version,reason:"邮箱已修复"});
  expect(await screen.findByText("补发已排队，请稍后刷新回执")).toBeVisible();
  expect(screen.queryByRole("button",{name:"确认补发"})).not.toBeInTheDocument();
});

it("never offers retry for uncertain receipts and keeps filters and pagination", async () => {
  const uncertain = {...item,status:"uncertain",can_retry:false,retry_reason:"请先核对回执"};
  vi.mocked(apiGet).mockImplementation(async path => String(path).includes("/notifications?") ? {...rows,items:[uncertain],total:22} : uncertain);
  mount("notification-records&kind=daily_email&status=attention");
  expect(screen.getByLabelText("发送状态")).toHaveValue("attention");
  await userEvent.click(await screen.findByRole("button",{name:"查看详情"}));
  expect(await screen.findByText("请先核对回执")).toBeVisible();
  expect(screen.queryByRole("button",{name:"确认补发"})).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button",{name:"关闭通知详情"}));
  await userEvent.click(screen.getByRole("button",{name:"下一页"}));
  await waitFor(() => expect(apiGet).toHaveBeenLastCalledWith(expect.stringMatching(/kind=daily_email&status=attention&account=&page=2/)));
  expect(apiPost).not.toHaveBeenCalled();
});
