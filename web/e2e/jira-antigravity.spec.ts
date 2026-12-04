/** Run against tests.run_jira_testing_site --antigravity with isolated databases. */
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
