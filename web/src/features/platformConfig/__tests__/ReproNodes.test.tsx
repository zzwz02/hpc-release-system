import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { apiGet, apiPost, apiFetch } from "../../../api/http";
import { PlatformConfigPage } from "../PlatformConfigPage";
vi.mock("../../../api/http", () => ({apiGet:vi.fn(),apiPost:vi.fn(),apiFetch:vi.fn()}));
const low={name:"owner-x86-133",arch:"amd64",docker_host:"ssh://bot@10.2.118.133",priority:50,enabled:true,extra_hosts:{},buildkit_config:"/worker/buildkit.toml"};
const high={...low,name:"owner-x86-84",docker_host:"ssh://bot@10.0.100.84",priority:200};
const pool={source:"platform",revision:3,nodes:[low,high]};
beforeEach(()=>{
  vi.resetAllMocks();vi.mocked(apiGet).mockResolvedValue(pool);
  vi.mocked(apiFetch).mockImplementation(async(_url,init)=>({...pool,...JSON.parse(init!.body as string),revision:4}));
  vi.mocked(apiPost).mockResolvedValue({ok:true,message:"Docker 连接和架构检查通过",architecture:"amd64",docker_version:"29",checked_at:"2026-11-27T00:00:00"});
});
function mount(){return render(<MemoryRouter initialEntries={["/platform-config?section=nodes"]}><PlatformConfigPage/></MemoryRouter>);}

it("opens node settings directly and displays highest priority first",async()=>{
  mount();await screen.findByRole("region",{name:high.name});
  expect(screen.getByRole("link",{name:/复议节点/})).toHaveAttribute("aria-current","page");
  expect(apiGet).toHaveBeenCalledWith("/api/cicd-agent/repro-nodes");
  expect(screen.getAllByRole("region").map(el=>el.getAttribute("aria-label")).filter(Boolean)).toEqual([high.name,low.name]);
  expect(screen.queryByText("新增 Agent")).not.toBeInTheDocument();
});
it("checks connectivity without saving and toggles only the chosen node",async()=>{
  mount();const row=await screen.findByRole("region",{name:high.name});
  await userEvent.click(within(row).getByRole("button",{name:"检查连接"}));
  expect(await within(row).findByRole("status")).toHaveTextContent("检查通过");
  expect(apiPost).toHaveBeenCalledWith("/api/cicd-agent/repro-nodes/check",{node:high});
  expect(apiFetch).not.toHaveBeenCalled();
  await userEvent.click(within(row).getByRole("button",{name:"停用"}));
  await waitFor(()=>expect(apiFetch).toHaveBeenCalledTimes(1));
  const body=JSON.parse(vi.mocked(apiFetch).mock.calls[0][1]!.body as string);
  expect(body).toEqual({expected_revision:3,nodes:[low,{...high,enabled:false}]});
  expect(await within(row).findByRole("button",{name:"启用"})).toBeEnabled();
});
it("adds a node with priority, preserves existing nodes, and does not request credentials",async()=>{
  mount();await screen.findByRole("region",{name:high.name});await userEvent.click(screen.getByRole("button",{name:"新增节点"}));
  await userEvent.type(screen.getByLabelText("节点名称"),"new-node");
  await userEvent.type(screen.getByLabelText("Docker SSH 地址"),"ssh://bot@10.0.100.85");
  await userEvent.clear(screen.getByLabelText("使用优先级"));await userEvent.type(screen.getByLabelText("使用优先级"),"300");
  expect(screen.queryByLabelText(/密码|私钥/)).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button",{name:"检查当前填写"}));
  expect(apiFetch).not.toHaveBeenCalled();
  await waitFor(()=>expect(screen.getByRole("button",{name:"保存节点"})).toBeEnabled());
  await userEvent.click(screen.getByRole("button",{name:"保存节点"}));
  await waitFor(()=>expect(apiFetch).toHaveBeenCalledTimes(1));
  const body=JSON.parse(vi.mocked(apiFetch).mock.calls[0][1]!.body as string);
  expect(body.nodes.slice(0,2)).toEqual([low,high]);
  expect(body.nodes[2]).toMatchObject({name:"new-node",priority:300,docker_host:"ssh://bot@10.0.100.85",extra_hosts:{}});
  expect(screen.queryByRole("form",{name:"编辑复议节点"})).not.toBeInTheDocument();
});
it("preserves edits after a revision conflict and offers explicit refresh",async()=>{
  vi.mocked(apiFetch).mockRejectedValue(new Error("节点配置已被更新，请刷新后重新编辑"));
  mount();await userEvent.click(within(await screen.findByRole("region",{name:high.name})).getByRole("button",{name:"编辑"}));
  await userEvent.clear(screen.getByLabelText("使用优先级"));await userEvent.type(screen.getByLabelText("使用优先级"),"400");
  await userEvent.click(screen.getByRole("button",{name:"保存节点"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("已被更新");
  expect(screen.getByLabelText("使用优先级")).toHaveValue(400);
  await userEvent.click(screen.getByRole("button",{name:"刷新"}));
  await waitFor(()=>expect(screen.queryByRole("form",{name:"编辑复议节点"})).not.toBeInTheDocument());
});
it("shows no-enabled warning without inventing a local node",async()=>{
  vi.mocked(apiGet).mockResolvedValue({...pool,nodes:[{...high,enabled:false}]});
  mount();expect(await screen.findByText(/没有已启用的构建节点/)).toBeInTheDocument();
  expect(screen.queryByText("Worker 本机 Docker")).not.toBeInTheDocument();
});
it("shows check failures and prevents edits while a check runs",async()=>{
  let resolve!: (value:unknown)=>void;
  vi.mocked(apiPost).mockImplementation(()=>new Promise(r=>{resolve=r;}));
  mount();const row=await screen.findByRole("region",{name:high.name});
  await userEvent.click(within(row).getByRole("button",{name:"检查连接"}));
  expect(within(row).getByRole("button",{name:"停用"})).toBeDisabled();
  resolve({ok:false,message:"Docker 连接失败：permission denied",checked_at:"2026-11-27T00:00:00"});
  expect(await within(row).findByRole("status")).toHaveTextContent("permission denied");
  await waitFor(()=>expect(within(row).getByRole("button",{name:"停用"})).toBeEnabled());
});
