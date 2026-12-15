import { expect, test } from "@playwright/test";
for (const width of [1440,390]) {
  test(`profile management at ${width}px`,async({page},info)=>{
    await page.setViewportSize({width,height:1000}); const writes:string[]=[]; const errors:string[]=[];
    page.on("pageerror",e=>errors.push(e.message));
    const p={id:"glm",name:"OpenCode GLM",engine:"opencode",revision:1,enabled:true,model:"litellm/GLM-5.3",variant:"",timeout_seconds:600,base_url:"https://agent.example",has_api_key:true};
    await page.route("**/api/**",async route=>{
      const req=route.request(),path=new URL(req.url()).pathname;
      if(!path.startsWith("/api/")) return route.continue();
      if(req.method()!=="GET")writes.push(path);
      let data:unknown={};
      if(path==="/api/platform/auth/me") data={user:{username:"rm",role:"RM"}};
      if(path==="/api/state")data={releases:[],apps:[],user_display_names:{}};
      if(path==="/api/cicd-agent/repro-agents")data={default_agent_id:"glm",selection_revision:p.revision,active:{agent_name:p.name,revision:p.revision,model:p.model},agents:[p]};
      if(path==="/api/cicd-agent/repro-agents/glm" && req.method()==="PUT") {
        const body=req.postDataJSON();expect(body.expected_selection_revision).toBe(1);
        p.model=body.model;p.variant=body.variant;p.revision+=1;data={...p,applied:true};
      }
      if(path==="/api/cicd-agent/repro-agents/discover-models") data={version:"test",models:[
        {id:"litellm/GLM-5.3",name:"GLM-5.3",provider_id:"litellm",variants:["cicd-low"]},
        {id:"litellm/deepseek-v4-flash",name:"DeepSeek",provider_id:"litellm",variants:[]}
      ]};
      await route.fulfill({json:data});
    });
    await page.goto("/platform-config"); await expect(page.getByRole("heading",{name:"诊断 Agent",exact:true})).toBeVisible();
    await expect(page.getByText(/小管家/)).toHaveCount(0);
    await page.getByRole("button",{name:"编辑",exact:true}).click();
    await expect(page.getByLabel("API Key",{exact:true})).toHaveValue("");
    await expect(page.getByRole("button",{name:"正在使用",exact:true})).toBeDisabled();
    await expect(page.getByRole("button",{name:"保存",exact:true})).toBeDisabled();
    await page.getByRole("button",{name:"读取模型",exact:true}).click();
    await expect(page.getByLabel("模型",{exact:true})).toHaveValue("litellm/GLM-5.3");
    await page.getByLabel("模型 Variant（可选）",{exact:true}).selectOption("cicd-low");
    await page.getByLabel("模型",{exact:true}).selectOption("litellm/deepseek-v4-flash");
    await expect(page.getByLabel("模型 Variant（可选）",{exact:true})).toHaveValue("");
    await expect(page.getByLabel("模型 Variant（可选）",{exact:true})).toBeDisabled();
    await expect(page.getByRole("button",{name:"保存",exact:true})).toBeEnabled();
    expect(await page.locator(".platform-config").evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy();
    await page.screenshot({path:info.outputPath(`agents-${width}.png`),fullPage:true});
    await page.getByRole("button",{name:"保存",exact:true}).click();
    await expect(page.getByText(/配置已保存并生效/)).toBeVisible();
    await expect(page.getByText(/当前生效：/)).toContainText("deepseek-v4-flash");
    await expect(page.getByRole("button",{name:"正在使用",exact:true})).toBeDisabled();
    expect(writes).toEqual(["/api/cicd-agent/repro-agents/discover-models","/api/cicd-agent/repro-agents/glm"]);expect(errors).toEqual([]);
  });
}
test("non RM cannot mount profile management",async({page})=>{
  const seen:string[]=[];
  await page.route("**/api/**",async route=>{const path=new URL(route.request().url()).pathname;
    if(!path.startsWith("/api/")) return route.continue();
    seen.push(path);
    await route.fulfill({json:path==="/api/platform/auth/me"?{user:{username:"owner",role:"Owner"}}:{}});});
  await page.goto("/platform-config");await expect(page.getByText("无权限访问此页面。")).toBeVisible();
  expect(seen.some(p=>p.includes("repro-agents"))).toBeFalsy();
});
