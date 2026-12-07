"""Exercise native review events and the generated Bun tool implementation."""

import asyncio
import json
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from app.integrations.agent_runtime import opencode_review
from app.integrations.agent_runtime.opencode import OpenCodeClient
from app.modules.jira_agent.learning.materials import TOOL
from app.modules.jira_agent.testing.domain import scoring as jira_test_scoring
from tests.jira_agent.test_opencode_executor import native as native


def client(server):
    return OpenCodeClient(
        server.url,
        directory=str(server.root),
        agent="hpc-jira",
        provider="litellm",
        model="deepseek",
        auth_type="bearer",
        token="test-token",
    )


def test_readonly_session_keeps_material_tool_requests_scoped(native):
    @native.app.post("/instance/dispose")
    async def dispose():
        return True

    @native.app.get("/experimental/tool/ids")
    async def tools():
        return [TOOL["name"], "submit_review"]

    async def exercise():
        native.hold = True
        async with client(native) as connection:
            thread = await connection.start_thread(
                cwd=str(native.root), tools=[TOOL], read_only=True
            )
            sid = thread["id"]
            permissions = native.sessions[sid]["permission"]
            assert permissions[0] == {"permission": "*", "pattern": "*", "action": "deny"}
            assert not any(
                rule["permission"] in ("bash", "edit", "write", "task")
                and rule["action"] == "allow"
                for rule in permissions
            )
            turn = await connection.start_turn(
                sid,
                "Review",
                output_schema={
                    "type": "object",
                    "properties": {"answer": {"type": "string"}},
                    "required": ["answer"],
                },
            )
            request = str(uuid.uuid4())
            args = {
                "action": "read",
                "source_id": "case:MC3-1",
                "offset": 0,
                "limit": 100,
                "reason": "verify",
            }
            native.messages[sid].append(
                {
                    "info": {"id": "assistant-review", "parentID": turn["id"], "role": "assistant"},
                    "parts": [
                        {
                            "id": "read-part",
                            "type": "tool",
                            "tool": TOOL["name"],
                            "state": {
                                "status": "running",
                                "input": args,
                                "metadata": {"jira_request": request},
                            },
                        }
                    ],
                }
            )
            event = None
            async with asyncio.timeout(10):
                while not event or event.get("method") != "item/tool/call":
                    event = await connection.next_event(timeout=2)
            assert event["params"]["threadId"] == sid and event["params"]["turnId"] == turn["id"]
            assert event["params"]["arguments"] == args
            with pytest.raises(Exception, match="不属于"):
                await connection.respond_tool("../outside", {"success": True})
            await connection.respond_tool(
                request,
                {
                    "success": True,
                    "contentItems": [{"type": "inputText", "text": "verified evidence"}],
                },
            )
            value = json.loads(
                (native.root / ".jira-tools/replies" / (request + ".json")).read_text()
            )
            assert value["content"] == ["verified evidence"]
            assert (native.root / ".opencode/tools/submit_review.ts").exists()
            assert "submit_review" in native.prompts[-1]["parts"][0]["text"]
            await connection.interrupt_turn(sid, turn["id"])

    asyncio.run(exercise())


def test_generated_tools_read_reply_and_write_only_designated_result(tmp_path):
    bun = shutil.which("bun")
    if not bun:
        pytest.skip("Bun is needed to exercise the OpenCode tool runtime")
    # Use real Zod; the plugin's tool() helper simply returns its input.
    package = tmp_path / "node_modules/@opencode-ai/plugin"
    package.mkdir(parents=True)
    (package / "package.json").write_text(
        json.dumps({"name": "@opencode-ai/plugin", "type": "module", "exports": "./index.js"})
    )
    zod = Path(__file__).parents[2] / "web/node_modules/zod"
    (package / "index.js").write_text(
        "import { z } from "
        + json.dumps(str(zod / "lib/index.mjs"))
        + "; export function tool(x) { return x }; tool.schema = z;"
    )
    # Support the version installed by the frontend.
    if not (zod / "lib/index.mjs").exists():
        (package / "index.js").write_text(
            "import { z } from "
            + json.dumps(str(zod / "index.js"))
            + "; export function tool(x) { return x }; tool.schema = z;"
        )
    (tmp_path / "read.ts").write_bytes(opencode_review.source(TOOL, str(tmp_path)))
    spec = {
        "name": "submit_review",
        "description": "submit",
        "inputSchema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
        },
    }
    (tmp_path / "submit.ts").write_bytes(
        opencode_review.source(spec, str(tmp_path), "artifacts/results/result.json")
    )
    (tmp_path / "score.ts").write_bytes(
        opencode_review.source(
            {**spec, "inputSchema": jira_test_scoring.schema()}, str(tmp_path), "score.json"
        )
    )
    (tmp_path / ".jira-tools/replies").mkdir(parents=True)
    (tmp_path / "artifacts/results").mkdir(parents=True)
    (tmp_path / "run.ts").write_text("""import read from './read';
import submit from './submit';
import score from './score';
const valid = {
  id: 'c1', level: 100, reason: 'evidence',
  evidence_ids: ['e1'], blocker: 'none', retry_condition: ''
};
score.args.criteria.parse([valid, {...valid,level:null}]);
if (score.args.criteria.safeParse([{...valid,level:13}]).success) {
  throw new Error('Invalid score accepted');
}
const args = {action:'read', source_id:'case:1', offset:0, limit:100, reason:'verify'};
const result = await read.execute(args, {abort: new AbortController().signal, metadata(value) {
  Bun.write(
    '.jira-tools/replies/' + value.metadata.jira_request + '.json',
    JSON.stringify({success:true, content:['evidence']})
  );
}});
if (JSON.parse(result).content[0] !== 'evidence') throw new Error('Missing reply');
await submit.execute({answer:'verified'}, {});
const submitted = await Bun.file('artifacts/results/result.json').json();
if (submitted.answer !== 'verified') throw new Error('Missing result');
""")
    subprocess.run(
        [bun, "run", "run.ts"], cwd=tmp_path, check=True, capture_output=True, timeout=15
    )
