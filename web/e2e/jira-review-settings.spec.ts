import { expect, test } from "@playwright/test";
const base = process.env.JIRA_REVIEW_E2E_URL ?? "";
test.skip(!/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires isolated website");

test("loading review defaults does not mark the form as edited", async ({ page }) => {
  const prompts: string[] = [];
  page.on("dialog", dialog => { prompts.push(dialog.message()); void dialog.accept(); });
  expect((await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  await page.goto(`${base}/platform-config?section=jira-agent`);
  await page.getByRole("tab", { name: "知识学习", exact: true }).click();
  const form = page.getByRole("form", { name: "知识学习默认设置" });
  await expect(form.getByLabel("思考深度", { exact: true })).not.toHaveValue("");
  await form.getByRole("button", { name: "刷新模型", exact: true }).click();
  await expect(form.getByRole("button", { name: "刷新模型", exact: true })).toBeEnabled();
  await form.getByRole("button", { name: "重新读取", exact: true }).click();
  await expect(form.getByLabel("思考深度", { exact: true })).not.toHaveValue("");
  await page.getByRole("tab", { name: "AI 初评", exact: true }).click();
  await expect(page.getByRole("form", { name: "AI 初评默认设置" }).getByLabel("思考深度", { exact: true })).not.toHaveValue("");
  await page.getByRole("tab", { name: "知识学习", exact: true }).click();
  await expect(form.getByLabel("思考深度", { exact: true })).not.toHaveValue("");
  expect(prompts).toEqual([]);

  await form.getByText("高级设置", { exact: true }).click();
  await form.getByLabel("任务超时（分钟）").fill("3");
  await page.getByRole("tab", { name: "AI 初评", exact: true }).click();
  expect(prompts).toEqual(["设置尚未保存，确定切换？"]);
});

test("starting learning offers no backend or model overrides", async ({ page }) => {
  expect((await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  await page.goto(`${base}/jira-agent?view=learning`);
  await page.getByRole("checkbox", { name: "选择 Jira MC3-1", exact: true }).check();
  await page.getByRole("button", { name: "联合学习（1 张）", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "开始联合学习" });
  await expect(dialog).toBeVisible();
  for (const name of ["执行后端", "执行服务", "服务商", "模型", "思考深度", "effort"]) {
    await expect(dialog.getByRole("combobox", { name, exact: true })).toHaveCount(0);
  }
  await expect(dialog.getByLabel("上传学习 Skill ZIP")).toHaveCount(1);
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
});

test("separate skill actions and independent review defaults", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  expect((await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  await page.goto(`${base}/platform-config?section=jira-agent`);
  await expect(page.getByRole("columnheader", { name: "Skill", exact: true })).toBeVisible();
  const actions = page.locator(".jira-connection-skill-actions").first();
  const download = await actions.getByRole("button").first().boundingBox();
  const update = await actions.getByRole("button").last().boundingBox();
  expect(update!.x - download!.x - download!.width).toBeGreaterThanOrEqual(16);
  await page.locator(".jira-connections").screenshot({ path: "/tmp/jira-skill-actions.png" });
  await page.getByRole("tab", { name: "知识学习", exact: true }).click();
  await page.getByRole("button", { name: "添加连接", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("名称", { exact: true }).fill("OpenCode 审阅");
  await dialog.getByLabel("服务 URL", { exact: true }).fill("https://new-opencode.example.test");
  await dialog.getByLabel("Token", { exact: true }).fill("test-token");
  await dialog.getByRole("button", { name: "检查连接", exact: true }).click();
  await expect(dialog.getByRole("status")).toContainText("检查通过");
  await dialog.getByRole("button", { name: "保存连接", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  const form = page.getByRole("form", { name: "知识学习默认设置" });
  await form.getByLabel("执行服务", { exact: true }).selectOption({ label: "OpenCode 审阅" });
  await expect(form.getByLabel("模型", { exact: true })).toHaveValue("deepseek");
  await form.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "新启动的任务" })).toBeVisible();
  await page.getByRole("tab", { name: "AI 初评", exact: true }).click();
  const grading = page.getByRole("form", { name: "AI 初评默认设置" });
  await expect(grading.getByLabel("执行服务", { exact: true })).toHaveValue("configured-evaluation-codex");
  await grading.getByLabel("执行服务", { exact: true }).selectOption({ label: "OpenCode 审阅" });
  await expect(grading.getByLabel("模型", { exact: true })).toHaveValue("deepseek");
  await grading.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "新启动的任务" })).toBeVisible();
  await page.screenshot({ path: "/tmp/jira-review-settings.png", fullPage: true });
  await page.getByRole("button", { name: "添加连接", exact: true }).click();
  await page.getByLabel("连接后端").selectOption("codex");
  await expect(page.getByLabel("工作目录", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Agent", { exact: true })).not.toBeVisible();
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await page.getByRole("tab", { name: "问题分析", exact: true }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator(".jira-connection-skill-actions").first()).toBeVisible();
  expect(await page.locator(".jira-connections").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  await page.locator(".jira-connections").screenshot({ path: "/tmp/jira-connection-actions-mobile.png" });
  expect(errors).toEqual([]);
});
