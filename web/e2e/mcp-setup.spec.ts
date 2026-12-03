import { test, expect } from "@playwright/test";

const base = process.env.MCP_SETUP_E2E_URL ?? "";
const mcpBase = base.replace(/^https:/, "http:");
// Vite forwards /api only; set the isolated FastAPI URL for direct MCP RPC.
const rpcBase = process.env.MCP_SETUP_API_URL ?? base;
test.skip(!/^https?:\/\/127\.0\.0\.1:\d+$/.test(base), "Requires tests.run_mcp_setup_site and isolated Vite");
test.skip(!/^https?:\/\/127\.0\.0\.1:\d+$/.test(rpcBase), "MCP RPC must target the isolated local site");
test.use({ ignoreHTTPSErrors: true });

test("MCP pane switches show only the selected content", async ({ page }) => {
  expect((await page.request.post(base + "/api/login", {
    data: { username: "mcp_rm_test", password: "test-password" },
  })).ok()).toBeTruthy();
  await page.goto(base + "/mcp-console");
  const stats = page.getByRole("combobox", { name: "时间范围" });
  const setup = page.getByRole("heading", { name: /一键配置/ });
  const permissions = page.getByRole("table", { name: "MCP 工具权限矩阵" });
  for (const tab of ["接入配置", "权限配置"]) {
    await page.getByRole("button", { name: "使用统计", exact: true }).click();
    await expect(stats).toBeVisible();
    await expect(setup).toBeHidden();
    await expect(permissions).toBeHidden();
    await page.getByRole("button", { name: tab, exact: true }).click();
    await expect(tab === "接入配置" ? setup : permissions).toBeVisible();
    await expect(stats).toBeHidden();
    await expect(tab === "接入配置" ? permissions : setup).toBeHidden();
  }
});

test("MCP usage includes zhawu only when checked, with matching statistics and logs", async ({ page }) => {
  expect((await page.request.post(base + "/api/login", {
    data: { username: "mcp_rm_test", password: "test-password" },
  })).ok()).toBeTruthy();
  await page.goto(base + "/mcp-console");
  await page.getByRole("button", { name: "使用统计", exact: true }).click();
  const include = page.getByRole("checkbox", { name: "包含 zhawu" });
  const user = page.getByRole("combobox", { name: "用户", exact: true });
  const token = page.getByRole("combobox", { name: "Token", exact: true });
  const calls = page.locator(".stat").filter({ has: page.getByText("总调用", { exact: true }) }).locator(".num");
  const log = page.locator(".mcp-logs");
  const pager = log.locator(".mcp-pager");
  await expect(include).not.toBeChecked();
  await expect(calls).toHaveText("51");
  await expect(log.getByText("共 51 条", { exact: true })).toBeVisible();
  await expect(user.locator('option[value="zhawu"]')).toHaveCount(0);

  await log.getByRole("button", { name: "下一页" }).click();
  await expect(pager).toContainText("2 / 2");
  const updatedUsage = Promise.all(["stats", "logs"].map(endpoint => page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === `/api/mcp/${endpoint}` && url.searchParams.get("include_zhawu") === "true";
  })));
  await include.check();
  const [stats, logs] = await updatedUsage;
  expect((await stats.json()).totals).toMatchObject({ calls: 53, errors: 2, users: 2 });
  expect(new URL(logs.url()).searchParams.get("offset")).toBe("0");
  expect((await logs.json()).total).toBe(53);
  await expect(pager).toContainText("1 / 2");
  await expect(calls).toHaveText("53");
  await expect(log.getByRole("cell", { name: "Zhawu usage test", exact: true }).first()).toBeVisible();
  await expect(user.locator('option[value="zhawu"]')).toHaveCount(1);

  const zhawuToken = token.locator("option").filter({ hasText: "zhawu-browser-usage" });
  await token.selectOption(await zhawuToken.getAttribute("value") ?? "");
  await expect(calls).toHaveText("2");
  await include.uncheck();
  await expect(token).toHaveValue("");
  await expect(calls).toHaveText("51");
  await expect(log.getByText("共 51 条", { exact: true })).toBeVisible();
  await expect(log.getByRole("cell", { name: "Zhawu usage test", exact: true })).toHaveCount(0);

  await include.check();
  await user.selectOption("zhawu");
  await expect(calls).toHaveText("2");
  await include.uncheck();
  await expect(user).toHaveValue("");
  await expect(calls).toHaveText("51");
});

test("MCP usage daily calls sort descending and summary panels have uniform compact height", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  expect((await page.request.post(base + "/api/login", {
    data: { username: "mcp_rm_test", password: "test-password" },
  })).ok()).toBeTruthy();
  await page.goto(base + "/mcp-console");
  const statsResponsePromise = page.waitForResponse(response =>
    new URL(response.url()).pathname === "/api/mcp/stats",
  );
  await page.getByRole("button", { name: "使用统计", exact: true }).click();
  const statsPayload = await (await statsResponsePromise).json() as { by_day: { day: string }[] };
  const expectedDays = statsPayload.by_day.map(row => row.day.slice(5));
  expect(expectedDays.length).toBe(3);
  expect([...expectedDays].sort().reverse()).toEqual(expectedDays);

  const dayLabels = page.locator(".mcp-day-label");
  await expect(dayLabels).toHaveCount(3);
  expect(await dayLabels.allInnerTexts()).toEqual(expectedDays);

  const panels = page.locator(".mcp-grid > .panel");
  await expect(panels).toHaveCount(3);
  const heights = await panels.evaluateAll(elements =>
    elements.map(el => el.getBoundingClientRect().height),
  );
  expect(Math.abs(heights[0] - heights[1])).toBeLessThanOrEqual(1);
  expect(Math.abs(heights[1] - heights[2])).toBeLessThanOrEqual(1);

  const headMetrics = await panels.locator(":scope > .panel-head").evaluateAll(heads =>
    heads.map(head => {
      const h3 = head.querySelector("h3");
      const h3Style = h3 ? getComputedStyle(h3) : null;
      return {
        height: head.getBoundingClientRect().height,
        marginTop: h3Style?.marginTop ?? "",
        marginBottom: h3Style?.marginBottom ?? "",
      };
    }),
  );
  for (const metric of headMetrics) {
    expect(metric.height).toBeLessThanOrEqual(44);
    expect(metric.marginTop).toBe("0px");
    expect(metric.marginBottom).toBe("0px");
  }
});

test("Guest MCP exposes only four tools and describes Jira browse permissions", async ({ page }) => {
  expect((await page.request.post(base + "/api/login", {
    data: { username: "mcp_guest_test", password: "test-password" },
  })).ok()).toBeTruthy();
  await page.goto(base + "/mcp-console");
  const tools = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "可用工具", exact: true }) });
  await expect(tools).toContainText("JIRA 查询和附件下载按个人 token 所属域账号的浏览权限执行");
  const names = ["jira_search", "jira_pull_issue", "jira_read_attachment", "skill_load"];
  for (const name of names) await expect(tools.locator("tbody").getByText(name, { exact: true })).toBeVisible();
  await expect(tools.locator("tbody tr")).toHaveCount(4);
  await expect(tools.locator("tbody").getByText("jira_add_comment", { exact: true })).toHaveCount(0);
  await expect(tools.locator("tbody").getByText("jenkins_search_failures", { exact: true })).toHaveCount(0);
  await expect(tools).not.toContainText("把这个结论评论到");
  const info = await (await page.request.get(base + "/api/mcp/info")).json();
  expect(info.tools.map((tool: { name: string }) => tool.name).sort()).toEqual([...names].sort());
  const created = await (await page.request.post(base + "/api/mcp/tokens", { data: { name: "browser-guest" } })).json();
  const response = await page.request.post(rpcBase + "/mcp", {
    headers: { Authorization: `Bearer ${created.token.token}` },
    data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "jira_add_comment", arguments: { issue_key: "MC3-1", body: "forbidden" } } },
  });
  expect(response.status()).toBe(200);
  expect((await response.json()).error.code).toBe(-32602);
  await page.getByRole("button", { name: "使用统计", exact: true }).click();
  await expect(page.getByText("仅显示你本人的使用记录", { exact: true })).toBeVisible();
});

test("RM grants and revokes JIRA writes for one Guest from MCP permissions", async ({ page, browser }) => {
  const username = "mcp_guest_test";
  const path = base + "/api/mcp/permissions";
  expect((await page.request.post(base + "/api/login", {
    data: { username: "mcp_rm_test", password: "test-password" },
  })).ok()).toBeTruthy();
  await page.goto(base + "/mcp-console");
  await page.getByRole("button", { name: "权限配置", exact: true }).click();
  const search = page.getByRole("searchbox", { name: "搜索 Guest 账号" });
  await search.fill("不存在的账号");
  await expect(page.getByText("没有匹配的 Guest 账号")).toBeVisible();
  await search.fill("MCP Guest test");
  const grantAll = page.getByRole("checkbox", { name: `允许 ${username} 写入所有 JIRA` });
  await expect(page.getByRole("checkbox", { name: `允许 ${username} 写入 JIRA`, exact: true })).toHaveCount(0);
  await expect(page.getByText("JIRA 查询按个人 token 所属域账号的浏览权限执行", { exact: false })).toBeVisible();
  await expect(grantAll).not.toBeChecked();
  const save = page.getByRole("button", { name: "保存权限" });
  await grantAll.check();
  await page.getByRole("button", { name: "放弃修改并重读" }).click();
  await expect(grantAll).not.toBeChecked();
  await expect(save).toBeDisabled();

  async function saveGrant(enabled: boolean) {
    await grantAll.setChecked(enabled);
    const responsePromise = page.waitForResponse(response => response.url() === path && response.request().method() === "POST");
    await save.click();
    const response = await responsePromise;
    expect(response.ok()).toBeTruthy();
    expect(response.request().postDataJSON()).toMatchObject({ guest_jira_write_all: { [username]: enabled } });
    expect(response.request().postDataJSON()).not.toHaveProperty("guest_jira_write");
    await expect(save).toBeDisabled();
    expect(await (await page.request.get(path)).json()).toMatchObject({
      guests: expect.arrayContaining([expect.objectContaining({ username, jira_write_all: enabled })]),
    });
  }

  await saveGrant(true);
  const guestPage = await browser.newPage();
  try {
    expect((await guestPage.request.post(base + "/api/login", {
      data: { username, password: "test-password" },
    })).ok()).toBeTruthy();
    await guestPage.goto(base + "/mcp-console");
    await expect(guestPage.getByRole("button", { name: "权限配置" })).toHaveCount(0);
    const tools = guestPage.locator("tbody");
    await expect(tools.getByText("jira_add_comment", { exact: true })).toBeVisible();
    await expect(tools.getByText("jira_upload_attachment", { exact: true })).toBeVisible();
    await expect(guestPage.getByText("可在本人有浏览权限的 JIRA 工单上评论和上传附件。", { exact: true })).toBeVisible();
    await saveGrant(false);
    await guestPage.reload();
    await expect(tools.getByText("jira_pull_issue", { exact: true })).toBeVisible();
    await expect(tools.getByText("jira_add_comment", { exact: true })).toHaveCount(0);
    await expect(tools.getByText("jira_upload_attachment", { exact: true })).toHaveCount(0);
  } finally {
    await guestPage.close();
  }
});

test("MCP setup offers Bash and PowerShell installers plus direct manual configuration", async ({ page, context }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  expect((await page.request.post(base + "/api/login", {
    data: { username: "mcp_setup_test", password: "test-password" },
  })).ok()).toBeTruthy();
  await page.goto(base + "/mcp-console");
  const panel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "手动配置（CLI 与 VS Code 扩展通用）" }) });
  for (const [platform, command] of [
    ["Linux / macOS / WSL（Bash）", `bash <(curl -fsSL '${mcpBase}/api/mcp/setup.sh')`],
    ["Windows（PowerShell）", `irm '${mcpBase}/api/mcp/setup.ps1' | iex`],
  ]) {
    const installer = page.getByRole("group", { name: platform, exact: true });
    await expect(installer.locator("pre")).toHaveText(command);
    await installer.getByRole("button", { name: "复制", exact: true }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(command);
  }
  const powershellScript = await page.request.get(base + "/api/mcp/setup.ps1");
  expect(powershellScript.ok()).toBeTruthy();
  expect(await powershellScript.text()).toContain("#Requires -Version 5.1");
  const section = (name: string) => panel.locator("details").filter({ has: page.locator(":scope > summary").filter({ hasText: new RegExp(`^${name}$`) }) });
  const config = (name: string) => section(name).locator(":scope > .mcp-code");
  for (const name of ["Claude Code", "Codex", "Antigravity", "其他 harness"]) {
    await expect(section(name)).toHaveJSProperty("open", false);
  }
  for (const name of ["Claude Code", "Codex", "Antigravity"]) {
    const details = section(name);
    await details.locator(":scope > summary").click();
    const snippet = config(name).locator("pre");
    await expect(snippet).toBeVisible();
    const text = await snippet.innerText();
    expect(text).toContain(`${mcpBase}/mcp`);
    expect(text).toContain("Bearer <你的 token>");
    expect(text).not.toContain("different.example");
    await config(name).getByRole("button", { name: "复制", exact: true }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(text);
  }
  expect(JSON.parse(await config("Claude Code").locator("pre").innerText())).toEqual({
    mcpServers: {
      "release-system": {
        type: "http",
        url: `${mcpBase}/mcp`,
        headers: { Authorization: "Bearer <你的 token>" },
      },
    },
  });
  expect(JSON.parse(await config("Antigravity").locator("pre").innerText())).toEqual({
    mcpServers: {
      "release-system": {
        serverUrl: `${mcpBase}/mcp`,
        headers: { Authorization: "Bearer <你的 token>" },
      },
    },
  });
  await expect(config("Codex").locator("pre")).toContainText("[mcp_servers.release-system]");
  await expect(panel.locator("pre").filter({ hasText: /setup\.sh|setup\.ps1|MCP_CLIENTS=/ })).toHaveCount(0);
  await expect(panel.getByText("查看配置文件内容", { exact: true })).toHaveCount(0);
  await section("其他 harness").locator(":scope > summary").click();
  await expect(section("其他 harness")).toContainText("各客户端配置格式不同");
  await expect(section("其他 harness")).toContainText("每次发评论时，请在表单中填写本人域账号用户名，勾选「确认执行」并提交");
  const response = page.waitForResponse(r => r.url().endsWith("/api/mcp/tokens") && r.request().method() === "POST");
  await page.getByRole("button", { name: "生成 token", exact: true }).click();
  const token = (await (await response).json()).token.token;
  for (const name of ["Claude Code", "Codex", "Antigravity"]) {
    await expect(config(name).locator("pre")).toContainText(`Bearer ${token}`);
  }
  const permissions = section("Codex").locator(".mcp-codex-permissions");
  await permissions.locator("summary").click();
  await expect(permissions.locator("pre")).toContainText('sandbox_mode = "danger-full-access"');
  await expect(permissions.locator("pre")).toContainText('mcp_elicitations = true');
  await expect(permissions).toContainText("文件顶层");
  await permissions.getByRole("button", { name: "复制", exact: true }).click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(await permissions.locator("pre").innerText());
  await expect(section("其他 harness").locator("pre")).toContainText(`URL: ${mcpBase}/mcp`);
  await expect(page.getByLabel("MCP 连接协议")).toHaveCount(0);
  await expect(page).toHaveURL(base + "/mcp-console");
  expect(errors).toEqual([]);
});
