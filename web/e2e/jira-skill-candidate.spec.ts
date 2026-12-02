import { expect, test } from "@playwright/test";

const base = process.env.JIRA_LEARNING_E2E_URL ?? "";
test.skip(!/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires isolated learning website");

test("reviewed changes reach independent tests and link their result back", async ({ page }) => {
  test.setTimeout(60000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  expect((await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  const deployed = await page.request.get(`${base}/api/jira-agent/connections/HPC/skill.zip?executor_backend=codex`);
  expect(deployed.ok()).toBeTruthy();
  const upload = await page.request.post(`${base}/api/jira-agent/skills/uploads`, { data: { agent_group: "HPC", filename: "skill.zip", content_base64: (await deployed.body()).toString("base64") } });
  expect(upload.ok()).toBeTruthy();
  const uid = (await upload.json()).id;
  const comparison = await page.request.post(`${base}/api/jira-agent/skills/uploads/${uid}/compare`, { data: { executor_backend: "codex" } });
  expect(comparison.ok()).toBeTruthy();
  const response = await page.request.post(`${base}/api/jira-agent/learning/jobs`, { data: {
    issue_keys: ["MC3-1"], agent_group: "HPC", title: "候选 Skill 验证", upload_id: uid, comparison_id: (await comparison.json()).comparison_id, baseline_choice: "matched",
  } });
  expect(response.ok()).toBeTruthy();
  const job = (await response.json()).job;
  await expect.poll(async () => (await (await page.request.get(`${base}/api/jira-agent/learning/jobs/${job.id}`)).json()).job.status).toBe("completed");
  const detail = await (await page.request.get(`${base}/api/jira-agent/learning/jobs/${job.id}`)).json();
  const proposal = detail.proposals[0];
  expect((await page.request.post(`${base}/api/jira-agent/learning/proposals/${proposal.id}/review`, { data: { decision: "approved", note: "Browser fixture" } })).ok()).toBeTruthy();
  const created = await page.request.post(`${base}/api/jira-agent/testing/cases`, { data: {
    title: "候选修改验证案例", input: { issue: { key: "MC3-1", summary: "Fixture", description: "输入", comments: [], attachments: [] }, files: [], note: "分析问题" }, provenance: {}, criteria: "", reference: "",
  } });
  expect(created.ok()).toBeTruthy();
  await page.goto(`${base}/jira-agent?view=learning&learning_job=${job.id}&learning_list=jobs`);
  await page.locator("summary").filter({ hasText: "更新与验证" }).click();
  await page.getByRole("checkbox", { name: new RegExp(proposal.title) }).check();
  await page.getByRole("button", { name: "验证修改", exact: true }).click();
  await expect(page.locator(".skill-candidate-banner")).toContainText(proposal.title);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.locator(".skill-candidate-banner").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  await page.screenshot({ path: "/tmp/jira-skill-candidate-mobile.png", fullPage: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.getByRole("checkbox", { name: /选择 候选修改验证案例/ }).check();
  await page.getByRole("button", { name: "开始测试", exact: true }).click();
  await expect(page).toHaveURL(/suite=jts_/);
  const suite = new URL(page.url()).searchParams.get("suite")!;
  await expect.poll(async () => (await (await page.request.get(`${base}/api/jira-agent/testing/suites/${suite}`)).json()).phase).toBe("completed");
  const validations = await (await page.request.get(`${base}/api/jira-agent/learning/jobs/${job.id}/validations`)).json();
  expect(validations.validations[0]).toMatchObject({ suite_id: suite, matches: true });
  await page.screenshot({ path: "/tmp/jira-skill-candidate-result.png", fullPage: true });
  await page.goto(`${base}/jira-agent?view=learning&learning_job=${job.id}&learning_list=jobs`);
  await page.locator("summary").filter({ hasText: "更新与验证" }).click();
  await expect(page.getByRole("tab", { name: "登记提交", exact: true })).not.toBeVisible();
  await page.getByRole("checkbox", { name: new RegExp(proposal.title) }).check();
  await page.getByRole("button", { name: "更新到分析服务", exact: true }).click();
  await page.getByLabel("Skill 分析服务").selectOption("codex:");
  await page.getByRole("button", { name: "预览更新", exact: true }).click();
  await page.getByRole("checkbox", { name: /确认更新此服务/ }).check();
  await page.getByRole("button", { name: "确认更新", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Skill 已更新" })).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "关闭", exact: true }).click();
  await expect(page.locator(".jira-learning-proposal-toggle").filter({ hasText: proposal.title })).toContainText("已更新到服务");
  await page.getByText("服务更新记录（1）", { exact: true }).click();
  await page.screenshot({ path: "/tmp/jira-skill-updated-proposal.png", fullPage: true });
  // Restore through the same public update API so later fixture scenarios start unchanged.
  const restored = await page.request.post(`${base}/api/jira-agent/skills/uploads`, { data: { agent_group: "HPC", filename: "original.zip", content_base64: (await deployed.body()).toString("base64") } });
  const request = { agent_group: "HPC", executor_backend: "codex", upload_id: (await restored.json()).id };
  const preview = await page.request.post(`${base}/api/jira-agent/skills/preview`, { data: request });
  expect((await page.request.post(`${base}/api/jira-agent/skills/apply`, { data: { ...request, ...await preview.json() } })).ok()).toBeTruthy();
  await page.reload();
  await expect(page.locator(".jira-learning-proposal-toggle").filter({ hasText: proposal.title })).toContainText("审核通过，待更新");
  expect(errors).toEqual([]);
});

test("learning requires an uploaded baseline and shows a compact comparison", async ({ page }) => {
  await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } });
  const deployed = await page.request.get(`${base}/api/jira-agent/connections/HPC/skill.zip?executor_backend=codex`);
  await page.goto(`${base}/jira-agent?view=learning`);
  await page.getByRole("checkbox", { name: "选择 Jira MC3-1", exact: true }).check();
  await page.getByRole("button", { name: "联合学习（1 张）" }).click();
  await expect(page.getByRole("button", { name: "开始学习", exact: true })).toBeDisabled();
  await page.getByLabel("上传学习 Skill ZIP").setInputFiles({ name: "skill.zip", mimeType: "application/zip", buffer: await deployed.body() });
  await expect(page.getByLabel("Skill 分析服务")).toHaveCount(0);
  await page.getByRole("button", { name: "上传并比对", exact: true }).click();
  await expect(page.getByText("与当前部署一致", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "开始学习", exact: true })).toBeEnabled();
  await page.screenshot({ path: "/tmp/jira-learning-upload.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.locator(".skill-upload").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await page.goto(`${base}/platform-config?section=jira-agent`);
  await expect(page.getByLabel("Git 地址")).toHaveCount(0);
  await page.locator(".jira-connections tr").filter({ hasText: "Codex" }).getByRole("button", { name: "更新 Skill", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByRole("button", { name: "确认更新", exact: true })).toBeDisabled();
  await page.getByLabel("上传更新 Skill ZIP").setInputFiles({ name: "skill.zip", mimeType: "application/zip", buffer: await deployed.body() });
  await page.getByRole("button", { name: "预览更新", exact: true }).click();
  await expect(page.getByText("与当前部署一致", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "确认更新", exact: true })).toBeDisabled();
  expect(await page.getByRole("dialog").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  await page.screenshot({ path: "/tmp/jira-skill-update-mobile.png", fullPage: true });
});

test("download the deployed skill from its service row", async ({ page }) => {
  await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } });
  await page.goto(`${base}/platform-config?section=jira-agent`);
  const button = page.getByRole("button", { name: /下载 Codex.*当前 Skill/ });
  await expect(button).toBeVisible();
  const received = page.waitForEvent("download");
  await button.click();
  const download = await received;
  expect(download.suggestedFilename()).toBe("HPC-codex-skill.zip");
  expect(await download.failure()).toBeNull();
  await expect(button).toBeEnabled();
  await page.locator(".jira-connections").screenshot({ path: "/tmp/jira-skill-download-service.png" });
});
