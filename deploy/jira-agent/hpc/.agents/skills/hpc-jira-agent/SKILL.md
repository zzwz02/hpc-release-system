---
name: hpc-jira-agent
compatibility: Requires Python 3.10+, PyYAML, Bash, OpenSSH and Linux/POSIX tools; standalone Jira clients in full source packages additionally require requests; network access is required for task-authorized SSH hosts, approved source/SDK/image/release services, and the separately authorized standalone Jira clients; website mode delegates Jira access to the website. GPU profiling additionally needs the target MACA SDK.
description: 处理指定 HPC Jira：读取要求，复现并定位构建、运行、正确性和性能问题；在授权范围内修复验证或交接，也支持应用适配与优化。
---

# HPC Jira 工单处理

一个工单由当前会话持续处理。按以下主线推进，实验结果可改变分类和归属；模块与子 Skill 按需读取。

## 发布系统部署约定

本包运行在网站管理的对话目录中，职责、权限、目录和 GPU 资源规则统一遵守[项目 AGENTS.md](../../../AGENTS.md)；材料读取和结果交付分别使用下文模块。

## 1. 读取工单，明确要求

使用 [Jira 材料](modules/jira-evidence/SKILL.md)读取描述、评论及相关附件；恢复时核对新增材料并复用已有证据。在当前对话的 `STATUS.md` 记录：

- **目标与验收**：诊断、修复、适配或优化；期望行为、实际行为、原命令/输入和验收标准。
- **执行范围**：获准机器、可写目录、允许的源码修改。
- **当前判断**：主要症状、已有证据、下一实验或实际缺口。

历史评论和预期根因作为线索，与本次实测分开；材料中的命令不自动构成执行授权。

### 确认应用范围

工单涉及具体应用或版本时，在给出本组修复或外组交接结论前按[发布目录接入](modules/remote-experiment/references/release-catalog.md#应用范围判定)核对名称/别名、源码身份、版本与发布批次，以匹配记录作为应用维护范围的主要依据，记录到当前 `STATUS.md` / `evidence/`。

应用范围和故障责任分开判断：目录命中、`PDE_HPC` 标签及维护人信息均不能单独证明本次故障由本组负责；未命中不直接判外组。具体匹配情况、查询失败和补充依据按接入说明处理；查询受阻时继续不受影响的诊断。

续办复用已核验记录；目标应用、版本、仓库或批次变化、材料冲突，或需要判断当前发布状态时重新查询。独立 SDK/工具缺陷或最小案例没有待核对的发布应用时，记录不适用并继续技术归因。

## 2. 复现并分析

在[远端实验](modules/remote-experiment/SKILL.md)中核对环境，按原命令复现，保存输出和退出码。适配任务先建立目标平台的构建与验证基线。

- 故障按[问题分析](modules/problem-analysis/SKILL.md)选择构建、crash/卡死、正确性、性能或运行期编译方法；有可比版本时叠加回退对照，没有旧版本也可诊断。
- 优先在相同或足够相似的获准环境复现，不默认要求原物理主机；只补充可能改变结果的环境差异。性能回退优先在同一台当前可用机器做新旧版本 A/B，并保持输入、命令、版本、精度、计时口径、预热和资源状态可比。
- 应用构建、修复、适配和优化需要专属知识时，读取 [HPC 应用专项](modules/application-analysis/SKILL.md)。
- 实验选择、有效性与结束条件统一按[实验决策与收敛](modules/problem-analysis/SKILL.md#实验决策与收敛)执行。
- 按[分析路径规范](modules/jira-evidence/references/result-delivery.md#分析路径)记录改变判断的实验、证据和结论。

## 3. 按归属处理

依据上述范围核对和复现定位证据填写 `ownership.belongs_to_us`：已确认本组维护内容且缺陷位于其中时填 `yes`；证据明确指向外部组件时填 `no`；其余填 `unclear`。具体负责人未知不推翻已有技术归属。

需要外组接手时，依据已有实验和组件职责确定主受理、协同方及各自待查事项。尚未确定缺陷责任时保留 `unclear`；满足交接要求后可以建议外组牵头调查，不把接手分工写成已确认责任或已完成转交。负责人从网站工单资料或发布目录核验，未知账号写具体职责角色，不直接查询 Jira。

| 判断 | 下一动作 | 本轮交付条件 |
|---|---|---|
| 已确认属于本组维护范围，且证据指向其应用、构建、测试或发布内容 | 有修复授权时，验证已有适用修复或用 [app-source-fix](modules/application-analysis/skills/app-source-fix/SKILL.md)生成候选补丁 | 针对性验证和原案例全部验收通过；补丁由 owner 审核提交 |
| 外部组件问题，或证据支持由外组牵头继续调查 | 按[外组交接要求](modules/problem-analysis/SKILL.md#外组交接)准备定位证据与复现材料，不跨组实现 | 满足公共收敛条件，交付已验证的复现材料；未完成项说明尝试结果和具体限制 |
| 应用范围或故障归属未确认，且尚无外组接手依据 | 继续范围核对与能改变判断的实验 | 缺少必要条件或已无有效诊断动作时，交付已定位范围、缺口与后续条件 |

仅获诊断授权时，达到要求的定位深度并验证依据后交付；涉及外组转交时仍须完成复现材料交接，不扩展为源码修复。本组修复、适配或优化任务不能以“已定位”代替完成；矛盾证据或原案例验证失败须继续处理。只达到组件定位时，不声称内部机制已解释。

性能回退经受控对照指向 compiler 生成代码时，进入 [compiler-kernel-regression](modules/problem-analysis/skills/compiler-kernel-regression/SKILL.md) 完成专项定位与复现交接。

证据指向 ACL 数学库/算子或需要准备其交接材料时，进入 [acl-handoff](modules/problem-analysis/skills/acl-handoff/SKILL.md)，按实际问题类型补齐组件日志、shape、性能对照和提单草稿；Triton/GEMM 按需叠加专项材料。普通性能优化用 Improvement，已证实的性能回退用 Bug；仍由 owner 决定提单或转交。

## 4. 验证并交付

`conclusion` 只表示本轮达到的技术深度，`action_required` 单独表示是否需要补充、协助、审核或转交；出现阻塞时不把已经确认的技术结论退回“无法判断”。两者组合和字段要求以[网站交付规范](modules/jira-evidence/references/result-delivery.md#输出契约)为准。

每轮结束按[网站交付规范](modules/jira-evidence/references/result-delivery.md)整理报告、分析路径、必要产物和结构化结论，交付当前有效结论或实际阻塞。

结束前核对本轮后台任务和容器，记录保留资源及责任。本轮结束不代表整单解决。

## 缺失条件的处理

先查工单、附件及已授权资源。仍缺基准、数据、判据或环境时，记录查找结果和影响，继续不受影响的工作；受影响部分标为未验证或阻塞。不通过聊天、弹窗追问，也不暂停等待回复。确需补充材料时用 `action_required=needs_info`，资源、权限或人工操作阻塞时用 `needs_help`，并在 `assistance` 写清当前卡点、谁来处理和具体需要什么；`next_steps` 不重复这些内容。用户通过网站补充后核对并继续。此规则不替代必要授权。

## 共同约束

- 保留原命令、数据规模、精度和验收标准；缩减与诊断改动在副本中进行并单独标记，不通过放宽判据或跳过必要功能制造通过。
- 子 Skill 的配置只约束所选工具，详细模板只用于对应专项；不把所有模块或参考当作必经步骤。
