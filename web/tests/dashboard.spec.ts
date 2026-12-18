import {test,expect} from '@playwright/test';
import {fixture,small,large,opts,active,idle} from './fixture';

test('opens the 9B preset without changing the active model; remembers selection',async({page})=>{
  const f=await fixture(page);f.run={...active};await page.goto('/');
  await expect(page.getByRole('heading',{name:small.name})).toBeVisible();
  await expect(page.getByLabel('Context length')).toHaveValue('65000');
  await expect(page.getByText('Existing model',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:new RegExp(`^${large.name}`)}).click();
  await expect(page.getByRole('heading',{name:large.name})).toBeVisible();
  await expect(page.getByLabel('Context length')).toHaveValue('8192');
  await page.reload();await expect(page.getByRole('heading',{name:large.name})).toBeVisible();
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);
});

test('add, scan, filter, edit a preset, copy its command, launch and stop',async({page,context})=>{
  const f=await fixture(page);
  await context.grantPermissions(['clipboard-read','clipboard-write']);await page.goto('/');
  await page.getByRole('button',{name:'Add GGUF'}).click();await page.getByLabel('GGUF path').fill('/fixtures/models/Added GGUF.gguf');
  await page.getByRole('button',{name:'Add to library'}).click();await expect(page.getByRole('button',{name:/Added GGUF.*GiB/})).toBeVisible();
  await page.getByRole('button',{name:'Scan folder'}).click();await page.getByLabel('Search models').fill('qwen3.');await expect(page.getByRole('button',{name:/Added GGUF.*GiB/})).toHaveCount(0);
  await page.getByRole('button',{name:new RegExp(`^${small.name}`)}).click();await page.getByLabel('Context length').fill('12345');
  await page.getByLabel('Served alias').fill('Daily model');
  await page.getByRole('button',{name:'Copy command'}).click();expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe("llama-server --alias 'Daily model' -c 12345");
  await page.getByRole('button',{name:'Save As',exact:true}).click();await page.getByLabel('Preset name').fill('Daily work');await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(page.getByLabel('Saved preset')).toHaveValue('saved');
  await page.getByRole('button',{name:'Launch model'}).click();await expect(page.getByText('Loading',{exact:true})).toBeVisible();
  f.run.state='ready';f.lines=['Listening on loopback','Runtime initialized'];await expect(page.getByText('Runtime initialized',{exact:true})).toBeVisible();await expect(page.getByText('Ready',{exact:true})).toBeVisible();
  await page.reload();await expect(page.getByText('Daily model',{exact:true})).toBeVisible();await page.getByRole('button',{name:'Stop model'}).click();await page.getByRole('dialog').getByRole('button',{name:'Confirm stop'}).click();await expect(page.getByText('Idle',{exact:true})).toBeVisible();
  expect(f.posts.filter(p=>p.url==='/launch').map(p=>p.data)).toEqual([{engine:'llama.cpp',model_id:'nine',options:{...opts,alias:'Daily model',context:12345},preset_id:'saved',expected_run_id:null}]);
  expect(f.posts.find(p=>p.url==='/stop')?.data).toEqual({expected_run_id:'fresh'});expect(f.posts.some(p=>p.url==='/library/scan')).toBeTruthy();
  expect(f.posts.every(p=>p.marker==='1'&&p.content==='application/json')).toBeTruthy();
});

test('older systemd prevents model launch but preserves Stop for the owned run',async({page})=>{
  const f=await fixture(page);f.run={...active};
  await page.route('**/api/status',route=>route.fulfill({json:{run:f.run,services:f.services,gpu:null,
    supervisor:{available:true,reason:'literal_argv_unsupported'}}}));
  await page.goto('/');
  await expect(page.getByRole('region',{name:'Active runtime'}).getByText(/systemd-run lacks literal argument support/)).toBeVisible();
  await page.getByRole('button',{name:'Stop model'}).click();
  await page.getByRole('button',{name:'Confirm stop'}).click();
  await expect(page.getByRole('heading',{name:'No model running'})).toBeVisible();
  await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  expect(f.posts.filter(post=>['/stop','/launch','/restore'].includes(post.url)).map(post=>[post.url,post.data])).toEqual([
    ['/stop',{expected_run_id:'owned-42'}]
  ]);
});

test('refreshes projectors inline without discarding edits or selecting a file automatically',async({page})=>{
  const f=await fixture(page);await page.goto('/');
  await page.getByRole('button',{name:new RegExp(`^${large.name}`)}).click();
  await page.getByLabel('Context length').fill('12288');
  const advanced=page.getByRole('region',{name:'Advanced settings'});
  const projector=advanced.getByLabel('Vision projector');
  await expect(advanced.getByText(/no projector found/i)).toBeVisible();
  await expect(page.getByRole('button',{name:'Scan folder'})).toBeEnabled();
  await advanced.getByRole('button',{name:'Refresh projectors'}).click();
  await expect(projector.locator('option')).toHaveText(['None (text only)','mmproj-F16.gguf']);
  await expect(projector).toHaveValue('');
  await expect(page.getByLabel('Context length')).toHaveValue('12288');
  await projector.selectOption('/fixtures/models/mmproj-F16.gguf');
  await expect(advanced.locator('pre')).toContainText("--mmproj '/fixtures/models/mmproj-F16.gguf'");
  expect(f.posts.filter(p=>p.url!=='/preview').map(p=>p.url)).toEqual(['/library/large/refresh']);
});

test('rechecks just the restored GGUF from its row, preserving selection and keyboard focus',async({page})=>{
  await page.setViewportSize({width:390,height:780});
  const f=await fixture(page);
  Object.assign(f.models.find(m=>m.id==='large')!,{available:false,file_issue:'changed'});
  let requests=0;
  await page.route('**/api/library/large/refresh',async route=>{
    expect(route.request().method()).toBe('POST');
    expect(route.request().postDataJSON()).toEqual({});
    if(++requests===1) return route.fulfill({status:422,json:{detail:'Restore the model file before rechecking.'}});
    const model=Object.assign(f.models.find(m=>m.id==='large')!,{available:true,file_issue:undefined});
    await route.fulfill({json:{model}});
  });
  await page.goto('/');
  const library=page.getByRole('region',{name:'Model library'});
  if(!await library.isVisible())await page.getByRole('button',{name:'Library',exact:true}).click();
  const row=library.getByRole('button',{name:new RegExp(`^${large.name}`)});
  const recheck=library.getByRole('button',{name:`Recheck this file: ${large.name}`});
  await expect(library.getByText('File changed since it was added.')).toBeVisible();
  await expect(row).toHaveAttribute('aria-pressed','false');
  await library.getByRole('button',{name:'Refresh library'}).click();
  await expect(library.getByText('Library refreshed.')).toBeVisible();
  expect(requests).toBe(0);
  await recheck.press('Enter');
  await expect(library.getByRole('alert')).toContainText('Restore the model file before rechecking.');
  await expect(recheck).toBeFocused();
  await recheck.press('Enter');
  await expect(library.getByRole('status')).toHaveText('Model file rechecked.');
  await expect(recheck).toHaveCount(0);
  await expect(row).toBeFocused();
  await expect(row).toHaveAttribute('aria-pressed','false');
  expect(requests).toBe(2);
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);
});

test('sets and saves a model-supported reasoning default separately from thinking mode and budget',async({page})=>{
  const f=await fixture(page);await page.goto('/');
  const mode=page.getByLabel('Thinking mode'),effort=page.getByLabel('Default reasoning effort');
  await expect(effort).toBeDisabled();
  await page.getByRole('button',{name:new RegExp(`^${large.name}`)}).click();
  await expect(mode).toHaveValue('off');
  await mode.selectOption('auto');
  await expect(effort.locator('option')).toHaveText(['Model default (xhigh)','Low','Medium','XHigh']);
  await effort.selectOption('medium');await page.getByLabel('Reasoning budget (optional)').fill('4096');
  const command=page.getByRole('region',{name:'Advanced settings'}).locator('pre');
  await expect(command).toContainText('--reasoning-effort medium');
  await expect(command).toContainText('--reasoning-budget 4096');
  await page.getByRole('button',{name:'Save As',exact:true}).click();await page.getByLabel('Preset name').fill('Medium fallback');
  await page.getByRole('button',{name:'Save as new preset'}).click();await expect(page.getByLabel('Saved preset')).toHaveValue('saved');
  await page.reload();await page.getByLabel('Saved preset').selectOption('saved');await expect(effort).toHaveValue('medium');
  await mode.selectOption('off');await expect(effort).toBeDisabled();
  await expect(command).toHaveText(/^(?!.*--reasoning-effort)llama-server/);
  expect(f.posts.find(p=>p.url==='/presets/large')?.data.options).toMatchObject({reasoning:'auto',reasoning_effort:'medium',reasoning_budget:4096});
});

test('requires actual run identity and refuses a stale switch confirmation',async({page})=>{
  const f=await fixture(page);f.run={...active};await page.goto('/');await page.getByRole('button',{name:'Switch model'}).click();
  const dialog=page.getByRole('dialog');await expect(dialog.getByText('Existing model',{exact:true})).toBeVisible();await expect(dialog.getByText(small.name,{exact:true})).toBeVisible();
  f.run.run_id='other';f.run.name='Another run';await dialog.getByRole('button',{name:'Confirm switch'}).click();await expect(page.getByText(/run changed/i)).toBeVisible();expect(f.posts.filter(p=>p.url==='/launch')).toHaveLength(0);
  await page.getByRole('button',{name:'Switch model'}).click();await dialog.getByRole('button',{name:'Confirm switch'}).click();await expect(page.getByText('Loading',{exact:true})).toBeVisible();expect(f.posts.filter(p=>p.url==='/launch').at(-1)?.data.expected_run_id).toBe('other');
});

test('conflicts and stale status fail closed; launch errors remain actionable',async({page})=>{
  const f=await fixture(page);f.run={...active,state:'conflict',managed:false,run_id:null,detail:'Port belongs to another application.'};await page.goto('/');
  await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();await expect(page.getByText(/Port belongs to another application/).first()).toBeVisible();await expect(page.getByRole('button',{name:'Stop model'})).toHaveCount(0);
  f.run.state='external';await expect(page.getByText('External',{exact:true})).toBeVisible();await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  f.run.state='idle';f.statusFail=true;await expect(page.getByText(/Status probe timed out/).first()).toBeVisible({timeout:8000});await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  f.statusFail=false;f.fail='GPU allocation failed.';await expect(page.getByRole('button',{name:'Launch model'})).toBeEnabled({timeout:8000});await page.getByRole('button',{name:'Launch model'}).click();await expect(page.getByRole('alert').filter({hasText:'GPU allocation failed.'})).toBeVisible();expect(f.posts.filter(p=>p.url==='/stop')).toEqual([]);
});

test('runtime labels the matched observe-only listener without hiding a replacement or granting control',async({page})=>{
  const f=await fixture(page);
  const run={...idle,port:8222,state:'conflict',detail:'Local port 8222 is occupied; identity unverified.'};
  const observation={port:8222,state:'reachable',reason:'models_listed',model_ids:['fixture/chat'],verified:true};
  let sameListener=true,statusPort=run.port;
  await page.route('**/api/status',route=>route.fulfill({json:{
    run:{...run,port:statusPort},observation,observed_runtime:sameListener,services:[],gpu:null,
  }}));
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  const runtime=page.getByRole('region',{name:'Active runtime'});
  const connection=page.getByRole('region',{name:'Running server connection'});
  await expect(runtime.getByRole('heading',{name:'Observe-only server'})).toBeVisible();
  await expect(runtime.getByText(/LMDash does not control it/)).toBeVisible();
  await expect(runtime.getByRole('heading',{name:'Endpoint occupied'})).toHaveCount(0);
  await expect(connection.getByText('Connected (observe-only)',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Stop model'})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  expect(f.posts.filter(p=>p.url!=='/preview')).toEqual([]);

  sameListener=false;
  await page.clock.runFor(2500);
  await expect(runtime.getByRole('heading',{name:'Endpoint occupied'})).toBeVisible();
  await expect(connection.getByText('Last check succeeded; current listener is unverified')).toBeVisible();
  await expect(connection.getByText('fixture/chat')).toBeVisible();

  sameListener=true;statusPort=8223;
  await page.clock.runFor(2500);
  await expect(runtime.getByText('127.0.0.1:8223')).toBeVisible();
  await expect(runtime.getByRole('heading',{name:'Endpoint occupied'})).toBeVisible();
});

test('shows only advertised speech actions, rechecks them, and bounds the journal',async({page})=>{
  const f=await fixture(page);f.run={...active};f.lines=Array.from({length:600},(_,i)=>`Journal entry ${i}`);await page.goto('/');await expect(page.getByText('Ready on demand',{exact:true})).toBeVisible();await expect(page.getByText('Journal entry 599',{exact:true})).toBeVisible();await expect(page.getByText('Journal entry 0',{exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Start Kokoro'})).toHaveCount(0);await page.getByRole('button',{name:'Start Parakeet'}).click();await page.getByRole('button',{name:'Cancel',exact:true}).click();expect(f.posts.filter(p=>p.url!=='/preview')).toHaveLength(0);
  await page.getByRole('button',{name:'Start Parakeet'}).click();await page.getByRole('dialog').getByRole('button',{name:'Confirm start'}).click();await expect(page.getByRole('button',{name:'Stop Parakeet'})).toBeVisible();expect(f.posts.filter(p=>p.url!=='/preview').map(({url,data})=>({url,data}))).toEqual([{url:'/services/parakeet/start',data:{}}]);
});

const managedComfy={id:'comfyui',name:'ComfyUI',kind:'Image',state:'running',label:'Running',detail:'Healthy.',
  actions:['stop'],port:18383,mode:'managed',action_token:'target-verified-1'};

test('legacy Stop does not dispatch from a preflight superseded by a busy poll',async({page})=>{
  const f=await fixture(page);
  const legacy={...managedComfy,mode:undefined,action_token:undefined};
  f.services=[legacy];
  let preflightStarted!:()=>void,release!:()=>void;
  const preflight=new Promise<void>(resolve=>{preflightStarted=resolve;}),held=new Promise<void>(resolve=>{release=resolve;});
  let reads=0;
  await page.route('**/api/status',async route=>{
    const read=++reads;
    if(read===2){preflightStarted();await held;}
    await route.fulfill({json:{run:idle,services:read<3?[legacy]:[],services_status:read<3?'ready':'busy',gpu:null}});
  });
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  await page.getByRole('button',{name:'Stop ComfyUI'}).press('Enter');
  const dialog=page.getByRole('dialog');
  try{
    await dialog.getByRole('button',{name:'Confirm stop'}).press('Enter');
    await preflight;
    await page.clock.runFor(2500);
    await expect(dialog.getByText(/Integration status is busy/)).toBeVisible();
  }finally{release();}
  await expect(dialog).toHaveCount(0);
  expect(f.posts.filter(({url})=>url.startsWith('/services/'))).toEqual([]);
  await expect(page.getByRole('alert')).toContainText('Review the current status');
});

test('managed confirmation sends the original action token for a matching target',async({page})=>{
  const f=await fixture(page);
  f.services.push({...managedComfy});
  await page.goto('/');
  await page.getByRole('button',{name:'Stop ComfyUI'}).click();
  await page.getByRole('dialog').getByRole('button',{name:'Confirm stop'}).press('Enter');
  await expect(page.getByText('Stop requested for ComfyUI.')).toBeVisible();
  expect(f.posts.filter(p=>p.url.startsWith('/services')).map(({url,data,marker})=>({url,data,marker}))).toEqual([
    {url:'/services/comfyui/stop',data:{expected_action_token:'target-verified-1'},marker:'1'},
  ]);
});

for(const [description,snapshot,change] of [
  ['managed token changes',managedComfy,{action_token:'target-verified-2'}],
  ['managed port changes',managedComfy,{port:18384}],
  ['legacy port changes',{...managedComfy,mode:undefined,action_token:undefined},{port:18384}],
  // Keep the token unchanged to ensure a mode change is independently rejected.
  ['mode changes from managed to legacy',managedComfy,{mode:undefined}],
] as const){
  test(`service confirmation refuses a stale target when the ${description}`,async({page})=>{
    const f=await fixture(page);
    const row={...snapshot};
    f.services.push(row);
    await page.goto('/');
    await page.getByRole('button',{name:'Stop ComfyUI'}).click();
    const dialog=page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    Object.assign(row,change);
    await dialog.getByRole('button',{name:'Confirm stop'}).press('Enter');
    await expect(dialog).toHaveCount(0);
    await expect(page.getByRole('alert')).toContainText('Service actions changed. Review the current service status.');
    expect(f.posts.filter(p=>p.url.startsWith('/services'))).toEqual([]);
  });
}

test('managed controls require an action token even if a verb is advertised',async({page})=>{
  const f=await fixture(page);
  const row={...managedComfy,action_token:undefined};
  f.services.push(row);
  await page.goto('/');
  await expect(page.getByRole('heading',{name:'ComfyUI'})).toBeVisible();
  await expect(page.getByRole('button',{name:'Stop ComfyUI'})).toHaveCount(0);
  expect(f.posts.filter(p=>p.url.startsWith('/services'))).toEqual([]);
});

test('puts ComfyUI under speech services and links only while serving',async({page})=>{
  const f=await fixture(page);
  const comfy={id:'comfyui',name:'ComfyUI',kind:'Image',state:'stopped',label:'Stopped',detail:'User service inactive.',actions:['start'],url:undefined as string|undefined};
  f.services.unshift(comfy);
  await page.goto('/');
  const panel=page.getByRole('region',{name:'Integrations'});
  await expect(panel.getByRole('heading',{level:3})).toHaveText(['Higgs Audio','Parakeet','Kokoro','ComfyUI']);
  const link=panel.getByRole('link',{name:'Open ComfyUI'});
  await expect(link).toHaveCount(0);
  await panel.getByRole('button',{name:'Start ComfyUI'}).click();
  Object.assign(comfy,{state:'running',url:'http://127.0.0.1:8188/'});
  await page.getByRole('button',{name:'Confirm start'}).click();
  await expect(link).toHaveAttribute('href',comfy.url!);
  await panel.getByRole('button',{name:'Stop ComfyUI'}).click();
  comfy.state='stopped';
  await page.getByRole('button',{name:'Confirm stop'}).click();
  await expect(link).toHaveCount(0);
  expect(f.posts.filter(p=>p.url.startsWith('/services')).map(p=>p.url)).toEqual(['/services/comfyui/start','/services/comfyui/stop']);
});

test('offers explicit recovery after replacement failure and rejects stale confirmation',async({page})=>{
  const f=await fixture(page);f.run={...active};await page.goto('/');
  const offer=page.getByRole('button',{name:'Restore previous configuration'});
  await expect(offer).toHaveCount(0);
  await page.getByRole('button',{name:'Switch model'}).click();
  await page.getByRole('button',{name:'Confirm switch'}).click();
  await expect(page.getByText('Loading',{exact:true})).toBeVisible();
  f.run={...f.run,state:'failed',detail:'Allocation failed.',previous:{name:active.name,port:active.port}};
  await expect(offer).toBeEnabled();
  expect(f.posts.filter(p=>p.url==='/restore')).toHaveLength(0);

  await offer.focus();await page.keyboard.press('Enter');
  const dialog=page.getByRole('dialog',{name:'Restore previous configuration?'});
  await expect(dialog.getByText(active.name,{exact:true})).toBeVisible();
  await expect(dialog.getByText(opts.alias,{exact:true})).toBeVisible();
  await expect(dialog.getByText('127.0.0.1:8222',{exact:true})).toBeVisible();
  await page.keyboard.press('Escape');await expect(offer).toBeFocused();
  expect(f.posts.filter(p=>p.url==='/restore')).toHaveLength(0);

  await offer.click();f.run.run_id='another-failure';
  await dialog.getByRole('button',{name:'Confirm restore'}).click();
  await expect(page.getByRole('alert').filter({hasText:/run changed/i})).toBeVisible();
  expect(f.posts.filter(p=>p.url==='/restore')).toHaveLength(0);

  await offer.click();await dialog.getByRole('button',{name:'Confirm restore'}).click();
  const runtime=page.getByRole('region',{name:'Active runtime'});
  await expect(runtime.getByRole('heading',{name:active.name})).toBeVisible();
  await expect(runtime.getByText('Loading',{exact:true})).toBeVisible();
  await expect(offer).toHaveCount(0);
  expect(f.posts.filter(p=>p.url==='/restore')).toEqual([{url:'/restore',data:{expected_run_id:'another-failure'},marker:'1',content:'application/json'}]);
});


test('Windows confirms the exact portable service endpoint and Quit policy',async({page})=>{
  const {windowsCapabilities}=await import('./fixture');
  const f=await fixture(page);
  const available={available:true,reason:null,detail:null};
  const capabilities={...windowsCapabilities,model_launch:available,integrations:available};
  const service={...managedComfy,state:'stopped',label:'Stopped',actions:['start']};
  f.services.push(service);
  await page.route('**/api/status',route=>route.fulfill({json:{run:idle,services_status:'ready',services:[service],capabilities}}));
  await page.goto('/');
  await page.getByRole('button',{name:'Start ComfyUI'}).click({timeout:2500});
  const dialog=page.getByRole('dialog');
  await expect(dialog).toContainText('127.0.0.1:18383',{timeout:1200});
  await expect(dialog).toContainText('Quit LMDash');
  await dialog.getByRole('button',{name:'Confirm start'}).click();
  await expect(page.getByText('Start requested for ComfyUI.')).toBeVisible();
  expect(f.posts.filter(p=>p.url.startsWith('/services')).map(p=>p.data)).toEqual([{expected_action_token:service.action_token}]);
});
