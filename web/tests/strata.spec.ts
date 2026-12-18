import {test,expect,type Locator,type Page} from '@playwright/test';
import {active,fixture,idle,opts,small} from './fixture';
import type {StrataModel,StrataOverrides,StrataPreview} from '../src/api';

const profile:StrataModel={id:'strata:Flash Next IQ2_XS 128K Q4',engine:'strata',name:'Flash Next IQ2_XS 128K Q4',profile:'Flash Next IQ2_XS 128K Q4',revision:'rev-1',available:true};
const preview:StrataPreview={argv:['/fixture/strata','serve','--profile',profile.profile,'--port','8080'],command:"/fixture/strata serve --profile 'Flash Next IQ2_XS 128K Q4' --port 8080",engine:'strata',port:8080,model_name:'qwen-flash-fixture',settings:{context:131072,kv:'q4_0',parallel:1,drafting:'dflash2',vram_reserve_mib:2048,conversation_cache_mib:1024}};
const nowPreview=(native:StrataPreview,options:Record<string,number|string>)=>{
  const {revision,port,...overrides}=options;
  const flags=Object.keys(overrides).sort().map(key=>`--${key.replaceAll('_','-')} ${overrides[key]}`);
  if(!native.command)throw new Error('Expected Linux command');
  const command=native.command.replace(/--port \d+/,`--port ${port??native.port}`);
  return {...native,port:Number(port??native.port),settings:{...native.settings,...overrides},command:[command,...flags].join(' ')};
};

const remainingSelectWidth=(select:Locator)=>select.evaluate(el=>{
  const c=document.createElement('canvas').getContext('2d')!,style=getComputedStyle(el);
  c.font=`${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const available=el.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
  return available-c.measureText((el as HTMLSelectElement).selectedOptions[0].text).width;
});

async function strataFixture(page:Page,strataFirst=false){
  const f=await fixture(page);
  const s={profiles:[] as StrataModel[],strataPreviews:[] as unknown[],strataLaunches:[] as unknown[],preview:{...preview},previewHold:undefined as Promise<void>|undefined};
  const presets:{id:string;name:string;options:StrataOverrides}[]=[];
  const presetRequests:{method:string;presetId?:string;data?:unknown}[]=[];
  await page.route('**/api/presets/**',route=>{
    const req=route.request(),[, , ,modelId,id]=new URL(req.url()).pathname.split('/');
    if(!decodeURIComponent(modelId).startsWith('strata:'))return route.fallback();
    if(req.method()==='GET'){
      presetRequests.push({method:'GET'});return route.fulfill({json:{presets}});
    }
    const data=req.postDataJSON();
    presetRequests.push({method:'POST',...(id?{presetId:decodeURIComponent(id)}:{}),data});
    const {revision,...options}=data.options;
    if(revision&&!s.profiles.some(p=>p.id===decodeURIComponent(modelId)&&p.revision===revision))return route.fulfill({status:409,json:{detail:'Fixture profile revision is stale.'}});
    if(id){
      const preset=presets.find(p=>p.id===decodeURIComponent(id));
      if(!preset)return route.fulfill({status:404,json:{detail:'Preset missing.'}});
      preset.options=options;return route.fulfill({json:{preset}});
    }
    const preset={id:'created-'+presets.length,name:data.name,options};
    presets.push(preset);return route.fulfill({json:{preset}});
  });
  await page.route('**/api/library',route=>route.fulfill({json:{models:strataFirst?[...s.profiles,...f.models]:[...f.models,...s.profiles],root:'/fixtures/models',engine:f.engine,engines:{'llama.cpp':f.engine,strata:{available:true,version:'fixture-0.2.18'}}}}));
  await page.route('**/api/preview',async route=>{
    const data=route.request().postDataJSON();
    if(!data.model_id.startsWith('strata:'))return route.fallback();
    s.strataPreviews.push(data);
    if(!s.profiles.some(p=>p.id===data.model_id&&p.revision===data.options.revision))return route.fulfill({status:409,json:{detail:'Fixture profile revision is stale.'}});
    if(Object.keys(data.options).length>1)await s.previewHold;
    return route.fulfill({json:nowPreview(s.preview,data.options)});
  });
  await page.route('**/api/launch',route=>{
    const data=route.request().postDataJSON();
    if(!data.model_id.startsWith('strata:'))return route.fallback();
    s.strataLaunches.push(data);
    const selected=s.profiles.find(p=>p.id===data.model_id);
    if(!selected||selected.revision!==data.options.revision||f.run.run_id!==data.expected_run_id)return route.fulfill({status:409,json:{detail:'Fixture launch is stale.'}});
    const target=nowPreview(s.preview,data.options);
    f.run={...active,engine:'strata',state:'loading',name:target.model_name,port:target.port,run_id:'strata-owned',configuration:{model_id:data.model_id,options:data.options,preset_id:data.preset_id}};
    return route.fulfill({json:f.run});
  });
  return {f,s,presets,presetRequests};
}

test('refreshes native Strata profiles without scanning GGUFs and previews inherited settings',async({page,context})=>{
  const {f,s}=await strataFixture(page);
  const requested:string[]=[];
  page.on('request',r=>requested.push(new URL(r.url()).pathname));
  await context.grantPermissions(['clipboard-read','clipboard-write']);
  await page.goto('/');
  await expect(page.getByText(/Save a profile in Strata/)).toBeVisible();
  const length=page.getByLabel('Context length');
  await length.fill('32768');
  const library=page.getByRole('region',{name:'Model library'});
  s.profiles.push(profile);
  await library.getByRole('button',{name:'Refresh library'}).click();
  await expect(library.getByRole('button',{name:/Flash Next/})).toBeVisible();
  await expect(length).toHaveValue('32768');
  await expect(page.getByRole('button',{name:'Save',exact:true})).toBeEnabled();
  await expect(library.getByLabel('Filter by engine')).toHaveCount(0);
  await library.getByRole('button',{name:/Flash Next/}).click();
  const editor=page.getByRole('region',{name:'Launch configuration'});
  await expect(editor.getByText('Selected model',{exact:true})).toBeVisible();
  const contextLength=editor.getByLabel('Context length');
  await expect(contextLength).toHaveValue('');
  await expect(contextLength).toHaveAttribute('placeholder','131,072');
  await expect(editor.getByLabel('KV cache').locator('option:checked')).toHaveText('Native · q4_0');
  await expect(editor.getByLabel('Drafting').locator('option:checked')).toHaveText('Native · dflash2');
  await expect(editor.getByLabel('Parallel slots')).toHaveAttribute('placeholder','1');
  await expect(editor.getByLabel('VRAM reserve')).toHaveAttribute('placeholder','2,048');
  await expect(editor.getByLabel('Conversation cache')).toHaveAttribute('placeholder','1,024');
  await expect(editor.getByText(/blank to inherit/i)).toBeVisible();
  await expect(editor.getByLabel('Port',{exact:true})).toHaveValue('');
  await expect(editor.getByLabel('Port',{exact:true})).toHaveAttribute('placeholder','8080');
  await expect(editor.getByText('http://127.0.0.1:8080/v1',{exact:true})).toBeVisible();
  await expect(editor.getByText(preview.model_name,{exact:true})).toBeVisible();
  await expect(editor.getByRole('button',{name:/projectors/i})).toHaveCount(0);
  await expect(editor.locator('pre')).toHaveText(preview.command);
  await editor.getByRole('button',{name:'Copy command'}).click();
  await expect.poll(()=>page.evaluate(()=>navigator.clipboard.readText())).toBe(preview.command);
  expect(s.strataPreviews).toEqual([{model_id:profile.id,options:{revision:profile.revision}}]);
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);
  expect(requested).not.toContain('/api/library/scan');
  await library.getByRole('button',{name:new RegExp(`^${small.name}`)}).click();
  await expect(length).toHaveValue('32768');
  await expect(page.getByRole('button',{name:'Save',exact:true})).toBeEnabled();
});

test('keeps the same model selected when changing between its prepared Strata profiles',async({page})=>{
  const {s,f}=await strataFixture(page);
  const alternate={...profile,id:'strata:dedicated-prefill',profile:'dedicated-prefill',revision:'rev-alt'};
  s.profiles.push(profile,alternate);
  await page.route('**/api/library',route=>route.fulfill({json:{models:[...f.models,...s.profiles],root:'/fixtures/models',engine:f.engine,
    engines:{'llama.cpp':f.engine,strata:{available:true,version:'fixture-0.2.18'}},model_entries:[{id:'flash-next',name:'Flash Next IQ2_XS',targets:{strata:[profile.id,alternate.id]}}]}}));
  await page.goto('/');
  const row=page.getByRole('region',{name:'Model library'}).getByRole('button',{name:/Flash Next IQ2_XS/});
  await expect(row).toHaveCount(1);
  await row.click();
  const editor=page.getByRole('region',{name:'Launch configuration'});
  const profiles=editor.getByLabel('Strata profile'),context=editor.getByLabel('Context length');
  await expect(editor.getByLabel('Inference engine')).toHaveValue('strata');
  await expect(profiles).toHaveValue(profile.id);
  await context.fill('99999');
  await profiles.selectOption(alternate.id);
  await expect(row).toHaveAttribute('aria-pressed','true');
  await expect(editor.getByRole('heading',{name:'Flash Next IQ2_XS',exact:true})).toBeVisible();
  await expect(context).toHaveValue('');
  await expect.poll(()=>s.strataPreviews.at(-1)).toEqual({model_id:alternate.id,options:{revision:alternate.revision}});
  await profiles.selectOption(profile.id);
  await expect(context).toHaveValue('99999');
  expect(s.strataLaunches).toEqual([]);
});

test('validates editable Strata overrides before showing or launching the exact command',async({page})=>{
  const {s}=await strataFixture(page,true);
  s.profiles.push(profile);
  await page.goto('/');
  await page.getByRole('button',{name:/Flash Next/}).click();
  const editor=page.getByRole('region',{name:'Launch configuration'});
  const launch=editor.getByRole('button',{name:'Launch model'});
  await expect(launch).toBeEnabled();
  const port=editor.getByLabel('Port',{exact:true});
  await port.fill('65536',{timeout:5000});
  await expect(editor.getByRole('alert')).toContainText(/port/i);
  await expect(launch).toBeDisabled();
  await expect(editor.getByRole('button',{name:'Copy command'})).toBeDisabled();
  expect(s.strataPreviews).toHaveLength(1);

  let release=()=>{};
  s.previewHold=new Promise<void>(resolve=>{release=resolve;});
  try {
    await port.fill('8091');
    await editor.getByLabel('Context length').fill('65536');
    await editor.getByLabel('KV cache').selectOption('int8');
    await editor.getByLabel('Parallel slots').fill('2');
    const drafting=editor.getByLabel('Drafting');
    await expect(drafting.locator('option')).toHaveText(['Native · dflash2','off','auto','dflash2','mtp']);
    await drafting.selectOption('off');
    await editor.getByLabel('VRAM reserve').fill('0');
    await editor.getByLabel('Conversation cache').fill('512');
    await expect(editor.locator('pre')).toHaveText('Validating configuration…');
    await expect(launch).toBeDisabled();
  }finally{release();}
  const options={revision:profile.revision!,context:65536,kv:'int8',parallel:2,drafting:'off',port:8091,vram_reserve_mib:0,conversation_cache_mib:512};
  await expect.poll(()=>s.strataPreviews.at(-1)).toEqual({model_id:profile.id,options});
  const expectedFlags=['--context 65536','--conversation-cache-mib 512','--drafting off','--kv int8','--parallel 2','--vram-reserve-mib 0'];
  await expect(editor.locator('pre')).toHaveText([preview.command.replace('--port 8080','--port 8091'),...expectedFlags].join(' '));
  await launch.click();
  await expect.poll(()=>s.strataLaunches).toEqual([{engine:'strata',model_id:profile.id,options,preset_id:null,expected_run_id:null}]);
});

test('saves Strata overrides without pinning the preset revision and launches with the selected preset ID',async({page})=>{
  const {s,presets,presetRequests}=await strataFixture(page);
  s.profiles.push(profile);
  await page.goto('/');
  await page.getByRole('button',{name:/Flash Next/}).click();
  const editor=page.getByRole('region',{name:'Launch configuration'});
  const selection=editor.getByLabel('Saved preset');
  await expect(selection.locator('option:checked')).toHaveText('Native profile');
  const context=editor.getByLabel('Context length');
  const port=editor.getByLabel('Port',{exact:true});
  const save=editor.getByRole('button',{name:'Save',exact:true});
  await expect(save).toBeDisabled();
  await context.fill('32768');
  await editor.getByRole('button',{name:'Save As',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'Save a new preset'});
  await dialog.getByLabel('Preset name').fill('Small context');
  await dialog.getByRole('button',{name:'Save as new preset'}).click();
  await expect(selection.locator('option:checked')).toHaveText('Small context');
  expect(presets).toEqual([{id:'created-0',name:'Small context',options:{context:32768}}]);
  expect(presetRequests.map(req=>req.method)).toEqual(['GET','POST','GET']);
  await expect(save).toBeDisabled();

  await port.fill('8092');
  await expect(editor.getByText('Modified',{exact:true})).toBeVisible();
  await editor.getByRole('button',{name:'Reset changes'}).click();
  await expect(port).toHaveValue('');
  await expect(context).toHaveValue('32768');
  await port.fill('8091');
  await save.click();
  await expect(editor.getByText('Modified',{exact:true})).toHaveCount(0);
  expect(presets[0].options).toEqual({context:32768,port:8091});
  expect(presetRequests.at(-2)?.presetId).toBe('created-0');
  expect(presetRequests.at(-1)?.method).toBe('GET');

  await editor.getByRole('button',{name:'Launch model'}).click();
  const request={engine:'strata',model_id:profile.id,options:{revision:profile.revision,context:32768,port:8091},preset_id:'created-0',expected_run_id:null};
  await expect.poll(()=>s.strataLaunches).toEqual([request]);
  const switchModel=editor.getByRole('button',{name:'Switch model'});
  await expect(switchModel).toBeDisabled();
  presets.push({id:'same-values',name:'Same overrides',options:{...presets[0].options}});
  await page.reload();
  await expect(selection).toHaveValue('created-0');
  await expect(context).toHaveValue('32768');
  await expect(switchModel).toBeDisabled();
  await selection.selectOption('same-values');
  await expect(switchModel).toBeEnabled(); // Same options, different preset ID.
  await selection.selectOption('created-0');
  await expect(switchModel).toBeDisabled();
  await context.fill('65536');
  await expect(switchModel).toBeEnabled(); // Same preset ID, different run options.
  await selection.selectOption('');
  await expect(context).toHaveValue('');
  await expect(port).toHaveValue('');
  await expect(editor.locator('pre')).toHaveText(preview.command);
});

test('revalidates a dirty Strata draft against the refreshed native revision without losing it on model switches',async({page})=>{
  const {s,presets}=await strataFixture(page);
  s.profiles.push(profile);
  presets.push({id:'lab',name:'Lab overrides',options:{port:8091}});
  await page.goto('/');
  const library=page.getByRole('region',{name:'Model library'});
  const model=library.getByRole('button',{name:/Flash Next/});
  await model.click();
  const editor=page.getByRole('region',{name:'Launch configuration'});
  const selection=editor.getByLabel('Saved preset');
  await selection.selectOption('lab');
  const context=editor.getByLabel('Context length');
  await context.fill('32768');
  await expect(context).toHaveAttribute('placeholder','131,072');
  await expect(editor.getByText('Modified',{exact:true})).toBeVisible();

  s.profiles[0]={...profile,revision:'rev-2'};
  s.preview.settings={...preview.settings,context:98304};
  await library.getByRole('button',{name:'Refresh library'}).click();
  await expect(context).toHaveAttribute('placeholder','98,304');
  await expect(context).toHaveValue('32768');
  await expect(selection).toHaveValue('lab');
  const options={revision:'rev-2',context:32768,port:8091};
  await expect.poll(()=>s.strataPreviews.at(-1)).toEqual({model_id:profile.id,options});

  await library.getByRole('button',{name:new RegExp(`^${small.name}`)}).click();
  await expect(editor.getByRole('heading',{name:small.name})).toBeVisible();
  await model.click();
  await expect(context).toHaveValue('32768');
  await expect(selection).toHaveValue('lab');
  await expect(editor.getByText('Modified',{exact:true})).toBeVisible();
  await editor.getByRole('button',{name:'Launch model'}).click();
  await expect.poll(()=>s.strataLaunches).toEqual([{engine:'strata',model_id:profile.id,options,preset_id:'lab',expected_run_id:null}]);
  expect(presets[0].options).toEqual({port:8091});
});

test('switches to a Strata profile after confirming the preview target and stops only the managed run',async({page})=>{
  const {f,s}=await strataFixture(page);
  s.profiles.push(profile);f.run={...active,engine:'llama.cpp'};
  await page.goto('/');
  await page.getByRole('button',{name:/Flash Next/}).click();
  const action=page.getByRole('button',{name:'Switch model'});
  await action.click();
  const dialog=page.getByRole('dialog',{name:'Switch running model?'});
  await expect(dialog.getByText(active.name,{exact:true})).toBeVisible();
  await expect(dialog.getByText(profile.name,{exact:true})).toBeVisible();
  await expect(dialog.getByText(/Served as qwen-flash-fixture/)).toBeVisible();
  await expect(dialog.getByText(/127\.0\.0\.1:8080/)).toBeVisible();
  expect(s.strataLaunches).toHaveLength(0);
  f.run.run_id='llama-replacement';
  await dialog.getByRole('button',{name:'Confirm switch'}).click();
  await expect(page.getByRole('alert').filter({hasText:/run changed/i})).toBeVisible();
  expect(s.strataLaunches).toHaveLength(0);
  await action.click();
  await dialog.getByRole('button',{name:'Confirm switch'}).click();
  const runtime=page.getByRole('region',{name:'Active runtime'});
  await expect(runtime.getByRole('heading',{name:preview.model_name})).toBeVisible();
  await expect(runtime.getByText('Strata',{exact:true})).toBeVisible();
  await expect(action).toBeDisabled();
  expect(s.strataLaunches).toEqual([{engine:'strata',model_id:profile.id,options:{revision:profile.revision},preset_id:null,expected_run_id:'llama-replacement'}]);
  await runtime.getByRole('button',{name:'Stop model'}).click();
  await page.getByRole('dialog',{name:'Stop managed model?'}).getByRole('button',{name:'Confirm stop'}).click();
  await expect(runtime.getByText('Idle',{exact:true})).toBeVisible();
  expect(f.posts.filter(p=>p.url==='/stop').map(p=>p.data)).toEqual([{expected_run_id:'strata-owned'}]);
});

test('offers Strata onboarding from an empty mobile workspace',async({page})=>{
  await page.setViewportSize({width:390,height:780});
  const {f,s}=await strataFixture(page);f.models=[];
  await page.goto('/');
  const empty=page.getByRole('region',{name:'Launch configuration'});
  await expect(empty.getByText(/Save a profile in Strata/)).toBeVisible();
  await empty.getByRole('button',{name:'Open model library'}).click();
  s.profiles.push(profile);
  const library=page.getByRole('region',{name:'Model library'});
  await library.getByRole('button',{name:'Refresh library'}).click();
  await library.getByRole('button',{name:/Flash Next/}).click();
  await expect(page.getByRole('button',{name:'Launch model'})).toBeEnabled();
});

test('retains the default GGUF workspace when Strata profiles sort first',async({page})=>{
  const {f,s}=await strataFixture(page,true);
  f.models.splice(1);s.profiles.push(profile);
  await page.goto('/');
  await expect(page.getByRole('heading',{name:f.models[0].name})).toBeVisible();
  await page.getByRole('button',{name:/Flash Next/}).click();
  await page.reload();
  await expect(page.getByText('Selected model',{exact:true})).toBeVisible();
});

test('can switch a legacy Strata run from port 8090 to the shared default',async({page})=>{
  const {f,s}=await strataFixture(page,true);
  s.profiles.push(profile);
  f.run={state:'ready',engine:'strata',name:profile.name,run_id:'legacy-strata',managed:true,port:8090,
    detail:'Model ready.',configuration:{model_id:profile.id,options:{revision:profile.revision!}}};
  await page.goto('/');
  await page.getByRole('button',{name:/Flash Next/}).click();
  const editor=page.getByRole('region',{name:'Launch configuration'});
  await expect(editor.locator('pre')).toContainText('--port 8080');
  await expect(editor.getByRole('button',{name:'Switch model'})).toBeEnabled({timeout:1500});
});

test('observes external Strata without stop controls and rejects only its occupied port',async({page})=>{
  const {f,s}=await strataFixture(page);
  s.profiles.push(profile);
  f.run={...idle,engine:'strata',state:'external',port:8080,name:'Standalone Strata',detail:'An external Strata listener is serving.'};
  await page.goto('/');
  const runtime=page.getByRole('region',{name:'Active runtime'});
  await expect(runtime.getByText('External',{exact:true})).toBeVisible();
  await expect(runtime.getByText('Strata',{exact:true})).toBeVisible();
  await expect(runtime.getByText('Observe only',{exact:true})).toBeVisible();
  await expect(runtime.getByRole('button',{name:/stop/i})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Launch model'})).toBeEnabled(); // llama.cpp on 8222
  await page.getByRole('button',{name:/Flash Next/}).click();
  await expect(page.getByText('This endpoint is observe-only. Choose an unused port in Launch overrides.')).toBeVisible();
  await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  expect(s.strataLaunches).toHaveLength(0);

  await page.getByRole('region',{name:'Launch configuration'}).getByLabel('Port',{exact:true}).fill('8091');
  await page.getByRole('button',{name:'Launch model'}).click();
  await expect(runtime.getByText('127.0.0.1:8091',{exact:true})).toBeVisible();
  expect(s.strataLaunches).toEqual([{engine:'strata',model_id:profile.id,options:{revision:profile.revision,port:8091},preset_id:null,expected_run_id:null}]);
  expect(f.posts.filter(p=>p.url==='/stop')).toHaveLength(0);
});

test('drops a Strata command and blocks launch when a refreshed profile becomes unavailable',async({page})=>{
  const {s}=await strataFixture(page);
  s.profiles.push(profile);
  s.preview.settings={context:null,kv:null,parallel:null,drafting:null,vram_reserve_mib:null,conversation_cache_mib:null};
  await page.goto('/');
  await page.getByRole('button',{name:/Flash Next/}).click();
  const editor=page.getByRole('region',{name:'Launch configuration'});
  await expect(editor.getByLabel('Context length')).toHaveAttribute('placeholder','Not reported');
  await expect(editor.getByLabel('KV cache').locator('option:checked')).toHaveText('Native · not reported');
  await expect(editor.getByRole('button',{name:'Copy command'})).toBeEnabled();
  s.profiles[0]={...profile,revision:null,available:false,error:'Saved profile has missing model files.'};
  await page.getByRole('button',{name:'Refresh library'}).click();
  await expect(editor.getByRole('alert')).toContainText('Saved profile has missing model files.');
  await expect(editor.getByRole('button',{name:'Copy command'})).toBeDisabled();
  await expect(editor.getByRole('button',{name:'Launch model'})).toBeDisabled();
  await expect(editor.locator('pre')).toHaveCount(0);
  expect(s.strataPreviews).toHaveLength(1);
});

test('does not switch when the confirmed Strata preview target changes',async({page})=>{
  const {f,s}=await strataFixture(page);
  s.profiles.push(profile);f.run={...active,engine:'llama.cpp'};
  await page.goto('/');
  await page.getByRole('button',{name:/Flash Next/}).click();
  await page.getByRole('button',{name:'Switch model'}).click();
  const confirm=page.getByRole('button',{name:'Confirm switch'});
  await expect(confirm).toBeVisible();
  s.preview.port=8091;
  await confirm.click();
  await expect(page.getByRole('alert')).toContainText('The Strata launch preview changed.');
  await expect(page.getByRole('region',{name:'Active runtime'}).getByRole('heading',{name:active.name})).toBeVisible();
  expect(s.strataLaunches).toHaveLength(0);
  expect(f.posts.filter(p=>p.url==='/stop')).toHaveLength(0);
});

test('switches from managed Strata to llama.cpp and offers the previous Strata configuration on failure',async({page})=>{
  const {f,s}=await strataFixture(page);
  s.profiles.push(profile);
  f.run={...active,engine:'strata',name:preview.model_name,port:preview.port,run_id:'strata-owned',configuration:{model_id:profile.id,preset_id:null,options:{revision:profile.revision}}};
  await page.goto('/');
  await page.getByRole('button',{name:'Switch model'}).click();
  const dialog=page.getByRole('dialog');
  await expect(dialog.getByText(preview.model_name,{exact:true})).toBeVisible();
  await expect(dialog.getByText('Strata',{exact:true})).toBeVisible();
  await dialog.getByRole('button',{name:'Confirm switch'}).click();
  const runtime=page.getByRole('region',{name:'Active runtime'});
  await expect(runtime.getByText('Loading',{exact:true})).toBeVisible();
  expect(f.posts.find(p=>p.url==='/launch')?.data).toEqual({engine:'llama.cpp',model_id:small.id,options:opts,preset_id:'base',expected_run_id:'strata-owned'});
  f.run={...f.run,state:'failed',previous:{name:preview.model_name,port:preview.port,engine:'strata'}};
  await page.getByRole('button',{name:'Restore previous configuration'}).click();
  await expect(dialog.getByText('Strata',{exact:true})).toBeVisible();
  await dialog.getByRole('button',{name:'Confirm restore'}).click();
  await expect(runtime.getByRole('heading',{name:preview.model_name})).toBeVisible();
  await expect(runtime.getByText('Strata',{exact:true})).toBeVisible();
  expect(f.posts.find(p=>p.url==='/restore')?.data).toEqual({expected_run_id:'fresh'});
});

for(const [width,height] of [[1920,1080],[1180,900],[390,780]]){
  test(`fits the mixed library and Strata workspace at ${width}×${height}`,async({page})=>{
    await page.setViewportSize({width,height});
    const {f,s}=await strataFixture(page);
    const longName=`Long Strata profile ${'x'.repeat(113)}`;
    s.profiles.push({...profile,name:longName,profile:longName});
    f.models.push(...Array.from({length:80},(_,i)=>({...small,id:`other-${i}`,name:`Another GGUF with a long file name ${i}`})));
    s.preview.model_name='fixture-'+ 'long'.repeat(30);
    s.preview.command+=` ${'x'.repeat(175)}`;
    await page.goto('/');
    if(width<1180)await page.getByRole('navigation',{name:'Workspace panels'}).getByRole('button',{name:'Library'}).click();
    const library=page.getByRole('region',{name:'Model library'});
    const refresh=library.getByRole('button',{name:'Refresh library'});
    await expect(refresh).toBeEnabled();
    await library.getByRole('button',{name:/Long Strata profile/}).click();
    const editor=page.getByRole('region',{name:'Launch configuration'});
    const launch=editor.getByRole('button',{name:'Launch model'});
    const copy=editor.getByRole('button',{name:'Copy command'});
    await expect(copy).toBeEnabled();
    await expect(launch).toBeEnabled();
    for(const name of ['Saved preset','Inference engine','KV cache','Drafting']){
      const select=editor.getByLabel(name);
      await expect(select).toBeEnabled();
      expect(await remainingSelectWidth(select),`${name} selection fits at ${width}px`).toBeGreaterThan(0);
    }
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    if(width>=1180){
      await expect(launch).toBeInViewport({ratio:1});
      expect(await page.evaluate(()=>document.documentElement.scrollHeight)).toBeLessThanOrEqual(height+1);
    }else await launch.scrollIntoViewIfNeeded();
    await expect(launch).toBeInViewport({ratio:1});
    await page.screenshot({path:test.info().outputPath(`strata-${width}.png`)});
  });
}
