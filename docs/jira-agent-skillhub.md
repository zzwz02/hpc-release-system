# 把共享技能发布到 SkillHub

网站与 SkillHub 使用同一份共享技能源码。当前用户指定以网站仓库 `main` 中的 `deploy/jira-agent/hpc` 为基准；通常部署的独立知识源规则仍见 [Jira Agent 文档](jira-agent.md)，不能把本次指定基准与独立仓库未提交快照混为一谈。

## 完整源码与网站运行包

打包器有两个明确的文件选择：

- `full`（默认）：保留共享技能树的全部文件，包括独立 Jira 工具、开发测试和文档检查器。
- `website`：按代码中的逐文件清单，排除网站流程不使用的独立 Jira 客户端及配套开发测试，以及 trace-report 的 `check_reference_routing.py`。这些文件仍留在源码仓库，完整包仍包含它们。

网站运行包保留 `jira-evidence/scripts/load_issue.py`、所有技能与参考文档，以及 trace 采集、分析、报告生成和产物同步脚本。读取网站快照、开展调查、生成结论并由网站发布的主流程不变。两种包不各自维护脚本实现，打包器也不重写保留的 Python 或 Shell 文件。

网站包不提供独立 Jira REST 能力，不在会话中下载或恢复排除文件。源码说明明确区分完整源码维护环境与网站运行包；误选需要 REST 的输入模式时，共享加载器在客户端缺失时返回 `jira_client_not_packaged`，不发起请求。完整包客户端存在时，原 `local/auto/jira/hybrid` 模式保留。

## 构建与核对

```bash
python3 deploy/jira-agent/build_skillhub_pack.py \
  --repository /path/to/hpc_release_system \
  --baseline <主线基准完整提交SHA> \
  --commit <发布源码完整提交SHA> \
  --knowledge-prefix deploy/jira-agent/hpc \
  --profile website \
  --output /path/to/new-release/hpc-jira-agent \
  --version 1.0.5
```

从完整提交导出，不读取未提交文件。源文件集合必须与固定基准一致，`website` 的排除发生在这个检查之后，不能用选项掩盖源文件删除。排除使用精确路径，新增 Python 文件不会自动消失；增删源文件仍需要明确更新基准并评审。

打包器调整根目录、映射后的 Markdown 相对链接和版本字段。ZIP 旁的 manifest 记录包类型、源码和基准提交、完整源码哈希、逐项排除路径/哈希/原因、保留文件映射和哈希、全部源码差异。检查包内链接，保留脚本与选定源码逐字节相同。输出目录、ZIP、外置 manifest 与补丁，不会登录、上传或改线上实例。

## 共享源码中的最小修复

修复直接落在共享技能文件中：声明实际网络依赖、由配置提供站点登录信息、限定安装脚本临时清理、为 GPU 状态查询加入截止时间，以及诊断输出只描述状态。

独立附件上传的网络异常与共享 HTTP 错误输出只保留错误类别或状态码；成功状态但无效 JSON 按失败处理。正常请求、授权校验和成功结果不变。

远端回收集成测试给子进程提供最小环境，不继承开发者的令牌、代理、Python 启动环境或 SSH agent，保留真实回环 SSH 测试和超时。参考文档检查器只读取本技能入口与直属 Markdown 参考，拒绝越界路径；它属于开发检查，在完整源码中继续维护。

根清单 `license` 暂无已确认的声明，用户已选择暂不确定；保留 info 提示，不擅自添加开源许可。

## 验证与发布

```bash
python -m pytest -q tests/jira_agent/test_skillhub_pack.py tests/jira_agent/test_opencode_pack.py
python3 tests/harnesses/check_skillhub_runtime.py \
  --package deploy/jira-agent/hpc/.agents/skills/hpc-jira-agent \
  --report-dir /path/to/full-source-records
python3 tests/harnesses/check_skillhub_website.py \
  --package /path/to/new-release/hpc-jira-agent \
  --report-dir /path/to/website-package-records
```

完整源码检查复用原来的全部加载模式测试，验证独立客户端没有被破坏；公司 Jira 替换为回环服务。网站包检查从源码引用原始本地读取测试、针对最终包执行，核对字段、评论、附件、采集完整性和损坏输入，并验证缺少客户端时不访问网络。trace 入口实际执行 `--help` 以检查 CLI 与导入；这不等同于已进行 GPU trace 实验。

开发边界与错误输出检查保留在 `tests/harnesses/check_skillhub_boundaries.py` 和 `tests/harnesses/check_jira_skill_error_output.py`，针对完整源码运行。`main@570768c` 的参考文档检查有 11 条文字锚点失败，之前已确认与路径边界修复后输出相同。这是既有未解决项，移出运行包不代表这些断言已修好。

上传本人私有 SkillHub 后记录上传、扫描、可安装列表和下载结果。HTTP 202 不等于发布成功。排除是明确减少运行包提供的能力，不通过改名、包装或运行时恢复文件隐藏功能，也不调整平台扫描规则。

历史版本与扫描记录保留。更新 SkillHub 与更新网站或 OpenCode 实例是不同动作，不能把包扫描通过当成线上部署完成。
