---
name: release-system-dev
description: Develop, debug, or review this HPC release collaboration repository using its current FastAPI/React architecture, release and CICD rules, and isolated verification workflow.
---

# 发布协作系统开发

适用于本仓库的功能开发、修复和代码审查。先读根目录 [README](../../../README.md) 了解产品与入口，再沿当前调用链确认行为；历史文档、注释与旧实现只提供线索。用户明确要求变更的规则可以调整，不能用旧规范否决已授权的工作。

## 按任务读取

- 发布决策、App、QA、审批/交付、最终产物：读 [workflows.md](references/workflows.md)，再看对应 domain、service 和测试。
- 前端：读 [web/README-web.md](../../../web/README-web.md)。交互修改要验证实际页面和真实请求形状。
- 测试、迁移、运行环境：读 [verification.md](references/verification.md)。文档修改只做相称的链接、语法和事实检查。
- JIRA agent（对话、队列、Codex app-server 客户端、服务器 B 知识包）：读相邻的 [jira-agent-dev](../jira-agent-dev/SKILL.md) 技能。
- C500/X201 发布说明、wiki 发布页和 AI4Sci 用户手册的更新使用相邻的 `c500-manual-integrator` 技能，本技能不代替其中的文档规则。

## 修改落点与事实源

当前运行层为 `app/`、`web/`、`shared/`；离线工具在 `tools/`；隔离测试与脚本在 `tests/`（按 `architecture/`、`core/`、`platform/`、`release_lifecycle/`、`cicd_agent/`、`jira_agent/`、`ai_tools/`、`harnesses/` 组织）。

`app/` 采用模块化单体分层，由 `tests/architecture/test_boundaries.py` 静态校验 5 条结构边界：
- `app/core/`：基础设施（`config.py`、`runtime_config.py`、`context.py`、`identity.py`、`timeutil.py`、`shared_metadata.py`、`db/`、`security/`、`api/`），只依赖标准库/三方库。
- `app/integrations/`：纯外部适配器（含 `jira/` 与 `agent_runtime/`），只可导入 `app.core.*`，不可导入 `app.modules.*`。
- `app/modules/`：五个业务子域（`platform`、`release_lifecycle`、`cicd_agent`、`jira_agent`、`ai_tools`）。跨子域调用**必须**通过 `app.modules.<name>.public` 且遵守无环 DAG（`platform` 无出边）；router 必须保持薄层（禁止直连 integrations/repo 或写 SQL）；service/domain 禁止原生 SQL（SQL 集中于 `repo*.py`、`schema/`、`app/core/db/`、`archive_repo.py`）；禁止模块级后台单例（全部 runner/poller/registry 由 `AppContext` 管理）。
- 静态权限唯一来源为 `shared/access_control.json`（`app/modules/platform/auth/permissions.py` / `web/src/lib/accessControl.ts`）；词表与字段描述为 `shared/domain_metadata.json`（`app/core/shared_metadata.py`）；Gerrit 路径配置在 `release_system.conf` 的 `[gerrit]` 节（由 `app/core/config.py` 解析并经 `/api/platform/auth/me` 运行时下发给前端）；路径解析统一从 `app.core.config` 导入 `PROJECT_ROOT`。
- 修改常量、默认值、状态、身份或权限前，先全仓搜索同义定义。让消费者使用现有权威实现，不复制角色数组、状态谓词或仓库解析。
- 所有权、阶段、锁定与申请状态由后端组合静态权限。读取模型已有 `allowed_actions` 时前端消费它；后端仍需重新鉴权，缓存中的动作列表不是写入凭证。
- `app/core/identity.py` 处理仓库短路径、manifest 存储身份与 Git 解析。使用 App ID 做当前身份；涉及历史匹配同时检查仓库与分支，不能仅按 URL、名称或模型名合并。

## MCP 开发第一原则：用户接入后自动获得更新

MCP 的功能、权限规则和 skill 内容应由网站服务端统一提供和更新。用户完成首次接入后，服务端发布更新应通过现有连接或正常重连生效，不要求用户重新下载脚本、修改接入配置或在各台使用机器上重新部署。

- 保持客户端直接连接远程 HTTP MCP；不要为了新增功能引入需要用户自行维护版本的本地 Python 转发脚本、代理或辅助服务。
- 接入脚本只负责首次配置，不把“重新运行安装脚本”作为日常升级机制。新增能力应优先使用服务端工具和标准 MCP 协议能力。
- 设计和评审 MCP 变更时，检查既有客户端配置能否继续使用、工具与 skill 更新如何被客户端发现。若存在客户端缓存或能力限制，应明确实际刷新方式与兼容行为，不能把需要手工下载安装或重新部署的方案称为自动更新。

## 配置落点

新增一个可调的值前，依次问：换一个部署环境它会变吗？前端也要用吗？按答案放到下面唯一一处，不在两处各放一份。

| 放在哪 | 放什么 | 例子 |
| --- | --- | --- |
| `release_system.conf`（`app/core/runtime_config.py` 读取） | 随部署变化的外部连接、账号与密钥、按服务器能力调的参数 | JIRA 地址/token、LDAP、CICD Agent、`[jenkins:<站点>]`、`[gerrit]`、`[jira_agent:<组>]`、`[jira_executor:<组>:<后端>]`、`[site] PUBLIC_BASE_URL`（通用大模型与钉钉机器人由网页「平台配置」管理） |
| 环境变量（`app/core/config.py` 的 `Settings`，可写 `.env`） | 文件在哪里，以及测试/隔离实例需要切换的开关 | 各库路径、`RUNTIME_CONF_PATH`、`JIRA_AGENT_RUNNER_ENABLED`、`ASSISTANT_*` |
| `shared/*.json` | 前后端必须一致、需版本化的约定 | 权限矩阵、词表 |
| 所在模块顶部的常量 | 其余一切：调优参数、固定业务规则、固定外部实例的标识 | `GERRIT_FETCH_WORKERS`、派单 JIRA 的项目/Component/类型/ETA 字段 |

`release_system.conf` 的规则：

- 键名大写，节名小写；每个集成一节，按组的对象用 `[前缀:<名>]`（如 `[jenkins:pde]`、`[jenkins:cicd]`、`[jira_agent:<组>]`、`[jira_executor:<组>:<后端>]`），`[jira]` 使用无前缀键名。新增键同步更新 `release_system.conf.example`（`tests/core/test_runtime_config.py` 与 `tests/core/test_migrate_runtime_conf.py` 会校验它）和 README 的节列表；`app/core/runtime_config.py` 严格拒绝已废弃节（`[dingtalk]`、`[llm]`、`[qa_llm]`）及旧节名/旧前缀键并抛出指明迁移的 `ConfigError`。
- 代码不替缺失的键补值：整节缺省表示该集成未配置；必填键用 `runtime_config.required()` / `required_int()` 读取，缺失时抛出指明节与键的 `ConfigError`；可选键为空只表示关闭对应功能，不能在代码里换成某个具体值。
- 每次使用时调用 `runtime_config.section()` 现读，不在模块级、`app.state` 或启动时缓存，保证改文件即时生效；配置升级或核验可使用 `tools/migrate_runtime_conf.py --check / --write`。
- 不为这些键再开环境变量覆盖，也不恢复旧的单独配置文件；密钥只出现在该文件中，不写入日志、接口返回或提交。
- 配置错误要让使用者看得到：接口返回可读的错误或提示，不能只写日志后静默跳过。

常量写在使用它的模块顶部、大写命名、注释说明取值理由，不建集中的常量文件，也不为它开放配置。确有部署差异再按上表移到 conf，而不是先加开关备用。

## 数据与外部调用

仓库根 `release_system.db` 可能是真实业务库：只读检查和测试隔离按 [verification.md](references/verification.md)，不读取认证密钥、口令哈希、会话 token。测试、迁移演练和故障复现用临时库或一致性备份；只有任务范围包含真实数据变更时才执行迁移、清理或恢复。

只有 JIRA agent 相关数据（对话与轮次、知识学习、测试用例与评测，以及 `jira_agent_turn` 通知回执）放在 `jira_agent_tasks.db`（CICD 助手会话在 `assistant_conversations.db`）；其他业务数据以及非 JIRA agent 的定时通知状态与去重回执（如 `notification_channels`、`notification_receipts`、`notification_repo_watches`）默认放在主库 `release_system.db`。三套数据库均通过 `app/core/db/migrations.py` 的 `_schema_migrations` 机制在 `open_*_db()` 初始化。

新增写操作把读取最新状态、检查权限/锁定、条件更新及审计放在同一事务边界。考虑 SQLite 写锁和冲突处理；整份 JSON 写回应有版本校验，不能只因套了 `transaction()` 就认定不会丢失更新。保存冲突必须可见，禁止静默覆盖。

同步 Git、LDAP、HTTP 和重计算不要直接堵在 `async def` 的事件循环里；使用同步路由、线程池或异步客户端。网络请求不占用长时间数据库写事务。Jira 等不可回滚的外部副作用需考虑重试幂等、失败状态和补偿，不能仅凭本地事务宣称原子性。

## 前端与时间

- 提供当前表格 CSV 下载的页面，网页和 CSV 必须始终采用一致的业务列定义、列顺序、行数据、筛选、排序及合并规则。网页按 App 等维度分组时，CSV 展开同一范围的明细。修改列或数据处理后，用相同筛选条件对比网页与实际下载文件，覆盖空值和数值 `0`。
- 保持按需刷新，不新增周期轮询；现有按秒轮询清单与缓存默认值见 [web/README-web.md](../../../web/README-web.md)。
- 设计缓存时同时考虑用户身份、release、查询参数与返回形状；账号切换、401、写操作需要合适的取消/清理/失效。共用查询键不能对应不同权限或字段集合。
- 共享周期选择使用 `uiStore`；编辑表单保留未保存变更保护。密集列表采用可检索表格或主从布局，选中项目后详情应直接可见。
- Markdown 使用统一 `Markdown.tsx` + DOMPurify，不增加任意 HTML 注入出口。
- 新业务事件使用 `app/core/timeutil.py` 的 `beijing_timestamp()`；deadline、日期分别使用对应归一化函数。日期输入使用 `DateInput`，提交 `YYYY-MM-DD`。
- 旧库可同时含带时区 ISO 与北京时间字符串。先统计列与嵌套字段的格式，再在副本制定迁移；禁止整库无差别加 8 小时或去掉 offset 后声称时区已转换。

## 完成标准

按 [verification.md](references/verification.md) 验证受影响行为，报告实际通过、失败和未执行项。前后端变更核对实际 payload / response，不能只通过双方各自的 mock。行为变更需要更新对应测试和文档，不删用例或放宽 golden 来掩盖错误。

保持工作区清晰，不提交数据库、配置密钥、备份、`node_modules/`、`web_dist/` 或临时报告。不要硬编码分支、测试数量、协作者模型或提交署名。用户未要求团队协作时单代理执行；未要求提交或部署时不把它们当成必需步骤。
