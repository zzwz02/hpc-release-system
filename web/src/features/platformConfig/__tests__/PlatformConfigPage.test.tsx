import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet, apiPost, apiFetch } from "../../../api/http";
import { PlatformConfigPage } from "../PlatformConfigPage";
vi.mock("../../../api/http", () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiFetch: vi.fn() }));
const registry = {default_agent_id:"c", selection_revision:2, active:{agent_name:"Codex",revision:1,model:""}, agents:[
  {id:"c",name:"Codex",engine:"codex",revision:1,enabled:true,model:"",timeout_seconds:600,checked_revision:1,check:{ok:true,message:"已登录"}},
  {id:"o",name:"GLM",engine:"opencode",revision:3,enabled:true,model:"litellm/GLM-5.3",variant:"cicd-low",timeout_seconds:600,base_url:"https://agent.example",has_api_key:true,checked_revision:3,check:{ok:true,message:"实例健康"}}
]};
const catalog = {version:"1.18.30",models:[
  {id:"litellm/GLM-5.3",name:"GLM-5.3",provider_id:"litellm",variants:["cicd-low"],output_limit:16384},
  {id:"litellm/deepseek-v4-flash",name:"DeepSeek",provider_id:"litellm",variants:[]}
]};
beforeEach(() => {vi.resetAllMocks();vi.mocked(apiGet).mockResolvedValue(registry);vi.mocked(apiPost).mockResolvedValue(catalog);});
function mount() {return render(<MemoryRouter><PlatformConfigPage /></MemoryRouter>);}

const activeOpenCode = () => ({...registry, default_agent_id:"o", active:{agent_name:"GLM",revision:3,model:"litellm/GLM-5.3",variant:"cicd-low"}});

it("saving the current agent immediately shows the applied model without another activation", async()=>{
  vi.mocked(apiGet).mockResolvedValue(activeOpenCode());
  mount();const row=await screen.findByRole("region",{name:"GLM"});
  expect(within(row).getByRole("button",{name:"正在使用"})).toBeDisabled();
  await userEvent.click(within(row).getByRole("button",{name:"编辑"}));
  expect(screen.getByText(/保存时自动检查连接/)).toBeVisible();
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  await userEvent.selectOptions(screen.getByLabelText("模型"),"litellm/deepseek-v4-flash");
  vi.mocked(apiGet).mockResolvedValue({...activeOpenCode(), selection_revision:3,
    active:{agent_name:"GLM",revision:4,model:"litellm/deepseek-v4-flash",variant:""},
    agents:[registry.agents[0],{...registry.agents[1],revision:4,model:"litellm/deepseek-v4-flash",variant:"",checked_revision:4}]});
  await userEvent.click(screen.getByRole("button",{name:"保存"}));
  expect(await screen.findByText(/配置已保存并生效/)).toHaveTextContent("deepseek-v4-flash");
  expect(screen.getByText(/当前生效：/)).toHaveTextContent("deepseek-v4-flash");
  const body=JSON.parse(vi.mocked(apiFetch).mock.calls[0][1]!.body as string);
  expect(body).toMatchObject({expected_revision:3,expected_selection_revision:2,model:"litellm/deepseek-v4-flash",variant:""});
  expect(apiPost).toHaveBeenCalledTimes(1); // discovery only; save checks/applies atomically on the backend
  expect(screen.queryByLabelText("名称")).not.toBeInTheDocument();
});

it("failed connection check during save keeps the form and previous effective model",async()=>{
  vi.mocked(apiGet).mockResolvedValue(activeOpenCode());
  vi.mocked(apiFetch).mockRejectedValue(new Error("保存失败：HTTP 401。原配置及当前生效模型未改变。"));
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"GLM"})).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  await userEvent.selectOptions(screen.getByLabelText("模型"),"litellm/deepseek-v4-flash");
  await userEvent.click(screen.getByRole("button",{name:"保存"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("原配置及当前生效模型未改变");
  expect(screen.getByText(/当前生效：/)).toHaveTextContent("GLM-5.3");
  expect(screen.getByLabelText("模型")).toHaveValue("litellm/deepseek-v4-flash");
  expect(apiPost).toHaveBeenCalledTimes(1);
});

it("shows unapplied legacy edits and never claims an older backend applied the save",async()=>{
  vi.mocked(apiGet).mockResolvedValue({...activeOpenCode(),active:{agent_name:"GLM",revision:2,model:"litellm/GLM-5.3"}});
  mount();const row=await screen.findByRole("region",{name:"GLM"});
  expect(within(row).getByText(/有未应用的旧版修改/)).toBeVisible();
  await userEvent.click(within(row).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  await userEvent.click(screen.getByRole("button",{name:"保存"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("配置已保存但尚未生效");
  expect(screen.queryByText(/配置已保存并生效/)).not.toBeInTheDocument();
});

it("keeps non-default profile selection explicit without exposing stored secrets", async () => {
  mount(); const row=await screen.findByRole("region",{name:"GLM"});
  expect(screen.queryByText(/小管家/)).not.toBeInTheDocument();
  await userEvent.click(within(row).getByRole("button",{name:"编辑"}));
  expect(screen.getByLabelText("API Key")).toHaveValue("");
  expect(within(row).getByRole("button",{name:"设为默认"})).toBeDisabled();
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/repro-agents/discover-models",{
    agent_id:"o",expected_revision:3,base_url:"https://agent.example",api_key:"",workdir:"/home/opencode/workspace"
  });
  expect(screen.getByLabelText("模型 Variant（可选）")).toHaveValue("cicd-low");
  expect(screen.getByText(/实例生成上限：16,384 token/)).toBeVisible();
  await userEvent.clear(screen.getByLabelText("名称")); await userEvent.type(screen.getByLabelText("名称"),"GLM updated");
  await userEvent.click(screen.getByRole("button",{name:"保存"}));
  await screen.findByRole("status"); expect(apiPost).toHaveBeenCalledTimes(1);
  const body=JSON.parse(vi.mocked(apiFetch).mock.calls[0][1]!.body as string);
  expect(body).toMatchObject({expected_revision:3,name:"GLM updated",api_key:""});
  await userEvent.click(within(row).getByRole("button",{name:"检查连接"}));
  await waitFor(()=>expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/repro-agents/o/check",{expected_revision:3}));
  await waitFor(()=>expect(within(row).getByRole("button",{name:"设为默认"})).toBeEnabled());
  await userEvent.click(within(row).getByRole("button",{name:"设为默认"}));
  await waitFor(()=>expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/repro-agents/o/select",{expected_revision:3,expected_selection_revision:2}));
});
it("keeps editing after a version conflict and never activates on failed save",async()=>{
  vi.mocked(apiFetch).mockRejectedValue(new Error("配置已被更新，请刷新后重新编辑"));
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"GLM"})).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  await userEvent.click(screen.getByRole("button",{name:"保存"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("配置已被更新");
  expect(screen.getByLabelText("名称")).toHaveValue("GLM");expect(apiPost).toHaveBeenCalledTimes(1);
});

it("discovers before a name or model exists, saves full IDs and resets variants on model change",async()=>{
  mount();await screen.findByRole("region",{name:"GLM"});
  await userEvent.click(screen.getByRole("button",{name:"新增 Agent"}));
  expect(screen.getByRole("button",{name:"读取模型"})).toBeDisabled();
  await userEvent.type(screen.getByLabelText("服务地址"),"https://new.example");
  await userEvent.type(screen.getByLabelText("API Key"),"new-secret");
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/repro-agents/discover-models",{
    base_url:"https://new.example",api_key:"new-secret",workdir:"/home/opencode/workspace"
  });
  expect(apiFetch).not.toHaveBeenCalled();
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
  await userEvent.selectOptions(screen.getByLabelText("模型"),"litellm/GLM-5.3");
  await userEvent.selectOptions(screen.getByLabelText("模型 Variant（可选）"),"cicd-low");
  await userEvent.selectOptions(screen.getByLabelText("模型"),"litellm/deepseek-v4-flash");
  expect(screen.getByLabelText("模型 Variant（可选）")).toHaveValue("");
  expect(screen.getByLabelText("模型 Variant（可选）")).toBeDisabled();
  expect(screen.getByText("完整模型 ID：litellm/deepseek-v4-flash")).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("名称"),"OpenCode DeepSeek");
  await userEvent.click(screen.getByRole("button",{name:"保存"}));
  await waitFor(()=>expect(apiFetch).toHaveBeenCalledTimes(1));
  const body=JSON.parse(vi.mocked(apiFetch).mock.calls[0][1]!.body as string);
  expect(body).toMatchObject({name:"OpenCode DeepSeek",model:"litellm/deepseek-v4-flash",variant:"",api_key:"new-secret"});
  expect(apiPost).toHaveBeenCalledTimes(1);
});

it("invalidates discovered models when address, key or workdir changes",async()=>{
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"GLM"})).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  await userEvent.clear(screen.getByLabelText("服务地址"));
  await userEvent.type(screen.getByLabelText("服务地址"),"https://changed.example");
  expect(screen.getByLabelText("模型")).toBeDisabled();
  expect(screen.getByRole("button",{name:"读取模型"})).toBeDisabled();
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
  await userEvent.type(screen.getByLabelText("API Key"),"replacement");
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(screen.getByRole("button",{name:"保存"})).toBeEnabled();
  await userEvent.type(screen.getByLabelText("API Key"),"-rotated");
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  await userEvent.click(screen.getByText("更多连接选项"));
  await userEvent.type(screen.getByLabelText("工作目录"),"/project");
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
});

it("keeps the draft after discovery errors and allows retry without saving",async()=>{
  vi.mocked(apiPost).mockRejectedValueOnce(new Error("OpenCode GET 请求失败: HTTP 401"));
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"GLM"})).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("401");
  expect(screen.getByLabelText("名称")).toHaveValue("GLM");
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByRole("button",{name:"保存"})).toBeEnabled();
  expect(apiFetch).not.toHaveBeenCalled();
});

it("requires choosing again when the saved model disappeared instead of choosing another automatically",async()=>{
  vi.mocked(apiPost).mockResolvedValue({...catalog,models:[catalog.models[1]]});
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"GLM"})).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(screen.getByLabelText("模型")).toHaveValue("");
  expect(screen.getByLabelText("模型 Variant（可选）")).toHaveValue("");
  expect(screen.getByRole("status")).toHaveTextContent("已不可用");
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
});

it("drops a removed variant with a visible notice",async()=>{
  vi.mocked(apiPost).mockResolvedValue({...catalog,models:[{...catalog.models[0],variants:[]}]});
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"GLM"})).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(screen.getByLabelText("模型")).toHaveValue("litellm/GLM-5.3");
  expect(screen.getByLabelText("模型 Variant（可选）")).toHaveValue("");
  expect(screen.getByRole("status")).toHaveTextContent("已不可用");
});

it("cannot change the connection or submit while discovery is pending",async()=>{
  let resolve!: (v:typeof catalog)=>void;
  vi.mocked(apiPost).mockImplementation(()=>new Promise(r=>{resolve=r;}));
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"GLM"})).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(screen.getByLabelText("服务地址")).toBeDisabled();
  expect(screen.getByRole("button",{name:"取消"})).toBeDisabled();
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
  resolve(catalog);
  await waitFor(()=>expect(screen.getByRole("button",{name:"保存"})).toBeEnabled());
});

it("still allows Codex configuration without remote discovery",async()=>{
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"Codex"})).getByRole("button",{name:"编辑"}));
  expect(screen.queryByRole("button",{name:"读取模型"})).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button",{name:"保存"}));
  await waitFor(()=>expect(apiFetch).toHaveBeenCalledTimes(1));
  expect(apiPost).not.toHaveBeenCalled();
});

it("does not allow saving an empty model catalog",async()=>{
  vi.mocked(apiPost).mockResolvedValue({models:[]});
  mount();await userEvent.click(within(await screen.findByRole("region",{name:"GLM"})).getByRole("button",{name:"编辑"}));
  await userEvent.click(screen.getByRole("button",{name:"读取模型"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("未返回可选模型");
  expect(screen.getByRole("button",{name:"保存"})).toBeDisabled();
});

it("deletes a non-default profile only after confirmation and preserves the default", async()=>{
  mount();const row=await screen.findByRole("region",{name:"GLM"});
  expect(within(screen.getByRole("region",{name:"Codex"})).getByRole("button",{name:"删除"})).toBeDisabled();
  await userEvent.click(within(row).getByRole("button",{name:"删除"}));
  expect(apiFetch).not.toHaveBeenCalled();
  expect(screen.getByRole("region",{name:"删除 Agent 确认"})).toHaveTextContent("历史任务继续保留");
  await userEvent.click(screen.getByRole("button",{name:"取消删除"}));
  expect(screen.queryByRole("region",{name:"删除 Agent 确认"})).not.toBeInTheDocument();
  expect(apiFetch).not.toHaveBeenCalled();
  await userEvent.click(within(row).getByRole("button",{name:"删除"}));
  vi.mocked(apiGet).mockResolvedValue({...registry,agents:[registry.agents[0]]});
  await userEvent.click(screen.getByRole("button",{name:"确认删除"}));
  await waitFor(()=>expect(apiFetch).toHaveBeenCalledWith("/api/cicd-agent/repro-agents/o",{
    method:"DELETE",body:JSON.stringify({expected_revision:3})}));
  await waitFor(()=>expect(screen.queryByRole("region",{name:"GLM"})).not.toBeInTheDocument());
  expect(screen.getByRole("status")).toHaveTextContent("历史分析及远端实例保留");
  expect(apiPost).not.toHaveBeenCalled();
});

it("keeps the profile and explains a delete version conflict",async()=>{
  vi.mocked(apiFetch).mockRejectedValue(new Error("配置已被更新，请刷新后再删除"));
  mount();const row=await screen.findByRole("region",{name:"GLM"});
  await userEvent.click(within(row).getByRole("button",{name:"删除"}));
  await userEvent.click(screen.getByRole("button",{name:"确认删除"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("刷新后再删除");
  expect(row).toBeInTheDocument();
  expect(screen.getByRole("button",{name:"取消删除"})).toBeEnabled();
});
