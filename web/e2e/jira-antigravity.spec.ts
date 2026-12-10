/** Run against tests.harnesses.run_jira_testing_site --antigravity with isolated databases. */
import { expect, test } from "@playwright/test";

const base = process.env.JIRA_ANTIGRAVITY_E2E_URL || "";
test.skip(!/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires the isolated Antigravity test site");

test("RM verifies an SSH connection and dispatches a ticket using Antigravity", async ({ page }) => {
  const { request } = page;
  expect((await request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  await page.goto(`${base}/platform-config?section=jira-agent`);
  const row = page.getByRole("row").filter({ hasText: "Antigravity" });
  await expect(row.getByRole("button", { name: /编辑/ })).toHaveCount(0);
  await row.getByRole("button", { name: "检查连接" }).click();
  await expect(page.getByRole("status")).toContainText("读到 1 个模型");
  await page.getByRole("button", { name: "添加连接" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByLabel("连接后端").locator('option[value="antigravity"]')).toHaveCount(0);
  await dialog.getByRole("button", { name: "取消" }).click();
  await page.goto(`${base}/jira-agent?issue=MC3-2`);
  const backend = page.getByLabel("执行后端");
  await expect(backend).toHaveValue("codex");
  await backend.selectOption("antigravity");
  await expect(page.getByLabel("服务商", { exact: true })).toHaveValue("google");
  await page.getByLabel("模型", { exact: true }).selectOption("gemini");
  const post = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/api/jira-agent/conversations"));
  await page.getByRole("button", { name: "交给 agent", exact: true }).click();
  const created = await post;
  expect(created.ok()).toBeTruthy();
  expect(created.request().postDataJSON()).toMatchObject({ executor_backend: "antigravity", model: "gemini" });
  const cid = (await created.json()).conversation.id;
  await expect.poll(async () => (await (await request.get(`${base}/api/jira-agent/conversations/${cid}`)).json()).turns[0].delivery_status).toBe("complete");
  await expect(backend.locator("option:checked")).toHaveText("Antigravity");
});

test("RM can recover Antigravity token counts from a historical test in the records view", async ({ page }) => {
  test.setTimeout(60_000);
  const { request } = page;
  expect((await request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  const title = `Antigravity 历史用量 ${Date.now()}`;
  expect((await request.post(`${base}/api/jira-agent/testing/cases`, { data: {
    title, input: { issue: { key: "TEST-16", summary: title, description: "核对用量" }, note: "核对历史用量", files: [] },
  } })).ok()).toBeTruthy();
  await page.goto(`${base}/jira-agent?view=testing`);
  await page.getByRole("button", { name: "测试设置", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "测试设置", exact: true });
  await settings.getByLabel("执行后端").selectOption("antigravity");
  await settings.getByLabel("模型", { exact: true }).selectOption("gemini");
  await settings.getByRole("button", { name: "完成", exact: true }).click();
  await page.getByLabel(`选择 ${title}`, { exact: true }).check();
  const submission = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/suites"));
  await page.getByRole("button", { name: "开始测试", exact: true }).click();
  const response = await submission;
  expect(response.ok()).toBeTruthy();
  const sid = (await response.json()).id;
  const suite = async () => (await request.get(`${base}/api/jira-agent/testing/suites/${sid}`)).json();
  await expect.poll(async () => (await suite()).entries[0]?.batch?.runs[0]?.metrics?.tokens?.total_tokens,
    { timeout: 30000 }).toBe(16033);
  const cid = (await suite()).entries[0].batch.runs[0].conversation_id;
  expect((await request.post(`${base}/api/_testing/clear-usage/${cid}`)).ok()).toBeTruthy();
  await page.goto(`${base}/jira-agent?view=testing&tab=records&suite=${sid}&run=${cid}`);
  const metrics = page.getByRole("region", { name: "测试用量" });
  await expect(metrics).toContainText("Token：未记录");
  const refresh = page.getByRole("button", { name: "补录 Antigravity 用量", exact: true });
  const saved = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/runs/${cid}/usage/refresh`));
  await refresh.click();
  expect((await (await saved).json()).tokens).toMatchObject({ total_tokens: 16033, status: "reported", sources: ["antigravity"] });
  await expect(metrics).toContainText("输入：15,567 · 输出：466");
  await expect(metrics).toContainText("缓存读取：0 · 缓存写入：未记录");
  await expect(refresh).toHaveCount(0);
});
