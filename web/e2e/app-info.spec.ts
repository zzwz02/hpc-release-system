import { test, expect, type Page } from "@playwright/test";

const base = process.env.APP_INFO_E2E_URL ?? "";
test.skip(!/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires tests.run_app_info_site and isolated Vite");

async function login(page: Page, username: string) {
  expect((await page.request.post(base + "/api/login", {
    data: { username, password: "test-password" },
  })).ok()).toBeTruthy();
  await page.goto(base + "/apps");
  await page.getByTestId("app-row-info-check").click();
  await expect(page.getByTestId("basic-info-section")).toBeVisible();
}

test("RM edits metadata, preserves drafts, syncs and sees scope warnings across cycles and tabs", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await login(page, "app_rm");
  const basic = page.getByTestId("basic-info-section");
  await expect(page.getByTestId("detail-tab-signup")).toHaveCount(0);
  await expect(page.getByTestId("detail-tab-app_info")).toHaveText("基本信息和app_info");
  await expect(page.getByTestId("app-detail-header").getByTestId("app-info-sync")).toHaveCount(0);
  const latestInfo = page.getByTestId("latest-app-info-section");
  await expect(latestInfo.locator("summary").getByRole("button", { name: "更新 commit 和 app_info", exact: true })).toBeVisible();
  await expect(page.getByTestId("app-info-sync")).toHaveAttribute("title", "commit 不变时跳过；commit 变化时更新 app_info，即使 JSON 内容相同也保存新版本");
  expect(await page.getByTestId("app-info-pane").locator(":scope > :first-child").getAttribute("data-testid"))
    .toBe("basic-info-section");
  await page.screenshot({ path: "/tmp/app-info-basic-check.png", fullPage: true });
  await basic.getByRole("button", { name: "✎ 修改" }).click();
  await basic.getByLabel("官方名称", { exact: true }).fill("App browser check");
  await basic.getByLabel("Owner", { exact: true }).fill("app_owner, app_other");
  const saved = page.waitForResponse(r => r.url().endsWith("/api/apps/profile") && r.request().method() === "POST");
  await basic.getByRole("button", { name: "保存", exact: true }).click();
  const response = await saved;
  expect(response.ok()).toBeTruthy();
  expect(response.request().postDataJSON()).toEqual({
    app_id: "info-check", fields: {
      official_name: "App browser check", owners: "app_owner, app_other", doc_target: "manual", type: "性能基准测试",
    },
  });
  await expect(page.getByTestId("app-detail-header")).toContainText("App browser check");
  const state = await (await page.request.get(base + "/api/state")).json();
  const app = state.apps.find((item: { id: string }) => item.id === "info-check");
  expect(app.owners).toEqual(["app_other", "app_owner"]);
  expect(app.description).toBe("保留的手册描述");

  await basic.getByRole("button", { name: "✎ 修改" }).click();
  await basic.getByLabel("官方名称", { exact: true }).fill("Unsubmitted draft");
  await expect(page.getByTestId("app-info-sync")).toBeDisabled();
  await page.getByTestId("detail-tab-profile").click();
  await page.getByTestId("confirm-cancel").click();
  await expect(basic.getByLabel("官方名称", { exact: true })).toHaveValue("Unsubmitted draft");
  await page.getByTestId("refresh-btn").click();
  await page.getByTestId("confirm-cancel").click();
  const releases = page.getByRole("combobox", { name: "选择版本" });
  const currentRelease = await releases.inputValue();
  const nextRelease = state.releases.find((release: { id: string; name: string }) =>
    release.id !== currentRelease && release.name.startsWith("browser-cycle-")).id;
  await releases.selectOption(nextRelease);
  await page.getByTestId("confirm-cancel").click();
  await expect(releases).toHaveValue(currentRelease);
  await expect(basic.getByLabel("官方名称", { exact: true })).toHaveValue("Unsubmitted draft");
  await basic.getByRole("button", { name: "取消", exact: true }).click();
  await page.getByTestId("detail-tab-profile").click();
  await expect(page.getByLabel("官方名称", { exact: true })).toHaveCount(0);
  await expect(page.getByLabel("官方 URL", { exact: true })).toHaveValue("https://example.test");
  await expect(page.getByTestId("app-info-sync")).toHaveCount(0);
  await page.getByTestId("detail-tab-app_info").click();
  const syncResponse = page.waitForResponse(r => r.url().endsWith("/api/apps/app-info/sync"));
  await page.getByTestId("app-info-sync").click();
  const firstSync = await (await syncResponse).json();
  expect(firstSync.status).toBe("updated");
  // An unchanged commit must not add another app_info version.
  const repeatedResponse = page.waitForResponse(r => r.url().endsWith("/api/apps/app-info/sync"));
  await page.getByTestId("app-info-sync").click();
  const repeatedSync = await (await repeatedResponse).json();
  expect(repeatedSync.status).toBe("unchanged");
  expect(repeatedSync.commit_id).toBe(firstSync.commit_id);
  expect(repeatedSync.version_id).toBeNull();
  const history = await (await page.request.get(base + "/api/apps/detail?app_id=info-check")).json();
  expect(history.app_info_versions[0].id).toBe(firstSync.version_id);
  expect(history.app_info_versions.filter((version: { commit_id: string }) => version.commit_id === firstSync.commit_id)).toHaveLength(1);
  await expect(latestInfo).toHaveAttribute("open", "");
  await expect(page.getByTestId("app-scope-warning")).toContainText("待 QA 审批");
  await expect(page.getByTestId("app-scope-warning")).toContainText("C600");
  await releases.selectOption(nextRelease);
  await expect(page.getByTestId("app-scope-warning")).toContainText("最新 app_info 已同步");
  await page.getByTestId("detail-tab-cicd").click();
  await expect(page.getByTestId("app-scope-warning")).toBeVisible();
  await page.screenshot({ path: "/tmp/app-info-scope-check.png", fullPage: true });

  await page.getByTestId("app-row-info-error").click();
  await page.getByTestId("app-info-sync").click();
  await expect(page.getByTestId("app-info-sync-error")).toContainText("Gerrit 测试连接失败");
  await page.getByTestId("detail-tab-profile").click();
  await expect(page.getByTestId("app-info-sync-error")).toBeVisible();
  expect(errors).toEqual([]);
});

test("Owner saves types and manual content separately; another Owner has read-only access", async ({ page }) => {
  await login(page, "app_owner");
  const basic = page.getByTestId("basic-info-section");
  await basic.getByRole("button", { name: "✎ 修改" }).click();
  await expect(basic.getByLabel("官方名称", { exact: true })).toBeDisabled();
  await expect(basic.getByLabel("Owner", { exact: true })).toBeDisabled();
  await basic.getByRole("combobox", { name: "类型", exact: true }).selectOption("ai4sci");
  await basic.getByRole("combobox", { name: "App 类型", exact: true }).selectOption("蛋白质与生物分子");
  await basic.getByRole("button", { name: "保存", exact: true }).click();
  await expect(basic.getByRole("combobox", { name: "类型", exact: true })).toBeDisabled();
  await page.reload();
  await page.getByTestId("app-row-info-check").click();
  await expect(basic.getByRole("combobox", { name: "App 类型", exact: true })).toHaveValue("蛋白质与生物分子");
  await page.getByTestId("detail-tab-profile").click();
  await page.getByRole("button", { name: "✎ 修改" }).click();
  await page.getByLabel("官方 URL", { exact: true }).fill("https://updated.example.test");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByLabel("官方 URL", { exact: true })).toBeDisabled();
  const state = await (await page.request.get(base + "/api/state")).json();
  const app = state.apps.find((item: { id: string }) => item.id === "info-check");
  expect(app.doc_target).toBe("ai4sci");
  expect(app.type).toBe("蛋白质与生物分子");
  expect(app.official_url).toBe("https://updated.example.test");
  const denied = await page.request.post(base + "/api/apps/profile", {
    data: { app_id: "info-check", fields: { official_name: "Forbidden name" } },
  });
  expect(denied.status()).toBe(403);
  await page.request.post(base + "/api/platform/auth/logout");
  await login(page, "app_other");
  // info-error belongs only to app_owner, even after RM adds app_other to info-check.
  await page.getByTestId("own-only-checkbox").uncheck();
  await page.getByTestId("app-row-info-error").click();
  await expect(page.getByTestId("basic-info-section").getByRole("button", { name: "✎ 修改" })).toHaveCount(0);
  await expect(page.getByTestId("app-info-sync")).toHaveCount(0);
  const syncDenied = await page.request.post(base + "/api/apps/app-info/sync", { data: { app_id: "info-error", force: true } });
  expect(syncDenied.status()).toBe(403);
});

test("RM bulk sync is limited to signup while individual sync remains available", async ({ page }) => {
  await login(page, "app_rm");
  const closedCycle = await page.getByRole("combobox", { name: "选择版本" }).inputValue();
  await expect(page.getByTestId("sync-all-app-info-btn")).toBeDisabled();
  const denied = await page.request.post(base + "/api/apps/app-info/sync-all", { data: { release_id: closedCycle } });
  expect(denied.status()).toBe(409);
  const created = await page.request.post(base + "/api/releases/create", { data: {
    name: "browser-sync-open", signup_deadline: "2099-01-01", qa_deadline: "2099-01-26", release_date: "2099-01-31",
  } });
  expect(created.ok(), await created.text()).toBeTruthy();
  const openCycle = (await created.json()).release_id;
  await page.getByTestId("refresh-btn").click();
  await page.getByRole("combobox", { name: "选择版本" }).selectOption(openCycle);
  await expect(page.getByTestId("sync-all-app-info-btn")).toBeEnabled();
  await page.getByTestId("sync-all-app-info-btn").click();
  await expect(page.getByTestId("confirm-dialog")).toContainText("同步全部 app_info");
  const started = page.waitForResponse(r => r.url().endsWith("/api/apps/app-info/sync-all"));
  await page.getByTestId("confirm-ok").click();
  const startedResponse = await started;
  expect(startedResponse.ok(), await startedResponse.text()).toBeTruthy();
  expect(startedResponse.request().postDataJSON()).toEqual({ release_id: openCycle });
  await expect.poll(async () => {
    const response = await page.request.get(base + "/api/apps/app-info/sync-status");
    expect(response.ok()).toBeTruthy();
    return (await response.json()).job.running;
  }).toBe(false);
  const status = await (await page.request.get(base + "/api/apps/app-info/sync-status")).json();
  expect(status.daily).toBeUndefined();
  expect(status.job.summary.checked).toBeGreaterThanOrEqual(2);
  expect(status.job.summary.failed).toBe(1);
  expect(status.apps.find((app: { app_id: string }) => app.app_id === "info-check").error).toBe("");
  expect(status.apps.find((app: { app_id: string }) => app.app_id === "info-error").error).toContain("Gerrit 测试连接失败");
  await page.getByTestId("refresh-btn").click();
  await expect(page.getByTestId("latest-app-info-section").getByLabel("版本", { exact: true })).toHaveValue("2.0");
  await page.goto(base + "/init");
  await page.getByTestId("subtab-sync").click();
  await expect(page.getByText(/已取消 app_info 每日自动同步/)).toBeVisible();
  await expect(page.getByRole("button", { name: "立即同步全部", exact: true })).toBeEnabled();
  await page.getByRole("combobox", { name: "选择版本" }).selectOption(closedCycle);
  await expect(page.getByRole("button", { name: "立即同步全部", exact: true })).toBeDisabled();
  await expect(page.getByText(/不允许全量同步 app_info/)).toBeVisible();
});
