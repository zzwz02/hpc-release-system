"""Dependency-free JIRA agent result schema and prompt contracts."""

from __future__ import annotations

from typing import Any

CONCLUSIONS: dict[str, str] = {
    "insufficient_evidence": "暂时无法判断",
    "reproduced": "问题已复现",
    "cannot_reproduce": "当前未复现",
    "scope_narrowed": "范围已缩小",
    "root_cause_confirmed": "已找到原因",
    "fix_prepared": "已有修复方案，待验证",
    "fixed_pending_review": "修复已验证",
    "analysis_done": "已完成分析",
    "not_our_group": "建议由其他组处理",
}

ACTIONS_REQUIRED: dict[str, str] = {
    "none": "",
    "needs_info": "需要补充",
    "needs_help": "需要协助",
    "needs_review": "需要审核",
    "needs_handoff": "需要转交",
}

ALLOWED_ACTIONS: dict[str, set[str]] = {
    "insufficient_evidence": {"needs_info", "needs_help"},
    "reproduced": {"none", "needs_info", "needs_help"},
    "cannot_reproduce": {"none", "needs_info", "needs_help"},
    "scope_narrowed": {"none", "needs_info", "needs_help", "needs_handoff"},
    "root_cause_confirmed": {"none", "needs_help", "needs_review", "needs_handoff"},
    "fix_prepared": {"needs_info", "needs_help", "needs_review"},
    "fixed_pending_review": {"needs_review"},
    "analysis_done": {"none", "needs_review"},
    "not_our_group": {"needs_handoff"},
}

OWNERSHIP: dict[str, str] = {
    "yes": "属于本组",
    "no": "不属于本组",
    "unclear": "暂无法判断",
}


def _obj(properties: dict[str, Any]) -> dict[str, Any]:
    """Strict JSON-schema object: every property required, nothing extra."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


_STR: dict[str, Any] = {"type": "string"}
_STR_LIST: dict[str, Any] = {"type": "array", "items": _STR}

RESULT_SCHEMA: dict[str, Any] = _obj(
    {
        "conclusion": {
            "type": "string",
            "enum": [key for key in CONCLUSIONS if key != "not_our_group"],
        },
        "action_required": {"type": "string", "enum": list(ACTIONS_REQUIRED)},
        "assistance": _obj(
            {
                "current_issue": _STR,
                "owner": _STR,
                "request": _STR,
            }
        ),
        "issue_category": _STR,
        "ownership": _obj(
            {
                "belongs_to_us": {"type": "string", "enum": list(OWNERSHIP)},
                "target_group": _STR,
                "reasoning": _STR,
            }
        ),
        "summary": _STR,
        "root_cause": _STR,
        "machine": _STR,
        "machines_used": _STR_LIST,
        "reproduction": _obj(
            {
                "reproduced": {"type": "boolean"},
                "environment": _STR,
                "steps": _STR_LIST,
            }
        ),
        "evidence": {
            "type": "array",
            "items": _obj({"description": _STR, "command": _STR, "result": _STR}),
        },
        "fix": _obj({"description": _STR}),
        "artifacts": _STR_LIST,
        "next_steps": {"type": "array", "items": _STR, "maxItems": 2},
        "skills_used": _STR_LIST,
        "comment": _obj(
            {
                "kind": {
                    "type": "string",
                    "enum": ["analysis", "blocked", "fix", "explanation", "status"],
                },
                "outcome": _STR,
                "body": _STR,
                "evidence_indices": {
                    "type": "array",
                    "maxItems": 2,
                    "items": {"type": "integer", "minimum": 0},
                },
                "commands": _STR_LIST,
                "link_text": _STR,
            }
        ),
    }
)

COMMENT_INSTRUCTIONS: str = (
    "comment 是给工单负责人的简短结果通知。首句直接说明当前结果，"
    "正文只保留理解该结果和接手所需的信息，多项问题分别交代结果或未解决之处。"
    "详细调查由网站报告承接，完整分析与产物照常保存。\n\n"
    "按实际任务表达，不固定栏目：\n"
    "- 阻塞：交代已经完成的有效工作、已确认可用的条件和实际障碍，"
    "再说明谁需恢复什么条件；不要只列失败检查或笼统说“已完成检查”。"
    "未启动实验时，不展开各类尚不能作出的技术归因。"
    "已定位问题并提出技术接手方时，保留判断依据和分工；"
    "资源恢复请求不能替代技术交接。\n"
    "- 分析或修复：说明具体问题、原因或已定位范围及关键对照。"
    "测试结果对应实际执行的配置；不同标签使用同一命令、未分别执行时，"
    "说明这一关系并保留未完成的验收项。有补丁时说明改动作用、原案前后验证和未完成项。"
    "涉及缺陷归属、职责变化或技术交接时，说明主受理/协同方及理由；"
    "普通进度不重复应用维护范围。\n"
    "- 解释或续办：直接回答问题或说明新增结果，仅保留理解所需的旧背景。"
    "修正旧判断时说明修正内容和依据，无变化时不重发旧报告、补丁验证或审核请求。\n\n"
    "正文不列环境核验清单、发布目录核验、软件包清单、材料数量/哈希、"
    "已处理的工具错误、正常清理和完整后续实验计划。这些细节保存在报告；"
    "只有直接影响结论、需要接手者处理或用户明确索要时才写入。"
    "用户指定的资源期限与释放结果用一句交代；尚未处理的资源异常写明所需操作。"
    "限制说明紧随相关结论，不为用户未提出、也不影响当前判断的疑问追加一串“不能证明”。"
    "同一事实、限制或请求只说一次。\n\n"
    "技术交接写明能复核结论的关键文件或程序、用途、验证范围和复核入口；"
    "报告链接不能代替材料说明。候选修复、有效故障复现、当前要求读者执行的诊断程序"
    "及用户索要的材料或操作按需展开。其余供 agent 续跑的工具、例行采样及辅助探针留在报告，"
    "不逐件介绍；报告和日志已保存也无需另起一段。"
    "内部职责约定直接表述为读者需要执行的操作，用户未询问规则或 skill 时不引用指令文件。\n\n"
    "请求写清负责人、对象和必要条件，保留定位日志所需的时间范围，"
    "保持验证、审核、提交的实际顺序。描述操作时使用“重新运行”“单独执行”等直接表达，"
    "写清操作对象和必要输入；只有再次观察到原故障，才称为“复现原问题”。必要术语就地解释。"
    "保留故障现象/实测/验收目标、诊断/修复、沿用/新增的区别；"
    "机制未知不等于归属未知，接手建议不等于已转交。不编造事实或后续结论，不按字数裁剪必要内容。\n\n"
    "按本轮 schema 输出：outcome 是一句具体结果；body 用自然段或必要列表，"
    "不重复首句，不套“依据/待办”等固定栏目。使用 JIRA wiki：空行分段、“* ”列项、"
    "{{符号}} 标代码。用户索要完整命令或本轮需要读者直接执行时，将命令放 commands，"
    "正文称“下方命令”而不重复命令；其他情况说明程序用途及运行说明所在材料，commands 留空。"
    "evidence_indices 最多两项，只能引用本轮 evidence 的零起始有效下标，不确定时留空；"
    "引用数量不限制正文事实数量。link_text 使用简短的材料名称，不编造文件直链。"
    "身份、链接、横线、固定声明和记录编号由网站添加。"
    "写作检查和发布回执不进入技术正文；用户询问发布本身时仍回答实际状态。旧 schema 沿用原字段。"
)
