import {test,expect} from '@playwright/test';
import {fixture,opts,active,idle,large,small,windowsCapabilities} from './fixture';

test('Windows preview saves basic GGUF presets only after readback with no launch actions',async({page})=>{
  await page.setViewportSize({width:1180,height:900});
  const f=await fixture(page);
  const engine={available:false,version:null,basic:true,default_port:8080};
  await page.route('**/api/status',route=>route.fulfill({json:{run:{...idle,detail:windowsCapabilities.model_launch.detail},services:[],gpu:null,ram:null,capabilities:windowsCapabilities}}));
  await page.route('**/api/setup/status',route=>route.fulfill({json:{version:1,install_kind:'source',legacy:false,engine:{state:'unsupported',reason:'windows_boot_only',candidates:[]},model:{state:'available',reason:'gguf_available'},observation:null,capabilities:windowsCapabilities}}));
  await page.route('**/api/library',route=>route.fulfill({json:{root:null,models:[{...small,path:'C:\\Models\\nine.gguf'}],engine,engines:{'llama.cpp':engine}}}));
  type BasicOptions={alias:string;context:number;port:number;gpu_layers:string};
  let stored:{id:string;name:string;options:BasicOptions}|null=null;
  let staleRead=false;
  const defaults={reasoning:null,mtp:false,draft_max:2,cache_k:null,cache_v:null,temperature:null,top_k:null,top_p:null,min_p:null,repeat_penalty:null,projector:''};
  const requests:{method:string;path:string;body:unknown}[]=[];
  await page.route(/\/api\/presets\/nine(?:\/mine)?$/,async route=>{
    const request=route.request(),method=request.method(),path=new URL(request.url()).pathname;
    const body=method==='POST'?request.postDataJSON():null;
    requests.push({method,path,body});
    if(method==='GET')return route.fulfill({json:{presets:stored?[stored]:[]}});
    const saved={id:'mine',name:body.name??stored?.name,options:body.options};
    // Exercise both a compact readback and the API's expanded defaults. An acknowledged
    // write with unchanged readback must leave the draft dirty and retryable.
    if(!staleRead)stored=path.endsWith('/mine')?{...saved,options:{...defaults,...saved.options}}:saved;
    return route.fulfill({json:{preset:{...saved,options:{...defaults,...saved.options}}}});
  });

  await page.goto('/');
  const editor=page.getByRole('region',{name:'Launch configuration'});
  await expect(editor).toContainText(windowsCapabilities.model_launch.detail);
  const alias=editor.getByLabel('Served alias'),context=editor.getByLabel('Context length'),port=editor.getByLabel('Port',{exact:true});
  const select=editor.getByLabel('Saved preset'),save=editor.getByRole('button',{name:'Save',exact:true});
  await expect(select).toHaveValue('');
  const options={...defaults,temperature:0,alias:'windows-gguf',context:3072,port:8231,gpu_layers:'0'};
  await editor.getByLabel('Temperature').fill('0');
  await alias.fill(options.alias);await context.fill(String(options.context));await port.fill(String(options.port));
  await editor.getByRole('button',{name:'Save As',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'Save a new preset'});
  await dialog.getByLabel('Preset name').fill('Windows preset');
  const create=dialog.getByRole('button',{name:'Save as new preset'});
  await expect(create).toBeEnabled();
  await create.click();
  await expect(dialog).toHaveCount(0);
  await expect(select).toHaveValue('mine');
  expect(requests.slice(-2)).toEqual([
    {method:'POST',path:'/api/presets/nine',body:{name:'Windows preset',options}},
    {method:'GET',path:'/api/presets/nine',body:null},
  ]);

  await page.reload();
  await expect(select).toHaveValue('mine');
  await expect(alias).toHaveValue(options.alias);await expect(context).toHaveValue('3072');await expect(port).toHaveValue('8231');
  await expect(save).toBeDisabled();
  await expect(editor.getByText('Modified',{exact:true})).toHaveCount(0);
  await port.fill('1023');
  await expect(save).toBeDisabled();
  await port.fill('65536');
  await expect(save).toBeDisabled();
  await expect(editor).toContainText('Port must be a whole number from 1024 to 65535.');
  await port.fill(String(options.port));
  await context.fill('4096');
  staleRead=true;
  await save.click();
  await expect(editor.getByRole('alert')).toHaveText('Could not verify the saved preset.');
  await expect(save).toBeEnabled();
  staleRead=false;
  await save.click();
  await expect(save).toBeDisabled();
  await expect(editor.getByText('Modified',{exact:true})).toHaveCount(0);
  expect(requests.slice(-2)).toEqual([
    {method:'POST',path:'/api/presets/nine/mine',body:{options:{...options,context:4096}}},
    {method:'GET',path:'/api/presets/nine',body:null},
  ]);
  await page.reload();
  await expect(context).toHaveValue('4096');
  await expect(editor.getByLabel('Temperature')).toHaveValue('0');
  await expect(editor.getByText(/Check engine compatibility|Launch target/)).toHaveCount(0);
  await expect(page.getByRole('button',{name:/Launch model|Stop model|Switch model|Retry launch|Restore previous configuration|Copy command|Preview & launch/})).toHaveCount(0);
  expect(f.posts).toEqual([]);
});

test('expires the launch notice after exactly five seconds',async({page})=>{
  await fixture(page);
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.goto('/');
  const launch=page.getByRole('button',{name:'Launch model'});
  await expect(launch).toBeEnabled();
  await page.clock.pauseAt(new Date('2026-01-01T00:00:10Z'));
  await launch.click();
  const notice=page.getByRole('status').filter({hasText:'Launch request submitted.'});
  await expect(notice).toBeVisible();
  await page.clock.runFor(4999);await expect(notice).toBeVisible();
  await page.clock.runFor(1);await expect(notice).toHaveCount(0);
});

test('distinguishes the runtime Stop button with a red background',async({page})=>{
  const f=await fixture(page);f.run={...active};await page.goto('/');
  const stop=page.getByRole('button',{name:'Stop model'});
  await expect(stop).toBeEnabled();
  const [red,green,blue]=await stop.evaluate(el=>getComputedStyle(el).backgroundColor.match(/\d+/g)!.map(Number));
  expect(red).toBeGreaterThan(Math.max(green,blue)*1.5);
});

test('saves changes in place and offers blue Save As even without changes',async({page})=>{
  const f=await fixture(page);await page.goto('/');
  const context=page.getByLabel('Context length');
  const preset=page.getByLabel('Saved preset');
  const save=page.getByRole('button',{name:'Save',exact:true});
  const saveAs=page.getByRole('button',{name:'Save As',exact:true});
  await expect(save).toBeDisabled();await expect(saveAs).toBeEnabled();
  await context.fill('32000');await expect(save).toBeEnabled();
  await context.fill('65000');await expect(save).toBeDisabled();
  await context.fill('32768');await expect(save).toBeEnabled();
  for(const button of [save,saveAs]){
    await expect.poll(()=>button.evaluate(el=>{const [r,g,b]=getComputedStyle(el).backgroundColor.match(/\d+/g)!.map(Number);return b>r+30&&b>g+30;})).toBe(true);
  }
  await save.click();
  await expect(save).toBeDisabled();await expect(page.getByText('Modified',{exact:true})).toHaveCount(0);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(preset).toHaveValue('base');
  expect(f.posts.find(p=>p.url==='/presets/nine/base')?.data).toEqual({options:{...opts,context:32768}});
  await page.reload();await expect(context).toHaveValue('32768');await expect(save).toBeDisabled();
  await saveAs.click();await page.getByLabel('Preset name').fill('Independent copy');
  await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(preset).toHaveValue('saved');await expect(save).toBeDisabled();
  expect(f.presets.nine.map(p=>[p.id,p.name,p.options.context])).toEqual([['base','Verified 9B baseline',32768],['saved','Independent copy',32768]]);
});

test('offers Save As from an unsaved or invalid draft',async({page})=>{
  const f=await fixture(page);f.presets.nine=[];await page.goto('/');
  await expect(page.getByLabel('Saved preset')).toHaveValue('');
  await expect(page.getByRole('button',{name:'Save',exact:true})).toBeDisabled();
  await page.getByLabel('Context length').fill('');
  await page.getByRole('button',{name:'Save As',exact:true}).click();
  await expect(page.getByRole('dialog').getByText(/positive whole number/)).toBeVisible();
});

test('only offers Switch model for a changed launch draft, including preset identity',async({page})=>{
  const f=await fixture(page);
  f.run={...active,configuration:{model_id:'nine',preset_id:'base',options:{reasoning_budget:null,...opts,context:32768}}};
  f.presets.nine.push({id:'same-values',name:'Separate preset',options:{...opts,context:32768}});
  await page.goto('/');
  const action=page.getByRole('button',{name:'Switch model'});
  const context=page.getByLabel('Context length');
  const preset=page.getByLabel('Saved preset');
  await expect(context).toHaveValue('32768');
  await expect(action).toBeDisabled();
  await context.fill('32000');await expect(action).toBeEnabled();
  await context.fill('32768');await expect(action).toBeDisabled();
  const alias=page.getByLabel('Served alias');
  await alias.fill('another alias');await expect(action).toBeEnabled();
  await alias.fill(opts.alias);await expect(action).toBeDisabled();
  await page.getByRole('button',{name:new RegExp(`^${large.name}`)}).click();await expect(action).toBeEnabled();
  await page.getByRole('button',{name:new RegExp(`^${small.name}`)}).click();await expect(action).toBeDisabled();
  await preset.selectOption('same-values');await expect(action).toBeEnabled();
  await action.click();await page.getByRole('button',{name:'Confirm switch'}).click();
  await expect(page.getByText('Loading',{exact:true})).toBeVisible();
  await expect(action).toBeDisabled();
  expect(f.posts.find(p=>p.url==='/launch')?.data).toEqual({engine:'llama.cpp',model_id:'nine',preset_id:'same-values',options:{...opts,context:32768},expected_run_id:active.run_id});
  await page.reload();await expect(preset).toHaveValue('same-values');await expect(action).toBeDisabled();
});
