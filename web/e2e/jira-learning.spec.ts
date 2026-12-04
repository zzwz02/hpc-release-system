/** Uses the isolated website and learning protocol peer, no Jira/model/GPU writes. */
import { test, expect, type APIRequestContext } from "@playwright/test";
const base = process.env.JIRA_LEARNING_E2E_URL ?? "";
test.skip(!/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires isolated joint-learning fixture");

async function baseline(request: APIRequestContext) {
  const pack = await request.get(`${base}/api/jira-agent/connections/HPC/skill.zip?executor_backend=codex`);
  expect(pack.ok()).toBeTruthy();
  const uploaded = await request.post(`${base}/api/jira-agent/skills/uploads`, { data: { filename: "skill.zip", content_base64: (await pack.body()).toString("base64") } });
  expect(uploaded.ok()).toBeTruthy();
  const upload_id = (await uploaded.json()).id;
  const comparison = await request.post(`${base}/api/jira-agent/skills/uploads/${upload_id}/compare`, { data: { executor_backend: "codex" } });
  return { upload_id, comparison_id: (await comparison.json()).comparison_id, baseline_choice: "matched" };
}

test("joint learning stays in one task through review, bundle export and revision", async ({ page }) => {
  test.setTimeout(60000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  expect((await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } })).ok()).toBeTruthy();
  await page.goto(`${base}/jira-agent?view=learning`);
  await page.getByRole("checkbox", { name: "选择 Jira MC3-1", exact: true }).check();
  await page.getByRole("checkbox", { name: "选择 Jira MC3-2", exact: true }).check();
  await page.getByRole("button", { name: "联合学习（2 张）" }).click();
  await expect(page.getByLabel("学习任务名称")).toHaveCount(0);
  const pack = await page.request.get(`${base}/api/jira-agent/connections/HPC/skill.zip?executor_backend=codex`);
  await page.getByLabel("上传学习 Skill ZIP").setInputFiles({ name: "skill.zip", mimeType: "application/zip", buffer: await pack.body() });
  await expect(page.getByLabel("Skill 分析服务")).toHaveCount(0);
  await page.getByRole("button", { name: "上传并比对" }).click();
  await expect(page.getByRole("button", { name: "开始学习", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "开始学习", exact: true }).click();
  await expect(page.getByRole("heading", { name: "联合学习 · 2 张 Jira" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "学习任务", exact: true })).toHaveAttribute("aria-selected", "true");
  const proposal = page.locator(".jira-learning-proposal-toggle").filter({ hasText: "明确可比条件与结论边界" });
  await expect(proposal).toBeVisible({ timeout: 20000 });
  await expect(proposal).toHaveText(/2 张 Jira/);
  const id = new URL(page.url()).searchParams.get("learning_job")!;
  const detail = await (await page.request.get(`${base}/api/jira-agent/learning/jobs/${id}`)).json();
  expect(detail.job.issue_keys).toEqual(["MC3-1", "MC3-2"]);
  expect(detail.turns).toHaveLength(1);
  await expect(page.getByRole("dialog", { name: "学习材料", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "查看学习材料", exact: true })).toHaveCount(0);
  const conversation = page.getByTestId("jira-learning-timeline");
  if (!(await conversation.isVisible())) await page.locator("summary").filter({ hasText: /^学习对话/ }).click();
  await expect(conversation.getByText("读取材料", { exact: true })).toHaveCount(2);
  const material = conversation.locator(".learning-material-list details").filter({ hasText: "MC3-1 Jira 正文" });
  await expect(material).not.toHaveAttribute("open", "");
  await material.locator("summary").click();
  await expect(material.getByText("运行时版本差异的定位，保留可核对的现象和条件。", { exact: true })).toBeVisible();
  await material.locator("summary").click();
  await page.screenshot({ path: "/tmp/jira-joint-learning-overview.png", fullPage: true });
  await proposal.click();
  await expect(page.getByRole("region", { name: "修改内容" })).toBeVisible();
  await page.getByRole("button", { name: "修改后全文", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Rule", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "差异", exact: true }).click();
  await expect(page.getByText("对照条件需能支持结论，未验证的场景应说明限制。", { exact: false }).first()).toBeVisible();
  const evidence = page.locator("details").filter({ has: page.locator(":scope > summary").filter({ hasText: "来源依据" }) }).first();
  await expect(evidence).not.toHaveAttribute("open", "");
  await page.locator("summary").filter({ hasText: "来源依据" }).click();
  await expect(page.locator(".learning-evidence-group").getByRole("heading", { name: "MC3-1", exact: true })).toBeVisible();
  await expect(page.locator(".learning-evidence-group").getByRole("heading", { name: "MC3-2", exact: true })).toBeVisible();
  expect(detail.proposals[0].evidence_notes.length).toBeGreaterThan(0);
  await expect(page.locator(".learning-citation-reason").first()).toContainText("案例中的版本差异");
  const citation = page.locator(".learning-evidence-group").filter({ has: page.getByRole("heading", { name: "MC3-1", exact: true }) }).locator("details").first();
  await citation.locator("summary").click();
  await expect(citation.locator(".learning-material-content")).toContainText("运行时版本差异");
  await citation.locator("summary").click();
  await page.screenshot({ path: "/tmp/jira-joint-learning-review.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.screenshot({ path: "/tmp/jira-joint-learning-review-mobile.png", fullPage: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.getByRole("button", { name: "审核通过", exact: true }).click();
  const download = page.waitForEvent("download");
  await page.locator(".learning-download summary").click();
  await page.getByRole("button", { name: "合并补丁包" }).click();
  expect((await download).suggestedFilename()).toBe("skill-changes.zip");
  await page.getByText("登记外部操作", { exact: true }).click();
  await page.getByRole("tab", { name: "关联验证", exact: true }).click();
  await expect(page.getByLabel("关联测试记录")).toBeVisible();
  await page.getByLabel("补充学习要求").fill("请保留对未覆盖场景的说明。");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect(page.getByText("此版本待审核", { exact: true })).toBeVisible({ timeout: 20000 });
  await expect(page.locator(".jira-learning-proposal-toggle").filter({ hasText: "明确可比条件与结论边界" })).toHaveCount(1);
  await page.reload();
  await expect(page.getByRole("heading", { name: "联合学习 · 2 张 Jira" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("compare related proposals and consolidate without changing originals", async ({ page }) => {
  test.setTimeout(60000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } });
  async function create(key: string) {
    const response = await page.request.post(`${base}/api/jira-agent/learning/jobs`, { data: { issue_keys: [key], agent_group: "HPC", title: `关联比较 ${key}`, ...await baseline(page.request) } });
    expect(response.ok()).toBeTruthy();
    const job = (await response.json()).job;
    await expect.poll(async () => (await (await page.request.get(`${base}/api/jira-agent/learning/jobs/${job.id}`)).json()).job.status).toBe("completed");
    return (await (await page.request.get(`${base}/api/jira-agent/learning/jobs/${job.id}`)).json()).proposals[0];
  }
  const first = await create("MC3-1");
  const second = await create("MC3-2");
  await page.goto(`${base}/jira-agent?view=learning&learning_list=jobs&learning_job=${first.job_id}`);
  await page.locator(".jira-learning-proposal-toggle").filter({ hasText: "明确可比条件与结论边界" }).click();
  await page.locator("summary").filter({ hasText: "相关提案" }).click();
  const row = page.getByTestId(`learning-related-${second.id}`);
  await row.getByRole("button", { name: "比较修改", exact: true }).click();
  const comparison = page.getByRole("region", { name: "提案比较" });
  await expect(comparison.getByText("共同文件的修改内容相同", { exact: true })).toBeVisible();
  await expect(comparison.locator("pre")).toHaveCount(2);
  await page.screenshot({ path: "/tmp/jira-learning-proposal-comparison.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(comparison).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.setViewportSize({ width: 1440, height: 1000 });
  await row.getByRole("checkbox").check();
  await page.getByLabel("整理意见（可选）").fill("保留有效条件，合并重复说明。");
  await page.getByRole("button", { name: "一起整理", exact: true }).click();
  await expect(page.getByRole("heading", { name: /提案整理/ })).toBeVisible();
  const combined = new URL(page.url()).searchParams.get("learning_job");
  expect(combined).not.toBe(first.job_id);
  const proposal = page.locator(".jira-learning-proposal-toggle").filter({ hasText: "明确可比条件与结论边界" });
  await expect(page.getByText("此版本待审核", { exact: true })).toBeVisible({ timeout: 20000 });
  for (const original of [first, second]) {
    const detail = await (await page.request.get(`${base}/api/jira-agent/learning/jobs/${original.job_id}`)).json();
    expect(detail.proposals[0].status).toBe("pending");
  }
  await page.locator("summary").filter({ hasText: "本次整理的原提案" }).click();
  await expect(page.getByRole("button", { name: "关闭重复项" }).first()).toBeDisabled();
  await proposal.click();
  await page.getByRole("button", { name: "审核通过", exact: true }).click();
  await expect(page.getByRole("button", { name: "关闭重复项" }).first()).toBeEnabled();
  await page.getByRole("button", { name: "关闭重复项" }).first().click();
  await expect(page.locator(".learning-origins").getByText("已关闭", { exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

// Commit last: preceding scenarios depend on the original temporary repository baseline.
test("register one reviewed commit and its deployment through the shared handoff", async ({ page }) => {
  test.setTimeout(60000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.request.post(`${base}/api/login`, { data: { username: "rm", password: "rm" } });
  const response = await page.request.post(`${base}/api/jira-agent/learning/jobs`, { data: { issue_keys: ["MC3-1"], agent_group: "HPC", title: "统一登记验证", ...await baseline(page.request) } });
  expect(response.ok()).toBeTruthy();
  const { job } = await response.json();
  const detail = async () => (await page.request.get(`${base}/api/jira-agent/learning/jobs/${job.id}`)).json();
  await expect.poll(async () => (await detail()).job.status).toBe("completed");
  const proposal = (await detail()).proposals[0];

  // Uploaded baselines register an engineer-provided commit without Git access.
  const commit_sha = "a".repeat(40);
  await page.goto(`${base}/jira-agent?view=learning&learning_list=jobs&learning_job=${job.id}`);
  await page.getByRole("button", { name: "审核通过", exact: true }).click();
  await page.getByText("登记外部操作", { exact: true }).click();
  await page.getByRole("tab", { name: "登记提交", exact: true }).click();
  await page.getByLabel("统一入库提交 SHA").fill(commit_sha);
  await page.getByRole("button", { name: "登记提交", exact: true }).click();
  await expect(page.locator(".learning-version").getByRole("status")).toHaveText("已登记");
  expect((await detail()).proposals[0].published_commit).toBe(commit_sha);
  await page.getByRole("tab", { name: "登记部署", exact: true }).click();
  await expect(page.getByLabel("部署提交")).toHaveValue(commit_sha);
  await page.getByLabel("部署目标服务").fill("isolated-analysis");
  await page.getByLabel("交付备注").fill("隔离环境人工核对");
  await page.getByRole("button", { name: "登记部署结果", exact: true }).click();
  await expect(page.locator(".learning-version").getByRole("status")).toHaveText("已登记");
  await expect(page.locator(".learning-version")).toContainText("isolated-analysis · 部署成功 · 人工登记");
  const records = (await detail()).proposals[0].deployments;
  expect(records).toHaveLength(1);
  expect(records[0]).toMatchObject({ commit_sha, target: "isolated-analysis", result: "succeeded" });
  await page.reload();
  await page.getByText("登记外部操作", { exact: true }).click();
  await page.getByRole("tab", { name: "登记部署", exact: true }).click();
  await expect(page.locator(".learning-version")).toContainText("隔离环境人工核对");
  await page.screenshot({ path: "/tmp/jira-learning-shared-deployment.png", fullPage: true });
  expect(errors).toEqual([]);
});
