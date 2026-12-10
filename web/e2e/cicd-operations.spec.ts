import { expect, test } from "@playwright/test";

const baseURL = process.env.CICD_OPS_E2E_URL || "http://127.0.0.1:5176";
for (const width of [1440,390]) {
  test(`operations and notification receipts at ${width}px`, async ({page},info) => {
    await page.setViewportSize({width,height:1000});
    const errors:string[] = [], writes:string[] = [];
    page.on("pageerror",e=>errors.push(e.message));
    const item = {key:"daily_email:1",kind:"daily_email",kind_label:"每日邮件",subject:"每日邮件",status:"failed",
      account:"hajiang",recipients:["test@example.invalid"],date_from:"2026-12-04",date_to:"2026-12-06",record_count:3,
      created_at:"2026-12-07T09:45:00",updated_at:"2026-12-07T09:45:01",version:"a".repeat(64),
      delivery_error:"无法查询收件邮箱，请检查目录服务连接",can_retry:true,retry_reason:"",attempt_count:1,related_failure_ids:[3155],retries:[]};
    await page.route("**/api/**",async route => {
      const req=route.request(), path=new URL(req.url()).pathname;
      if (!path.startsWith("/api/")) return route.abort();
      if (req.method()!=="GET") writes.push(path);
      let data:unknown = {};
      if (path==="/api/platform/auth/me") data={user:{username:"rm",role:"RM"}};
      if (path==="/api/state") data={releases:[],apps:[],user_display_names:{}};
      if (path.endsWith("/operations/status")) data={checked_at:"2026-12-09T10:00:00",components:[
        {key:"workbench",label:"工作台 Python 服务",state:"online",detail:"当前工作台服务响应正常",version:"demo-1234"},
        {key:"backend",label:"CICD backend",state:"online",detail:"API 与数据库查询正常",version:"demo-5678"},
        {key:"analysis",label:"首次诊断处理",state:"online",detail:"待处理队列与后台线程状态",counts:{pending:3,processing:1}},
        {key:"repro",label:"复议 Worker",state:"offline",detail:"按复议 Worker 心跳判断",last_seen:"2026-12-08T19:00:00",counts:{queued:2}},
        {key:"daily_email",label:"每日邮件调度",state:"unknown",detail:"未发现升级后的执行记录；需核对外部定时任务",notification_kind:"daily_email"},
        {key:"weekly",label:"周报任务",state:"observed",detail:"已观测脚本执行，不代表 cron 进程当前在线",notification_kind:"weekly"},
      ],notification_issues:{daily_email:1},notes:["未主动探测 SMTP、LDAP、模型或构建节点，不触发发送和构建。"]};
      if (path.endsWith("/notifications")) data={items:[item],total:1,page:1,page_size:20,note:"已提交发送表示服务已受理，不表示用户已读。周报记录从本次升级后开始采集。"};
      if (path.endsWith("/notifications/daily_email/1")) data=item;
      if (path.endsWith("/retry")) data={message:"补发已排队"};
      await route.fulfill({json:data});
    });
    await page.goto(`${baseURL}/platform-config?section=operations`);
    await expect(page.getByRole("heading",{name:"运行状态",exact:true})).toBeVisible();
    await expect(page.getByRole("article",{name:"每日邮件调度"})).toContainText("待核实");
    await page.screenshot({path:info.outputPath(`operations-${width}.png`),fullPage:true});
    await page.getByRole("link",{name:/每日邮件 · 1 条需关注/}).click();
    await expect(page.getByLabel("发送状态")).toHaveValue("attention");
    await page.getByRole("button",{name:"查看 / 补发"}).click();
    await expect(page.getByRole("button",{name:"确认补发"})).toBeDisabled();
    await expect(page.getByRole("button",{name:"关闭通知详情"})).toBeVisible();
    expect(await page.locator(".platform-config").evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy();
    await page.screenshot({path:info.outputPath(`notifications-${width}.png`),fullPage:true});
    expect(writes).toEqual([]);
    await page.getByLabel("补发原因").fill("已修复邮箱配置");
    await page.getByRole("button",{name:"确认补发"}).click();
    await expect(page.getByText("补发已排队，请稍后刷新回执")).toBeVisible();
    expect(writes).toEqual(["/api/cicd-agent/operations/notifications/daily_email/1/retry"]);
    expect(errors).toEqual([]);
  });
}
