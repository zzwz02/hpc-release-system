---
name: jira-agent-dev
description: Develop, debug, or review the JIRA agent (per-group digital employee) in this repository — website-side conversations/queue/JIRA comments, the Codex app-server WebSocket client, the server-B knowledge pack (AGENTS.md + skills), and its isolated and end-to-end verification.
---

# JIRA agent 开发

适用于 JIRA agent 的功能开发、排障和审查。通用仓库约束（分层、真实数据保护、前端与时间规则）仍按 [release-system-dev](../release-system-dev/SKILL.md) 执行；产品说明见 [README](../../../README.md) 的 JIRA agent 一节，部署与迁移见 [docs/jira-agent.md](../../../docs/jira-agent.md)。

## 不可随意改变的边界

以下是用户明确定下的规则。新的明确需求可以调整，但不能在实现中顺手放宽：

- **A/B 分工**：网站（A）只管理对话、消息、文件、排队、执行记录和 JIRA 评论，通过 WebSocket + capability token 直连组服务器 B 上的 `codex app-server`。**B 上不写适配服务**，只有启动命令、知识包、Codex `auth.json` 和访问 C/D/E 的 SSH 凭证。沙箱与审批策略由 B 的启动参数决定，A 在 `thread/start`、`turn/start` 中不传 sandbox/approval。
- **执行机器**（交单时二选一，续办沿用 `execution_config_json`）：
  - 自动模式从本组 RM 维护的系统机器中按需选择一台或多台。指定模式保存结构化目标列表和机器类型说明，数据依赖固定自动判断；页面逐台添加机器，不提供批量粘贴、机器使用方式或共享数据依赖选项，新任务统一由 agent 按需选择，兼容历史任务已保存的全部需要策略；单个 SSH 目标仍由 `shared/domain/config.py` 的 `parse_ssh_target` 严格校验，不能用分号拼接传 SSH。
  - 指定模式每次交单逐台经 `shared/ssh_key_service.py` 上传 B 的公钥并验证，密码只经 PTY 转发，不存储或记录；提醒使用专用测试账号及公钥不会自动失效。
  - `shared/preflight_service.py` 从 B 检查每台 SSH；仅自填机器额外检查数据目录（实际来源、小文件可读性及可选标识），系统机器的数据检查标记 skipped 且不产生数据告警，配置在 `[jira_agent:<组>] DATASET_*`；未配置/超时不能算通过。`POST /execution-preflights` 支持 JSON 与 NDJSON。
  - 检查快照持久化，有效期不超过 10 分钟和逐机 SSH 凭证剩余时间；最终交单携带 `preflight_id`、`request_id`、`acknowledged_issue_ids`，在创建任务的同一事务里消费全部凭证。任务创建失败必须回滚消费；同请求重试返回原任务，跨用户/组/用途/版本及改变内容的请求被拒绝。
  - 自填全部需要时任何 SSH 失败阻止提交；候选池可排除失败项。数据异常确认只允许继续独立工作，不代表所需测试输入可用。出队复核、容器与具体数据复核另做，不能省略多机必需节点。
  - 新轮结果用 `machines_used` 数组，旧 `machine` 仅兼容单机。对话配置固定，换机新建对话；恢复已有远端轮次使用已存机器范围。
- **只评论**：agent 不改 assignee、不转单、不 resolve、不提交代码；网站把结构化结论渲染成评论追加到 JIRA，由 assignee 决定下一步（human-in-the-loop）。
  - 是否发评论按轮次由用户选（交单和发消息都带 `post_comment`，默认 true）。一轮内以最后一条消息为准（合并、steer 都会覆盖 `jira_agent_turns.post_comment`），runner 收尾时重新读取。不发时照样渲染 `comment_body` 并记 `jira_comment` 事件 `status: skipped`，`comment_status` 保持空，重试接口不接受。给 agent 的提示词和 outputSchema 不区分两种轮次。
- **谁能操作**：只有当前 JIRA assignee 或 RM 能交单、发消息，每次写操作都实时读 JIRA 校验。查看权限为对话 owner、交单人或 RM。页签角色只来自 `shared/access_control.json` 的 `jira-agent`。
- **找单**（`GET /api/jira-agent/issues?q=`，分类逻辑在 `shared/domain/config.py` 的 `parse_issue_query`）：
  - 留空时，普通用户看 `assignee = "<网站用户名>" AND status != Closed`，RM 看 `assignee in membersOf("<JIRA_MEMBERS_GROUP>")`。不能用 `currentUser()`，它指向 release_system.conf `[jira]` 的 token 账号。
  - 输入是一个 `项目KEY-数字`（字母开头，允许数字和下划线）时读这张单，找不到列入 `missing`；只由多个编号组成时报错“一次只能查询一个 JIRA 编号”（用户明确要求只支持一个）。
  - RM 专用 `?scope=handled`（`conversations/issue_query_service.py` 的 `list_handled_issues`）：数据库里所有交给过 agent 的工单，含 JIRA 已关闭的，按最近活动排序且不截断；状态用 `key in (...)` 分批查 JIRA，必须带 `validateQuery=false`，否则任一编号不存在时整条 JQL 报 400。
  - 其他输入原样作为 JQL，JIRA 返回 400 时把 `errorMessages` 回给用户。
  - 不识别工单网址（业务 JIRA 地址与测试环境不同）。搜索用 `[jira]` 账号的可见范围，交单仍校验 assignee 或 RM。
- **对话隔离**：一个对话 = 一个 Codex thread + B 上一个工作目录，owner 是交单时的 assignee（RM 代操作时 owner 仍是 assignee）。
  - assignee 变更后旧对话关闭为 `superseded`（只读）；A→B→A 转回也新建对话，不复活旧对话。
  - 同一 assignee 可显式新建对话（`new_conversation`）。
  - 同一工单同一时间最多一个 open 对话，数据库部分唯一索引兜底。
- **跨组**：每组有自己的数字员工（`release_system.conf` 中一节 `[jira_agent:<组名>]` 对应一个 B），一个数字员工不跨组修复。当前只部署 HPC。
- **排队**：app-server 本身会并行执行不同 thread 的 turn，所以队列和并发上限必须在 A 上：每组 `MAX_CONCURRENT`，FIFO。A 不做机器占用调度：只把系统机器列表或用户指定的机器写进每轮提示，GPU 并发由知识包约定的 `flock` 锁控制。

## 代码地图

| 修改目标 | 入口 |
| --- | --- |
| HTTP 契约、请求体 | [conversations/router.py](../../../app/modules/jira_agent/conversations/router.py)（及 `learning/router.py`、`testing/router.py`、`skills/router.py`） |
| 交单、续办、新建对话、assignee 变更、取消、评论重试、视图 | [conversation_service.py](../../../app/modules/jira_agent/conversations/conversation_service.py)、[issue_query_service.py](../../../app/modules/jira_agent/conversations/issue_query_service.py)、[comments_service.py](../../../app/modules/jira_agent/conversations/comments_service.py)、[files_service.py](../../../app/modules/jira_agent/conversations/files_service.py)、[views.py](../../../app/modules/jira_agent/conversations/views.py) |
| 调度循环、单轮执行、输入同步、事件记录、产物拉回、评论发布、健康检查 | [runner/service.py](../../../app/modules/jira_agent/conversations/runner/service.py)（`scheduler.py`、`recovery.py`、`turn_executor.py`、`artifact_collector.py`、`comment_publisher.py`、`health.py`） |
| 系统机器列表增删改、交单机器校验与预检查 | [machine_service.py](../../../app/modules/jira_agent/conversations/machine_service.py)、[preflight_service.py](../../../app/modules/jira_agent/shared/preflight_service.py) |
| 自填机器上传公钥终端（B 上 ssh-copy-id + BatchMode 验证） | [ssh_key_service.py](../../../app/modules/jira_agent/shared/ssh_key_service.py) |
| 结论 JSON schema、组配置解析、工作目录路径、提示词、评论 wiki markup | [conversations/domain/](../../../app/modules/jira_agent/conversations/domain/)（`schema.py`、`prompts.py`、`wiki_markup.py`）、[shared/domain/config.py](../../../app/modules/jira_agent/shared/domain/config.py)、[contracts.py](../../../app/integrations/agent_runtime/contracts.py) |
| Codex app-server / OpenCode 运行时客户端（无 JIRA 逻辑） | [codex_app_server.py](../../../app/integrations/agent_runtime/codex_app_server.py)、[opencode.py](../../../app/integrations/agent_runtime/opencode.py)、[jira_executor.py](../../../app/integrations/agent_runtime/jira_executor.py) |
| JIRA 读单、下载附件、追加评论 | [app/integrations/jira/](../../../app/integrations/jira/)（`issues.py`、`attachments.py`、`comments.py`） |
| 表结构 / 数据访问 | [baseline.sql](../../../app/modules/jira_agent/schema/baseline.sql)（经 `app/core/db/migrations.py` + `open_jira_agent_db` 初始化）、[conversations/repo/](../../../app/modules/jira_agent/conversations/repo/) |
| 页面与 API 类型 | [web/src/features/jiraAgent/](../../../web/src/features/jiraAgent/)（含 `jiraAgent.css`、`types.ts`、`useJiraAgentConversation.ts`） |
| B 侧启动与知识包 | [deploy/jira-agent/](../../../deploy/jira-agent/)（`start-app-server.sh`、`sync-pack.sh`、`hpc/AGENTS.md`、`hpc/.agents/skills/`） |

Runner 挂在 `AppContext`（`app/core/context.py`）中并随 FastAPI lifespan 启停（`settings.jira_agent_runner_enabled`），网站必须保持单 worker。

## 数据模型与状态

- **`jira_agent_conversations`**：`status` 为 open/closed，`close_reason` 为 superseded/new_conversation；另有 `thread_id`、`workspace`、`thread_archived`、`machine`（旧单机兼容字段）；新配置在 `execution_config_json`，提交证据在 `execution_snapshot_json`（旧库由 `_ensure_column` 补列）。
- **`jira_agent_machines`**：系统机器列表（组 + `ssh_target` 唯一 + 说明），仅 RM 增删改。自填机器不入库，旧库的 `jira_agent_ssh_keys` 表在初始化时删除。
- **`jira_agent_turns`**：
  - `status` 取 queued / running / completed / failed / cancelled / interrupted。queued 行就是持久队列，按 rowid FIFO；每个对话最多一个 queued 或 running（部分唯一索引）。
  - `delivery_status` 为历史空值 / collecting / incomplete / complete；`delivery_errors_json` 保存回收错误。分析先保存为 completed，交付不完整时保留结果并暂停评论。`POST /turns/{id}/delivery/retry` 只回收文件，不重跑模型，且只允许当前开放对话的最新轮次；回收中禁止续办和关闭对话，启动时将遗留 collecting 标为 incomplete。
  - `comment_status` 为空 / pending / posted / failed，失败只重试发布，不重跑模型。`post_comment`（默认 1，旧库由 `_ensure_column` 补列）为 0 的轮次完成后 `comment_status` 保持空。
- **`jira_agent_events`**：时间线。`seq` 是显示顺序，`rev` 在每次插入或更新时递增，前端用 `?after=rev` 增量轮询；命令事件按 `item_id` 原地更新（started → completed）。
- **`jira_agent_files`**：`source` 为 jira/upload/artifact；`remote_path` 是 B 工作目录内的相对路径，`local_path` 只对上传和拉回的产物存在。
- **对话状态**：`state` 由对话与最新轮次派生：closed / idle / queued / running / delivering（分析完成、正在回收文件）/ delivery_incomplete（分析完成、交付不完整）/ waiting_review（最新轮 completed 且文件已收齐或历史空状态）/ failed / cancelled / interrupted。
- **运行阶段**：内存中 `ActiveTurn.phase` 为 preparing → starting → running → finishing；重启接管时为 recovering → running → finishing。
  - 运行中（running）的消息走 `turn/steer`；preparing 阶段的消息合并进本轮输入；starting、finishing 阶段返回 409。
  - 取消：
    - running：调 `turn/interrupt`。
    - preparing：直接取消任务，此时 B 上还没有 turn。
    - starting / recovering：只记录停止原因，拿到 turnId 后立即 `turn/interrupt`。这时 B 上可能已有 turn，不能直接取消任务，否则 B 上的 turn 会继续跑。
    - 超时从出队（`started_at`）开始计时，跨重启不重置，中断后等待 60 秒宽限。
  - 停止与启动恢复（`runner.start` → `_recover` → `_reattach`）：
    - 网站停止时 preparing 的轮次重新排队，其余保持 running，不写 interrupted。
    - 启动时对每个 running：没有 thread_id 就重新排队；否则 `thread/resume` + `thread/turns/list` 取最新一轮。没有 `codex_turn_id`（停在 starting）时，按 `startedAt >= started_at` 认领。
    - 找到的 turn 仍 inProgress 且 thread 为 active：补录 items 后继续 `_consume`；已结束：补录 items 后按状态收尾（completed 照常拉产物、发评论，已拉回的产物不重复拉）；B 上没有这一轮：重新排队。
    - 连不上 B 或 B 重启过（turn 为 interrupted）才标记 interrupted。启动时补发 `comment_status=pending` 的评论。
  - 续办前 `_stop_leftover_turn`：resume 后 thread 仍 active 就先中断遗留的 turn，等它 `turn/completed` 后再 `turn/start`。
  - recovering 期间结果未知：服务层 `_check_not_recovering` 让取消、发消息和关闭对话（新建对话、assignee 变更）返回 409，前端按 `phase` / `open_conversation.recovering` 禁用按钮。
  - 已关闭对话不再执行：重新排队前有 `stop_reason` 就标 cancelled；`_recover` 对已关闭且没有 thread 的轮次直接取消；调度器跳过已关闭对话的 queued 轮次。

## Codex app-server 协议要点

协议以 `codex app-server generate-json-schema --out <临时目录>` 生成的 schema 为准，升级 Codex 后先重新核对。实测过的行为：

- **认证**：`--ws-auth capability-token` 时，客户端在握手请求头带 `Authorization: Bearer <token>`；token 错误返回 HTTP 401。非回环地址监听必须开认证。
- **握手**：每个连接先 `initialize` 请求，再发 `initialized` 通知。
- **通知路由**：thread 的通知只发给 start/resume 它的连接，因此一轮执行期间保持同一连接，steer/interrupt 也经过这条连接发送。`thread/status/changed` 例外，会广播给所有连接。
- **断线与重启**（0.153.4 实测，升级后重测）：
  - 客户端断开不影响 turn：thread 保持 `active`，turn 照常跑完，结果留在 `thread/turns/list`（`itemsView: "full"`）里。
  - 新连接 `thread/resume` 后会收到这一轮剩余的通知，也能 `turn/interrupt`。
  - 对 active thread 调 `turn/start` 不会新建 turn，返回正在跑的那一轮并把输入并进去（等同 steer）。
  - `turn/interrupt` 立即结束 turn，但不杀已启动的 shell 命令。
  - app-server 进程被杀后重启：thread 变为 `notLoaded`，resume 后为 `idle`，那一轮为 `interrupted`，之后可以正常开新一轮。有运行中的轮次时，SIGTERM 在 10 秒内没有退出。
- **用到的方法**：
  - 线程与回合：`thread/start`（cwd、developerInstructions、model、serviceName）、`thread/resume`（excludeTurns）、`thread/turns/list`（最新在前）、`thread/archive`、`turn/start`（input、outputSchema、model）、`turn/steer`（必须带 `expectedTurnId`）、`turn/interrupt`。
  - 文件：`fs/createDirectory`、`fs/writeFile` / `fs/readFile`（`dataBase64`，绝对路径）。
  - 命令（公钥终端与执行环境预检查使用）：`command/exec`。
    - tty 模式需要客户端给 `processId`（只在本连接内有效）。输出走 `command/exec/outputDelta`（base64，PTY 输出都在 stdout），输入用 `command/exec/write`（`deltaBase64`），`command/exec/terminate` 结束进程（exitCode 1）。请求要到进程退出才返回 `exitCode`。
    - **默认 10 秒超时**（0.153.4 实测：交互进程被杀，exit 124），不够人输密码。上传公钥终端带 `timeoutMs: 60000`（`ssh_key_service.PROCESS_TIMEOUT_MS`），超时由 app-server 执行，网站停了也会按时杀进程；网站不另设空闲或总时长限制，退出码 124 显示为超时。
    - 非 tty 带 `timeoutMs` 时一次返回 stdout/stderr。
- **读取的通知**：`item/started`、`item/completed`（agentMessage / commandExecution / fileChange / reasoning 等）、`turn/completed`（status 为 completed / interrupted / failed）、`error`（`willRetry` 为 false 才记录）。delta 类通知不用。
- **结构化结论**：`outputSchema` 必须是 strict schema（每层 `additionalProperties: false`，所有属性 required）。最终 agentMessage 的文本就是 JSON；`parse_result` 兼容外层 ```json 包裹。
- **不处理的服务端请求**：审批请求和 `item/tool/call` 客户端不处理，统一回错误并记事件。如果出现，说明 B 没按 `approval_policy=never` 启动。

## 知识包（B 侧）开发

- 正式知识源在独立的 `jira_agent_skill` 仓库；`deploy/jira-agent/hpc/` 是保留的打包副本，不作为正式发布版本源。用 `sync-pack.sh` 指定 `SKILL_REPO` 和完整 `SKILL_COMMIT` 同步到 B 的 `PACK_DIR`。该目录会被初始化为 git 仓库，Codex 以它为项目根，所以 `workspaces/` 下的工作目录会加载 AGENTS.md 和 `.agents/skills`；启动脚本把知识根目录标为 trusted。
- AGENTS.md 放组职责、边界、机器清单与资源规则、证据规则、结论含义；流程细节放 skills（分类归属 → 复现修复 → 转交材料）。修改走 git 评审后再同步，不直接在 B 上改正式版本。
- 工作目录约定：`issue.md`（每轮刷新）、`attachments/`、`uploads/`、`work/`、`artifacts/`。`artifacts` 字段必须列出文件而不是目录，否则拉回会失败。
- 提示词中与组无关的框架（不操作 JIRA、真实证据、输出 schema）在 `app/modules/jira_agent/conversations/domain/prompts.py` 的 `developer_instructions` / `build_turn_prompt` 与 `app/integrations/agent_runtime/contracts.py`；组知识不写进网站代码。

## 验证

**单元与集成测试**：`python -m pytest -q tests/jira_agent/test_jira_agent.py tests/jira_agent/test_jira_execution.py tests/jira_agent/test_jira_testing.py tests/jira_agent/test_jira_testing_batch.py`。

- 测试用真实 websockets 起一个假的 app-server（token 认证、thread/turn/steer/interrupt/fs、`hold` 计划），并替换 `jira` 适配器方法（`get_issue` / `download_attachment` / `add_comment`）。
- 新增行为时扩展 `FakeCodex` 的计划，不要 mock 掉 runner。
- 权限矩阵测试在 `tests/platform/test_access_control.py` 和 `web/src/lib/__tests__/accessControl.test.ts`。
- 前端：`web/src/features/jiraAgent/__tests__/JiraAgentPage.test.tsx`，外加 tsc、lint、build。

**隔离**：lifespan 会运行 runner，并默认在仓库根创建 `jira_agent_tasks.db`；按 [verification.md](../release-system-dev/references/verification.md) 设置 `JIRA_AGENT_DATABASE_URL`、`JIRA_AGENT_DATA_DIR` 和 `RUNTIME_CONF_PATH`。测试中的组配置写进临时 `release_system.conf` 的 `[jira_agent:<组>]`。

**真实端到端**（只在用户授权的工单上做，它会在 JIRA 追加评论）：

1. 用 `deploy/jira-agent/start-app-server.sh` 启动 B，`curl http://<B>:<端口>/readyz` 就绪。
2. 用业务库的一致性副本（SQLite backup API）作为 `DB_PATH` 启动网站，在 `release_system.conf` 的 `[site]` 填写 `PUBLIC_BASE_URL`，并把 B 的地址加入 `NO_PROXY`。
3. `GET /api/jira-agent/health` 确认连通后，交单（`POST /api/jira-agent/conversations`），轮询对话详情直到最新轮次结束，从 JIRA 回读评论，核对 status 和 assignee 未被修改。
4. 续办验证同一 `thread_id`；页面截图用 Playwright，时间线面板有 `max-height`，整页截图时需要去掉。

## 已知陷阱

- **代理**：本机设置了 `ALL_PROXY` 等代理变量，`websockets` 会走代理。A 连接 B 时必须让 B 的地址命中 `NO_PROXY`，否则连接失败或误走代理。
- **`pkill -f <模式>`**：模式会匹配执行它的 shell 自身，把 shell 杀掉。停止 app-server 用 `ss -ltnp` 找监听 PID 再 kill。
- **JIRA 评论排序**：`/rest/api/2/issue/<key>/comment` 不保证按请求参数排序，回读最新评论时按 `created` 自行排序。
- **测试里留下在飞的轮次**：Runner 由每个 `create_app()` 创建的 `AppContext` 持有并在 `AppContext.stop()` 关闭；但测试如果取消或中断一轮后未等待其完成，后台任务仍可能跨越到 teardown 导致 “future belongs to a different loop” 或占用测试实例的 `MAX_CONCURRENT`。测试取消/中断轮次后应等待其真正结束。
- **测试单被“污染”**：MC3-7672 带有旧分支 agent 的修复附件和含根因的评论，agent 会读到，不能用它评估真实分析能力。
- **共享 GPU**：执行机 GPU 常被其他用户任务占用。知识包要求独占时 agent 会停下并给出 `needs_help`，这是预期行为；需要放宽时由 assignee 在对话中明确授权。
- **B 上的 Codex 配置**：B 上的 `~/.codex` 配置和用户级 skills 会带入 agent。正式部署使用专用 hpc 用户，避免混入个人配置。

## 后续阶段（未实现，改动前先确认需求）

- **学习闭环**：在权限范围内回读最终 root cause 和人工纠正，对比 `result_json`，沉淀案例，产出知识、skill、测试改进建议，经评审后更新知识包。
- **多组路由**：按 component 路由到其他组的 B；目标组没有数字员工时，评论建议人工接手。
- **更多任务类型**：适配类、优化类任务（接入外部 skill）。
