import {test,expect,type Locator,type Page} from '@playwright/test';
import {active,fixture,idle,small,windowsCapabilities} from './fixture';
import type {MayaModel,MayaOptions,MayaOverrides,MayaPreset} from '../src/api';

const plain={profile:'plain',context:131072,kv:'fp8',reasoning_effort:'minimal',max_output_tokens:32768,vision:true,idle_unload_s:900,port:8080} as const;
const model:MayaModel={engine:'maya',id:'maya:inkling-2-mini',name:'Inkling 2 Mini',revision:'maya-rev-1',available:true,
  profiles:{plain:{...plain},dspark:{...plain,profile:'dspark',kv:'fp8-global'}}};
const root='/fixtures/Maya Inkling';
const command=`cd '${root}' && exec .venv/bin/python -m serve.server --engine maya --config local/inkling-2-mini.json --host 127.0.0.1 --port 8080`;
function target(native:MayaModel,options:MayaOptions){
  const {revision,...overrides}=options;
  const settings={...native.profiles[options.profile??'plain']!,...overrides};
  settings.max_output_tokens=Math.min(settings.context,settings.max_output_tokens);
  const config=`local/inkling-2-mini${settings.profile==='dspark'?'.dspark':''}.json`;
  return {argv:['.venv/bin/python','-m','serve.server','--engine','maya','--config',config,'--host','127.0.0.1','--port',String(settings.port)],
    command:command.replace('local/inkling-2-mini.json',config).replace('--port 8080',`--port ${settings.port}`),
    working_directory:root,engine:'maya',port:settings.port,model_name:'inkling-2-mini',settings};
}

async function mayaFixture(page:Page){
  const f=await fixture(page);
  const m={model:{...model} as MayaModel|null,previews:[] as unknown[],launches:[] as unknown[],presets:[] as MayaPreset[],presetRequests:[] as {method:string;id?:string;data?:unknown}[],
    badReadback:false,previewHold:undefined as Promise<void>|undefined,workingDirectory:root};
  await page.route('**/api/library',route=>route.fulfill({json:{models:[...(m.model?[m.model]:[]),...f.models],root:'/fixtures/models',engine:f.engine,
    engines:{'llama.cpp':f.engine,maya:{available:true,version:null}}}}));
  await page.route('**/api/presets/**',route=>{
    const req=route.request(),[,,,modelId,presetId]=new URL(req.url()).pathname.split('/');
    if(decodeURIComponent(modelId)!==model.id)return route.fallback();
    if(req.method()==='GET'){
      m.presetRequests.push({method:'GET'});
      return route.fulfill({json:{presets:m.badReadback?m.presets.map(p=>({...p,options:{...p.options,port:8081}})):m.presets}});
    }
    const data=req.postDataJSON(),id=presetId&&decodeURIComponent(presetId);
    m.presetRequests.push({method:'POST',id,data});
    const {revision,...options}=data.options;
    if(revision!==m.model?.revision)return route.fulfill({status:409,json:{detail:'Fixture Maya revision is stale.'}});
    const preset=id?m.presets.find(p=>p.id===id):{id:`maya-saved-${m.presets.length}`,name:data.name,options};
    if(!preset)return route.fulfill({status:404,json:{detail:'Preset missing.'}});
    preset.options=options;
    if(!id)m.presets.push(preset);
    return route.fulfill({json:{preset}});
  });
  await page.route('**/api/preview',async route=>{
    const data=route.request().postDataJSON();
    if(data.model_id!==model.id)return route.fallback();
    m.previews.push(data);
    if(!m.model||data.options.revision!==m.model.revision)return route.fulfill({status:409,json:{detail:'Fixture Maya revision is stale.'}});
    await m.previewHold;
    return route.fulfill({json:{...target(m.model,data.options),working_directory:m.workingDirectory}});
  });
  await page.route('**/api/launch',route=>{
    const data=route.request().postDataJSON();
    if(data.model_id!==model.id)return route.fallback();
    m.launches.push(data);
    if(!m.model||data.options.revision!==m.model.revision||f.run.run_id!==data.expected_run_id)return route.fulfill({status:409,json:{detail:'Fixture launch is stale.'}});
    const replacement=target(m.model,data.options);
    f.run={...active,engine:'maya',state:'loading',name:replacement.model_name,port:replacement.port,run_id:`maya-owned-${m.launches.length}`,
      configuration:{model_id:data.model_id,options:data.options,preset_id:data.preset_id}};
    return route.fulfill({json:f.run});
  });
  return {f,m};
}

const libraryOf=(page:Page)=>page.getByRole('region',{name:'Model library'});
const editorOf=(page:Page)=>page.getByRole('region',{name:'Launch configuration'});
const inklingOf=(page:Page)=>libraryOf(page).getByRole('button',{name:/Inkling 2 Mini/});

test('discovers installed Maya without a GGUF scan and copies its native command',async({page,context})=>{
  const {f,m}=await mayaFixture(page);
  m.model=null;
  await context.grantPermissions(['clipboard-read','clipboard-write']);
  await page.goto('/');
  const editor=editorOf(page),library=libraryOf(page);
  await expect(editor.getByRole('heading',{name:small.name})).toBeVisible();
  await editor.getByLabel('Context length').fill('32768');
  m.model={...model};
  await library.getByRole('button',{name:'Refresh library'}).click();
  await expect(inklingOf(page)).toBeVisible();
  await expect(editor.getByLabel('Context length')).toHaveValue('32768');
  await expect(library.getByLabel('Filter by engine')).toHaveCount(0);
  await inklingOf(page).click();
  await expect(editor.getByText('Selected model')).toBeVisible();
  await expect(editor.getByLabel('Decode profile')).toHaveValue('');
  await expect(editor.getByLabel('Context length')).toHaveAttribute('placeholder','131,072');
  await expect(editor.getByLabel('Maximum output tokens')).toHaveAttribute('placeholder','32,768');
  await expect(editor.getByLabel('Vision').locator('option:checked')).toHaveText('Native · on');
  await expect(editor.getByLabel('Port',{exact:true})).toHaveAttribute('placeholder','8080');
  await expect(editor.getByText('http://127.0.0.1:8080/v1',{exact:true})).toBeVisible();
  await expect(editor.getByText('inkling-2-mini',{exact:true})).toBeVisible();
  await expect(page.locator('footer')).toContainText('Maya / Version unreported');
  await expect(editor.locator('pre')).toHaveText(command);
  await editor.getByRole('button',{name:'Copy command'}).click();
  await expect.poll(()=>page.evaluate(()=>navigator.clipboard.readText())).toBe(command);
  expect(m.previews).toEqual([{model_id:model.id,options:{revision:model.revision}}]);
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);
  await library.getByRole('button',{name:new RegExp(`^${small.name}`)}).click();
  await expect(editor.getByLabel('Context length')).toHaveValue('32768');
});

test('validates Maya overrides and previews the effective inherited output cap',async({page})=>{
  const {m}=await mayaFixture(page);
  await page.goto('/');
  await inklingOf(page).click();
  const editor=editorOf(page),copy=editor.getByRole('button',{name:'Copy command'});
  const launch=editor.getByRole('button',{name:'Launch model'});
  await expect(copy).toBeEnabled();
  const context=editor.getByLabel('Context length'),output=editor.getByLabel('Maximum output tokens'),port=editor.getByLabel('Port',{exact:true});
  await context.fill('1023');
  await expect(editor.getByRole('alert')).toContainText('Context length must be a whole number from 1024 to 131072');
  await expect(copy).toBeDisabled();
  await expect(launch).toBeDisabled();
  await context.fill('8192');
  await output.fill('8193');
  await expect(editor.getByRole('alert')).toContainText('Maximum output tokens cannot exceed context length');
  await output.clear();
  await port.fill('1023');
  await expect(editor.getByRole('alert')).toContainText('Port must be a whole number from 1024 to 65535');
  let release=()=>{};
  m.previewHold=new Promise<void>(resolve=>{release=resolve;});
  try{
    await port.fill('8097');
    await editor.getByLabel('Decode profile').selectOption('dspark');
    await expect(editor.getByLabel('KV cache').locator('option:checked')).toHaveText('Native · fp8-global');
    await editor.getByLabel('KV cache').selectOption('f16');
    await editor.getByLabel('Default reasoning effort').selectOption('xhigh');
    await editor.getByLabel('Vision').selectOption('off');
    await editor.getByLabel('Idle unload').fill('0');
    await expect(copy).toBeDisabled();
    await expect(launch).toBeDisabled();
    await expect(editor.locator('pre')).toHaveText('Validating configuration…');
  }finally{release();}
  const options={revision:model.revision,profile:'dspark',context:8192,kv:'f16',reasoning_effort:'xhigh',vision:false,idle_unload_s:0,port:8097};
  await expect.poll(()=>m.previews.at(-1)).toEqual({model_id:model.id,options});
  await expect(output).toHaveValue('');
  await expect(output).toHaveAttribute('placeholder','32,768');
  await expect(editor.getByText('Inherited output cap reduced to 8,192 tokens to fit this context.')).toBeVisible();
  await expect(editor.locator('pre')).toContainText('--config local/inkling-2-mini.dspark.json --host 127.0.0.1 --port 8097');
});

test('keeps a Maya draft across model selection and native revision refresh',async({page})=>{
  const {m}=await mayaFixture(page);
  m.presets.push({id:'lab',name:'Lab overrides',options:{profile:'dspark',port:8097}});
  await page.goto('/');
  await inklingOf(page).click();
  const editor=editorOf(page),context=editor.getByLabel('Context length'),choice=editor.getByLabel('Saved preset');
  await choice.selectOption('lab');
  await context.fill('12288');
  await expect(editor.getByText('Modified',{exact:true})).toBeVisible();
  await expect(editor.getByLabel('KV cache').locator('option:checked')).toHaveText('Native · fp8-global');
  m.model={...model,revision:'maya-rev-2',profiles:{...model.profiles,dspark:{...model.profiles.dspark!,kv:'fp8'}}};
  await libraryOf(page).getByRole('button',{name:'Refresh library'}).click();
  await expect(editor.getByLabel('KV cache').locator('option:checked')).toHaveText('Native · fp8');
  await expect(context).toHaveValue('12288');
  await libraryOf(page).getByRole('button',{name:new RegExp(`^${small.name}`)}).click();
  await inklingOf(page).click();
  await expect(choice).toHaveValue('lab');
  await expect(context).toHaveValue('12288');
  await expect(editor.getByText('Modified',{exact:true})).toBeVisible();
  await expect.poll(()=>m.previews.at(-1)).toEqual({model_id:model.id,options:{revision:'maya-rev-2',profile:'dspark',context:12288,port:8097}});
  expect(m.presets[0].options).toEqual({profile:'dspark',port:8097});
});

test('verifies Maya preset overrides by saved ID before clearing the draft',async({page})=>{
  const {m}=await mayaFixture(page);
  await page.goto('/');
  await inklingOf(page).click();
  const editor=editorOf(page),selection=editor.getByLabel('Saved preset'),save=editor.getByRole('button',{name:'Save',exact:true});
  const context=editor.getByLabel('Context length'),port=editor.getByLabel('Port',{exact:true});
  await expect(selection.locator('option:checked')).toHaveText('Native profile');
  await expect(save).toBeDisabled();
  await context.fill('32768');
  await editor.getByLabel('Vision').selectOption('off');
  await editor.getByLabel('Idle unload').fill('0');
  await editor.getByRole('button',{name:'Save As',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'Save a new preset'});
  await dialog.getByLabel('Preset name').fill('Inkling low footprint');
  await dialog.getByRole('button',{name:'Save as new preset'}).click();
  const options:MayaOverrides={context:32768,vision:false,idle_unload_s:0};
  await expect(selection).toHaveValue('maya-saved-0');
  expect(m.presetRequests.map(r=>r.method)).toEqual(['GET','POST','GET']);
  expect(m.presetRequests[1].data).toEqual({name:'Inkling low footprint',options:{revision:model.revision,...options}});
  expect(m.presets).toEqual([{id:'maya-saved-0',name:'Inkling low footprint',options}]);
  await expect(save).toBeDisabled();
  await port.fill('8097');
  await editor.getByRole('button',{name:'Reset changes'}).click();
  await expect(port).toHaveValue('');
  await expect(context).toHaveValue('32768');
  await port.fill('8097');
  m.badReadback=true;
  await save.click();
  await expect(editor.getByRole('alert')).toContainText('Could not verify the saved preset.');
  await expect(editor.getByText('Modified',{exact:true})).toBeVisible();
  await expect(port).toHaveValue('8097');
  m.badReadback=false;
  await save.click();
  await expect(editor.getByText('Modified',{exact:true})).toHaveCount(0);
  expect(m.presetRequests.at(-2)).toEqual({method:'POST',id:'maya-saved-0',data:{options:{revision:model.revision,...options,port:8097}}});
  expect(m.presetRequests.at(-1)?.method).toBe('GET');
  await page.reload();
  await expect(selection).toHaveValue('maya-saved-0');
  await expect(context).toHaveValue('32768');
  await expect(port).toHaveValue('8097');
  await expect(editor.getByLabel('Vision')).toHaveValue('off');
});

test('launches the selected Maya preset and applies later saves only by confirmed switch',async({page})=>{
  const {f,m}=await mayaFixture(page);
  m.presets.push({id:'lab',name:'Inkling preset',options:{context:16384}});
  await page.goto('/');
  await inklingOf(page).click();
  const editor=editorOf(page),selection=editor.getByLabel('Saved preset');
  await selection.selectOption('lab');
  await editor.getByRole('button',{name:'Launch model'}).click();
  const options={revision:model.revision,context:16384};
  const request={engine:'maya',model_id:model.id,options,preset_id:'lab',expected_run_id:null};
  await expect.poll(()=>m.launches).toEqual([request]);

  const runtime=page.getByRole('region',{name:'Active runtime'}),switchModel=editor.getByRole('button',{name:'Switch model'});
  await expect(runtime.getByRole('heading',{name:'inkling-2-mini'})).toBeVisible();
  await expect(runtime.getByText('Maya',{exact:true})).toBeVisible();
  await expect(switchModel).toBeDisabled();
  m.presets.push({id:'same',name:'Same overrides',options:{context:16384}});
  await page.reload();
  await expect(selection).toHaveValue('lab');
  await selection.selectOption('same');
  await expect(switchModel).toBeEnabled();
  await selection.selectOption('lab');
  await expect(switchModel).toBeDisabled();

  const port=editor.getByLabel('Port',{exact:true}),save=editor.getByRole('button',{name:'Save',exact:true});
  await port.fill('8097');
  await save.click();
  await expect(save).toBeDisabled();
  await expect(runtime.getByText('127.0.0.1:8080',{exact:true})).toBeVisible();
  expect(m.launches).toEqual([request]);
  await page.reload();
  await expect(port).toHaveValue('8097');
  await switchModel.click();
  const dialog=page.getByRole('dialog',{name:'Switch running model?'});
  await expect(dialog.getByText('inkling-2-mini',{exact:true})).toBeVisible();
  await expect(dialog.getByText('Inkling 2 Mini',{exact:true})).toBeVisible();
  await expect(dialog.getByText('Maya · 127.0.0.1:8097')).toBeVisible();
  await dialog.getByRole('button',{name:'Cancel'}).click();
  expect(m.launches).toEqual([request]);
  await switchModel.click();
  await dialog.getByRole('button',{name:'Confirm switch'}).click();
  await expect(runtime.getByText('127.0.0.1:8097',{exact:true})).toBeVisible();
  await expect(switchModel).toBeDisabled();
  expect(m.launches[1]).toEqual({...request,options:{...options,port:8097},expected_run_id:'maya-owned-1'});
  await runtime.getByRole('button',{name:'Stop model'}).click();
  await page.getByRole('dialog',{name:'Stop managed model?'}).getByRole('button',{name:'Confirm stop'}).click();
  await expect(runtime.getByText('Idle',{exact:true})).toBeVisible();
  expect(f.posts.filter(p=>p.url==='/stop').map(p=>p.data)).toEqual([{expected_run_id:'maya-owned-2'}]);
});

test('rejects a Maya switch when the confirmed working directory changes',async({page})=>{
  const {f,m}=await mayaFixture(page);
  f.run={...active,engine:'llama.cpp'};
  await page.goto('/');
  await inklingOf(page).click();
  await editorOf(page).getByRole('button',{name:'Switch model'}).click();
  const dialog=page.getByRole('dialog',{name:'Switch running model?'});
  await expect(dialog.getByText(active.name,{exact:true})).toBeVisible();
  m.workingDirectory='/fixture/changed';
  await dialog.getByRole('button',{name:'Confirm switch'}).click();
  await expect(page.getByRole('alert')).toContainText('The Maya launch preview changed.');
  expect(m.launches).toHaveLength(0);
  expect(f.posts.filter(p=>p.url==='/stop')).toHaveLength(0);
});

test('keeps standalone Maya observe-only and blocks managed Maya even on a free port',async({page})=>{
  const {f,m}=await mayaFixture(page);
  const external={...idle,engine:'maya',state:'external',name:'Standalone Maya',port:18085,detail:'Standalone Maya is serving.'} as const;
  f.run={...external};
  await page.goto('/');
  const runtime=page.getByRole('region',{name:'Active runtime'}),editor=editorOf(page);
  await expect(runtime.getByText('Observe only',{exact:true})).toBeVisible();
  await expect(runtime.getByText('Maya',{exact:true})).toBeVisible();
  await expect(runtime.getByRole('button',{name:/stop/i})).toHaveCount(0);
  await expect(editor.getByRole('button',{name:'Launch model'})).toBeEnabled(); // llama.cpp on 8222
  await inklingOf(page).click();
  const launch=editor.getByRole('button',{name:'Launch model'});
  await expect(editor.getByText(/Standalone Maya is using the GPU/)).toBeVisible();
  await expect(launch).toBeDisabled();
  await editor.getByLabel('Port',{exact:true}).fill('8097');
  await expect(editor.getByText('http://127.0.0.1:8097/v1',{exact:true})).toBeVisible();
  await expect(launch).toBeDisabled();
  f.run={...idle};
  await expect(launch).toBeEnabled();
  // A listener appearing after the last status poll still blocks the actual request.
  f.run={...external};
  await launch.click();
  await expect(page.getByRole('alert')).toContainText('Standalone Maya is using the GPU');
  expect(m.launches).toHaveLength(0);
  expect(f.posts.filter(p=>p.url==='/stop')).toHaveLength(0);
});

const remainingSelectWidth=(select:Locator)=>select.evaluate(el=>{
  const canvas=document.createElement('canvas').getContext('2d')!,style=getComputedStyle(el);
  canvas.font=`${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  return el.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight)-canvas.measureText((el as HTMLSelectElement).selectedOptions[0].text).width;
});

for(const width of [1920,1180,390]){
  test(`fits the Maya launch workspace at ${width}px`,async({page})=>{
    await page.setViewportSize({width,height:width===390?780:900});
    await mayaFixture(page);
    await page.goto('/');
    if(width===390)await page.getByRole('navigation',{name:'Workspace panels'}).getByRole('button',{name:'Library'}).click();
    await inklingOf(page).click();
    const editor=editorOf(page),launch=editor.getByRole('button',{name:'Launch model'});
    await expect(launch).toBeEnabled();
    for(const name of ['Saved preset','Inference engine','Decode profile','KV cache','Default reasoning effort','Vision']){
      const select=editor.getByLabel(name);
      await expect(select).toBeEnabled();
      expect(await remainingSelectWidth(select),`${name} selection fits at ${width}px`).toBeGreaterThan(0);
    }
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    if(width===390)await launch.scrollIntoViewIfNeeded();
    await expect(launch).toBeInViewport({ratio:1});
  });
}


test('Windows prepared Maya fixture requires literal review and the requested decode profile',async({page})=>{
  const {f,m}=await mayaFixture(page);
  const capabilities={...windowsCapabilities,model_launch:{available:true,reason:null,detail:null}};
  await page.route('**/api/status',r=>r.fulfill({json:{capabilities,run:f.run,services:[],gpu:null}}));
  await page.route('**/api/preview',r=>{
    const {model_id,options}=r.request().postDataJSON();
    if(model_id!==model.id)return r.fallback();
    const current=target(model,options);
    if(!options.profile)return r.fulfill({json:current}); // never accept a POSIX preview
    const cwd='C:\\Maya install';
    const settings={...current.settings,profile:options.vision===false?'dspark':'plain'};
    return r.fulfill({json:{engine:'maya',model_name:current.model_name,port:current.port,settings,
      command_format:'argv',review_id:'a'.repeat(64),working_directory:cwd,
      argv:[cwd+'\\.venv\\Scripts\\python.exe','-m','serve.server','--config','fixture.json']}});
  });
  await page.goto('/');await inklingOf(page).click();
  const e=editorOf(page),launch=e.getByRole('button',{name:'Launch model'});
  await expect(e.getByRole('alert')).toContainText('Windows launch preview is incomplete');
  await expect(launch).toBeDisabled();
  await e.getByLabel('Decode profile').selectOption('dspark');
  await expect(e.getByRole('alert')).toContainText('Maya launch preview is incomplete');
  await expect(launch).toBeDisabled();
  await e.getByLabel('Vision').selectOption('off');
  await expect(e.locator('pre')).toContainText('serve.server');
  await expect(e.getByRole('button',{name:'Copy command'})).toHaveCount(0);
  await launch.click();
  await expect.poll(()=>m.launches).toEqual([{model_id:model.id,engine:'maya',options:{revision:model.revision,profile:'dspark',vision:false},
    review_id:'a'.repeat(64),expected_run_id:null,preset_id:null}]);
});
