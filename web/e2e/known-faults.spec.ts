import { expect, test } from "@playwright/test";

interface MockRuleConfig {
  enabled?: boolean;
  mode?: string;
  owner_role?: string;
  [key: string]: unknown;
}

interface MockKnownFaultRule {
  id: number;
  revision: number;
  state: string;
  config: MockRuleConfig;
  updated_by: string;
  updated_at?: string;
  deleted_by?: string;
  deleted_at?: string;
}

interface RecordedWrite {
  path: string;
  body: {
    config?: MockRuleConfig & { platforms?: string[]; ecc_states?: string[] };
    source_record_ids?: number[];
    expected_revision?: number;
    record_ids?: number[];
    [key: string]: unknown;
  };
}

for (const width of [1440, 390]) {
  test(`owner build JIRA signature report at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 960 });
    const errors: string[] = []; page.on("pageerror", error => errors.push(error.message));
    const keyError = "mk-build-deps: Unable to install all build-dep packages";
    const record = { id: 3113, job_name: "Hpc_Slurm_Release", build_number: 247, official_name: "Slurm",
      code_owner: "hajiang", owner_role: "Code Owner", owner_account: "hajiang", normalized_stage: "build image",
      record_source: "pipeline_diagnosis", record_state: "active", key_error_snippet: keyError };
    const writes: RecordedWrite[] = []; let rules: MockKnownFaultRule[] = [];
    await page.route("**/api/**", async route => {
      const req = route.request(), path = new URL(req.url()).pathname;
      if (!path.startsWith("/api/")) return route.continue();
      const body = (req.method() === "GET" ? null : req.postDataJSON()) as RecordedWrite["body"] | null;
      if (body) writes.push({path, body});
      let data: Record<string, unknown> = {};
      if (path === "/api/platform/auth/me") data = {user: {username: "hajiang", role: "Owner"}};
      else if (path === "/api/state") data = {apps: [], releases: [], user_display_names: {}};
      else if (path.endsWith("/filter-options")) data = {owners: [], owner_accounts: []};
      else if (path.endsWith("/summary")) data = {total_records: 1, groups: []};
      else if (path.endsWith("/failures")) data = {records: [record], total: 1, page: 1, page_size: 20, total_pages: 1};
      else if (path.endsWith("/known-fault-rules")) {
        if (body?.config) {
          expect(body.config.mode).toBe("signature"); expect(body.config.owner_role).toBe("Code Owner");
          expect(body.source_record_ids).toEqual([3113]);
          const rule: MockKnownFaultRule = {id: 5, revision: 1, state: "active", config: {...body.config, scope_owner: "hajiang"}, updated_by: "hajiang"};
          rules = [rule]; data = { ...rule };
        } else data = {items: rules};
      } else if (path.endsWith("/preview")) data = {preview_id: "c".repeat(32), rule_id: 5, revision: 1, rule_active: true,
        expires_at: "2026-12-01T17:00:00", items: [{id: 3113, app: "Slurm", job: record.job_name, build: 247,
          before: {role: "Code Owner", account: "hajiang"}, after: {role: "Code Owner", account: "hajiang", summary: "跟进 SDK 问题"},
          eligible: true, manual: false, evidence: {source: "saved_key_error", quotes: [keyError]}}]};
      else if (path.endsWith("/apply")) data = {count: 1, applied_ids: [3113]};
      await route.fulfill({json: data});
    });
    await page.goto("/jenkins-failures");
    await expect(page.getByLabel("选择记录 #3113", {exact: true})).toBeEnabled();
    await page.getByLabel("选择记录 #3113", {exact: true}).check();
    await page.getByRole("button", {name: "上报 JIRA 故障 / 我的规则", exact: true}).click();
    const modal = page.getByRole("dialog", {name: "已知故障规则", exact: true});
    await expect(modal.getByRole("combobox", {name: "规则类型", exact: true})).toHaveValue("signature");
    await expect(modal.getByRole("textbox", {name: "关键错误（全部匹配）", exact: true})).toHaveValue(keyError);
    await expect(modal.getByLabel("失败阶段", {exact: true})).toBeDisabled();
    await expect(modal.getByLabel("Job", {exact: true})).toBeDisabled();
    await modal.getByLabel("关联 JIRA", {exact: true}).fill("DEMO-3113");
    await modal.getByLabel("原因摘要", {exact: true}).fill("演示构建 JIRA 上报，仅验证流程");
    await modal.getByLabel("启用规则", {exact: true}).check();
    await page.screenshot({path: info.outputPath(`owner-build-${width}.png`), fullPage: true});
    await modal.getByRole("button", {name: "保存规则", exact: true}).click();
    await expect(modal.getByRole("button", {name: "确认应用 1 条", exact: true})).toBeEnabled();
    await modal.getByText("匹配证据 · 已保存关键错误", {exact: true}).click();
    await expect(modal.getByText(keyError, {exact: true})).toBeVisible();
    await modal.getByRole("button", {name: "确认应用 1 条", exact: true}).click();
    await page.locator(".confirm-card").getByRole("button", {name: "确认应用", exact: true}).click();
    await expect(modal.getByRole("status")).toContainText("已应用到 1 条记录");
    expect(writes.filter(w => w.path.endsWith("/apply"))).toHaveLength(1);
    expect(errors).toEqual([]);
  });
}

test.use({ baseURL: process.env.KNOWN_FAULT_UI_URL || "http://127.0.0.1:8033",
  launchOptions: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
    ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH } : undefined });

for (const width of [1440, 390]) {
  test(`known fault create, preview and selected application at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 960 });
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    const record = { id: 10, job_name: "Hpc_Demo_Release", build_number: 99, official_name: "Demo",
      code_owner: "rm", owner_role: "DevOps", owner_account: "m00930", normalized_stage: "build image",
      record_source: "pipeline_diagnosis", record_state: "active", responsibility_status: "ai_suggested",
      key_error_snippet: "libibumad-dev : Depends: libibumad3 but a different version is to be installed",
      reason_summary: "依赖安装失败", created_at: "2026-11-23T09:00:00" };
    let rules: MockKnownFaultRule[] = [];
    const writes: RecordedWrite[] = [];
    // All requests are intercepted: this scenario cannot modify development data or send messages.
    await page.route("**/api/**", async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (!path.startsWith("/api/")) return route.continue();
      const body = (request.method() === "GET" ? null : request.postDataJSON()) as RecordedWrite["body"] | null;
      if (body) writes.push({ path, body });
      let data: Record<string, unknown> = {};
      if (path === "/api/platform/auth/me") data = { user: { username: "rm", display_name: "RM Test", role: "RM" } };
      else if (path === "/api/state") data = { apps: [], releases: [], user_display_names: {} };
      else if (path.endsWith("/tasks")) data = { tasks: [] };
      else if (path.endsWith("/requests")) data = { requests: [] };
      else if (path.endsWith("/deliveries")) data = { deliveries: [] };
      else if (path.endsWith("/filter-options")) data = { owners: [], owner_accounts: [] };
      else if (path.endsWith("/summary")) data = { total_records: 1, groups: [] };
      else if (path.endsWith("/failures")) data = { records: [record], total: 1, page: 1, page_size: 20, total_pages: 1 };
      else if (path.endsWith("/failures/10")) data = { record };
      else if (path.endsWith("/known-fault-rules")) {
        if (request.method() === "POST" && body?.config) {
          const rule: MockKnownFaultRule = { id: 1, revision: 1, state: body.config.enabled ? "active" : "disabled",
            config: body.config, updated_by: "rm", updated_at: "2026-11-23T10:00:00" };
          rules = [rule]; data = { ...rule };
        } else data = { items: rules };
      } else if (path.endsWith("/preview")) data = { preview_id: "a".repeat(32), rule_id: 1, revision: 1,
        rule_active: true, expires_at: "2026-11-23T10:15:00", items: [{ id: 10, app: "Demo", job: record.job_name,
          build: 99, before: { role: "DevOps", account: "m00930", summary: "原诊断" },
          after: { role: "Code Owner", account: "rm", summary: "通信库调整，暂挂 Code Owner" },
          eligible: true, manual: false, skip_reason: "", evidence: { source: "saved_key_error", quotes: [record.key_error_snippet] } }] };
      else if (path.endsWith("/apply")) data = { count: 1, applied_ids: [10] };
      await route.fulfill({ json: data });
    });
    await page.goto("/cicd");
    await page.getByRole("button", { name: "已知故障规则", exact: true }).click();
    await page.getByRole("button", { name: "新增规则", exact: true }).click();
    await page.getByLabel("规则名称", { exact: true }).fill("通信库调整导致 libibumad 依赖冲突");
    await page.getByLabel("关键错误（全部匹配）", { exact: true }).fill("libibumad-dev*Depends:*libibumad3*but*is to be installed\nUnable to correct problems");
    await page.getByLabel("原因摘要", { exact: true }).fill("通信库调整 libibverbs 等库的安装导致，暂且挂靠 Code Owner。");
    await page.getByLabel("处理建议", { exact: true }).fill("联系通信库团队核对离线 deb 包版本；确认前不要自行替换依赖。");
    await page.getByLabel("启用规则", { exact: true }).check();
    await expect(page.getByLabel("基础镜像版本（可选）")).toHaveValue("");
    const form = page.locator(".known-fault-editor");
    expect(await form.evaluate(e => e.scrollWidth <= e.clientWidth + 1)).toBeTruthy();
    await page.screenshot({ path: info.outputPath(`editor-${width}.png`), fullPage: true });
    await page.getByRole("button", { name: "保存规则", exact: true }).click();
    await expect(page.getByRole("status")).toContainText("已保存 #1 v1");
    await page.getByRole("button", { name: "预览匹配", exact: true }).click();
    await expect(page.getByRole("button", { name: "确认应用 1 条", exact: true })).toBeEnabled();
    await page.screenshot({ path: info.outputPath(`preview-${width}.png`), fullPage: true });
    expect(writes.filter(w => w.path.endsWith("/apply"))).toHaveLength(0);

    await page.goto("/jenkins-failures");
    await page.getByRole("checkbox", { name: "选择记录 #10", exact: true }).check();
    await page.getByRole("button", { name: "故障规则 / 批量应用", exact: true }).click();
    const modal = page.getByRole("dialog", { name: "已知故障规则", exact: true });
    await expect(modal).toBeVisible();
    const close = modal.getByRole("button", { name: "关闭规则管理", exact: true });
    const initialCloseBox = await close.boundingBox();
    const iconBox = await close.locator("svg").boundingBox();
    expect(iconBox?.width).toBeGreaterThanOrEqual(18);
    expect(iconBox?.height).toBeGreaterThanOrEqual(18);
    const scroller = modal.locator(".known-fault-dialog-body");
    await scroller.evaluate(element => { element.scrollTop = element.scrollHeight; });
    expect(await scroller.evaluate(element => element.scrollTop)).toBeGreaterThan(0);
    const scrolledCloseBox = await close.boundingBox();
    expect(scrolledCloseBox?.y).toBe(initialCloseBox?.y);
    await expect(close).toBeInViewport();
    await page.screenshot({ path: info.outputPath(`close-scrolled-${width}.png`), animations: "disabled" });
    await close.click();
    await expect(modal).toHaveCount(0);
    await page.getByRole("button", { name: "故障规则 / 批量应用", exact: true }).click();
    await modal.getByRole("button", { name: "取消编辑", exact: true }).click();
    await modal.getByRole("button", { name: "历史匹配", exact: true }).click();
    await modal.getByRole("button", { name: "预览匹配", exact: true }).click();
    await modal.getByRole("button", { name: "确认应用 1 条", exact: true }).click();
    const confirm = page.locator(".confirm-card");
    await expect(confirm).toBeVisible();
    await page.screenshot({ path: info.outputPath(`confirmation-${width}.png`), fullPage: true, animations: "disabled" });
    await confirm.getByRole("button", { name: "确认应用", exact: true }).click();
    await expect(modal.getByRole("status")).toContainText("已应用到 1 条记录");
    expect(writes.filter(w => w.path.endsWith("/apply"))).toHaveLength(1);
    expect(writes.filter(w => w.path.endsWith("/preview")).at(-1)?.body.record_ids).toEqual([10]);
    await page.keyboard.press("Escape");
    await expect(modal).toHaveCount(0);
    expect(errors).toEqual([]);
  });
}

for (const width of [1440, 390]) {
  test(`owner JIRA incident multi-select and partial preview at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 960 });
    const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
    const record = { id: 3445, job_name: 'Hpc_HTR-Solver_Test', build_number: 1107, official_name: 'HTR-solver',
      code_owner: 'dyu', owner_role: 'Code Owner', owner_account: 'dyu', normalized_stage: 'test case results',
      record_source: 'test_case_result', record_state: 'active', responsibility_status: 'ai_suggested', chip: 'c500' };
    const defaults = { chips: ['c500'], platforms: ['ub22_x86'], ecc_states: ['ON'], case_names: ['MultispeciesTBL'], test_statuses: ['Failed'] };
    let rules: MockKnownFaultRule[] = []; const writes: RecordedWrite[] = [];
    await page.route('**/api/**', async route => {
      const req=route.request(), path=new URL(req.url()).pathname;
      if (!path.startsWith('/api/')) return route.continue();
      const body=(req.method()==='GET' ? null : req.postDataJSON()) as RecordedWrite["body"] | null;
      if(body) writes.push({path,body});
      let data: Record<string, unknown> = {};
      if(path==='/api/platform/auth/me') data={user:{username:'dyu',role:'Owner'}};
      else if(path==='/api/state') data={apps:[],releases:[],user_display_names:{}};
      else if(path.endsWith('/filter-options')) data={owners:[],owner_accounts:[]};
      else if(path.endsWith('/summary')) data={total_records:1,groups:[]};
      else if(path.endsWith('/failures')) data={records:[record],total:1,page:1,page_size:20,total_pages:1};
      else if(path.endsWith('/scope-options')) data={defaults,options:{...defaults,chips:['c500','c600'],platforms:['ub22_x86','ub24_x86'],ecc_states:['ON','OFF'],case_names:['MultispeciesTBL','Coleman'],test_statuses:['Failed','Timeout','Exception']}};
      else if(path.endsWith('/known-fault-rules')) {
        if(body?.config) {
          const rule: MockKnownFaultRule = {id:4,revision:1,state:'active',updated_by:'dyu',updated_at:'2026-12-01T13:00:00',config:{...body.config,scope_owner:'dyu'}};
          rules=[rule]; data={...rule};
        } else data={items:rules.filter(r => new URL(req.url()).searchParams.get('include_deleted') === 'true' || r.state !== 'deleted')};
      } else if(path.endsWith('/known-fault-rules/4') && req.method()==='DELETE') {
        expect(body?.expected_revision).toBe(1);
        rules=[{...rules[0],revision:2,state:'deleted',config:{...rules[0].config,enabled:false},deleted_by:'dyu',deleted_at:'2026-12-01T14:00:00'}];
        data={...rules[0]};
      } else if(path.endsWith('/known-fault-rules/4/history')) {
        data={rule:rules[0],hit_count:1,hits:[{failure_id:3445,revision:1,actor:'dyu',created_at:'2026-12-01T13:00:00'}],
          versions:[{revision:2,config:rules[0].config,actor:'dyu',created_at:rules[0].deleted_at,action:'deleted'}]};
      } else if(path.endsWith('/preview')) data={preview_id:'b'.repeat(32),rule_id:4,revision:1,rule_active:true,expires_at:'2026-12-01T13:15:00',items:[{
        id:3445,app:'HTR-solver',job:record.job_name,build:1107,before:{role:'Code Owner',account:'dyu',summary:'原统计'},after:{role:'Code Owner',account:'dyu',summary:'原统计'},
        effect:'仅关联命中 Case，不改变整条记录责任与原因摘要',eligible:true,manual:false,evidence:{source:'structured_test_result',coverage:'partial',matched_count:1,total_abnormal:2,
          quotes:['c500 / ub22_x86 / ECC ON / MultispeciesTBL: Failed'],unmatched_quotes:['c500 / ub22_x86 / ECC OFF / Coleman: Failed']}}]};
      else if(path.endsWith('/apply')) data={count:1,applied_ids:[3445]};
      await route.fulfill({json:data});
    });
    await page.goto('/jenkins-failures');
    await page.getByLabel('选择记录 #3445',{exact:true}).check();
    await page.getByRole('button',{name:'上报 JIRA 故障 / 我的规则',exact:true}).click();
    const modal=page.getByRole('dialog',{name:'已知故障规则',exact:true});
    await expect(modal.getByLabel('ON',{exact:true})).toBeChecked();
    await expect(modal.getByLabel('Job',{exact:true})).toBeDisabled();
    await modal.getByLabel('ub24_x86',{exact:true}).check();
    await modal.getByRole('group',{name:'ECC',exact:true}).getByLabel('全部（不限定）',{exact:true}).check();
    await modal.getByLabel('关联 JIRA',{exact:true}).fill('MC3-18227');
    await modal.getByLabel('根因关联团队（可选）',{exact:true}).fill('SW Driver');
    await modal.getByLabel('原因摘要',{exact:true}).fill('通信库调整引起测试失败，跟进 MC3-18227。');
    await modal.getByLabel('启用规则',{exact:true}).check();
    expect(await modal.locator('.known-fault-editor').evaluate(e=>e.scrollWidth<=e.clientWidth+1)).toBeTruthy();
    await page.screenshot({path:info.outputPath(`jira-owner-${width}.png`),fullPage:true});
    await modal.getByRole('button',{name:'保存规则',exact:true}).click();
    await expect(modal.getByText('部分命中 1/2 个异常',{exact:true})).toBeVisible();
    await expect(modal.getByRole('link',{name:/JIRA · MC3-18227/})).toHaveAttribute('href','https://jira.metax-tech.com/browse/MC3-18227');
    await modal.getByText('匹配证据 · 测试结果',{exact:true}).click();
    await expect(modal.getByText('未覆盖的异常',{exact:true})).toBeVisible();
    await page.screenshot({path:info.outputPath(`jira-preview-${width}.png`),fullPage:true});
    const saved=writes.find(w=>w.path.endsWith('/known-fault-rules'))?.body;
    expect(saved?.config?.platforms).toEqual(['ub22_x86','ub24_x86']);expect(saved?.config?.ecc_states).toEqual([]);
    expect(saved?.source_record_ids).toEqual([3445]);
    await modal.getByRole('button',{name:'确认应用 1 条',exact:true}).click();
    await page.locator('.confirm-card').getByRole('button',{name:'确认应用',exact:true}).click();
    await expect(modal.getByRole('status')).toContainText('已应用到 1 条记录');
    await modal.getByRole('button',{name:'删除 MC3-18227 · HTR-solver',exact:true}).click();
    await expect(page.locator('.confirm-card')).toContainText('已处理记录的责任和历史依据保留');
    await page.locator('.confirm-card').getByRole('button',{name:'删除规则',exact:true}).click();
    await expect(modal.getByRole('status')).toContainText('已删除');
    await expect(modal.getByRole('button',{name:'历史匹配',exact:true})).toHaveCount(0);
    await modal.getByRole('combobox',{name:'状态',exact:true}).selectOption('deleted');
    await expect(modal.getByRole('button',{name:'历史 MC3-18227 · HTR-solver',exact:true})).toBeVisible();
    await expect(modal.getByRole('button',{name:/^删除 /})).toHaveCount(0);
    await expect(modal.getByRole('button',{name:/^编辑 /})).toHaveCount(0);
    await modal.getByRole('button',{name:'历史 MC3-18227 · HTR-solver',exact:true}).click();
    await expect(modal.getByText(/已由 dyu 于/)).toBeVisible();
    await expect(modal.getByText(/^v2 · 删除规则 · dyu ·/)).toBeVisible();
    await page.screenshot({path:info.outputPath(`jira-deleted-${width}.png`),fullPage:true});
    expect(errors).toEqual([]);
  });
}
