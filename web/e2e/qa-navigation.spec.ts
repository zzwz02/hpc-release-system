import { test, expect } from "@playwright/test";

const base = process.env.QA_NAV_E2E_URL ?? "";
test.skip(!/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires tests.run_app_info_site and isolated Vite");

for (const username of ["app_owner", "app_qa"]) {
  test(`${username} opens history and dependencies through QA and direct links`, async ({ page }) => {
    expect((await page.request.post(base + "/api/login", { data: { username, password: "test-password" } })).ok()).toBeTruthy();
    await page.goto(base + "/qa");
    const tabs = page.locator("nav.tabs");
    const subnav = page.getByRole("navigation", { name: "QA", exact: true });
    await expect(subnav.getByRole("link")).toHaveText(["QA report", "本期发布app", "测试命令", "QA log", "开发者社区产物", "历史查询", "兼容性验证"]);
    await expect(page.locator(".tab-subnav")).toHaveCount(0);
    await expect(subnav.getByRole("link", { name: "QA report", exact: true })).toHaveAttribute("aria-current", "page");
    await expect(subnav.getByRole("link", { name: "QA report", exact: true })).toHaveAttribute("href", "/qa?tab=mark");
    await expect(subnav.getByRole("link", { name: "QA log", exact: true })).toHaveAttribute("href", "/qa?tab=report");
    await expect(tabs.getByRole("link", { name: "历史查询", exact: true })).toHaveCount(0);
    await expect(tabs.getByRole("link", { name: "兼容性验证", exact: true })).toHaveCount(0);
    await subnav.getByRole("link", { name: "历史查询", exact: true }).click();
    await expect(page.getByRole("heading", { name: "历史查询", exact: true })).toBeVisible();
    await expect(tabs.getByRole("link", { name: "QA", exact: true })).toHaveClass(/active/);
    await expect(page.getByTestId("published-apps-pane")).toBeVisible();
    await expect(page.getByRole("button", { name: "发布app列表", exact: true })).toHaveClass(/active/);
    await expect(page.getByRole("button", { name: "按 App", exact: true })).toHaveCount(0);
    await subnav.getByRole("link", { name: "兼容性验证", exact: true }).click();
    await expect(page.getByRole("heading", { name: "兼容性验证", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "导出当前测试清单 CSV", exact: true })).toBeEnabled();
    await page.reload();
    await expect(subnav.getByRole("link", { name: "兼容性验证", exact: true })).toHaveClass(/active/);
    await expect(tabs.getByRole("link", { name: "QA", exact: true })).toHaveClass(/active/);
    await subnav.getByRole("link", { name: "本期发布app", exact: true }).click();
    await expect(page.getByRole("heading", { name: "本期发布app", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "加载报告", exact: true }).click();
    await expect(page.locator("#qaReleaseReportPane table")).toBeVisible();
    await subnav.getByRole("link", { name: "测试命令", exact: true }).click();
    await expect(page.getByRole("heading", { name: "测试命令", exact: true })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("heading", { name: "测试命令", exact: true })).toBeVisible();
    await subnav.getByRole("link", { name: "开发者社区产物", exact: true }).click();
    await expect(page.getByRole("heading", { name: "开发者社区产物", exact: true })).toBeVisible();
    await page.goBack();
    await expect(subnav.getByRole("link", { name: "测试命令", exact: true })).toHaveAttribute("aria-current", "page");
    await subnav.getByRole("link", { name: "QA report", exact: true }).click();
    await expect(page.getByRole("heading", { name: "QA log 失败汇总", exact: true })).toBeVisible();
    await page.screenshot({ path: `/tmp/qa-navigation-${username}.png`, fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    const navBounds = await subnav.locator(".subtabs").boundingBox();
    expect(navBounds!.x + navBounds!.width).toBeLessThanOrEqual(390);
    await expect(subnav.getByRole("link", { name: "兼容性验证", exact: true })).toBeVisible();
  });
}

for (const username of ["app_guest", "app_spd"]) {
  test(`${username} cannot use history or dependencies direct links or APIs`, async ({ page }) => {
    expect((await page.request.post(base + "/api/login", { data: { username, password: "test-password" } })).ok()).toBeTruthy();
    if (username === "app_guest") {
      await page.goto(base + "/qa");
      await expect(page.getByRole("navigation", { name: "QA", exact: true }).getByRole("link")).toHaveText([
        "QA report", "本期发布app", "测试命令", "QA log", "开发者社区产物",
      ]);
    }
    for (const path of ["/lookup", "/dependencies"]) {
      await page.goto(base + path);
      await expect(page.getByRole("link", { name: "历史查询", exact: true })).toHaveCount(0);
      await expect(page.getByRole("link", { name: "兼容性验证", exact: true })).toHaveCount(0);
      await expect(page.getByTestId(path === "/lookup" ? "lookup-page" : "dependencies-page")).toHaveCount(0);
    }
    for (const path of ["/api/qa/lookup/releases", "/api/qa/lookup/release?release_id=unknown", "/api/qa/lookup/latest-running", "/api/apps/dependencies", "/api/lookup/latest-running/export"]) {
      expect((await page.request.get(base + path)).status()).toBe(403);
    }
  });
}
