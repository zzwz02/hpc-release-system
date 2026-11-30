/** Requires tests.run_jira_testing_site --executors, with isolated databases. */
import { expect, test, type Page } from "@playwright/test";

const base = process.env.JIRA_DEFAULTS_E2E_URL || "";
test.skip(!/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires isolated local site");
const endpoint = `${base}/api/jira-agent/model-defaults/HPC`;
const url = `${base}/platform-config?section=jira-agent`;

async function login(page: Page, username = "rm") {
  expect((await page.request.post(`${base}/api/login`, { data: { username, password: username } })).ok()).toBeTruthy();
}

test("RM saves website defaults, refreshes them and resolves an edit conflict", async ({ page }) => {
  await login(page);
  const initial = (await (await page.request.get(`${base}/api/jira-agent/model-defaults`)).json()).groups[0];
  expect((await page.request.put(endpoint, { data: { executor_backend: "codex", model_provider: "openai",
    model: "default-model", effort: "medium", revision: initial.revision } })).ok()).toBeTruthy();
  await page.goto(url);
  const form = page.getByRole("form", { name: "Jira agent 默认模型" });
  await expect(form.getByLabel("模型", { exact: true })).toHaveValue("default-model");
  await form.getByLabel("模型", { exact: true }).selectOption("other-model");
  await form.getByLabel("思考深度").selectOption("high");
  await form.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("已保存");
  expect(await (await page.request.get(endpoint)).json()).toMatchObject({ model: "other-model", effort: "high" });
  await page.reload();
  await expect(form.getByLabel("模型", { exact: true })).toHaveValue("other-model");
  await form.getByLabel("模型", { exact: true }).selectOption("test-model");
  const saved = (await (await page.request.get(`${base}/api/jira-agent/model-defaults`)).json()).groups[0];
  expect((await page.request.put(endpoint, { data: { ...saved, model: "tested-model" } })).ok()).toBeTruthy();
  await form.getByRole("button", { name: "保存", exact: true }).click();
  await expect(form.getByRole("alert")).toContainText("其他人修改");
  await expect(form.getByLabel("模型", { exact: true })).toHaveValue("test-model");
  page.once("dialog", dialog => dialog.accept());
  await form.getByRole("button", { name: "重新读取" }).click();
  await expect(form.getByLabel("模型", { exact: true })).toHaveValue("tested-model");
  await form.getByLabel("执行服务").selectOption("opencode:");
  await form.getByLabel("服务商").selectOption("moonshot");
  await expect(form.getByLabel("模型", { exact: true })).toHaveValue("kimi-test");
  await form.getByLabel("思考深度").selectOption("max");
  await form.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("已保存");
  expect(await (await page.request.get(endpoint)).json()).toMatchObject({ executor_backend: "opencode", model: "kimi-test", effort: "max" });
  await page.locator("main.page").evaluate(element => { element.scrollTop = 0; });
  await page.screenshot({ path: "/tmp/jira-agent-defaults-desktop.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await expect(form.getByRole("button", { name: "保存", exact: true })).toBeVisible();
  await page.locator("main.page").evaluate(element => { element.scrollTop = 0; });
  await page.screenshot({ path: "/tmp/jira-agent-defaults-mobile.png", fullPage: true });
});

test("RM adds a connection, checks errors, switches the default and edits credentials", async ({ page }) => {
  await login(page);
  await page.goto(url);
  const current = await (await page.request.get(endpoint)).json();
  await page.getByRole("button", { name: "添加 OpenCode" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("名称", { exact: true }).fill("新 OpenCode 服务");
  await dialog.getByLabel("服务 URL").fill("https://new-opencode.example.test");
  await dialog.getByLabel("Token", { exact: true }).fill("invalid-token");
  await dialog.getByRole("button", { name: "检查连接", exact: true }).click();
  await expect(dialog.getByRole("alert")).toContainText("401");
  await expect(dialog.getByRole("button", { name: "保存连接", exact: true })).toBeDisabled();
  await dialog.getByLabel("Token", { exact: true }).fill("test-token");
  await dialog.getByRole("button", { name: "检查连接", exact: true }).click();
  await expect(dialog.getByRole("status")).toContainText("检查通过");
  await expect(dialog.getByLabel("Agent", { exact: true })).toHaveValue("hpc-jira");
  await dialog.getByRole("button", { name: "保存连接", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("status")).toContainText("连接已保存");
  expect(await (await page.request.get(endpoint)).json()).toEqual(current);
  const connections = (await (await page.request.get(`${base}/api/jira-agent/connections/HPC`)).json()).connections;
  const added = connections.find((item: { name: string }) => item.name === "新 OpenCode 服务");
  const form = page.getByRole("form", { name: "Jira agent 默认模型" });
  await form.getByLabel("执行服务").selectOption(`opencode:${added.id}`);
  await expect(form.getByLabel("模型", { exact: true })).toHaveValue("deepseek");
  await form.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("已保存");
  const defaults = (await (await page.request.get(`${base}/api/jira-agent/model-defaults`)).json()).groups[0];
  expect(defaults.connection_id).toBe(added.id);
  await page.reload();
  await expect(form.getByLabel("执行服务")).toHaveValue(`opencode:${added.id}`);
  await page.getByRole("button", { name: "编辑 新 OpenCode 服务", exact: true }).click();
  await expect(dialog.getByLabel("Token", { exact: true })).toHaveValue("");
  await expect(dialog.getByLabel("服务 URL")).toHaveAttribute("readonly");
  await dialog.getByLabel("名称", { exact: true }).fill("OpenCode 已更新");
  await dialog.getByRole("button", { name: "检查连接", exact: true }).click();
  await expect(dialog.getByRole("status")).toContainText("检查通过");
  await page.screenshot({ path: "/tmp/jira-connections-desktop.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await expect(dialog.getByRole("button", { name: "保存连接", exact: true })).toBeVisible();
  await page.screenshot({ path: "/tmp/jira-connections-mobile.png", fullPage: true });
  await dialog.getByRole("button", { name: "保存连接", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("button", { name: "编辑 OpenCode 已更新", exact: true })).toBeVisible();
});

test("Owner reads the effective model but cannot manage defaults or choose a model", async ({ page }) => {
  await login(page, "owner_test");
  expect((await page.request.put(endpoint, { data: { executor_backend: "codex", model: "test-model", revision: 0 } })).status()).toBe(403);
  expect((await page.request.get(`${base}/api/jira-agent/models?group=HPC`)).status()).toBe(403);
  const defaults = await (await page.request.get(endpoint)).json();
  expect((await page.request.post(`${base}/api/_testing/import-materials`, { data: {
    key: "MC3-1", issue: { assignee: { name: "owner_test", displayName: "Owner" } },
  } })).ok()).toBeTruthy();
  await page.goto(`${base}/jira-agent?issue=MC3-1`);
  await expect(page.getByText(`默认模型：${defaults.model} · ${defaults.effort}`)).toBeVisible();
  await expect(page.getByLabel("模型", { exact: true })).toHaveCount(0);
});
