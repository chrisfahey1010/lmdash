import {test,expect} from '@playwright/test';
import {active,fixture,small,windowsCapabilities} from './fixture';

const available={available:true,version:'test'};

test('keeps an unverified engine selectable without discarding the original model or draft',async({page})=>{
  const f=await fixture(page);
  await page.goto('/');
  const workspace=page.getByRole('region',{name:'Launch configuration'});
  const engine=workspace.getByLabel('Inference engine');
  const context=workspace.getByLabel('Context length');
  await expect(engine).toHaveValue('llama.cpp');
  expect(await workspace.getByLabel('Saved preset').evaluate((preset)=>Boolean(preset.compareDocumentPosition(document.querySelector('[aria-label="Inference engine"]')!) & Node.DOCUMENT_POSITION_FOLLOWING))).toBe(true);
  await context.fill('12345');
  await engine.selectOption('strata');
  await expect(workspace.getByRole('heading',{name:small.name})).toBeVisible();
  await expect(workspace.getByText(/prepared Strata profile/)).toBeVisible();
  await expect(workspace.getByRole('button',{name:'Launch model'})).toBeDisabled();
  await engine.selectOption('maya');
  await expect(workspace.getByText(/prepared Maya installation/)).toBeVisible();
  await engine.selectOption('llama.cpp');
  await expect(context).toHaveValue('12345');
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);
});

test('shows known build-specific incompatibility without disallowing another unverified engine',async({page})=>{
  const f=await fixture(page);
  const maya={id:'maya:inkling-2-mini',engine:'maya',name:'Inkling 2 Mini',available:false,profiles:{},revision:null};
  await page.route('**/api/library',r=>r.fulfill({json:{root:'/models',engine:f.engine,engines:{maya:available,strata:available},
    models:[maya], model_entries:[{id:'inkling',name:maya.name,targets:{maya:[maya.id]},incompatible:{'llama.cpp':'This build does not recognize inkling2.'}}]}}));
  await page.goto('/');
  const engine=page.getByLabel('Inference engine');
  await expect(engine).toHaveValue('maya');
  await expect(engine.locator('option[value="llama.cpp"]')).toBeDisabled();
  await expect(page.getByText(/does not recognize inkling2/)).toBeVisible();
  await engine.selectOption('strata');
  await expect(engine).toHaveValue('strata');
});

test('checks an exact GGUF with Strata without launching when no prepared profile exists',async({page})=>{
  const f=await fixture(page);
  const entry={id:'exact-model',name:small.name,targets:{'llama.cpp':[small.id]},gguf_path:small.path};
  await page.route('**/api/library',r=>r.fulfill({json:{root:'/models',engine:f.engine,engines:{strata:available},models:[small],model_entries:[entry]}}));
  let checked=false;
  await page.route('**/api/library/exact-model/strata-check',r=>{
    expect(r.request().method()).toBe('POST');
    expect(r.request().postDataJSON()).toEqual({});
    checked=true;return r.fulfill({json:{status:'unsupported',detail:'This Strata build does not support these weights.'}});
  });
  await page.goto('/');
  await page.getByLabel('Inference engine').selectOption('strata');
  await page.getByRole('button',{name:'Check with Strata'}).click({timeout:3000});
  await expect(page.getByText('This Strata build does not support these weights.')).toBeVisible();
  expect(checked).toBe(true);
  expect(f.posts.filter(p=>p.url==='/launch'||p.url==='/stop')).toEqual([]);
});

test('indexes the same native GGUF for a llama.cpp trial without changing the model selection',async({page})=>{
  const f=await fixture(page);
  const path='/fixtures/models/native-weights.gguf';
  const maya={id:'maya:prepared',engine:'maya',name:'Test checkpoint',available:false,profiles:{},revision:null};
  await page.route('**/api/library',r=>{
    const added=f.models.find(m=>m.path===path);
    return r.fulfill({json:{root:'/models',engine:f.engine,engines:{maya:available},models:[maya,...(added?[added]:[])],
      model_entries:[{id:'checkpoint',name:maya.name,gguf_path:path,targets:{maya:[maya.id],...(added?{'llama.cpp':[added.id]}:{})}}]}});
  });
  await page.goto('/');
  const engine=page.getByLabel('Inference engine');
  await engine.selectOption('llama.cpp');
  await page.getByRole('button',{name:'Use this GGUF with llama.cpp'}).click();
  await expect(page.getByLabel('Context length')).toBeVisible();
  await expect(page.getByRole('region',{name:'Model library'}).getByRole('button',{name:/^Test checkpoint/})).toHaveAttribute('aria-pressed','true');
  await expect(page.getByRole('region',{name:'Launch configuration'}).getByRole('heading',{name:'Test checkpoint',exact:true})).toBeVisible();
  await expect(engine).toHaveValue('llama.cpp');
  expect(f.posts.filter(p=>p.url==='/library/add').map(p=>p.data)).toEqual([{path}]);
  expect(f.posts.filter(p=>p.url==='/launch')).toEqual([]);
  await page.getByRole('button',{name:'Launch model'}).click();
  await expect.poll(()=>f.posts.find(p=>p.url==='/launch')?.data).toMatchObject({engine:'llama.cpp',model_id:'added'});
});


test('Windows reviews only advertised engines, preserves profile drafts and refuses stale Switch',async({page})=>{
  const f=await fixture(page);
  f.run={...active,engine:'llama.cpp'};
  const profiles=['first','second'].map(profile=>({id:`strata:${profile}`,engine:'strata',profile,revision:profile,name:small.name,available:true}));
  const entry={id:'exact',name:small.name,targets:{'llama.cpp':[small.id],strata:profiles.map(p=>p.id)}};
  const capabilities={...windowsCapabilities,model_launch:{available:true,reason:null,detail:null}};
  await page.route('**/api/status',r=>r.fulfill({json:{capabilities,run:f.run,services:[],gpu:null}}));
  await page.route('**/api/library',r=>r.fulfill({json:{root:null,engine:f.engine,engines:{'llama.cpp':f.engine,strata:available},models:[small,...profiles],model_entries:[entry]}}));
  let generation=1;
  await page.route('**/api/preview',r=>{
    const {model_id,options}=r.request().postDataJSON();
    const argv=['C:\\control\\runner.exe','serve','--profile',model_id];
    return r.fulfill({json:{argv,working_directory:'C:\\control',command_format:'argv',engine:'strata',port:8222,model_name:small.name,
      settings:{context:8192,kv:'fp16',...options},review_id:`${generation}:${options.revision}:${options.context}`}});
  });
  await page.goto('/');
  const e=page.getByRole('region',{name:'Launch configuration'}),engine=e.getByLabel('Inference engine');
  await expect(engine.locator('option')).toHaveText(['llama.cpp','Strata']);
  await e.getByLabel('Context length').fill('4096');
  await engine.selectOption('strata');
  await e.getByLabel('Context length').fill('32000');
  await e.getByLabel('Strata profile').selectOption('strata:second');
  await expect(e.getByLabel('Context length')).toHaveValue('');
  await engine.selectOption('llama.cpp');
  await expect(e.getByLabel('Context length')).toHaveValue('4096');
  await engine.selectOption('strata');
  await e.getByLabel('Strata profile').selectOption('strata:first');
  await expect(e.getByLabel('Context length')).toHaveValue('32000');
  await expect(e.getByRole('button',{name:'Copy arguments'})).toBeVisible();
  await expect(e.getByRole('button',{name:'Copy command'})).toHaveCount(0);
  const open=e.getByRole('button',{name:'Switch model'}),dialog=page.getByRole('dialog');
  await open.click();
  await expect(dialog.locator('pre')).toContainText('strata:first');
  await expect(engine).toBeDisabled();
  generation++;
  await dialog.getByRole('button',{name:/switch/i}).click();
  await expect(page.getByText(/Windows launch review changed/).first()).toBeVisible();
  expect(f.posts).toEqual([]);
  await open.click();
  await dialog.getByRole('button',{name:/switch/i}).click();
  await expect.poll(()=>f.posts.map(p=>p.data)).toEqual([{model_id:'strata:first',engine:'strata',options:{revision:'first',context:32000},
    review_id:'2:first:32000',preset_id:null,expected_run_id:active.run_id}]);
});


test('Windows verifies a supported Strata installation only on request, without a GGUF trial',async({page})=>{
  const f=await fixture(page);
  const capabilities={...windowsCapabilities,model_launch:{available:true,reason:null,detail:null}};
  const entry={id:'exact',name:small.name,targets:{'llama.cpp':[small.id]},gguf_path:small.path};
  const requests:unknown[]=[];
  await page.route('**/api/status',r=>r.fulfill({json:{capabilities,run:f.run,services:[],gpu:null}}));
  await page.route('**/api/library',r=>r.fulfill({json:{root:null,engine:f.engine,engines:{'llama.cpp':f.engine,
    strata:{available:!!requests.length,version:null,can_verify:true}},models:[small],model_entries:[entry]}}));
  await page.route('**/api/setup/workspace/strata/verify',r=>{
    requests.push(r.request().postDataJSON());return r.fulfill({json:{capabilities}});
  });
  await page.goto('/');
  await page.getByLabel('Inference engine').selectOption('strata');
  expect(requests).toEqual([]);
  await page.getByRole('button',{name:'Verify Strata'}).click({timeout:2000});
  await expect.poll(()=>requests).toEqual([{}]);
  await expect(page.getByText(/No prepared Strata profile/)).toBeVisible();
  await expect(page.getByRole('button',{name:'Check with Strata'})).toHaveCount(0);
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);
});


test('Windows can explicitly import approved profiles into an empty library',async({page})=>{
  const f=await fixture(page);
  const capabilities={...windowsCapabilities,model_launch:{available:true,reason:null,detail:null}};
  const requests:string[]=[];
  await page.route('**/api/status',r=>r.fulfill({json:{capabilities,run:f.run,services:[],gpu:null}}));
  await page.route('**/api/library',r=>r.fulfill({json:{root:null,engine:f.engine,engines:{'llama.cpp':f.engine,
    strata:{available:!!requests.length,version:null,can_verify:true}},models:[],model_entries:[]}}));
  await page.route('**/api/setup/workspace/strata/verify',r=>{
    requests.push(r.request().method());return r.fulfill({json:{capabilities}});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'Verify Strata'}).click({timeout:1800});
  await expect.poll(()=>requests).toEqual(['POST']);
});

test('Windows cannot reuse a selected profile after it moves to different weights',async({page})=>{
  const f=await fixture(page);
  const profiles=['first','second'].map(profile=>({id:`strata:${profile}`,engine:'strata',profile,revision:profile,name:small.name,available:true}));
  const capabilities={...windowsCapabilities,model_launch:{available:true,reason:null,detail:null}};
  let moved=false;
  await page.route('**/api/status',r=>r.fulfill({json:{capabilities,run:f.run,services:[],gpu:null}}));
  await page.route('**/api/library',r=>{
    const entry={id:'exact',name:small.name,targets:{'llama.cpp':[small.id],strata:moved?['strata:first']:profiles.map(p=>p.id)}};
    const other={id:'other',name:'Other weights',targets:{strata:['strata:second']}};
    return r.fulfill({json:{root:null,engine:f.engine,engines:{'llama.cpp':f.engine,strata:{...available,can_verify:true}},
      models:[small,...profiles],model_entries:moved?[entry,other]:[entry]}});
  });
  await page.route('**/api/setup/workspace/strata/verify',r=>{moved=true;return r.fulfill({json:{capabilities}});});
  await page.goto('/');
  const e=page.getByRole('region',{name:'Launch configuration'});
  await e.getByLabel('Inference engine').selectOption('strata');
  await e.getByLabel('Strata profile').selectOption('strata:second');
  await e.getByRole('button',{name:'Verify Strata'}).click();
  await expect(e.getByLabel('Strata profile').locator('option')).toHaveText(['Choose a prepared profile','first']);
  await expect(e.getByRole('heading',{name:'Setup required'})).toBeVisible({timeout:1600});
  await expect(e.getByRole('button',{name:'Launch model'})).toBeDisabled();
  expect(f.posts.filter(p=>p.url==='/launch')).toEqual([]);
});
