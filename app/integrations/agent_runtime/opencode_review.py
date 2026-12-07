"""Task-local OpenCode tools for read-only review sessions.

Calls travel through native session events; replies use the existing file API.
No inbound website endpoint or additional service credential is needed.
"""

import json
import re


def schema(value):
    if "enum" in value:
        if all(isinstance(item, str) for item in value["enum"]):
            return "tool.schema.enum(" + json.dumps(value["enum"]) + ")"
        return (
            "tool.schema.union(["
            + ",".join("tool.schema.literal(" + json.dumps(item) + ")" for item in value["enum"])
            + "])"
        )
    kind = value.get("type")
    if kind == "object":
        required = value.get("required", [])
        fields = [
            json.dumps(key) + ":" + schema(item) + ("" if key in required else ".optional()")
            for key, item in value.get("properties", {}).items()
        ]
        return "tool.schema.object({" + ",".join(fields) + "})"
    if kind == "array":
        result = "tool.schema.array(" + schema(value["items"]) + ")"
        if "maxItems" in value:
            result += ".max(" + str(value["maxItems"]) + ")"
    elif kind in ("integer", "number"):
        result = "tool.schema.number()" + (".int()" if kind == "integer" else "")
        for field, method in [("minimum", "min"), ("maximum", "max")]:
            if field in value:
                result += "." + method + "(" + str(value[field]) + ")"
    elif kind in ("string", "boolean", "null"):
        result = "tool.schema." + kind + "()"
    else:
        raise ValueError("OpenCode 审阅工具不支持此字段类型：" + str(kind))
    if value.get("description"):
        result += ".describe(" + json.dumps(value["description"], ensure_ascii=False) + ")"
    return result


def source(spec, directory, result_path=""):
    if not re.fullmatch(r"[a-z][a-z0-9_]*", spec["name"]):
        raise ValueError("无效的审阅工具名称")
    args = schema(spec["inputSchema"]) + ".shape"
    if result_path:
        execute = (
            "await Bun.write("
            + json.dumps(directory + "/" + result_path)
            + ', JSON.stringify(args)); return "结果已保存。";'
        )
    else:
        execute = """const id = crypto.randomUUID();
    context.metadata({ title: spec.name, metadata: { jira_request: id } });
    const file = Bun.file(directory + '/.jira-tools/replies/' + id + '.json');
    const deadline = Date.now() + 300000;
    while (Date.now() < deadline) {
      if (context.abort.aborted) throw new Error('任务已停止');
      if (await file.exists()) return await file.text();
      await Bun.sleep(250);
    }
    throw new Error('材料读取等待超时，请重试本次读取');"""
    return (
        "import { tool } from '@opencode-ai/plugin';\n"
        + "const spec = "
        + json.dumps({"name": spec["name"]}, ensure_ascii=False)
        + ";\n"
        + "const directory = "
        + json.dumps(directory)
        + ";\n"
        + "export default tool({ description: "
        + json.dumps(spec["description"], ensure_ascii=False)
        + ", args: "
        + args
        + ", async execute(args, context) {\n"
        + execute
        + "\n} });\n"
    ).encode()
