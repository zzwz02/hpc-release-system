import {expect,test} from '@playwright/test';
for (const width of [1440,390]) {
  test(`node management at ${width}px`,async({page},info)=>{
    await page.setViewportSize({width,height:1000});const errors:string[]=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('console',message=>{if(message.type()==='error')errors.push(message.text());});
    let pool={source:'platform',revision:2,nodes:[
      {name:'owner-x86-133',arch:'amd64',docker_host:'ssh://fu_pde-hpc_bot@10.2.118.133',priority:50,enabled:true,extra_hosts:{},buildkit_config:'/worker/buildkit.toml'},
      {name:'owner-x86-84',arch:'amd64',docker_host:'ssh://fu_pde-hpc_bot@10.0.100.84',priority:200,enabled:true,extra_hosts:{},buildkit_config:'/worker/buildkit.toml'}]};
    await page.route('**/api/**',async route=>{
      const request=route.request(),path=new URL(request.url()).pathname;let data:unknown={};
      if(path==='/api/platform/auth/me')data={user:{username:'rm',role:'RM'}};
      if(path==='/api/state')data={releases:[],apps:[],user_display_names:{}};
      if(path==='/api/cicd-agent/repro-nodes'){
        if(request.method()==='PUT')pool={...pool,...request.postDataJSON(),revision:pool.revision+1};data=pool;
      }
      if(path==='/api/cicd-agent/repro-nodes/check')data={ok:true,message:'Docker 连接和架构检查通过',docker_version:'29',checked_at:'2026-11-27T00:00:00'};
      await route.fulfill({json:data});
    });
    await page.goto('/platform-config?section=nodes');
    const row=page.getByRole('region',{name:'owner-x86-84',exact:true});await expect(row).toBeVisible();
    await expect(page.locator('.repro-node-row').first()).toHaveAttribute('aria-label','owner-x86-84');
    await row.getByRole('button',{name:'检查连接',exact:true}).click();await expect(row.getByRole('status')).toContainText('检查通过');
    await row.getByRole('button',{name:'停用',exact:true}).click();await expect(row.getByRole('button',{name:'启用',exact:true})).toBeVisible();
    await row.getByRole('button',{name:'启用',exact:true}).click();await expect(row.getByRole('button',{name:'停用',exact:true})).toBeVisible();
    await row.getByRole('button',{name:'编辑',exact:true}).click();
    await expect(page.getByLabel('使用优先级',{exact:true})).toHaveValue('200');
    await page.getByLabel('使用优先级',{exact:true}).fill('300');await page.getByRole('button',{name:'保存节点',exact:true}).click();
    await expect(row.getByText('优先级 300',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'新增节点',exact:true}).click();
    await expect(page.getByLabel('节点名称',{exact:true})).toBeVisible();
    await page.getByLabel('节点名称',{exact:true}).fill('bad node');
    expect(await page.locator('#node-name').evaluate((el: HTMLInputElement)=>el.validity.patternMismatch)).toBeTruthy();
    await page.getByLabel('节点名称',{exact:true}).fill('owner-x86-85');
    expect(await page.locator('#node-name').evaluate((el: HTMLInputElement)=>el.validity.patternMismatch)).toBeFalsy();
    expect(await page.locator('.platform-config').evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy();
    await page.screenshot({path:info.outputPath(`nodes-${width}.png`),fullPage:true});
    expect(errors).toEqual([]);
  });
}
