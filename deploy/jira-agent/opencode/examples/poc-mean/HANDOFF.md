# 本轮授权与验收：POC-1103

这是操作者授权的独立合成验收，不是真实 Jira 工单。只在当前会话的任务目录内工作。本案例明确允许使用 AI Factory OpenCode 容器的现有 python3 进行轻量 CPU 测试；不安装依赖，不访问网络、Jira、SSH 或 GPU，不读取环境变量和凭据，不提交或推送代码。无需查询 HPC 发布目录，本案例不涉及发布应用。

请使用项目的 hpc-jira-agent 主流程与适用模块，实际完成以下目标：

1. 读取 issue.md 和原始附件；把源码与测试复制到 work/，保留附件原件不变。
2. 先运行附件中的四项 unittest，保存原始输出和退出码；不要修改、删除或放宽测试。
3. 修复本组维护的合成示例 calc.py，重跑同一份测试，四项均须通过。
4. 保存前后测试日志、退出码、候选 diff -u 补丁、修复后的源码和可独立运行的测试；维护 STATUS.md、ANALYSIS_PATH.md 和报告。
5. 把审阅所需文件放在 artifacts/，输出符合项目 contracts/result.schema.json 的 artifacts/result.json，并运行项目 tools/validate_result.py 校验。结论必须依据实际执行结果；无法完成时写明具体阻塞。

只验证本次 OpenCode 知识加载、工具执行和产物交付。不得将本案例成功写成真实 HPC 问题已解决、生产网站已切换、远程执行已通过或 Jira 已发布评论。
