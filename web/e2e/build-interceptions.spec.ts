import { expect, test } from "@playwright/test";

for (const width of [1440,390]) {
  test(`notification and interception tabs at ${width}px`, async ({page},info) => {
    await page.setViewportSize({width,height:1000});
    const errors:string[]=[];page.on("pageerror",e=>errors.push(e.message));
    let revision=0, successDays=365;
    await page.route("**/api/**",async route=>{
      const req=route.request(), url=new URL(req.url()), path=url.pathname;
      let data:unknown={};
      if(path==="/api/platform/auth/me")data={user:{username:"rm",role:"RM"}};
      if(path==="/api/state")data={releases:[],apps:[],user_display_names:{}};
      if(path.endsWith("/build-retention")){
        if(req.method()==="POST"){const body=req.postDataJSON();expect(body.expected_revision).toBe(revision);revision++;successDays=body.success_days;}
        data={revision,success_days:successDays,interception_days:90,baseline_count:10,interception_count:21};
      }
      if(path.endsWith("/build-interceptions"))data={total:21,page:Number(url.searchParams.get("page")||1),page_size:20,items:[{
        id:1,official_name:"HPCG",created_at:"2026-12-16T10:00:00",reason:"already_succeeded",message:"相同参数及源码已有成功构建",
        inputs:{maca_version:"20261216-927",arch:"x86",product:"maca",build_type:"master",git_branch:"maca",git_url:"ssh://git.invalid/PDE/HPC/hpc_hpcg",source_kind:"git",source_revision:"a".repeat(40)},
        build:{job_name:"Hpc_Hpcg_Release",build_number:2,build_url:"https://jenkins.invalid/job/Hpc_Hpcg_Release/2/"},
        reference:{job_name:"Hpc_Hpcg_Release",build_number:1,build_url:"https://jenkins.invalid/job/Hpc_Hpcg_Release/1/"}
      }]};
      if(path.endsWith("/notifications"))data={total:0,page:1,page_size:20,items:[],note:""};
      await route.fulfill({json:data});
    });
    await page.goto("/platform-config?section=notification-records&tab=interceptions");
    await expect(page.getByRole("tab",{name:"构建拦截记录"})).toHaveAttribute("aria-selected","true");
    await expect(page.getByText("查询范围内：共拦截 21 次")).toBeVisible();
    await page.getByText("查看匹配信息").click();
    await expect(page.getByText(/Git commit：/)).toBeVisible();
    await page.getByText("数据保留设置").click();
    await expect(page.getByLabel("成功基线保留天数")).toHaveValue("365");
    await page.getByLabel("成功基线保留天数").fill("180");
    await page.getByRole("button",{name:"保存保留期限"}).click();
    await expect(page.getByText("保留期限已保存，后台将自动分批清理到期记录。")).toBeVisible();
    expect(await page.locator(".platform-config").evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy();
    await page.screenshot({path:info.outputPath(`interceptions-${width}.png`),fullPage:true});
    await page.getByRole("tab",{name:"通知记录",exact:true}).click();
    await expect(page.getByLabel("通知类型")).toBeVisible();
    await page.getByRole("tab",{name:"构建拦截记录"}).click();
    await expect(page.getByText("查询范围内：共拦截 21 次")).toBeVisible();
    expect(errors).toEqual([]);
  });
}
