# 在网页选择 Codex / OpenCode 执行后端

网站现在可以同时连接 Codex 和 OpenCode。RM 在新建工单对话或「测试设置」中，依次选择 **执行后端 → 模型服务商 → 模型**。网站继续负责工单、文件、排队、执行记录和评论，所选后端负责读取 skill、调用模型、执行命令和产生结果。两种后端共用网站的任务流程，没有增加另一套 Jira 处理流程，也没有修改 skill 内容。

这次是代码功能；原部署不会自动获得另一种执行服务。管理员需配置两种服务并部署代码，页面才会同时显示两个选项。原单后端配置仍能使用。知识学习和 AI 初评保持各自独立配置。

## 页面行为

- RM 可以为每个新对话、每批测试选择后端。普通用户继续使用组的默认后端。
- 选择 OpenCode 后，服务商列表来自该实例的原生 `/provider`，只包含已连接且有模型的服务商。公司网关 `litellm` 显示为 **MetaX LLM**。Kimi、DeepSeek 等外部服务商需先在该 OpenCode 实例配置接口和 Key，页面不负责创建凭据。
- 选择 Codex 后，默认服务商及模型来自 app-server，可用 Codex profile 的 `MODEL_PROVIDER` 和 `MODEL` 覆盖本站新对话的默认值；额外服务商沿用 `MODEL_CATALOGS` 和 B 侧 provider 配置。
- 切换后端会清除表单中之前的服务商、模型和推理强度。OpenCode 从原生模型目录读取可用 `variants` 作为推理档位，并在执行时传递所选 `variant`；`default` 沿用 OpenCode 配置，不传额外档位。没有声明档位的模型只显示默认设置。Codex 展示其模型目录声明的强度。
- 一个对话固定执行后端和服务商。空闲时可调整同一服务商下的模型；切换后端或服务商要新建对话，原对话不会跨引擎迁移。
- 工单对话和测试详情显示实际后端；OpenCode 对话继续提供「在 OpenCode 中查看」。

「已连接」表示实例已有服务商配置，不等于所有模型都经过推理实测。网络、额度、模型权限仍由相应模型服务决定。

OpenCode 的模型 `options.reasoningEffort` 或 `options.effort` 与已声明的 variant 匹配时，网站将其显示并采用为默认档位。额外服务商的默认模型优先读取原生 `/config` 的 `model`；网站默认服务商及其默认模型仍由执行 profile 决定，因此可以让网站默认 MetaX LLM，同时让切换到 Kimi Code 时默认选中其指定模型。

## 配置两个执行服务

`release_system.conf` 中，`[jira_agent:HPC]` 保留工单归属、机器检查、超时和并发等共同规则，并指定默认后端。连接地址、认证、工作目录、SSH 密钥路径和模型配置分别放在 `[jira_executor:HPC:codex]`、`[jira_executor:HPC:opencode]`。

下面是结构示例，地址、路径和占位值必须替换为部署环境已验证的配置：

```ini
[jira_agent:HPC]
DISPLAY_NAME = HPC 数字员工
COMPONENTS = PDE_HPC
JIRA_MEMBERS_GROUP = pde_hpc
EXECUTOR_BACKEND = opencode
MAX_CONCURRENT = 2
TURN_TIMEOUT_SECONDS = 7200
DATASET_PATH = /pde_hpc/dataset
DATASET_EXPECTED_SOURCES = []
DATASET_PROBE_RELATIVE_PATH =
DATASET_PROBE_EXPECTED_VALUE =

[jira_executor:HPC:codex]
CODEX_WS_URL = ws://codex-host:4510
CODEX_WS_TOKEN = <Codex capability token>
WORKSPACE_ROOT = /home/hpc-agent/hpc-jira-agent/workspaces
SSH_KEY_PATH = /home/hpc-agent/.ssh/id_ed25519
MODEL_PROVIDER =
MODEL =
MODEL_CATALOGS =
# 例如 {"deepseek": "/home/hpc-agent/.codex/deepseek-models.json"}

[jira_executor:HPC:opencode]
OPENCODE_URL = https://your-instance.agent.example.com
OPENCODE_AUTH_TYPE = bearer
OPENCODE_TOKEN = <AI Factory API 访问密钥>
OPENCODE_AGENT = hpc-jira
OPENCODE_PROVIDER = litellm
MODEL = deepseek-v4-flash
WORKSPACE_ROOT = /home/opencode/workspace/hpc-jira-agent/workspaces
SSH_KEY_PATH = /home/opencode/workspace/.jira-agent/ssh/id_ed25519
OPENCODE_CA_FILE = /etc/company-ca.pem
```

配置要点：

1. 两个 profile 都应完整填写。profile 不继承组配置里的连接、认证、目录、SSH 路径或模型字段，避免另一台机器的配置混入。`SSH_KEY_PATH` 可空，但自填执行机器需要该后端自己的公钥。`MODEL` 对 OpenCode 必填；Codex 的 `MODEL_PROVIDER` 和 `MODEL` 可空，使用规则见 [对话模型设置](jira-agent.md#对话服务商模型与-effort)。
2. `OPENCODE_TOKEN` 是网站访问实例的认证密钥，与 OpenCode 内部访问模型网关的 Key 不同。不能填浏览器 SSO Cookie。原有 basic 认证配置仍可使用，前提是平台为该实例提供这种接入方式。
3. HTTPS 证书继续校验。`OPENCODE_CA_FILE` 指向网站服务器上的公司 CA 文件；为空时沿用系统信任及 `SSL_CERT_FILE`。
4. 默认后端由 `[jira_agent:HPC] EXECUTOR_BACKEND` 决定。两种后端均配置成 profile 后，可以修改这个值；已有对话仍从原 profile 获取认证。
5. 每组并发上限由两种后端共同使用。例如 `MAX_CONCURRENT = 2` 表示该组总共最多运行两轮，不是每种后端各两轮。
6. 每个后端都需要准备相同版本的知识包和相应执行机访问权限。网站选择后端不会自动复制部署目录、模型 Key、SSH 私钥或历史会话。

从旧单后端配置迁移时，将原连接、目录、SSH、模型字段原样放入相应 profile；特别是地址必须保持一致。补齐另一份 profile 后再切换默认值。没有 profile 时，旧 `[jira_agent:HPC]` 的配置方式继续生效。

## 为什么旧任务不会被切走

创建对话时，网站保存后端类型、服务地址、工作目录根、SSH 密钥路径、模型目录和 OpenCode agent 等绑定信息，**不保存凭据副本**。后续续办、恢复、文件回收和归档都先读取该绑定，再从对应 profile 获取当前凭据。

如果原后端被删掉，或 profile 改指向另一实例，旧任务会报错停止，不能拿旧 session ID 去新实例继续。更新认证密钥可在地址不变的情况下进行。没有绑定信息的早期历史对话只在默认后端仍为 Codex 时按旧逻辑执行；切换默认值前，应按 [迁移说明](jira-agent-opencode.md) 备份并补齐历史绑定，不能仅凭新增 profile 猜测旧会话所属实例。

批量测试在提交时也保存后端绑定，后台准备知识包时按绑定取包。这样即使提交后修改默认后端，待准备的批次仍使用原服务。测试依然冻结当次知识包，保留原有可复核机制。

自填执行机器的公钥上传、SSH 验证、数据检查均从选定后端发起。上传会话检查后端、地址和密钥路径；预检查凭据还绑定工作目录等配置。另一后端的检查结果不能直接用于提交，需要重新检查。

## 接口变更

| 接口 | 新参数 / 作用 |
| --- | --- |
| `GET /api/jira-agent/executors?group=HPC` | RM 获取可选后端及默认后端，不返回认证信息 |
| `GET /api/jira-agent/models` | 可传 `executor_backend`；续办传 `conversation_id`，读取该对话绑定服务的模型 |
| 新建对话、测试运行、测试批次 | 请求可传 `executor_backend: codex / opencode`；省略则使用默认值 |
| SSH 公钥信息、上传会话、执行预检查 | 同样传所选 `executor_backend` |
| 对话详情、测试配置快照 | 返回实际 `executor_backend`，便于查看记录 |

接口仍执行权限和模型合法性校验；只修改浏览器请求不能越过 RM 权限，也不能改变已有对话的后端。

## 本轮验证范围

使用临时 SQLite、本机 Codex WebSocket 协议端和 OpenCode HTTP/PTY 协议端，验证任务创建、模型选择、文件传输、结论回收、旧对话续办、批次后台准备、权限和预检查隔离。OpenCode 测试端在临时目录执行文件命令，不访问真实 Jira、GPU 或外部模型。

浏览器验证启动方式：

```bash
# 后端：使用安装了仓库依赖的 Python
python -m tests.harnesses.run_jira_testing_site --port 18791 --executors
# web 目录：
API_TARGET=http://127.0.0.1:18791 npm run dev -- --host 127.0.0.1 --port 18792 --strictPort
JIRA_EXECUTOR_E2E_URL=http://127.0.0.1:18792 npm run test:e2e -- e2e/jira-executor-switch.spec.ts
```

这些验证覆盖网站的切换机制；正式部署仍需使用部署环境的两个服务地址分别进行验收。

### 2026-11-05 验证记录（北京时间）

| 检查 | 结果 |
| --- | --- |
| 原有 Jira agent、机器预检查、测试用例、测试批次、OpenCode 协议回归 | 198 项通过 |
| 配置解析、新增后端切换、知识学习系列、测试批次兼容性回归 | 139 项通过；与上一行有重叠，不相加作为独立用例数 |
| 最后一次后端切换及 OpenCode 协议复核 | 31 项通过 |
| Jira agent 前端组件回归 | 82 项通过；新增后端预检查断言后，该文件 5 项再次通过 |
| TypeScript / Vite 构建、ESLint | 通过；构建仍提示现有较大资源包 |
| Chromium 实际页面提交 | 2 项通过：工单后端/服务商选择与历史绑定；测试设置、批量提交、配置回读及窄屏布局 |

本轮遇到的环境问题及处理：首次后端回归受到代理影响，连接本地 WebSocket 测试端失败；设置 `NO_PROXY=localhost,127.0.0.1` 后重跑通过。首次浏览器启动未找到默认缓存中的匹配版本，改用本机已有的 `/tmp/jira-testing-browsers`。Vite 开发服务因文件监听数量达到上限退出，改由隔离 FastAPI 服务提供 `web_dist` 构建结果，浏览器访问 `http://127.0.0.1:18791` 完成验证。没有修改系统文件监听上限。

未执行：8013 线上部署、真实 Jira 写入、真实 SSH 目标登录、外部模型推理。本轮没有改动 8013 的服务配置、已安装 skill 或模型 Key。
