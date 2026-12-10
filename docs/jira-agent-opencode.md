# AI Factory OpenCode 迁移试用

通过 SkillHub 发布网站运行技能的构建、边界和验证步骤见 [SkillHub 发布说明](jira-agent-skillhub.md)。

本页说明独立知识包与网站执行适配。知识包可直接在 AI Factory OpenCode 会话中使用；网站适配在 A 侧将原生 HTTP/PTY 接入现有任务队列，不要求在 B 上部署协议转换服务。启用条件和尚未完成的线上验收见下文。

## 构建

使用本仓库 Python 环境，从正式的独立 `jira_agent_skill` 来源生成包。默认应选择完整 commit；有明确需求保留尚未提交的工作时使用 `--worktree`，包内同时记录基础 commit、工作区状态、各源文件哈希和快照哈希。构建不修改知识源。

```sh
.venv/bin/python deploy/jira-agent/build_opencode_pack.py \
  --knowledge-repo /path/to/jira_agent_skill \
  --commit <完整40位commit> \
  --output /tmp/hpc-jira-opencode-release
```

`--worktree` 与 `--commit` 二选一。输出目录和同名 ZIP 必须不存在，不能覆盖知识源。包只收录 AGENTS.md 和 .agents 下的版本化/未忽略文件，排除 Git 登录信息；拒绝符号链接、已知凭据文件名和私钥正文。此检查不是任意机密内容识别器，发布到共享平台前仍需按实际来源审阅内容。

网站当前 RESULT_SCHEMA、状态组合和评论写作规则直接从 `app/integrations/agent_runtime/contracts.py` 与 `app/modules/jira_agent/conversations/domain/` 导出，随包固定，不手工另写一份业务协议。

## 部署与运行

通过已认证、证书可信的 OpenCode 专业 UI 或原生接口，将 ZIP 解压到实例的持久路径 `/home/opencode/workspace/hpc-jira-agent`。只部署到新的独立目录，不覆盖既有任务。核验 ZIP 及 manifest 中每个文件的 SHA-256，执行 `git init` 建立项目边界，打开项目并确认 `hpc-jira` agent 和主 skill 可见。模型配置沿用平台实例，不复制任何 Codex 或平台凭据。

包内 USAGE.md 给出任务目录、材料和合成验收方法。主知识包保持原路径，OpenCode 项目入口只补充本阶段材料交付方式与 result.json 校验。模型必须实际使用工具执行案例；外部检查需要读取源码、前后日志、补丁及结果，复跑原测试，不仅采信模型最终文字。

平台基础镜像可能缺少 python3。包内 `tools/bootstrap_python.sh` 只供操作者在专用 Debian 实例中显式补齐最小 Python 环境；安装不会随工作区文件自动持久化，实例重建后需复核。后续正式镜像或部署初始化应提供这项依赖。本包不自动安装全部 HPC 工具链。

## 验证与下一步

本地打包和结果校验测试：`.venv/bin/python -m pytest -q tests/jira_agent/test_opencode_pack.py`。

原生实测至少记录：实例与版本、知识快照、会话、选择的模型、实际工具输出、前后测试和退出码、文件哈希、结果 schema 校验及原测试复跑。区分模板验证、模型自报、外部回读和外部复跑，不混写为成功。

后续网站适配需先验证长期服务身份、命令超时和 PTY、二进制文件传输、轮次映射、事件回放与断线恢复。适配逻辑在网站 A；不能把个人 SSO cookie 或 SkillHub token 当成执行服务凭据。学习服务的动态工具与只读隔离另行迁移。

## 当前原生接口实测注意事项

2026-11-03 在 AI Factory 的 OpenCode 1.18.30 专用实例中，知识加载、文件与命令工具、合成案例先复现再修复、原测试复跑和候选补丁回收已实际执行。仅覆盖轻量 CPU 合成案例，不代表真实 HPC 任务或生产网站集成验收。

- 带现有 RESULT_SCHEMA 的 `format: json_schema` 请求返回 204，但会话回读返回 `Expected OutputFormatJsonSchema` 的 400；本轮使用普通文本模式并独立校验 `artifacts/result.json` 完成案例。该原生格式兼容问题尚未解决。
- `/file/content` 在所测文本文件中去掉末尾换行，不能将其返回文本的哈希当作远端原文件哈希。需要逐字节交付时，使用已验证的二进制传输方式；本轮通过原生 PTY 回收限定任务文件的 tar.gz，并对原附件、测试和补丁独立核验。
- 模型首轮最终文字出现路径笔误，JSON 内容与结果文件不完全一致。要求原样复制结果文件的续办回复仍不是有效 JSON，原始回复已保留。交付以校验后的文件为准，不能直接将聊天末条回复用作可发布的业务结果。
- PTY 创建曾返回一次 nginx 500；随后短命令和二进制回收成功，原因未确定。还不能据此承诺生产级执行稳定性。

## 网站执行适配

网站现有队列可通过 `[jira_agent:<组>] EXECUTOR_BACKEND = codex | opencode` 选择默认执行后端；缺省仅为兼容历史 Codex 配置。OpenCode 连接项见 `release_system.conf.example`，不会通过改 WebSocket 地址自动切换协议。配置必须提供 HTTPS 地址、已获平台支持的后台认证、agent、provider、model 与工作目录。公司 CA 验证服务器证书，不代替平台账号或服务身份认证。AI Factory 的个人 API Key 使用 Bearer；Basic 仅用于平台另行提供的服务身份。

需要同时配置两种执行服务、在网页选择后端和模型时，见 [执行后端切换说明](jira-agent-executors.md)。新对话持久化后端、端点、工作目录根及 SSH 密钥路径、模型目录等非密钥配置，不保存凭据。调度、恢复、文件回收和删除按该绑定选择执行服务；端点发生变化时拒绝把旧 session 发到新实例。旧库在切换前必须备份，在原配置仍有效时为历史对话填入 `executor_binding_json`，并保留其 Codex 连接项。迁移工具 `deploy/jira-agent/bind_legacy_executors.py --database <库路径> --config <原配置路径>` 默认只预览；停站后加 `--apply --backup <新备份路径>` 才备份并写入，遇到活动任务、目录不匹配或已切换配置会拒绝。未绑定的旧对话在默认后端已改为 OpenCode 后不能执行；查看历史不受影响。历史 Codex 与新 OpenCode 会话不互相迁移。

普通工单和测试任务的详情中，在原生会话创建后显示“在 OpenCode 中查看”，点击后在新标签页打开该任务的原生对话，无需手动添加项目目录。链接按对话保存的实例地址、工作目录和 session ID 生成，不跟随默认执行后端切换，也不携带 API Token；浏览器仍使用 AI Factory 自身登录和权限。历史 Codex 对话、尚未创建原生会话的任务不显示入口。按钮位于处理过程折叠区域之外，链接变化通过现有事件轮询触发刷新。

OpenCode 通过原生 session API 执行；每次 prompt 的用户 message ID 对应一个网站轮次。会话 metadata 保存网站指令与各轮结果路径，网站重启后从消息历史回读并接管。每轮交付写入独立的 `artifacts/results/<message-id>.json`，外部读取后验证 schema，再交由现有业务结果检查和产物回收流程处理。聊天文字不能代替结果文件，缺少本轮结果文件时不复用旧的 `artifacts/result.json`。

原生会话结束不代表已经交付结论。缺失本轮结果、JSON 损坏或字段不符合约定时，适配器保留本轮消息与命令，并返回明确的响应失败（`failure_kind=response`），不会因读取异常阻断历史轮次查询。测试“继续执行”在确认原生会话空闲、工作目录及冻结知识快照有效后，沿同一会话启动新轮次；已运行的轮次或丢失开始响应的轮次优先接管，不重复提交。此前若连续几次恢复都在发送请求前失败，会沿 `resume_from` 追溯到实际原生轮次，保留所有失败记录。权限不足、路径越界与传输错误仍分别报错，不冒充缺失结果。修复不会自动重跑历史失败任务，也不会把缺少结论的任务改成成功。

文件与命令使用原生 PTY；传输数据经 stdin 的 Base64 帧保留二进制和末尾换行，避免 `/file/content` 的文本转换与操作系统 argv 长度限制。命令包装有服务端超时，PTY 输入等待与结果回收也有限时；只清理本客户端创建的 PTY。OpenCode 镜像仍需有完整 python3、timeout、SSH 工具及可用的专用 SSH 密钥。现有执行机器预检查、公钥上传、网站权限与 Jira 评论开关继续有效，不将平台容器默认当作 HPC 执行机。

当前限制：运行中追加消息返回 409，要求本轮结束后续办；原生 `prompt_async` 尚未验证与 Codex `expectedTurnId` 相同的原子追加语义。模型 effort 显示原生模型目录声明的 `variants`，未声明时只有默认设置；选择值经校验后作为 `variant` 传给原生会话，具体参数由 OpenCode 模型配置决定。知识学习与自动评价仍使用独立 Codex 服务，其动态工具、只读隔离不在本次替换范围内。session 的目录及工具权限规则不等于操作系统级多租户隔离。

本地验证使用真实 HTTP/WebSocket 接口替身与临时 PTY，覆盖网站上传、两轮续办、取消、消息回读、结果与二进制回收、认证重定向拒绝、schema 失败、旧结果拒绝与路径逃逸。模型、Jira 和 SSH 目标在测试中是替身；这不能替代 AI Factory、公司 SSH 机器和重启场景的真实验收。

测试知识包使用批量同步：按相对路径、文件内容 SHA-256 和可执行权限生成缓存键，缓存位于执行工作根目录的 `.jira-test-pack-cache-v1/`。首次使用先查询缓存，再通过一次 PTY 传输 gzip 压缩包；复用时仅校验缓存并在执行端复制文件，不重新上传知识包。缓存发布通过文件锁和临时目录完成，命中时重新检查文件内容与权限，损坏时从本批冻结快照恢复。各测试目录使用独立文件，不使用硬链接或指向缓存的符号链接；现有工单输入、实验目录和产物不会被整体替换。缓存尚无自动清理策略，只能在确认没有准备中的任务后清理；清理后下一次运行重新上传。

测试详情在处理过程折叠时也显示当前准备状态：知识包检查/批量同步、输入同步、模型启动。准备事件通过现有增量事件接口更新，不增加轮询。Codex 后端继续使用已有长连接的文件 RPC。此优化只改变测试材料准备方式，不修改已保存的测试输入、知识版本、机器范围或模型提示。

正式切换顺序：备份 8013 配置和数据库 → 在隔离副本验证历史绑定及升级 → 在 8013 容器验证公司 CA 和后台认证 → 验证 OpenCode 知识、Python、SSH 公钥及执行机预检查 → 使用不发评论的授权合成任务验证上传、续办、取消和恢复 → 再修改 8013 默认后端。后台认证未通时保留现有服务，不将 302 登录跳转当作健康。

## AI Factory API Key 接入

平台「设置 → API Key」提供个人访问令牌，使用 `Authorization: Bearer afpat_…` 访问本人拥有或被分享的实例。平台文档限制实例创建时间，实际接入时应从网站服务器用新令牌验证，不能仅凭日期或浏览器 SSO 成功判断。令牌明文仅在创建时返回一次，应直接写入服务器权限为 `0600` 的 `release_system.conf`，不要放入聊天、前端、版本库或测试报告。

对应配置为 `OPENCODE_AUTH_TYPE = bearer` 与 `OPENCODE_TOKEN`。同时填写 `OPENCODE_CA_FILE`、实例地址、agent、provider、MODEL、WORKSPACE_ROOT 和 SSH_KEY_PATH。OpenCode 使用原生模型目录，应清除该组的 `MODEL_CATALOGS`；旧对话使用的原目录信息由迁移绑定保存。

2026-11-04 从网站容器对专用 OpenCode 1.18.30 实例实测：无令牌的健康请求返回 302，使用 API Key 返回 200；标准 `/api/pty` 创建、连接票据及 WebSocket 连接也成功，原生适配器的二进制传输和真实模型工具执行可用。但平台当前 [API Key 使用引导](https://ai-factory.kai.metax-tech.com/docs/agent-guide/api-key/) 声明终端通道不开放，因此这项观测仅说明该实例当时的实际行为，不代表其他实例或平台升级后仍受支持。必须保留实例级验收和回退；若终端被拒绝，不通过其他别名规避限制。

WORKSPACE_ROOT 应是已准备好的持久工作目录。网站在创建任务子目录前就会使用此目录运行文件操作，不能把尚未创建的路径直接作为连接目录。健康检查成功也不能代替该目录下的真实命令和文件检查。

实测发现，模型完成瞬间先读消息、再读会话状态，可能将较早的工具消息与较新的空闲状态组合成“已中断”。适配器改为先读状态、再读消息：较早的忙碌状态最多延迟一轮轮询，不会把刚完成的轮次误判为中断。可控交错回归用例在旧实现重现失败，修复后原生协议、网站执行与知识包的 108 项针对性回归通过。

原生 JSON schema 校验与网站业务校验是两层检查。例如，无需协助时 `assistance` 三个字段必须为空字符串；模型填入“无”等文字仍会被业务规则拒绝。实测中保留这类失败并通过原会话反馈给模型续办，不放宽规则。测试等待期限也应覆盖模型实际执行时间；任务期限跨网站重启不会重置。

导出包的 `tools/validate_result.py` 与网站共用 `app/modules/jira_agent/shared/domain/result.py`（及 `app/integrations/agent_runtime/jira_result.py`）中的协助字段校验规则；更新已有项目时需一起更新 `tools/validate_result.py`、`tools/jira_result.py` 和 `tools/result_schema.py`，无需修改技能内容。测试“继续执行”会附上对应失败轮次的具体错误；响应校验失败时，提示模型复用已有证据、修正结论及必要的产物引用，不重复已完成的实验，也不能为了通过校验删掉真实协助请求。该修复不新增自动重试，也不改写历史结果。

需要跳板连接执行机时，使用独立 SSH 密钥，私钥保存在 OpenCode 持久卷中，公钥按明确授权安装到跳板和目标账号。跳板公钥应限定可转发的目标并禁止远程命令；目标公钥关闭不需要的转发。固定已验证的主机公钥，不关闭主机身份验证。OpenSSH 读取的用户目录来自系统账号信息，可能与 `HOME` 不同；该镜像曾出现 `HOME=/home/opencode`、系统账号目录为 `/root` 的情况，应为实际 SSH 用户配置入口。容器重建后须恢复 SSH 配置入口并重新验证 Python、SSH、主机公钥、文件传输和任务恢复，不能只因工作区文件仍在就视为恢复完成。
