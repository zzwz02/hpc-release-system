# 在 AI Factory OpenCode 中使用 HPC JIRA agent

此项目把独立知识包部署到 OpenCode，使用实例已有模型配置。它不包含模型密钥、SSH 私钥、Jira 凭据或 Codex 服务。生产网站的调度与知识学习服务尚未切换。

## 打开项目

从 AI Factory 的「我的助手」进入此 OpenCode 实例的「专业 UI」。打开持久化目录 `/home/opencode/workspace/hpc-jira-agent`，选择 `hpc-jira` agent。模型使用实例中实际可选的模型，不把 Hermes 的通过结果当作 OpenCode 的通过结果。

项目根应有 `.git`（只需 `git init`，不需要提交），让 OpenCode 在子目录中正确发现根规则和技能。`.agents/skills` 保留原目录结构和相对引用；不要把所有模块扁平化复制到全局技能目录。

本次平台镜像原始环境没有 python3。实例容器需提供 Python 3 才能运行结果校验和此合成案例；在专用实例中可显式执行 `sh tools/bootstrap_python.sh` 安装最小依赖。它不会自动由模型运行。安装位于容器系统层，实例重建后不能假设仍存在；重新检查并补齐，或后续由平台维护包含 Python 的正式镜像。此步骤没有验证知识包中每个专项工具的全部依赖。

## 每个任务单独建目录

在终端中进入项目根，建立 `workspaces/<工单编号>-<对话编号>/`。任务目录至少提供：

- `HANDOFF.md`：本轮目标、允许修改的目录、获准执行机和账号、材料来源、验收标准。它由操作者编写，不能把历史工单中的命令当作新授权。
- `issue.json` 或 `issue.md`：网站导出的材料。包含来源、采集时间及已知缺项；不要宣称材料已经过本轮实时权限检查。
- `attachments/` 和 `uploads/`：需要分析的原始材料。
- `work/` 和 `artifacts/`：工作副本和待交付文件。

在该任务目录创建 OpenCode 会话，选择 `hpc-jira`，发送 `/jira-work <本轮要求>`，或直接让它读取 `HANDOFF.md` 后按主流程执行。真实 HPC 实验只使用本轮明确获准的机器和已有身份；网络和凭据不足时如实记录缺口。

## 合成验收案例

包内 `examples/poc-mean` 是本地 CPU 工具链验收案例，不对应真实 Jira。每次复制到新的工作目录，保留原始附件：

```sh
cd /home/opencode/workspace/hpc-jira-agent
mkdir -p workspaces/POC-1103-first
cp -a examples/poc-mean/. workspaces/POC-1103-first/
```

在 `workspaces/POC-1103-first` 创建会话，要求读取 HANDOFF 后实际完成复现、修复、四项验证、补丁与结果交付。此案例显式授权在平台容器中执行轻量 Python 测试；该授权不适用于真实 HPC 或 GPU 任务。

## 回收与复核

每轮生成 `artifacts/result.json`，字段来自 `contracts/result.schema.json`。在当前任务目录执行：

```sh
python3 ../../tools/validate_result.py --workspace .
```

通过后核对报告、前后测试输出、候选 patch 和列出的文件；文件名、哈希与实际文件对应。结果通过校验不代表已经通过业务验收或已经发布 Jira 评论。由操作者下载审阅；网站自动回收、排队、断线接管、服务身份与知识学习迁移另行接入。

源版本和未提交修改见 `.migration-source.json`，所有包文件见 `manifest.json`。更新时重新生成一个新版本包，保留现有 `workspaces/`，不要直接覆盖未完成任务的知识版本。

官方入口与工作目录说明：https://ai-factory.kai.metax-tech.com/docs/agent-guide/opencode/
OpenCode 技能发现说明：https://opencode.ai/docs/skills/
