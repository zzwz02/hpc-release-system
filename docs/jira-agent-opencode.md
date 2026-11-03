# AI Factory OpenCode 迁移试用

此阶段将 JIRA agent 的知识与任务执行流程部署到 AI Factory OpenCode，供独立会话使用。网站生产调度、权限检查、评论发布和知识学习服务仍使用现有实现；本包没有把 OpenCode 当作 Codex app-server 的协议替身。

## 构建

使用本仓库 Python 环境，从正式的独立 `jira_agent_skill` 来源生成包。默认应选择完整 commit；有明确需求保留尚未提交的工作时使用 `--worktree`，包内同时记录基础 commit、工作区状态、各源文件哈希和快照哈希。构建不修改知识源。

```sh
.venv/bin/python deploy/jira-agent/build_opencode_pack.py \
  --knowledge-repo /path/to/jira_agent_skill \
  --commit <完整40位commit> \
  --output /tmp/hpc-jira-opencode-release
```

`--worktree` 与 `--commit` 二选一。输出目录和同名 ZIP 必须不存在，不能覆盖知识源。包只收录 AGENTS.md 和 .agents 下的版本化/未忽略文件，排除 Git 登录信息；拒绝符号链接、已知凭据文件名和私钥正文。此检查不是任意机密内容识别器，发布到共享平台前仍需按实际来源审阅内容。

网站当前 RESULT_SCHEMA、状态组合和评论写作规则直接从 `app/domain/jira_agent.py` 导出，随包固定，不手工另写一份业务协议。

## 部署与运行

通过已认证、证书可信的 OpenCode 专业 UI 或原生接口，将 ZIP 解压到实例的持久路径 `/home/opencode/workspace/hpc-jira-agent`。只部署到新的独立目录，不覆盖既有任务。核验 ZIP 及 manifest 中每个文件的 SHA-256，执行 `git init` 建立项目边界，打开项目并确认 `hpc-jira` agent 和主 skill 可见。模型配置沿用平台实例，不复制任何 Codex 或平台凭据。

包内 USAGE.md 给出任务目录、材料和合成验收方法。主知识包保持原路径，OpenCode 项目入口只补充本阶段材料交付方式与 result.json 校验。模型必须实际使用工具执行案例；外部检查需要读取源码、前后日志、补丁及结果，复跑原测试，不仅采信模型最终文字。

平台基础镜像可能缺少 python3。包内 `tools/bootstrap_python.sh` 只供操作者在专用 Debian 实例中显式补齐最小 Python 环境；安装不会随工作区文件自动持久化，实例重建后需复核。后续正式镜像或部署初始化应提供这项依赖。本包不自动安装全部 HPC 工具链。

## 验证与下一步

本地打包和结果校验测试：`.venv/bin/python -m pytest -q tests/test_opencode_pack.py`。

原生实测至少记录：实例与版本、知识快照、会话、选择的模型、实际工具输出、前后测试和退出码、文件哈希、结果 schema 校验及原测试复跑。区分模板验证、模型自报、外部回读和外部复跑，不混写为成功。

后续网站适配需先验证长期服务身份、命令超时和 PTY、二进制文件传输、轮次映射、事件回放与断线恢复。适配逻辑在网站 A；不能把个人 SSO cookie 或 SkillHub token 当成执行服务凭据。学习服务的动态工具与只读隔离另行迁移。

## 当前原生接口实测注意事项

2026-11-03 在 AI Factory 的 OpenCode 1.18.30 专用实例中，知识加载、文件与命令工具、合成案例先复现再修复、原测试复跑和候选补丁回收已实际执行。仅覆盖轻量 CPU 合成案例，不代表真实 HPC 任务或生产网站集成验收。

- 带现有 RESULT_SCHEMA 的 `format: json_schema` 请求返回 204，但会话回读返回 `Expected OutputFormatJsonSchema` 的 400；本轮使用普通文本模式并独立校验 `artifacts/result.json` 完成案例。该原生格式兼容问题尚未解决。
- `/file/content` 在所测文本文件中去掉末尾换行，不能将其返回文本的哈希当作远端原文件哈希。需要逐字节交付时，使用已验证的二进制传输方式；本轮通过原生 PTY 回收限定任务文件的 tar.gz，并对原附件、测试和补丁独立核验。
- 模型首轮最终文字出现路径笔误，JSON 内容与结果文件不完全一致。要求原样复制结果文件的续办回复仍不是有效 JSON，原始回复已保留。交付以校验后的文件为准，不能直接将聊天末条回复用作可发布的业务结果。
- PTY 创建曾返回一次 nginx 500；随后短命令和二进制回收成功，原因未确定。还不能据此承诺生产级执行稳定性。
