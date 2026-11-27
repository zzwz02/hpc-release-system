/** Requires the isolated --executors site: real HTTP with local Codex/OpenCode protocol peers. */
import { test, expect } from "@playwright/test";
const base = process.env.JIRA_EXECUTOR_E2E_URL ?? "";
test.skip(!/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires isolated --executors site");

test("new tasks select backend/provider; old conversations stay bound after default changes", async ({ page }) => {
  test.setTimeout(60000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  expect((await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  const created = await page.request.post(`${base}/api/jira-agent/conversations`, { data: {
    issue_key: "MC3-1", executor_backend: "codex", request_id: crypto.randomUUID(),
  } });
  expect(created.ok()).toBeTruthy();
  const cid = (await created.json()).conversation.id;
  await page.goto(`${base}/jira-agent?issue=MC3-2`);
  await expect(page.getByLabel("执行后端")).toHaveValue("codex");
  await page.getByLabel("模型", { exact: true }).selectOption("other-model");
  await page.getByLabel("执行后端").selectOption("opencode");
  await expect(page.getByLabel("服务商", { exact: true })).toHaveValue("litellm");
  await expect(page.getByLabel("服务商", { exact: true })).toContainText("MetaX LLM");
  await expect(page.getByLabel("模型", { exact: true })).toHaveValue("");
  await page.getByLabel("服务商", { exact: true }).selectOption("moonshot");
  await expect(page.getByLabel("模型", { exact: true })).toContainText("kimi-test");
  const post = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/api/jira-agent/conversations"));
  await page.getByRole("button", { name: "交给 agent", exact: true }).click();
  const response = await post;
  expect(response.ok()).toBeTruthy();
  expect(response.request().postDataJSON()).toMatchObject({ executor_backend: "opencode", model_provider: "moonshot" });
  const nativeId = (await response.json()).conversation.id;
  await expect.poll(async () => (await (await page.request.get(`${base}/api/jira-agent/conversations/${nativeId}`)).json()).conversation.state).toBe("waiting_review");
  await expect(page.getByLabel("执行后端")).toHaveValue("opencode");
  await expect(page.getByLabel("执行后端")).toBeDisabled();
  await page.request.post(`${base}/api/_testing/executor-default?backend=opencode`);
  const catalog = page.waitForResponse(response => response.url().includes(`/api/jira-agent/models?`) && response.url().includes(`conversation_id=${cid}`));
  await page.goto(`${base}/jira-agent?issue=MC3-1&conversation=${cid}`);
  expect((await catalog).ok()).toBeTruthy();
  await expect(page.getByLabel("执行后端")).toHaveValue("codex");
  await expect(page.getByLabel("服务商", { exact: true })).toHaveValue("openai");
  await expect(page.getByLabel("执行后端")).toBeDisabled();
  const snapshot = await (await page.request.get(`${base}/api/jira-agent/conversations/${nativeId}`)).json();
  expect(snapshot.conversation.model_provider).toBe("moonshot");
  expect(snapshot.turns[0].model).toBe("kimi-test");
  expect(errors).toEqual([]);
  await page.request.post(`${base}/api/_testing/executor-default?backend=codex`);
});

test("test settings apply the selected backend to the whole batch", async ({ page }, info) => {
  test.setTimeout(60000);
  expect((await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  const title = "后端切换浏览器验证";
  const created = await page.request.post(`${base}/api/jira-agent/testing/cases`, { data: {
    title, input: { issue: { key: "TEST-2", summary: title, description: "保留输入" }, note: "接口验证", files: [] },
  } });
  expect(created.ok()).toBeTruthy();
  await page.goto(`${base}/jira-agent?view=testing`);
  await page.getByRole("button", { name: "测试设置", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "测试设置", exact: true });
  await settings.getByLabel("执行后端").selectOption("opencode");
  await expect(settings.getByLabel("服务商", { exact: true })).toHaveValue("litellm");
  await settings.screenshot({ path: info.outputPath("executor-settings.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.setViewportSize({ width: 1440, height: 1000 });
  await settings.getByRole("button", { name: "完成", exact: true }).click();
  await page.getByLabel(`选择 ${title}`, { exact: true }).check();
  const submitted = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/suites"));
  await page.getByRole("button", { name: "开始测试", exact: true }).click();
  const response = await submitted;
  expect(response.ok()).toBeTruthy();
  expect(response.request().postDataJSON().executor_backend).toBe("opencode");
  const sid = (await response.json()).id;
  await expect.poll(async () => {
    const suite = await (await page.request.get(`${base}/api/jira-agent/testing/suites/${sid}`)).json();
    return suite.entries[0]?.batch?.runs[0]?.status;
  }, { timeout: 30000 }).toBe("completed");
  const suite = await (await page.request.get(`${base}/api/jira-agent/testing/suites/${sid}`)).json();
  expect(suite.executor_backend).toBe("opencode");
  expect(suite.entries[0].batch.config).toMatchObject({ executor_backend: "opencode", model_provider: "litellm", model: "deepseek" });
  expect(suite.entries[0].batch.config.executor_binding.endpoint).toBe("https://opencode.example.test");
  const run = suite.entries[0].batch.runs[0];
  expect(run.metrics.tokens).toMatchObject({ total_tokens: 200, input_tokens: 150, output_tokens: 50, status: "reported" });
  expect(run.metrics.duration_seconds).toBeGreaterThanOrEqual(0);
  await page.goto(`${base}/jira-agent?view=testing&tab=records&suite=${sid}&run=${run.conversation_id}`);
  await expect(page.getByRole("columnheader", { name: "执行后端", exact: true })).toBeVisible();
  await expect(page.getByRole("table", { name: "测试记录" }).getByRole("cell", { name: "OpenCode", exact: true })).toBeVisible();
  const usage = page.getByRole("region", { name: "测试用量", exact: true });
  await expect(page.getByRole("columnheader", { name: "执行耗时", exact: true })).toBeVisible();
  await expect(usage).toContainText("Token：200");
  await expect(usage).toContainText("输入：150 · 输出：50");
  await expect(usage).toContainText("缓存读取：40 · 缓存写入：10 · 思考：30");
  await page.request.post(`${base}/api/_testing/clear-usage/${run.conversation_id}`);
  await page.reload();
  await expect(usage).toContainText("Token：未记录");
  await page.getByRole("button", { name: "补录 OpenCode 用量", exact: true }).click();
  await expect(usage).toContainText("Token：200");
  await expect(page.getByRole("button", { name: "补录 OpenCode 用量", exact: true })).toHaveCount(0);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.screenshot({ path: info.outputPath("test-usage.png"), fullPage: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(`${base}/jira-agent?view=testing&tab=records&case=${suite.entries[0].case_id}`);
  await expect(page.getByRole("table", { name: "测试记录" }).getByRole("cell", { name: "OpenCode", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "测试记录", exact: true }).click();
  await expect(page.getByRole("table", { name: "批次记录" }).getByRole("cell", { name: "OpenCode", exact: true })).toBeVisible();
  await page.screenshot({ path: info.outputPath("test-record-backends.png"), fullPage: true });
});
