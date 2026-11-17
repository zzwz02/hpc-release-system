# HPC App 发布信息协作系统

用于管理 HPC / AI4Sci App 的发布范围、Owner 文档、Gerrit app_info、QA 结果、CICD 申请与交付，以及发布文档产物。当前运行入口是 `app/main.py`（FastAPI）和 `web/src/main.tsx`（React）。

本文说明当前实现，规则以代码为准；拟建功能见 [发布流程改进建议](docs/release-process-roadmap.md)。仓库根的数据库可能是真实业务库，开发、测试和导出按下文隔离。

## 从哪里开始

| 使用者 | 日常入口与职责 |
| --- | --- |
| RM | 周期管理：初始化或克隆周期、设置 deadline、最终锁定；App 工作台：维护范围与信息；CICD：审批、交付处理；发布文档：导出和检查 |
| Owner | App 工作台：维护和保存本人负责的 App、文档与测试说明，提交新增或 CICD 配置申请 |
| QA | QA：查看测试范围与命令、批量标注结果、上传日志、使用 AI 分析建议；App 工作台：doc deadline 之前维护任意 App 的 app_info（从 Gerrit 拉取或上传） |
| SPD | CICD：查看交付任务、确认交付或退回；Jenkins 失败查询和 CICD 助手辅助排查 |
| Guest | 查看总览、App 和 QA 等矩阵允许的页面；不编辑业务数据 |
| Admin | 系统管理：角色维护、数据库清理、全局 App 删除；前端只进入 `/admin`，不承担 RM 审批职责 |

这是职责摘要，不是权限实现。角色、页签与命名能力以 [access_control.json](shared/access_control.json) 为准；所有权、阶段、锁定与申请状态还会进一步限制操作。后端鉴权是最终边界，前端按钮仅用于展示。

App 工作台和 Jenkins 失败查询中，Owner 默认勾选“只看我的”，RM 默认查看全部。Jenkins 查询的 RM“只看我的”默认不勾选，链接中的明确筛选条件优先。

其他页面：开发 WIKI，以及「AI助手」页签下的五个子页签 Jenkins 失败查询、CICD 助手（旧版 V1 只保留直达地址）、JIRA agent、周报、MCP，各有自己的地址与权限。完整导航见 [routeConfig.ts](web/src/routes/routeConfig.ts)。

## 发布周期怎么运行

1. 首次使用由 RM 导入 CSV。`import_initial_rows()` 只允许在尚无 release 时初始化；同一仓库与分支的行合并为一个 App，没有仓库或分支的行跳过。
2. 后续周期由 RM 从最近一个 release 克隆。代码继承已有快照和 Owner 确认状态，重置 QA 状态、QA 备注、缺失项缓存及快照锁定标记；不会自动要求每个 Owner 重新确认。
3. Owner / RM 在 App 工作台维护发布决策、说明与配置。新增 App 时必须选择类型（HPC/AI4Sci，默认留空），App 类型从统一的 23 类标准词表选择，按 HPC/AI4Sci 筛选；走 CICD-first 流程，没有直接 `/api/apps/new` 创建接口。
4. RM、该 App 的 Owner 和 QA 在 doc deadline 之前从 Gerrit 获取或上传 app_info，记录来源、commit 和同步时间，派生版本、芯片及测试说明。实际内容变化可能使 Owner 确认失效；重复拉取相同内容不会仅因拉取动作而取消确认。
5. QA 使用范围表、命令表和日志记录结果。AI 分析返回建议，最终状态仍由 QA / RM 保存；分析成功不等于自动批准发布。AI 分析在服务器后台运行，同一发布周期同时只有一个；QA 和 RM 都能看到、也能中止别人发起的分析，刷新页面后会自动接上。分析结果完成即保存为“AI 建议”（`qa_ai_suggestions` 表），直到保存 QA 状态、手动丢弃或上传新 log 为止。
6. RM 检查范围、缺项、QA、待处理 CICD 申请与产物，再最终锁定。需要修改时可以解锁，解锁会删除最终产物；目前没有独立的签字审批或不可覆盖的发布包版本库。

总览展示 Doc 未完成 App 数和各 App 的 Doc 状态；App 工作台展示文档待补标记及具体缺项清单，均按下述文档完整性规则计算。Owner 使用普通“保存”，无需提交 doc 确认；“只看doc未完成”可筛选仍有文档缺项的 App。

新增 App 和工作台详情中的 App 类型共用 [标准词表](shared/domain_metadata.json)：HPC 14 类、AI4Sci 9 类，按一级类型筛选，不再汇总历史快照的类型。切换一级类型会清空不适用的标准分类。不提供“其他”选项或自填输入框。历史或自定义类型仅作为对应 App 的“当前值”显示，不进入公共选项。沿用文档字段的编辑权限和截止时间限制。

总览和 App 工作台顶部显示当前 release 的 App freeze（发布范围冻结）与 Doc freeze（文档截止）时间，供 Owner 查看；时间按北京时间展示，未填写时显示“未设置”，切换 release 后同步更新。

阶段由 [phases.py](app/domain/phases.py) 根据锁定标记和 deadline 计算，并非人工填写状态。

```mermaid
flowchart LR
    A[App 冻结前] -->|app freeze deadline| B[App 冻结后]
    B -->|doc deadline| C[文档截止后]
    A -->|RM 最终锁定| D[已最终锁定]
    B -->|RM 最终锁定| D
    C -->|RM 最终锁定| D
    D -->|RM 解锁| E[按当前 deadline 重新判断阶段]
```

- 冻结前可以新增发布范围。冻结后不能升级为 `release`，已在发布范围内的 app_info 更新也不能扩大受控 QA 范围；只有 QA 例外：接口先返回修改点和新增范围不写库，QA 确认接受后才写入，并记一条 `qa_accept_scope_expansion` 审计。RM 和 Owner 仍然被直接拒绝。
- 文档截止前仍可维护文档、app_info 和 Owner 确认；截止后保留的操作包括符合规则的决策调整、CICD 配置、Gerrit 身份、QA 状态与日志。
- 最终锁定后阶段操作表为空，受阶段管控的修改全部拒绝。
- 空 deadline 表示尚未设置截止时间。日期输入提交 `YYYY-MM-DD`，后端 deadline 归一化为该日 `23:59`。

## 三个概念必须区分

| 概念 | 当前实现 |
| --- | --- |
| 发布决策 | `release`：计划进入发布/文档/QA；`cicd_only`：仅 CICD；`stopped`：停止维护/发布。后两者不进入当前生成的发布文档 |
| 文档收录资格 | `qualifies_for_docs()`：决策为 release、无文档类缺项，无需 Owner 确认。**QA 状态不是文档收录门槛** |
| QA 发布资格 | `qualifies_for_final()`：文档条件成立，且 QA 为 `qa_passed` 或 `has_issues`。Manager Review 使用此资格；`has_issues` 可以通过此门槛，不代表问题已关闭 |

文档完整性只检查类型（HPC/AI4Sci）和 App 类型。当 CICD 开发者社区产物选择了镜像或软件包时，还要求填写“开发者社区发布情况”“社区包支持 Python 版本”“社区包支持框架及版本”。文档正文、测试说明、描述、版本、芯片、app_info、Owner 和 Owner 确认均不作为文档完整性门槛。历史 Owner 确认状态仍可保留作记录。

规则见 [gates.py](app/domain/gates.py)、[qa.py](app/domain/qa.py) 和 [domain_metadata.json](shared/domain_metadata.json)。

**最终锁定不是“全部 App 已通过 QA”的审批证明。** 当前锁定生成逻辑采用文档收录条件，缺项 App 可被排除在生成文档之外；它会检查特定未完成的 CICD 决策同步，但没有完整的发布签核流程。对外发布前应显式核对完整计划范围和实际收录范围。

## CICD 与 App 的关系

- `apps.id` 是当前业务身份。`cicd_task_requests.app_id` 关联 App，兼容字段 `task_id` 也保存同一 App ID。`cicd_tasks` 是遗留兼容表，不是当前任务事实源。
- CICD 状态由 App / release 快照和未完成请求派生；`release`、`cicd_only` 对应 Running，`stopped` 对应 Stopped。普通配置申请不允许直接修改 `status`。
- 新增和配置变更均先进入 pending，再由 RM 审批。RM 可以审批自己的申请，记录 `is_self_approved`。
- 审批可立即应用，也可派发 SPD，等交付确认再应用。SPD 可以退回；RM 可以重新派发、按规则应用退回申请，或填写原因后拒绝退回申请。
- CICD 工作台的任务配置是只读的，申请审批与交付操作仍在该页；配置编辑入口在 App 工作台的 CICD tab。
- Running / Stopped 边界变化会联动所有符合条件的未锁定周期，不能只考虑后续周期。启动升级、停止降级、拒绝回滚和冻结跨越的细节见 [业务流程开发约束](.agents/skills/release-system-dev/references/workflows.md)。
- 不提供 CICD Abandoned / 删除生命周期。全局 App 删除归 Admin 管理，代码会检查锁定周期引用。

实现入口：[cicd_service.py](app/services/cicd_service.py)、[decision_sync.py](app/domain/decision_sync.py)、[identity.py](app/identity.py)。仓库身份匹配必须同时考虑仓库与分支；manifest XML 的存储路径与解析后的 Git 身份不能混为一谈。

## JIRA agent（数字员工）

JIRA agent 是按组配置的数字员工，第一阶段处理 HPC 组的 Bug 类工单：收集信息、分类、判断归属、复现、分析，属于本组且能修复时完成修复与验证。部署、配置和迁移步骤见 [JIRA agent 部署与使用](docs/jira-agent.md)，开发约束见 [jira-agent-dev 技能](.agents/skills/jira-agent-dev/SKILL.md)。

| 位置 | 职责 |
| --- | --- |
| 服务器 A（本网站） | 对话、消息、文件、排队、执行记录、JIRA 评论；通过 WebSocket + token 连接 B |
| 服务器 B（组的 `codex app-server`） | agent 本体；本组知识包（AGENTS.md、skills）、Codex 登录凭证、访问 C/D/E 的 SSH 凭证。B 上不部署适配服务 |
| 服务器 C/D/E | 复现、构建、测试环境，由 B 上的执行用户登录。交单时选择：agent 从 RM 维护的系统机器列表中自选，或用户指定多台 `user@host`（逐机上传公钥，统一检查 SSH 和共享数据，异常确认后提交） |

要点：只有当前 JIRA assignee 或 RM 能交单和发消息；工单收到 Codex cybersecurity risk warning 后，非 RM 操作锁定，只能由 RM 处理（owner 仍可查看）。锁定跨对话和 assignee 变更保留，删除历史对话不会解锁，部署时会补录历史错误/告警；agent **只在 JIRA 追加评论**，不改 assignee、状态或代码；每组并发由网站排队控制，网站重启不丢轮次。RM 可在“知识学习”中从 agent 处理过的 Jira 或添加的历史 Jira 批量学习，审核提案后人工更新独立 `jira_agent_skill` 仓库，分别登记入库和部署。知识学习见 [docs/jira-learning.md](docs/jira-learning.md)。完整的找单、对话、排队、学习与恢复规则见 [docs/jira-agent.md](docs/jira-agent.md)。

RM 可在新建对话时选择服务商（例如 OpenAI / DeepSeek / MetaX）、模型和 effort；**同一对话固定服务商，切换服务商必须新建对话**。续办允许调整同一服务商的模型和 effort，排队或运行中不可修改。默认仍使用 B 的默认服务商；默认模型从 app-server 获取，额外服务商从组配置 `MODEL_CATALOGS` 指定的 B 侧模型目录读取，Key 仅保留在 B。MetaX 的 Codex 配置、模型目录和测试限制见 [部署说明](docs/jira-agent.md#metax-自建模型网关)。模型和 effort 在对话内持续保留，新建对话恢复默认。分析结果不自动发布；用户在评论框点击“发送到 JIRA”，编辑正文并选择本轮产物后确认发送，编辑历史可查，已发送轮次禁止重复发送。每轮产物在可展开的回收状态栏中预览和打包下载。

实现入口：[jira_agent_service.py](app/services/jira_agent_service.py)（交单与对话规则）、[jira_agent_runner.py](app/services/jira_agent_runner.py)（排队与执行）、[codex_app_server.py](app/integrations/codex_app_server.py)（通用 Codex 协议客户端）、[jira_agent.py](app/domain/jira_agent.py)（结论 schema、提示词、评论格式）、[JiraAgentPage.tsx](web/src/features/jiraAgent/JiraAgentPage.tsx)，B 侧知识包与启动脚本在 [deploy/jira-agent/](deploy/jira-agent/)。

AI Factory OpenCode 的知识包、网站执行适配和接入限制见 [OpenCode 迁移说明](docs/jira-agent-opencode.md)。支持 RM 在新建任务时选择 Codex / OpenCode，再选择对应服务商和模型；公司 `litellm` 显示为 MetaX LLM。通过独立执行 profile 配置两种服务，`EXECUTOR_BACKEND` 指定默认值，历史对话保留原后端。配置和行为见 [执行后端切换说明](docs/jira-agent-executors.md)。启用前需验证平台后台认证及执行机连接；知识学习服务保持独立。

后续阶段（尚未实现）：按 component 路由到其他组的数字员工、适配类与优化类任务。

## 周报

现阶段是周报的 JIRA 更新检查；以后由 JIRA 数字员工按约定格式的 JIRA 更新自动生成周报，也放在这个页签。

RM 每周上传 PDE HPC Project Plan 周报（.xlsx，每人一页，A 列日期、B 列周报），网站给出每人的周报与 JIRA 问题清单，按 ISO 周留档，可导出 Markdown / CSV。规则沿用原本地脚本 `weekly_report_jira_check.py`：

| 问题 | 判定 | 谁来判 |
| --- | --- | --- |
| 周报日期异常 | 最上面一条的年份早于 2025、晚于今天 7 天以上，或不是本页最新日期 | 代码 |
| 周报未更新 | 最上面日期比报告日期早 3 天以上，或本周更新为空 | 代码 |
| 未写JIRA / JIRA ID不完整 | 工作项没有 JIRA ID；只写了数字、缺项目前缀 | LLM 拆工作项 |
| JIRA不存在 / JIRA无权限 | 接口返回 404 / 403（`[jira]` 的 token 无权浏览该项目） | 代码 |
| JIRA未更新 | 单子 assignee 是本人，窗口内本人没改字段、没写 comment / worklog、也不是新建；Closed / Resolved 照查；一个工作项挂多个本人的单，更新其一即可 | 代码 |
| 更新与周报不符 / 部分相符 | 本人在 JIRA 上的更新与周报描述对不上；拿不准按一致 | LLM |

要点：

- 报告日期默认取各页最上面日期的众数，可在分析前改；周由报告日期的 ISO 周决定（如 `2026-W41`）。日期有问题的页照常分析。
- 周报页 ↔ 账号只来自 RM 在页面“手工对应”里维护的表（页名不分大小写），可按“页名,JIRA 用户名[,不检查]”批量导入。Project、Template 等不是个人的页和不检查的人（如组长）也在这里登记并勾选“不检查”。表里没有的页提示“找不到对应的用户”，只查是否写了 JIRA ID。
- assignee 是别人的单子不查更新。
- 每周只留最后一版：同一周再分析会覆盖，分析失败或被 RM 中止都不动旧版；上传和分析各写一条 `audit`。分析中可点“中止分析”：立即断开进行中的 LLM 请求并停止（正在进行的 JIRA 查询不等待，几秒内自行结束），上传的周报保留到过期，可直接重新分析。分析在服务器后台运行，刷新页面或切走不影响；RM 回到周报页会自动接上正在进行的分析（可看进度、中止）。同一周同时只能有一个分析在跑。
- 周报文件不落盘：只在内存里解析，分析完成或上传 1 小时内没有分析就丢弃，库里只记文件名和大小。
- 网站对 JIRA 只读（GET issue），不评论、不改单，也不自动通知任何人。
- RM 和 Owner 能看各周结果；上传、分析和成员管理需要 `weekly-report.run` 能力（RM）。

实现入口：[weekly_report.py](app/domain/weekly_report.py)（解析、日期规则、问题判定）、[weekly_report_prompts.py](app/domain/weekly_report_prompts.py)（两个 prompt）、[weekly_report_service.py](app/services/weekly_report_service.py)（一次检查、入库、导出）、[weekly_report_jobs.py](app/services/weekly_report_jobs.py)（内存中的上传与后台作业）、[WeeklyReportPage.tsx](web/src/features/weeklyReport/WeeklyReportPage.tsx)。没有单独的配置节：JIRA 用 `[jira]`，大模型用 `[llm]`；JIRA 更新窗口默认 192 小时，在上传周报后的分析窗口里可改。

## MCP（AI助手 → MCP）

网站在 `POST /mcp` 提供 MCP Streamable HTTP 服务（普通请求返回 JSON，用户名确认使用 SSE），供 Claude Code、Codex 等客户端连接。页面地址是 `/mcp-console`（不能用 `/mcp`，否则浏览器刷新会打到 MCP 接口；浏览器直接访问 `/mcp` 会被跳转到页面）。「接入配置」生成个人 token（只显示一次，库里只存 SHA-256），并给出 Claude Code / Codex 的接入命令；「使用统计」展示调用量、失败率、每日调用、按工具/用户的统计及调用日志，不展示会话数、按 token 表格、客户端分类和常操作对象统计。列表最多显示 10 行，超出后内部滚动；调用日志标题与筛选框水平排列。仍可按 token 筛选（只显示 token 名称和前缀）。

- 每人只有一个有效 token：生成新的会吊销旧的（鉴权也只认每人最新的一个）。网页「我的 token」只显示前几位，可重新生成或吊销。
- MCP 接入配置页面统一生成 HTTP 的一键安装命令、各客户端命令和手动配置地址，沿用浏览器当前域名及非默认端口，不使用 `[site] PUBLIC_BASE_URL` 覆盖，也不提供协议选择；网站继续通过原地址访问。服务器须开放对应 HTTP 入口，容器无需配置网站证书；HTTP 会明文传输账号密码和 token，仅用于受控内网。安装脚本按下载请求的协议生成后续账号请求及 MCP 地址，已安装客户端可复用原 token 更新配置，无需卸载。
- HTTPS 由 Nginx 等反向代理终止时，代理须覆盖设置 `proxy_set_header Host $http_host;` 和 `proxy_set_header X-Forwarded-Proto $scheme;`。MCP 返回的脚本、接入地址和附件传输链接会据此保留 HTTPS，避免登录 POST 请求误发到 HTTP 后遇到 301；不会使用 `X-Forwarded-Host` 替换目标主机，也不会将 HTTPS 降级到 HTTP。
- 一键配置：`bash <(curl -fsSL <网站>/api/mcp/setup.sh)`，菜单为 1 一键配置本机 / 2 查询完整 token / 3 重新生成 / 4 卸载本机配置（也可带参数 `configure|status|regenerate|uninstall`）。经 `POST /api/mcp/account`（action=status|regenerate）用域账号密码操作，与登录页同一认证，首次登录同样按 LDAP 组建用户，但不建网站会话；同一用户名 10 分钟内失败 5 次后锁定。脚本直接改 `~/.claude.json` 与 `~/.codex/config.toml`（先备份为 `*.bak-release-mcp`），不依赖 claude/codex 命令，只装 VS Code 扩展也可用；第二台机器复用本机配置里或粘贴的已有 token，选择重新生成则旧 token 在所有机器失效。 配置脚本以彩色区分提示、成功和错误，完整显示已生成或本机可读取的 token，并以加粗横幅提示跨环境复用和重新生成的失效规则；不再输出结尾的 Codex 重启提醒。服务器仍只存摘要，无法恢复未保存在本机的 token 原文。终端自动启用颜色，`NO_COLOR=1` 可关闭，`FORCE_COLOR=1` 可在重定向时保留颜色；API 数据及复制用的配置正文不含颜色控制字符。
- 按客户端配置已有 token：页面“手动配置”按 Claude Code、Codex、其他 harness 折叠展示。Claude/Codex 的命令使用 `MCP_CLIENTS=claude|codex bash <(curl -fsSL <网站>/api/mcp/setup.sh) use-token`，校验已有 token 后只更新指定客户端；未提供 `MCP_TOKEN` 时安全提示粘贴，不创建或重置 token。脚本仅完成一次性配置，客户端仍直接通过 HTTP 连接网站，无需安装本地转发服务。
- 安装结果先显示 MCP URL，完成后将完整 token 放在“重要提示”横幅内，与跨环境复用和重新生成失效的说明一起展示。选项 2 显示本机完整 token 及其有效状态；服务器只保存摘要，无法恢复未保存在本机的 token 原文。已有有效 token 时，一键配置中回车选择重新生成和菜单“重新生成”都会再次提示“其他机器上的旧 Token 将立即失效，是否继续？[y/N]”；回车或选 n 均取消，不生成 token，也不修改本机配置。菜单已移除“仅输出配置方法”；安装成功后不追加其他客户端的接入说明与文档链接。
- 确认等待期间每 15 秒发送 SSE 注释保活，并用 `X-Accel-Buffering: no` 禁用代理缓冲，避免等待用户输入时连接空闲断开、客户端只收到 `Transport closed`。用户名不匹配、拒绝、取消和超时均通过工具错误返回具体原因及 `structuredContent`（`status=not_executed`、`reason`、`retryable=false`），要求 agent 告知用户，不自动重试或代填用户名；再次尝试须由用户明确发起。确认失败日志保留目标工单号。真正的网络故障仍可能导致结果无法送达，不能仅凭断线判断 JIRA 是否已写入。
- 写操作的用户确认：服务端统一按 `read_only=False` 且 `destructive=True` 决定是否要求用户名确认，不依赖工具名或是否提供预览函数；只读或非 destructive 工具无需确认。客户端支持 MCP form elicitation 时，`tools/call` 以 SSE 发出 `elicitation/create`（300 秒超时）。`jira_add_comment` 要求用户手工输入域账号用户名，不预填，去除首尾空白并忽略大小写后与 token 所属账号完整匹配才发送；空值、类型错误、不匹配、拒绝、取消、超时均不发送，不支持 form elicitation 的客户端不能发评论。协议仍使用 `action=accept` 表示提交表单，但仅 accept 不足以发布。评论先通过与网站 JIRA agent 共用的 `app/domain/jira_format.py` 处理格式（当前为 JIRA wiki 行内代码间距修正，保留代码块，不做通用 Markdown 转换），客户端调用前先在对话中展示拟发送的完整评论；确认弹窗对短评论展示全文，长评论只展示最多 240 字符、6 行的摘要并明确标注截断，输入框标题直接提示输入本人域账号用户名，发布时仍使用完整正文并追加署名；空正文和超长内容在弹窗前拒绝。`jira_upload_attachment` 不请求 elicitation 确认，直接返回上传命令；签发票据和实际上传时仍核验权限。日志 `extra_json.confirm` 记录 `username_matched` / `username_mismatch` / `client_cannot_confirm` / `decline` / `cancel` / `timeout`。待确认请求在进程内，须单 worker；所有写操作要求有效、未结束且属于当前 token 的会话，批量调用被拒绝；确认回复绑定发起 token 和会话，提交前再次核验 token 与当前角色。
- 其他 harness 的配置文档链接和「能否弹确认」的核实结果维护在 [mcp_harnesses.json](shared/mcp_harnesses.json)（`confirm` 为 form/none/unknown），页面「手动配置」和脚本的配置/输出结果共用这份列表，对不支持的标注「不推荐」。
- Codex 没有用户名弹窗时，检查当前会话实际生效的审批策略：客户端声明支持 form elicitation 不保证策略允许显示。`approval_policy = "never"` 可能在显示前自动拒绝输入表单；服务端收到 `decline` / `cancel` 不能判断用户是否看到了弹窗，返回信息会说明这一点，Codex 客户端返回拒绝或取消时提示「客户端拒绝或取消，未执行。可能是用户拒绝，也可能是codex设置了Full Access模式。如果是后者，请改为Approve for me，或手动评论。」可在执行端 `~/.codex/config.toml`（设置 CODEX_HOME 时使用该目录）的顶层、所有表头之前替换审批键为 `approval_policy = { granular = { sandbox_approval = false, rules = false, mcp_elicitations = true } }`，保留原 `sandbox_mode`；需要完全访问时可配 `sandbox_mode = "danger-full-access"`。重启后开新会话，避免命令行 `--yolo`、profile、项目配置或客户端“完全访问”预设覆盖回 `never`；不支持细粒度策略的客户端可用 `on-request`。见 [Codex 官方配置参考](https://developers.openai.com/codex/config-reference/)。接入页和脚本给出指引，不自动修改用户审批/沙箱策略；服务端发布更新无需用户重新安装脚本或重发 token，客户端审批策略须在执行端配置。
- 鉴权：`Authorization: Bearer rsmcp_...`。每次请求实时读取 token 对应用户的当前角色，须在 `shared/access_control.json` 的 `mcp` 页签内；吊销或角色变更在后续鉴权时生效，附件下载、上传及确认后的提交都会重新核验；上传还会重新检查当前 assignee；MCP 评论和附件上传均不检查 JIRA agent 风险锁。统计和日志 RM（`mcp.logs.view.all`）看全部，其他人只看自己。
- 工具：`jira_search`、`jira_pull_issue`（默认只查询并返回工单字段、状态、描述、评论和附件列表，直接回答用户，不创建本地文件或下载附件；仅在用户明确要求下载/保存时传 `save_to_local=true`，才返回 issue.md 保存指引和附件下载命令。保存目录优先使用 `target_dir`，未指定时为 `jira/<KEY>/`，`include_attachments=false` 可只保存正文；查询模式下即使传了目录或附件选项也不签发下载票据。附件链接 30 分钟内有效，票据存在进程内，所以网站须保持单 worker）、`jira_add_comment`（只限当前 assignee 或 RM，经用户名确认后发送，不受 JIRA agent 的 cybersecurity risk 锁限制，也不解除该锁；以 `[jira]` 账号发出，正文末尾注明网站用户和客户端）、`jira_upload_attachment`（同样只限 assignee 或 RM，不受 JIRA agent 风险锁限制，也不解除该锁；MCP 读不到本机文件，所以返回一次性的 `curl --data-binary @文件 PUT /api/mcp/uploads/<票据>` 命令，由客户端执行，上传时再核对一次权限，单文件 50 MB，成功一次即失效、失败可重试，记为 `upload` 日志）。
- Jenkins 失败查询：`jenkins_search_failures` 支持日期、关键词、任务、应用、责任人、阶段、芯片等筛选与分页（默认每页 20，最多 100）；`jenkins_get_failure` 按记录 ID 返回后端保存的完整详情，包括已有的错误原因、关键错误片段、处理建议、责任变更历史及测试汇总。缺失字段不代表已诊断成功，也不等同于完整 console 日志。复用 `[cicd_agent]` 配置和网页查询权限，回收站仅 RM 可读；均为只读工具，不触发用户名确认、不重跑构建。无需更新客户端脚本，客户端重新发现工具后即可使用。
- Jenkins 原始错误：`jenkins_get_build_errors` 接受失败记录中的 `build_url`，默认读取构建信息和失败 JUnit case 的错误详情、堆栈及标准输出；`source=console` 按 `next_start` 分段读取原始控制台日志，`has_more` 表示仍有未读内容，`building` 仅表示构建仍在运行。`source=artifact` 配合 `artifact_path` 可读取构建归档列表中的自定义 JSON 测试报告。未发布测试报告时明确标记缺失，不宣称测试通过，也不把构建 SUCCESS 当作所有 case 通过。凭据配置在 `[cicd_agent]` 的 `JENKINS_BASE_URL`、`JENKINS_USERNAME`、`JENKINS_API_TOKEN`、`JENKINS_TIMEOUT_SECONDS`，每次调用现读；只允许配置的 Jenkins 构建地址，禁止跟随重定向，仅发 GET；TLS 使用系统受信 CA，支持已安装内部 CA 的部署环境。
- 文本附件：`jira_read_attachment(issue_key, attachment_id)` 在服务端核对附件归属后返回文本，下载上限 2 MiB、每页最多 500 行 / 24000 字符。默认识别 UTF-8 / 带 BOM 的 UTF-16，可显式指定 GB18030；二进制或超限附件仍使用下载功能。用返回的 `next_start_line`、`next_start_column` 和 `expected_sha256` 续读，超长行不会静默丢失。
- Jenkins 直接发现：`jenkins_list_jobs` 支持任务名称过滤、目录和分页；`jenkins_list_builds` 返回任务构建及链接，日期为北京时间的构建启动日期（首尾日均包含）。这两个工具直接访问 Jenkins，不依赖 CICD Agent。过滤应用于当前扫描页，空结果仍可能有 `next_offset`；目录通过 `parent_url` 逐层查询，不做无限递归。保留所有构建状态，不能据 SUCCESS 判定 case 全部通过。
- 按 case 取证：现有 `jenkins_get_build_errors` 增加 `case_name`，结合 JUnit、自定义 `cicd-test-results/*.json` 和日志返回指定 case 的结果、错误上下文、来源位置。单次最多扫描 1 MiB 日志、10 份自定义报告；`console.has_more` 为真时用 `console.next_start` 继续，可改 `source=console` 避免重复拉取报告。未找到仅代表当前扫描范围内未定位；纯文本提及和明确 case 起始标记分开标注，并行日志仍可能交错。原始日志分页读取保留。
- 跨系统关联：JIRA 拉取、失败记录、构建及 case 查询补充 `correlations`，包含明确记录的工单/构建链接、应用版本、镜像 tag/digest、仓库等字段，并附来源和 JSON 字段路径；JIRA 原生 issue link 与正文提及分别标注。没有新增聚合工具，不按名称或时间猜测同一故障；无关联字段不等于已证明不存在关联。实际数据是否完整仍取决于上游记录。
- HPC 专家方法：`skill_load`（只读，所有可用 MCP 的角色都能调）把 skill 的方法正文下发给客户端，先给主方法，`page=build|diagnosis` 按需再取参考页；当前提供 `cu-bridge` 和 `jira-format`；后者直接读取已有 `jira-issue-manager` skill 的 `references/jira-format.md`，仅含排版规则。读的是网站随附的知识包副本 `deploy/jira-agent/hpc/`（打包副本，不是正式发布源 `jira_agent_skill` 仓库）。服务端 `instructions` 里提示先调用它，Claude Code 与 Codex ≥ 0.167.1 会自动加载（Codex 0.166 不读服务端 instructions）。只能下发方法文本，不含可执行脚本。
- 扩展：在新模块里 `register(Tool(...))` 并在 `mcp_tools.load_tools()` 导入。工具声明 `category`、`read_only`、`destructive`、可选 `roles` 与 `log_args`（脱敏）；`confirm` 仅定制确认文案，不提供时使用工具名称和参数的通用预览，不会跳过 destructive 写操作的用户名确认。返回的 `ToolLog` 写入通用日志列 `target_type/target/extra_json`，无需改表即可进入统计页。
- 代码：[mcp.py](app/api/routers/mcp.py)、[mcp_protocol.py](app/services/mcp_protocol.py)、[mcp_tools.py](app/services/mcp_tools.py)、[mcp_jira_tools.py](app/services/mcp_jira_tools.py)、[mcp_skill_tools.py](app/services/mcp_skill_tools.py)、[mcp_service.py](app/services/mcp_service.py)；表 `mcp_tokens`、`mcp_sessions`、`mcp_call_logs`（主库）。日志目前不自动清理。

## 数据与文档产物

| 数据 | 存储与边界 |
| --- | --- |
| App | `apps`：全局仓库身份、别名和 CICD 配置 |
| 周期快照 | `snapshots`：以 `(release_id, app_id)` 为键，业务字段存于 `data_json` |
| 发布周期、时间线 | `releases` 与 `release_schedule` 是两张独立表；当前没有周期外键将时间线条目和 release 强制绑定 |
| 申请和交付 | `cicd_task_requests`；申请记录与 App 关联，部分跨周期信息存于 payload |
| QA 日志 | `qa_logs.content` 为 BLOB，每个 release 当前只保留一份，重新上传覆盖；旧 `storage_path` 用于兼容迁移 |
| 发布产物 | `artifacts` 以 `(release_id, kind)` 为键；同类草稿重新生成会覆盖，不是历史版本库 |
| 用户、会话、审计 | `users`、`sessions`、`audit`；这些数据不应整体导出到文档或测试夹具 |
| WIKI | `wiki_articles`、`wiki_images`，图片存于数据库 |
| 周报 | `weekly_report_weeks`（每个 ISO 周一行，重新分析覆盖）、`weekly_report_findings`、`weekly_report_members`、`weekly_report_items`（LLM 拆分结果缓存）；周报 xlsx 不保存 |
| CICD 助手会话 | 独立 SQLite 库，由 `ASSISTANT_DATABASE_URL` 指定；不写入主业务库 |
| JIRA agent | 独立 SQLite 库 `JIRA_AGENT_DATABASE_URL`（对话、轮次、时间线、文件索引）；上传文件与拉回的产物在 `JIRA_AGENT_DATA_DIR`；Codex thread 与工作目录在服务器 B |

常规生成的四类产物为 `release_note`、`manual`、`ai4sci`、`data`。Manager Review CSV 单独生成；测试范围 CSV 按需导出，不是 artifacts 的一个 kind。最终锁定生成上述四类 final 产物，不会自动把 Manager Review 升格为最终审批记录。

生成文档是一个时间点的结果，不能假定后续编辑已同步到旧草稿。C500/X201 发布说明、wiki 发布页和 AI4Sci 用户手册的更新使用 [文档整合技能](.agents/skills/c500-manual-integrator/SKILL.md)，先指定目标 release，避免误取另一个周期的数据。

## 代码结构与事实源

```text
app/api/routers/       HTTP、依赖和权限入口
app/services/          业务编排与事务；部分历史 SQL 尚未下沉
app/domain/            阶段、决策、门槛、权限与解析规则
app/repositories/      数据访问
app/db/                主库与助手库连接、建表和兼容处理
app/integrations/      LDAP / Gerrit / Jira / LLM / Codex app-server 集成
web/src/               React 页面、HTTP 客户端、查询缓存和 UI 状态
shared/                跨前后端权限、词表和 Gerrit 路径
deploy/jira-agent/     JIRA agent 服务器 B 的启动脚本与 HPC 知识包
deploy/jira-evaluation/ 测试初评 skill，随网站一起部署
.agents/skills/        开发、JIRA agent 开发与 C500/X201 文档工作流（.claude/skills 为指向它的软链接）
```

- 权限：`shared/access_control.json` → Python `domain/permissions.py` / React `lib/accessControl.ts`。
- 稳定词表和字段描述：`shared/domain_metadata.json` → 后端 `domain/shared_metadata.py` 及前端对应 lib。
- Gerrit 路径：`shared/integrations.json` → `app/config.py` / 前端 `lib/git.ts`；浏览器只取得它所需的非敏感配置。
- 运行时服务配置：`release_system.conf` → `app/runtime_config.py`，每次使用时现读。
- 时间：新写入为 `app/timeutil.py` 的北京时间无时区字符串；**旧库仍可能有 UTC ISO 数据**，不能对全部值统一加 8 小时。

`server.py`、`index.html`、`release_system/` 是旧实现与测试兼容参考，日常开发不修改，其行为也不能推翻当前实现。开发约束见 [release-system-dev 技能](.agents/skills/release-system-dev/SKILL.md)。

## 安装和本地开发

后端按 `pyproject.toml` 使用 Python 3.11+，依赖未锁定版本；前端依赖见 `web/package-lock.json`。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cd web
npm ci
cd ..
```

开发实例使用独立数据库，下面启动一个空实例，再在界面导入测试数据：

```bash
export NO_PROXY=localhost,127.0.0.1
export no_proxy=localhost,127.0.0.1
export DB_PATH=/tmp/release-system-dev.db
export ADMIN_PASSWORD_FILE=/tmp/release-system-dev-admin.local
export ASSISTANT_DATABASE_URL=sqlite:////tmp/release-system-dev-assistant.db
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

另一个终端从 `web/` 运行 `npm run dev`（5173，`/api` 代理到 8000），详见 [前端说明](web/README-web.md)。

首次初始化会创建 `app/domain/authn.py` 中的固定开发账号（没有仅开发环境启用的开关），部署前应处理。Admin 不存在时依次使用 `HPC_ADMIN_PASSWORD`、`ADMIN_PASSWORD_FILE` 指定的文件或随机口令。会话没有服务端过期策略。

生产形态由单个进程服务 API 和前端：在 `web/` 运行 `npm run build` 校验并打包内置测试用例、生成 `web_dist/`，再从仓库根启动 uvicorn。构建需要 Python 3；用例包位于 `app/resources/jira_test_cases/_packages/`，随 `app/` 一起部署。启用测试初评时，还需保留 `deploy/jira-evaluation/` 目录及其中的隐藏目录 `.agents/`。用例加载与维护见 [内置测试用例](docs/jira-agent.md#内置测试用例)。**保持单 worker**：QA 任务状态、JIRA agent 队列以及周报的上传和作业都在进程内。

## 集成配置

LDAP、JIRA、大模型、CICD Agent、网站对外地址和各组 JIRA 数字员工的配置统一放在根目录 `release_system.conf`（已 gitignore），分为 `[auth]`、`[ldap]`、`[jira]`、`[llm]`、`[cicd_agent]`、`[dingtalk]`、`[proxy]`、`[site]`、`[jira_agent:<组名>]`、`[jira_learning:<组名>]`、`[jira_evaluation:<组名>]` 几节。大模型一节供 QA AI 分析和周报等所有功能共用，代码里统一经 [llm.py](app/integrations/llm.py) 的 `ask_json()` 调用；原来的 `[qa_llm]` 已改名为 `[llm]`，键名去掉 `QA_` 前缀，仍写旧节名时会提示如何改。复制 `release_system.conf.example` 起步，各键含义与必填规则见其中注释。配置在每次使用时现读，修改后即时生效。旧的 `ldap.conf` / `jira.conf` / `qa_llm.env` / `jira_agent.conf` 已不再读取，升级时把内容搬到对应节。

同一域名/IP 部署多个网站时，可增加 `[auth] SESSION_COOKIE_NAME` 隔离登录会话，例如 8011 使用 `hpc_session_8011`、8013 使用 `hpc_session_8013`。浏览器 Cookie 不按端口隔离；不同站点必须配置不同名称。本地登录、LDAP 登录、身份读取、受保护接口和退出统一使用该配置，且不回退读取或清除旧名称。缺少整个 `[auth]` 节时保持历史 `hpc_session` 行为；一旦配置该节，名称必填。修改名称后需重新登录，不影响已提交任务。

Codex 可用 `MODEL_PROVIDER` 和 `MODEL` 设置本站新对话的默认服务商及模型：单后端配置写在 `[jira_agent:<组名>]`，使用执行 profile 时写在 `[jira_executor:<组名>:codex]`。OpenCode 沿用 `OPENCODE_PROVIDER` 和 `MODEL`。配置示例见 [对话模型设置](docs/jira-agent.md#对话服务商模型与-effort)。

`[jira_agent:<组名>]` 可用 `MODEL_PROVIDER` 和 `MODEL` 设置本站新对话的默认服务商及模型，配置示例见 [对话模型设置](docs/jira-agent.md#对话服务商模型与-effort)。

环境变量只放文件位置和少数开发参数（下表），由 `app/config.py` 的 `Settings` 从环境变量和根目录 `.env` 读取，改后需重启。前后端共用的约定在 `shared/*.json`；调优参数和固定业务规则（如派单 JIRA 的项目、Component、issue 类型和 ETA 字段）是代码常量。新增配置放在哪里见 [release-system-dev 技能](.agents/skills/release-system-dev/SKILL.md) 的“配置落点”。

| 配置入口 | 作用 |
| --- | --- |
| `DB_PATH` / `ADMIN_PASSWORD_FILE` | 主业务库与 Admin 初始口令文件 |
| `RUNTIME_CONF_PATH` | 上述统一配置文件路径，默认根目录 `release_system.conf` |
| `GERRIT_SSH_BASE_URL` | 覆盖共享的 Gerrit SSH origin；前端格式化也使用它时需重新构建 |
| `ASSISTANT_DATABASE_URL` | 助手会话库；当前仅支持 `sqlite:///` URL |
| `ASSISTANT_HISTORY_LIMIT` / `ASSISTANT_SUMMARY_*` | 助手上下文窗口及滚动摘要配置 |
| `JIRA_AGENT_DATABASE_URL` / `JIRA_AGENT_DATA_DIR` | JIRA agent 独立库与文件目录 |
| `JIRA_AGENT_RUNNER_ENABLED` | 是否在进程内运行 JIRA agent 队列 |
| `HPC_ADMIN_PASSWORD` | 首次创建 Admin 时使用的口令 |

## 只读检查、备份与验证

检查真实库用 SQLite URI `mode=ro` 和 `PRAGMA query_only=ON`。不要用 `app.db.connection.connect()` 或 `GET /api/state`，它们会建表、补默认账号或回写缺失项。

```python
import sqlite3
from pathlib import Path

uri = Path("release_system.db").resolve().as_uri() + "?mode=ro"
with sqlite3.connect(uri, uri=True) as conn:
    conn.execute("PRAGMA query_only=ON")
    print(conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0])
```

在线备份用 SQLite backup API 或 `sqlite3 ... .backup`，不要直接复制活跃 WAL 数据库的主文件；主库、助手库、JIRA agent 库分别备份，备份不提交 Git。恢复、迁移和清理先在副本验证。

测试入口：后端 `python -m pytest -q`；前端 `npm run build`、`npm run lint`、`npm test`、`npm run test:e2e`。隔离参数与 E2E 端口见 [验证说明](.agents/skills/release-system-dev/references/verification.md)，golden 见 [golden 说明](tests/golden/README.md)。

## 文档维护

README 负责产品、使用入口和运行方式；技能负责开发约束，`references/` 放按需读取的细节；部署手册与功能建议放 `docs/`。同一规则只写在一处，其他地方链接过去；不把一时的业务数量、特定模型名或机器路径写成永久要求。

## 钉钉通知

在 `release_system.conf` 的 `[dingtalk]` 填写 `ACCESS_TOKEN`、加签 `SECRET` 和要 @ 的 `USERID`（多个 ID 用逗号分隔）。`ACCESS_TOKEN` 留空关闭通知；配置现读，填好后无需重启。机器人须启用加签安全设置。`[proxy]` 的 `URL` 配置公共 HTTP/HTTPS 代理（例如 `http://proxy.sha-dc01.metax-tech.com:1080`），服务按需接入，目前钉钉和大模型（`[llm]`）使用，其他服务不自动切换；`LLM_BASE_URL` 是 `metax-tech.com`、`metax-internal.com` 或其子域名时大模型直连，不走代理；修改后下次发送或调用生效；留空或省略则直连，不读取环境代理变量。

- JIRA agent 每分钟检查完成、失败或意外中断的轮次，用工单号、本轮发起人的姓名和网页结论/操作标记发送一句话；姓名读取网站用户资料，缺失时回退显示该轮发起人的域账号。失败和意外中断附上简短原因（如 cybersecurity、model capacity、codex disconnected），未分类错误提示查看对话详情；交付不完整时明确提示，不报成功。主动取消不通知。首次启用只接收启用后结束的轮次，之后停机期间漏发的轮次会补发，每轮通知一次。
- Jenkins 在北京时间每天 10:00–20:00 的整点（包含 10:00 和 20:00，其他时段不查询、不告警）查询一次网页同源的 `/api/v1/failures/summary`，按责任组聚合，北京时间开始/结束日期均为当天，不附加用户筛选。所有 Code Owner 总错误数 **>20**、DevOps（SPD）总错误数 **>30** 时发送一条包含两项数量的通知；当天发送成功后不再发送，次日重新计算。首次启动不立即补查，等待下一个整点；允许时段内整点启动则立即查询。
- 成功回执保存在 JIRA agent 数据库的 `notification_receipts`，重启不会重复告警；失败在后续轮询重试，不影响 JIRA 处理。远端已接收但本地尚未记录时发生断网/退出，重试仍可能重复一条消息（钉钉没有幂等键）。首次启用前的旧轮次不补发。
- RM 登录后可访问 `/api/notifications/status` 查看是否启用、最近检查时间及脱敏错误；单 worker 运行，与 JIRA runner 的部署要求一致。Jenkins 未配置时跳过其检查。
