import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch, apiGet, apiPost } from "../../../api/http";
import { confirmDialog } from "../../../lib/confirm";
import { KnownFaultDialog, KnownFaultRules, JiraPill } from "../KnownFaultRules";

vi.mock("../../../api/http", () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiFetch: vi.fn() }));
vi.mock("../../../lib/confirm", () => ({ confirmDialog: vi.fn(), getActiveConfirm: vi.fn() }));
const config = { name: "通信库冲突", mode: "signature", enabled: true, starts_at: "2026-11-23T09:00:00", ends_at: "2026-11-26T09:00:00",
  stages: ["build image"], apps: [], jobs: [], chips: [], maca_versions: [], error_patterns: ["libibumad-dev*Depends:*libibumad3", "held broken packages"],
  ignore_versions: false, owner_role: "Code Owner", owner_account: "", summary: "通信库调整，暂挂 Owner", action: "联系通信库团队", root_team: "通信库", provisional: true };
const rule = { id: 1, revision: 3, config, state: "active", updated_by: "rm", updated_at: "2026-11-23T09:00:00" };
const preview = { preview_id: "a".repeat(32), rule_id: 1, revision: 3, rule_active: true, expires_at: "2026-11-23T09:15:00", items: [
  { id: 10, app: "APP", job: "Test", build: 1, before: { role: "DevOps", account: "m00930" }, after: { role: "Code Owner", account: "alice", summary: config.summary }, eligible: true, manual: false, evidence: { source: "saved_key_error", quotes: ["held broken packages"] } },
  { id: 11, app: "APP2", job: "Test2", build: 1, before: { role: "DevOps", account: "m00930" }, after: { role: "Code Owner", account: "bob" }, eligible: false, manual: true, skip_reason: "已人工处理" },
] };
function mount() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><KnownFaultRules /></QueryClientProvider>);
}
beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(apiGet).mockResolvedValue({ items: [rule] });
  vi.mocked(apiFetch).mockResolvedValue(rule);
  vi.mocked(apiPost).mockResolvedValue(preview);
  vi.mocked(confirmDialog).mockResolvedValue(true);
});
describe("known fault rules", () => {
  it("deletes after confirmation with revision and clears an old preview", async () => {
    mount(); const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "历史匹配" }));
    await user.click(screen.getByRole("button", { name: "预览匹配" }));
    await screen.findByRole("button", { name: "确认应用 1 条" });
    vi.mocked(apiGet).mockResolvedValue({ items: [] });
    await user.click(screen.getByRole("button", { name: "删除 通信库冲突" }));
    expect(confirmDialog).toHaveBeenCalledWith(expect.objectContaining({ confirmText: "删除规则", body: expect.stringContaining("历史依据保留") }));
    expect(apiFetch).toHaveBeenCalledWith("/api/cicd-agent/known-fault-rules/1", { method: "DELETE", body: JSON.stringify({ expected_revision: 3 }) });
    expect(await screen.findByRole("status")).toHaveTextContent("已删除「通信库冲突」");
    expect(screen.queryByRole("button", { name: "确认应用 1 条" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "删除 通信库冲突" })).not.toBeInTheDocument();
  });
  it("does not delete when cancelled and keeps the row on a revision conflict", async () => {
    mount(); const user = userEvent.setup();
    vi.mocked(confirmDialog).mockResolvedValue(false);
    await user.click(await screen.findByRole("button", { name: "删除 通信库冲突" }));
    expect(apiFetch).not.toHaveBeenCalled();
    vi.mocked(confirmDialog).mockResolvedValue(true);
    vi.mocked(apiFetch).mockRejectedValue(new Error("规则已被修改，请刷新后重新确认删除"));
    await user.click(screen.getByRole("button", { name: "删除 通信库冲突" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("请刷新后重新确认删除");
    expect(screen.getByRole("button", { name: "删除 通信库冲突" })).toBeEnabled();
  });
  it("shows deleted rules only through the read-only history filter for owners", async () => {
    const deleted = { ...rule, state: "deleted", deleted_by: "alice", deleted_at: rule.updated_at, config: { ...config, enabled: false } };
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><KnownFaultRules manager={false} viewer="alice" /></QueryClientProvider>);
    const user = userEvent.setup();
    await screen.findByRole("button", { name: "删除 通信库冲突" });
    vi.mocked(apiGet).mockResolvedValue({ items: [deleted] });
    await user.selectOptions(screen.getByLabelText("状态"), "deleted");
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith("/api/cicd-agent/known-fault-rules?include_deleted=true"));
    expect(await screen.findByRole("button", { name: "历史 通信库冲突" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "删除 通信库冲突" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "编辑 通信库冲突" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "历史匹配" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("通信库冲突 启用")).not.toBeInTheDocument();
    vi.mocked(apiGet).mockResolvedValue({ rule: deleted, hit_count: 1, hits: [], versions: [{ revision: 4, config, actor: "alice", created_at: rule.updated_at, action: "deleted" }] });
    await user.click(screen.getByRole("button", { name: "历史 通信库冲突" }));
    expect(await screen.findByText(/已由 alice 于/)).toBeInTheDocument();
    expect(screen.getByText(/v4 · 删除规则/)).toBeInTheDocument();
  });
  it("keeps the close control outside scrolling content and closes on click", async () => {
    const onClose = vi.fn();
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <KnownFaultDialog records={[]} onClose={onClose} onApplied={vi.fn()} />
    </QueryClientProvider>);
    expect(screen.getAllByRole("heading", { name: "已知故障规则" })).toHaveLength(1);
    const close = screen.getByRole("button", { name: "关闭规则管理" });
    expect(close.closest(".known-fault-dialog-header")).not.toBeNull();
    expect(close.closest(".known-fault-dialog-body")).toBeNull();
    await userEvent.setup().click(close);
    expect(onClose).toHaveBeenCalledOnce();
  });
  it("edits optional version and comma-separated scope with revision", async () => {
    mount(); const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "编辑 通信库冲突" }));
    expect(screen.getByLabelText("基础镜像版本（可选）")).toHaveValue("");
    await user.type(screen.getByLabelText("Chip"), "n300, c500");
    await user.click(screen.getByRole("button", { name: "保存 v4" }));
    await waitFor(() => expect(apiFetch).toHaveBeenCalled());
    const options = vi.mocked(apiFetch).mock.calls[0][1];
    const body = JSON.parse(options?.body as string);
    expect(body.expected_revision).toBe(3);
    expect(body.config.chips).toEqual(["n300", "c500"]);
    expect(body.config.maca_versions).toEqual([]);
  });
  it("previews before applying and never selects protected records", async () => {
    mount(); const user=userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "历史匹配" }));
    await user.click(screen.getByRole("button", { name: "预览匹配" }));
    expect(await screen.findByLabelText("选择记录 10")).toBeChecked();
    expect(screen.getByLabelText("选择记录 11")).toBeDisabled();
    expect(vi.mocked(apiPost).mock.calls[0][0]).toBe("/api/cicd-agent/known-fault-rules/1/preview");
    vi.mocked(apiPost).mockResolvedValue({count:1});
    await user.click(screen.getByRole("button", { name: "确认应用 1 条" }));
    await waitFor(() => expect(apiPost).toHaveBeenLastCalledWith("/api/cicd-agent/known-fault-rules/1/apply", { preview_id: "a".repeat(32), record_ids:[10],confirm_manual:"" }));
    expect(await screen.findByRole("status")).toHaveTextContent("已应用到 1 条记录");
  });
  it("changing preview scope invalidates the old selection", async () => {
    mount(); const user=userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "历史匹配" }));
    await user.click(screen.getByRole("button", { name: "预览匹配" }));
    await screen.findByLabelText("选择记录 10");
    await user.click(screen.getByLabelText("包含已人工处理"));
    expect(screen.queryByRole("button", { name: "确认应用 1 条" })).not.toBeInTheDocument();
  });
  it("disabled rules can be previewed but cannot be applied", async () => {
    vi.mocked(apiPost).mockResolvedValue({...preview,rule_active:false});
    mount(); const user=userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "历史匹配" }));
    await user.click(screen.getByRole("button", { name: "预览匹配" }));
    expect(await screen.findByRole("button", { name: "确认应用 1 条" })).toBeDisabled();
  });
  it("keeps edit values on optimistic conflict", async () => {
    vi.mocked(apiFetch).mockRejectedValue(new Error("规则已被修改"));
    mount(); const user=userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "编辑 通信库冲突" }));
    await user.click(screen.getByRole("button", { name: "保存 v4" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("规则已被修改");
    expect(screen.getByLabelText("规则名称")).toHaveValue(config.name);
  });
});

const incidentRecord = { id: 3445, job_name: "Hpc_HTR-Solver_Test", official_name: "HTR-solver", build_number: 1107, code_owner: "dyu", record_source: "test_case_result" as const, normalized_stage: "test case results", chip: "c500" };
const scope = { options: { chips: ["c500", "c600"], platforms: ["ub22_x86", "ub24_x86"], ecc_states: ["ON", "OFF"], case_names: ["MultispeciesTBL", "Coleman"], test_statuses: ["Failed", "Timeout", "Exception"] },
  defaults: { chips: ["c500"], platforms: ["ub22_x86"], ecc_states: ["ON"], case_names: ["MultispeciesTBL"], test_statuses: ["Failed"] } };
it("prefills abnormal selectors and lets owner select multiple platforms and all ECC", async () => {
  vi.mocked(apiPost).mockResolvedValue(scope);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <KnownFaultRules selectedRecords={[incidentRecord]} manager={false} />
  </QueryClientProvider>);
  const user = userEvent.setup();
  await waitFor(() => expect(screen.getByLabelText("ON")).toBeChecked());
  expect(screen.getByLabelText("OFF")).not.toBeChecked();
  expect(screen.getByLabelText("Job")).toBeDisabled();
  expect(screen.getByLabelText("APP")).toBeDisabled();
  expect(screen.queryByLabelText("包含已人工处理")).not.toBeInTheDocument();
  await user.click(screen.getByLabelText("ub24_x86"));
  await user.click(within(screen.getByRole("group", { name: "ECC" })).getByLabelText("全部（不限定）"));
  await user.type(screen.getByLabelText("关联 JIRA", { exact: true }), "MC3-18227");
  await user.type(screen.getByLabelText("原因摘要"), "通信库故障，暂时跟进关联 JIRA");
  await user.click(screen.getByLabelText(/保存后预览已选/));
  await user.click(screen.getByRole("button", { name: "保存规则" }));
  await waitFor(() => expect(apiFetch).toHaveBeenCalled());
  const body = JSON.parse(vi.mocked(apiFetch).mock.calls[0][1]?.body as string);
  expect(body.config.mode).toBe("test_incident");
  expect(body.config.platforms).toEqual(["ub22_x86", "ub24_x86"]);
  expect(body.config.ecc_states).toEqual([]);
  expect(body.config.case_names).toEqual(["MultispeciesTBL"]);
  expect(body.source_record_ids).toEqual([3445]);
  expect(body.config.owner_role).toBe("Code Owner");
  expect(body.config.name).toContain("MC3-18227");
});
it("renders only validated JIRA links", () => {
  const { rerender } = render(<JiraPill id="MC3-18227" />);
  expect(screen.getByRole("link")).toHaveAttribute("href", "https://jira.metax-tech.com/browse/MC3-18227");
  rerender(<JiraPill id="javascript:alert(1)" />);
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

it("lets an owner report a build signature with locked scope and real error prefill", async () => {
  const record = { ...incidentRecord, id: 3113, record_source: "pipeline_diagnosis" as const,
    job_name: "Hpc_Slurm_Release", official_name: "Slurm", normalized_stage: "build image",
    key_error_snippet: "undefined reference to sdkCreateContextV2" };
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <KnownFaultRules selectedRecords={[record]} manager={false} viewer="dyu" />
  </QueryClientProvider>);
  const user = userEvent.setup();
  expect(screen.getByLabelText("规则类型")).toHaveValue("signature");
  expect(screen.getByLabelText("规则类型")).toBeDisabled();
  expect(screen.getByLabelText("失败阶段")).toHaveValue("build image");
  expect(screen.getByLabelText("失败阶段")).toBeDisabled();
  expect(screen.getByLabelText("Job")).toHaveValue("Hpc_Slurm_Release");
  expect(screen.getByLabelText("Job")).toBeDisabled();
  expect(screen.getByLabelText("关键错误（全部匹配）")).toHaveValue(record.key_error_snippet);
  expect(screen.getByLabelText("临时挂靠")).toBeChecked();
  expect(screen.getByLabelText("临时挂靠")).toBeDisabled();
  expect(apiPost).not.toHaveBeenCalled();
  await user.type(screen.getByLabelText("关联 JIRA", { exact: true }), "MC3-18227");
  await user.type(screen.getByLabelText("原因摘要"), "SDK 接口异常，暂挂 Code Owner 跟进");
  await user.click(screen.getByLabelText(/保存后预览已选/));
  await user.click(screen.getByRole("button", { name: "保存规则" }));
  await waitFor(() => expect(apiFetch).toHaveBeenCalled());
  const body = JSON.parse(vi.mocked(apiFetch).mock.calls[0][1]?.body as string);
  expect(body.config.mode).toBe("signature");
  expect(body.config.error_patterns).toEqual([record.key_error_snippet]);
  expect(body.config.owner_role).toBe("Code Owner");
  expect(body.source_record_ids).toEqual([3113]);
});

it("rejects mixed build and test selection before saving an owner rule", async () => {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <KnownFaultRules manager={false} selectedRecords={[
      { ...incidentRecord, record_source: "pipeline_diagnosis", key_error_snippet: "undefined reference to sdkCreateContextV2" },
      { ...incidentRecord, id: 3446 },
    ]} />
  </QueryClientProvider>);
  const user = userEvent.setup();
  await user.type(screen.getByLabelText("关联 JIRA", { exact: true }), "MC3-18227");
  await user.type(screen.getByLabelText("原因摘要"), "SDK 异常");
  await user.click(screen.getByRole("button", { name: "保存规则" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("构建失败和测试异常使用不同的匹配方式");
  expect(apiFetch).not.toHaveBeenCalled();
});
it("shows partial matched and uncovered cases without claiming a whole-record reassignment", async () => {
  vi.mocked(apiPost).mockResolvedValue({ ...preview, items: [{ ...preview.items[0], effect: "仅关联命中 Case，不改变整条记录责任与原因摘要",
    evidence: { source: "structured_test_result", quotes: ["ECC ON / MultispeciesTBL: Failed"], coverage: "partial", matched_count: 1, total_abnormal: 2, unmatched_quotes: ["ECC OFF / Coleman: Failed"] } }] });
  mount(); const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "历史匹配" }));
  await user.click(screen.getByRole("button", { name: "预览匹配" }));
  expect(await screen.findByText("部分命中 1/2 个异常")).toBeInTheDocument();
  expect(screen.getByText("未覆盖的异常")).toBeInTheDocument();
  expect(screen.getByText("ECC OFF / Coleman: Failed")).toBeInTheDocument();
});
