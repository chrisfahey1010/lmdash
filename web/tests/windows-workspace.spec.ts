import {expect,test,type Page} from '@playwright/test';
import {fixture,idle,large,windowsCapabilities} from './fixture';
import type {StarterJob} from '../src/api';

const capabilities={...windowsCapabilities,model_launch:{available:true,reason:null,detail:null},starter:{available:true,reason:null,detail:null}};
const device={id:'vk0-token',name:'Fixture Vulkan GPU',key:'a',total_mib:8192};
const otherDevice={id:'vk1-token',name:'Other Vulkan GPU',key:'b',total_mib:16384};
const asset=(id:string)=>({id,filename:`${id}.zip`,url:'https://example.test/release.zip',source_url:'https://example.test/source',revision:'fixture',sha256:'0'.repeat(64),size:100,license:'MIT'});
const modelPath='C:\\My Models\\Imported λ $[x].gguf';
const cwd='C:\\LMDash Assets\\vulkan';
const reviewId='a'.repeat(64);
const argv=[`${cwd}\\llama-server.exe`,'-m',modelPath,'--alias','imported local','-c','3072','--port','8241','--host','127.0.0.1','--no-mmproj','--offline','-ngl','all','--fit','off','--device','Vulkan0','--split-mode','none'];
async function workspaceFixture(page:Page){
  const f=await fixture(page);
  f.models.length=0;
  Object.assign(f.engine,{available:false,basic:true,default_port:8080});
  const w={workspace:{cpu:{revision:'cpu1',features:{mtp:false,reasoning_effort:false},state:'verified',asset:asset('llama-cpu')},gpu:{revision:'gpu1',features:{mtp:true,reasoning_effort:true},state:'verified',asset:asset('llama-vulkan'),detail:null as string|null,devices:[device,otherDevice],selected:device as typeof device|null}},jobs:new Map<string,StarterJob>(),reviewId,statusFail:false,
    failNext:false,beforeStatus:undefined as undefined|(()=>Promise<void>),requests:[] as {path:string;data:any}[]};
  let serial=0, restoreRun:typeof f.run|undefined;
  const status=()=>({run:f.run,services:[],gpu:null,capabilities,workspace:w.workspace});
  const setup=()=>({version:1,install_kind:'source',legacy:false,engine:{state:'unsupported',reason:'windows_boot_only',candidates:[]},model:{state:'available',reason:'gguf_available'},capabilities,workspace:w.workspace});
  await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname.replace(/^\/api/,''),post=req.method()==='POST';
    const data=post?req.postDataJSON():null, send=(json:unknown,status=200)=>route.fulfill({json,status});
    if(post)w.requests.push({path,data});
    if(path==='/status'){
      const snapshot=JSON.parse(JSON.stringify(status()));
      const before=w.beforeStatus;await before?.();
      return w.statusFail?send({detail:'Status unavailable'},503):send(snapshot);
    }
    if(path==='/setup/status')return send(setup());
    if(path==='/preview'){
      const options=data.options,gpu=options.gpu_layers!=='0',directory=gpu?cwd:'C:\\LMDash Assets\\cpu';
      const target=f.models.find(model=>model.id===data.model_id);
      const flags=gpu?['--fit','off','--device',`Vulkan${w.workspace.gpu.devices.findIndex(d=>d.id===w.workspace.gpu.selected?.id)}`,'--split-mode','none']:['--device','none','--no-kv-offload','--no-op-offload'];
      for(const [key,flag] of Object.entries({temperature:'--temp',top_k:'--top-k',top_p:'--top-p',min_p:'--min-p',repeat_penalty:'--repeat-penalty',cache_k:'-ctk',cache_v:'-ctv',reasoning:'--reasoning',reasoning_effort:'--reasoning-effort',reasoning_budget:'--reasoning-budget'})){
        if(options[key]!=null)flags.push(flag,String(options[key]));
      }
      if(options.mtp)flags.push('--spec-type','draft-mtp','--spec-draft-n-max',String(options.draft_max));
      return send({command_format:'argv',argv:[`${directory}\\llama-server.exe`,'-m',target?.path,'--alias',options.alias,'-c',String(options.context),
        '--port',String(options.port),'--host','127.0.0.1',...(options.projector?['--mmproj',options.projector]:['--no-mmproj']),'--offline','-ngl',options.gpu_layers,...flags],working_directory:directory,review_id:w.reviewId});
    }
    if(path==='/launch'){
      const old=f.run, gpu=data.options.gpu_layers!=='0';
      f.run={...idle,managed:true,state:'ready',run_id:`windows-${++serial}`,name:data.options.alias,port:data.options.port,configuration:{model_id:data.model_id,preset_id:data.preset_id,options:data.options},...{mode:gpu?'vulkan':'cpu',actual_context:1024,device:gpu?w.workspace.gpu.selected?.name:undefined,device_key:gpu?w.workspace.gpu.selected?.key:undefined,full_offload:gpu&&data.options.gpu_layers==='all',placed_layers:data.options.gpu_layers==='all'?25:Number(data.options.gpu_layers),total_layers:25}};
      if(w.failNext&&old.managed){
        w.failNext=false;restoreRun=old;
        f.run={...f.run,managed:false,state:'failed',detail:'Replacement did not load.',...{full_offload:false},previous:{name:old.name!,port:old.port!,engine:'llama.cpp',mode:'vulkan',device:old.device,device_key:old.device_key}};
      }
      return send(f.run);
    }
    if(path==='/restore'){
      if(data.expected_run_id!==f.run.run_id||!restoreRun)return send({detail:'Run changed'},409);
      f.run={...restoreRun,run_id:`windows-${++serial}`};restoreRun=undefined;
      return send(f.run);
    }
    const prefix=path.replace(/\/(job|download|cancel)$/,'');
    if(path.endsWith('/job'))return send(w.jobs.get(prefix)??null);
    if(path.endsWith('/download')){
      const job={id:'download-1',state:'downloading',total:100,received:30,error:null} as const;
      w.jobs.set(prefix,job);return send(job,202);
    }
    if(path.endsWith('/cancel')){
      const job=w.jobs.get(prefix);
      if(job?.id!==data.job_id)return send({detail:'Download changed'},409);
      w.jobs.set(prefix,{...job!,state:'cancelled'});return send(w.jobs.get(prefix));
    }
    if(path==='/setup/starter/engine'){w.workspace.cpu.state='verified';return send(setup());}
    if(path==='/setup/workspace/gpu/verify'){w.workspace.gpu.state='select_device';return send(setup());}
    if(path==='/setup/workspace/gpu/device'){w.workspace.gpu.selected=w.workspace.gpu.devices.find(d=>d.id===data.device_id)??null;w.workspace.gpu.state='verified';return send(setup());}
    return route.fallback();
  });
  return {f,w};
}
const editor=(page:Page)=>page.getByRole('region',{name:'Launch configuration'});
async function addModel(page:Page){
  const nav=page.getByRole('navigation',{name:'Workspace panels'});
  if(await nav.isVisible())await nav.getByRole('button',{name:'Library'}).click();
  await page.getByRole('button',{name:'Add GGUF',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'Add GGUF'});
  await dialog.getByLabel('GGUF path').fill(modelPath);
  await dialog.getByRole('button',{name:'Add to library'}).click();
  await expect(editor(page).getByLabel('Served alias')).toBeVisible();
}

test('Windows opens imported GGUFs with a saved GPU preset and reviews literal argv',async({page})=>{
  const {w}=await workspaceFixture(page);
  await page.setViewportSize({width:1180,height:900});
  await page.goto('/');await addModel(page);
  const e=editor(page), mode=e.getByLabel('GPU layers');
  await expect(e.getByRole('heading',{name:'Launch workspace'})).toBeVisible();
  await expect(e.getByLabel('Inference engine').locator('option')).toHaveText(['llama.cpp']);
  await expect(mode).toHaveValue('0');
  await expect(mode.locator('option')).toHaveText(['0 (CPU)','all (Vulkan)','Custom']);
  await expect(e.getByLabel('Thinking mode')).toBeVisible();
  const options={reasoning:null,mtp:false,draft_max:2,cache_k:null,cache_v:null,temperature:null,top_k:null,top_p:null,min_p:null,repeat_penalty:null,projector:'',alias:'imported local',context:3072,port:8241,gpu_layers:'all'};
  await e.getByLabel('Served alias').fill(options.alias);
  await e.getByLabel('Context length').fill(String(options.context));
  await e.getByLabel('Port',{exact:true}).fill(String(options.port));
  await mode.selectOption('all');
  await e.getByRole('button',{name:'Save As'}).click();
  await page.getByLabel('Preset name').fill('Imported Vulkan');
  await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(e.getByLabel('Saved preset')).toHaveValue('saved');
  expect(w.requests.find(p=>p.path==='/presets/added')?.data).toEqual({name:'Imported Vulkan',options});
  await page.reload();
  await expect(mode).toHaveValue('all');
  const modeFits=await mode.evaluate(select=>{
    const element=select as HTMLSelectElement,css=getComputedStyle(element);
    const measure=document.createElement('canvas').getContext('2d')!;
    measure.font=`${css.fontSize} ${css.fontFamily}`;
    return element.clientWidth-parseFloat(css.paddingLeft)-parseFloat(css.paddingRight)>=measure.measureText(element.selectedOptions[0].text).width;
  });
  expect(modeFits).toBe(true);
  await expect(e.getByText('Each array element is one argument. This is not a terminal command.')).toBeVisible();
  await expect(e.locator('.command code')).toHaveText(cwd);
  expect(JSON.parse((await e.locator('.command pre').textContent())!)).toEqual(argv);
  await expect(e.getByRole('button',{name:'Copy command'})).toHaveCount(0);
  expect(w.requests.filter(p=>p.path==='/launch'||p.path.startsWith('/setup/'))).toEqual([]);
  await e.getByRole('button',{name:'Launch model'}).click();
  await expect(page.getByRole('region',{name:'Active runtime'})).toContainText('Full layer offload');
  expect(w.requests.filter(p=>p.path==='/launch').map(p=>p.data)).toEqual([{
    model_id:'added',engine:'llama.cpp',options,preset_id:'saved',expected_run_id:null,review_id:reviewId,
  }]);
  expect(w.requests.filter(p=>p.path==='/preview').at(-1)?.data).toEqual({model_id:'added',engine:'llama.cpp',options});
});

test('Windows verifies only the CPU engine, without changing the draft or requiring the starter GGUF',async({page})=>{
  const {w}=await workspaceFixture(page);
  w.workspace.cpu.state='missing';
  await page.setViewportSize({width:390,height:844});
  await page.goto('/');await addModel(page);
  const e=editor(page),alias=e.getByLabel('Served alias'), launch=e.getByRole('button',{name:'Launch model'});
  const download=e.getByRole('button',{name:'Download CPU engine'});
  await alias.fill('keyboard draft');
  await expect(launch).toBeDisabled();
  await expect(e.locator('.command')).toHaveCount(0);
  expect(w.requests.filter(p=>p.path.startsWith('/setup/'))).toEqual([]);
  await expect(download).toBeEnabled();await download.press('Enter');
  const cancel=e.getByRole('button',{name:'Cancel CPU engine download'});
  await expect(cancel).toBeEnabled();await expect(cancel).toBeFocused();await cancel.press('Enter');
  await expect(download).toBeEnabled();await download.press('Enter');
  await expect(cancel).toBeEnabled();
  w.workspace.cpu.state='unchecked';
  w.jobs.set('/setup/starter',{id:'download-1',state:'complete',received:100,total:100,error:null});
  const verify=e.getByRole('button',{name:'Verify CPU engine'});
  await expect(verify).toBeEnabled();await verify.press('Enter');
  await expect(launch).toBeEnabled();
  await expect(verify).toBeFocused();await expect(alias).toHaveValue('keyboard draft');
  expect(w.requests.filter(p=>p.path.startsWith('/setup/'))).toEqual([
    {path:'/setup/starter/download',data:{asset_ids:['llama-cpu']}},{path:'/setup/starter/cancel',data:{job_id:'download-1'}},
    {path:'/setup/starter/download',data:{asset_ids:['llama-cpu']}},{path:'/setup/starter/engine',data:{}},
  ]);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('Windows Vulkan no-device state preserves the preset and verification selects a session device',async({page})=>{
  const {w}=await workspaceFixture(page);
  Object.assign(w.workspace.gpu,{state:'no_device',detail:'No usable hardware Vulkan device was found.',selected:null});
  await page.goto('/');await addModel(page);
  const e=editor(page),mode=e.getByLabel('GPU layers'), launch=e.getByRole('button',{name:'Launch model'});
  await mode.selectOption('all');
  await expect(e.getByText('No usable hardware Vulkan device was found.')).toBeVisible();
  await expect(launch).toBeDisabled();
  await expect(e.locator('.command')).toHaveCount(0);
  const alias=e.getByLabel('Served alias');await alias.fill('draft survives');
  await e.getByRole('button',{name:'Verify GPU engine'}).click();
  const choose=e.getByLabel('Vulkan device');await choose.selectOption(otherDevice.id);
  await e.getByRole('button',{name:'Use selected device'}).click();
  await expect(launch).toBeEnabled();await expect(alias).toHaveValue('draft survives');
  expect(w.requests.filter(p=>p.path.startsWith('/setup/'))).toEqual([
    {path:'/setup/workspace/gpu/verify',data:{}},{path:'/setup/workspace/gpu/device',data:{device_id:otherDevice.id}},
  ]);
  expect(w.requests.filter(p=>p.path==='/launch')).toEqual([]);
});

test('Windows Vulkan download and cancellation are independent of the CPU starter',async({page})=>{
  const {w}=await workspaceFixture(page);
  w.workspace.gpu.state='missing';w.workspace.gpu.selected=null;
  await page.goto('/');await addModel(page);
  const e=editor(page);
  await e.getByLabel('GPU layers').selectOption('all');
  await e.getByRole('button',{name:'Download GPU engine'}).click();
  await expect(e.getByText('Downloading: 30 / 100 bytes')).toBeVisible();
  await e.getByRole('button',{name:'Cancel GPU engine download'}).click();
  await expect(e.getByRole('button',{name:'Download GPU engine'})).toBeEnabled();
  await expect(e.getByRole('button',{name:'Launch model'})).toBeDisabled();
  expect(w.requests.filter(p=>p.path.startsWith('/setup/'))).toEqual([
    {path:'/setup/workspace/gpu/download',data:{}},{path:'/setup/workspace/gpu/cancel',data:{job_id:'download-1'}},
  ]);
});

test('Windows confirms CPU/Vulkan switches, restores a settled GPU run, and stops by exact ID',async({page})=>{
  const {f,w}=await workspaceFixture(page);
  // Keep the Dashboard's 2.5s background status poll out of this lifecycle
  // sequence. The separate held-status test exercises the real poll race.
  await page.addInitScript(()=>{
    const browser:Window=window;
    const set=browser.setTimeout.bind(browser);
    browser.setTimeout=(handler,delay,...args)=>set(handler,delay===2500?60_000:delay,...args);
  });
  f.models.push({...large});
  await page.goto('/');await addModel(page);
  const e=editor(page),mode=e.getByLabel('GPU layers'), runtime=page.getByRole('region',{name:'Active runtime'});
  const switchModel=e.getByRole('button',{name:'Switch model'}), confirm=page.getByRole('button',{name:'Confirm switch'});
  await e.getByRole('button',{name:'Launch model'}).click();
  await expect(runtime.getByText('CPU · Actual context: 1024',{exact:true})).toBeVisible();
  await mode.selectOption('all');
  await switchModel.click();
  await expect(page.getByRole('dialog')).toContainText('GPU (Vulkan)');
  await expect(page.getByRole('dialog').getByRole('heading',{name:'Exact launch arguments'})).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(switchModel).toBeFocused();
  expect(w.requests.filter(p=>p.path==='/launch')).toHaveLength(1);
  await switchModel.click();await confirm.click();
  await expect(runtime).toContainText('Full layer offload');

  await page.getByRole('button',{name:new RegExp(`^${large.name}`)}).first().click();
  await expect(mode).toHaveValue('all');
  w.failNext=true;
  await switchModel.click();await confirm.click();
  await expect(runtime).toContainText('Replacement did not load.');
  await expect(runtime).not.toContainText('Full layer offload');
  await expect(runtime.getByRole('button',{name:'Stop model'})).toHaveCount(0);
  await page.getByRole('button',{name:'Restore previous configuration',exact:true}).click();
  const restore=page.getByRole('dialog',{name:'Restore previous configuration?'});
  await expect(restore).toContainText(device.name);
  await restore.getByRole('button',{name:'Confirm restore'}).click();
  await expect(runtime).toContainText('Full layer offload');
  await switchModel.click();await confirm.click();
  await expect(runtime.getByRole('heading',{name:'local-large'})).toBeVisible();
  await expect(runtime).toContainText('Full layer offload');
  await mode.selectOption('0');
  await switchModel.click();await confirm.click();
  await expect(runtime.getByText('CPU · Actual context: 1024',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Stop model'}).click();
  await page.getByRole('button',{name:'Confirm stop'}).click();
  await expect(runtime).toContainText('No model running');
  expect(w.requests.filter(p=>p.path==='/launch').map(({data})=>[data.model_id,data.options.gpu_layers,data.expected_run_id,data.review_id])).toEqual([
    ['added','0',null,reviewId],['added','all','windows-1',reviewId],['large','all','windows-2',reviewId],['large','all','windows-4',reviewId],['large','0','windows-5',reviewId],
  ]);
  expect(w.requests.filter(p=>p.path==='/restore'||p.path==='/stop')).toEqual([
    {path:'/restore',data:{expected_run_id:'windows-3'}},{path:'/stop',data:{expected_run_id:'windows-6'}},
  ]);
});

for(const stale of ['run','device','review','status'] as const){
  test(`Windows rejects a stale ${stale} after switch confirmation`,async({page})=>{
    const {f,w}=await workspaceFixture(page);
    await page.goto('/');await addModel(page);
    const e=editor(page);
    await e.getByRole('button',{name:'Launch model'}).click();
    await e.getByLabel('GPU layers').selectOption('all');
    await e.getByRole('button',{name:'Switch model'}).click();
    const confirm=page.getByRole('button',{name:'Confirm switch'});
    await expect(confirm).toBeEnabled();
    if(stale==='run')f.run={...f.run,run_id:'different-run'};
    if(stale==='device')w.workspace.gpu.selected=otherDevice;
    if(stale==='review')w.reviewId='b'.repeat(64);
    if(stale==='status')w.statusFail=true;
    await confirm.click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.getByRole('alert').first()).toContainText(stale==='run'?'active run changed':stale==='status'?'Status unavailable':'launch review changed');
    expect(w.requests.filter(p=>p.path==='/launch')).toHaveLength(1);
  });
}

test('Windows discards a held confirmation status when a newer poll changes the device',async({page})=>{
  const {w}=await workspaceFixture(page);
  await page.goto('/');await addModel(page);
  const e=editor(page);
  await e.getByRole('button',{name:'Launch model'}).click();
  await e.getByLabel('GPU layers').selectOption('all');
  await e.getByRole('button',{name:'Switch model'}).click();
  const confirm=page.getByRole('button',{name:'Confirm switch'});
  await expect(confirm).toBeEnabled();
  let release!:()=>void;
  const held=new Promise<void>(resolve=>{release=resolve;});
  let arrived!:()=>void;
  const entered=new Promise<void>(resolve=>{arrived=resolve;});
  w.beforeStatus=async()=>{w.beforeStatus=undefined;arrived();await held;};
  await confirm.click();await entered;
  try{
    w.workspace.gpu.selected=otherDevice;
    await page.waitForResponse(r=>r.url().endsWith('/api/status')&&r.ok());
  }finally{release();}
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByRole('alert').first()).toContainText(/newer status check|launch review changed/);
  expect(w.requests.filter(p=>p.path==='/launch')).toHaveLength(1);
});

test('Windows leaves the edited preset and keyboard focus intact when leaving Setup and polling',async({page})=>{
  const {w}=await workspaceFixture(page);
  w.workspace.gpu.state='unchecked';
  await page.setViewportSize({width:390,height:844});
  await page.goto('/');await addModel(page);
  const e=editor(page),alias=e.getByLabel('Served alias'), mode=e.getByLabel('GPU layers');
  await mode.selectOption('all');await alias.fill('keep this draft');
  await e.getByRole('button',{name:'Save As'}).click();
  await page.getByLabel('Preset name').fill('GPU after verification');
  await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(e.getByLabel('Saved preset')).toHaveValue('saved');
  await alias.fill('unsaved alias');
  await page.getByRole('button',{name:'Get started',exact:true}).click();
  const open=page.getByRole('button',{name:'Open Launch Workspace'});
  await expect(open).toBeEnabled();await open.press('Enter');
  await expect(e).toBeFocused();await expect(alias).toHaveValue('unsaved alias');await expect(mode).toHaveValue('all');
  await expect(e.getByLabel('Saved preset')).toHaveValue('saved');
  await alias.focus();
  await page.waitForResponse(r=>r.url().endsWith('/api/status')&&r.ok());
  await expect(alias).toBeFocused();await expect(alias).toHaveValue('unsaved alias');
  expect(w.requests.filter(p=>p.path==='/launch'||p.path.startsWith('/setup/'))).toEqual([]);
});

// Compare the ordered accessibility tree, including disabled/checked states. Only
// these exact deltas are native. Do not filter out whole sections or unknown roles.
for(const placement of ['0','12'])test(`verified workspace inventory matches across platforms: ${placement}`,async({page,context},info)=>{
  const gpu=placement!=='0';
  async function inventory(target:Page,windows:boolean){
    const session=windows?await workspaceFixture(target):null;
    if(session)Object.assign(session.w.workspace.cpu.features,{mtp:true,reasoning_effort:true});
    const f=session?.f??await fixture(target);
    Object.assign(f.engine,{basic:true,default_port:8080});
    f.models.splice(0,f.models.length,{...large,projectors:['/fixtures/models/vision.gguf']});
    delete f.presets.large;
    await target.setViewportSize({width:1920,height:2400});
    await target.goto('/');
    const e=editor(target), layers=e.getByLabel('GPU layers',{exact:true});
    await expect(layers).toHaveValue('0');
    if(windows&&gpu){
      await layers.selectOption('custom');
      await e.getByLabel('Layer count').fill(placement);
    }else if(!windows)await layers.fill(placement);
    await e.getByRole('switch',{name:'MTP'}).check();
    await expect(e.getByRole('button',{name:windows?'Copy arguments':'Copy command'})).toBeEnabled();
    await expect(e.getByRole('button',{name:'Launch model'})).toBeEnabled();
    if(process.env.LMDASH_PARITY_SCREENSHOTS==='1' && gpu){
      expect(await e.locator('.editor-scroll').evaluate(n=>n.scrollHeight<=n.clientHeight)).toBe(true);
      await e.screenshot({path:info.outputPath(windows?'windows.png':'linux.png')});
    }
    return (await e.ariaSnapshot()).split('\n').map(row=>row.trim())
      .filter(row=>/^- [a-z]+ "/.test(row));
  }
  const linux=await inventory(page,false);
  const windows=await inventory(await context.newPage(),true);
  const native=gpu?[
    '- region "llama.cpp GPU engine (Vulkan)":','- heading "llama.cpp GPU engine (Vulkan)" [level=3]',
    '- button "Verify GPU engine"','- combobox "Vulkan device":','- option "Choose a device" [disabled]',
    '- option "Fixture Vulkan GPU" [selected]','- option "Other Vulkan GPU"','- button "Use selected device" [disabled]',
  ]:[
    '- region "llama.cpp CPU engine":','- heading "llama.cpp CPU engine" [level=3]','- button "Verify CPU engine" [disabled]',
  ];
  const replacements:Record<string,string[]>={
    // Unqualified prepared engines are absent from the Windows catalog.
    '- option "Strata"':[], '- option "Maya"':[],
    [`- textbox "GPU layers": "${placement}"`]:[
      '- combobox "GPU layers":',`- option "0 (CPU)"${gpu?'':' [selected]'}`,'- option "all (Vulkan)"',
      `- option "Custom"${gpu?' [selected]':''}`,...(gpu?['- textbox "Layer count":']:[]),
    ],
    '- group "Sampling & token limits":':[...native,'- group "Sampling & token limits":'],
    '- heading "Exact command" [level=3]':['- heading "Exact launch arguments" [level=3]'],
    '- button "Copy command"':['- button "Copy arguments"'],
  };
  expect(windows).toEqual(linux.flatMap(row=>replacements[row]??[row]));
});

for(const platform of ['Windows','Linux'])test(`${platform} uses the shared llama.cpp workspace`, async ({page}) => {
  if(platform==='Windows')await workspaceFixture(page);
  else {const f=await fixture(page); f.models.length=0;Object.assign(f.engine,{basic:true,default_port:8080});}
  await page.goto('/');
  await addModel(page);
  const e = editor(page);
  for (const name of ['Launch workspace', 'Launch preset', 'Common overrides', 'Advanced settings']) {
    await expect(e.getByRole('heading', {name, exact: true})).toBeVisible();
  }
  await expect(e.getByText('Preset settings', {exact: true})).toHaveCount(0);
  await expect(e.locator('fieldset legend')).toHaveText(['Server','Memory & offload','Sampling & token limits']);
  await expect(e.locator('input,select').filter({visible:true})).toHaveCount(21); // 19 settings + preset and engine
  await expect(e.getByRole('switch',{name:'DFlash'})).toBeVisible();
  await expect(e.getByLabel('Inference engine',{exact:true})).toBeVisible();
  await expect(e.getByRole('switch', {name: 'MTP'})).toBeVisible();
  for (const name of ['Context length', 'Thinking mode', 'Default reasoning effort',
    'Vision projector', 'Served alias', 'Port', 'Key cache', 'Value cache', 'GPU layers',
    'Draft maximum', 'Temperature', 'Top K', 'Top P', 'Min P', 'Repeat penalty',
    'Reasoning budget (optional)']) {
    await expect(e.getByLabel(name, {exact: true})).toHaveCount(1);
    await expect(e.getByLabel(name, {exact: true})).toBeVisible();
  }
});

test('Windows saves advanced values, previews once and copies the literal arguments',async({page})=>{
  await page.context().grantPermissions(['clipboard-read','clipboard-write']);
  const {w}=await workspaceFixture(page);
  await page.goto('/');await addModel(page);
  const e=editor(page), preview=e.locator('.command pre');
  await expect(preview).toBeVisible();
  w.requests.length=0;
  await e.getByLabel('Temperature').fill('0');
  await expect(preview).toContainText('--temp');
  await e.getByRole('button',{name:'Copy arguments'}).click();
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toEqual(await preview.textContent());
  expect(w.requests.map(r=>r.path)).toEqual(['/preview']);
  await e.getByRole('button',{name:'Save As'}).click();
  await page.getByLabel('Preset name').fill('Deterministic');
  await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(e.getByLabel('Saved preset')).toHaveValue('saved');
  await page.reload();await expect(e.getByLabel('Temperature')).toHaveValue('0');
  await e.getByRole('button',{name:'Launch model'}).click();
  await expect(e.getByRole('button',{name:'Switch model'})).toBeDisabled();
  await e.getByLabel('Temperature').fill('');
  await expect(e.getByText('Modified')).toBeVisible();
  await e.getByRole('button',{name:'Save',exact:true}).click();
  await expect(e.getByRole('button',{name:'Switch model'})).toBeEnabled();
  expect(w.requests.filter(r=>r.path==='/launch').map(r=>r.data.options.temperature)).toEqual([0]);
});

for(const capable of ['cpu','gpu'] as const)test(`Windows uses only verified ${capable} MTP and effort evidence`,async({page})=>{
  const {f,w}=await workspaceFixture(page);f.models.push({...large});
  for(const mode of ['cpu','gpu'] as const)w.workspace[mode].features={mtp:mode===capable,reasoning_effort:mode===capable};
  if(capable==='gpu')w.workspace.cpu.state='missing';
  await page.goto('/');const e=editor(page), layers=e.getByLabel('GPU layers');
  await layers.selectOption(capable==='gpu'?'all':'0');
  const mtp=e.getByRole('switch',{name:'MTP'}),draft=e.getByLabel('Draft maximum'),effort=e.getByLabel('Default reasoning effort');
  await expect(draft).toBeDisabled();await mtp.check();await draft.fill('6');
  await e.getByLabel('Thinking mode').selectOption('auto');await effort.selectOption('low');
  await expect(e.locator('.command pre')).toContainText('--spec-draft-n-max');
  await layers.selectOption(capable==='gpu'?'0':'all');
  await expect(e.locator('.command')).toHaveCount(0);await expect(mtp).toBeChecked();
  await expect(e.getByRole('option',{name:'Unavailable: low'})).toHaveCount(1);
  await mtp.uncheck();await expect(draft).toBeDisabled();await expect(draft).toHaveValue('6');
  await e.getByLabel('Thinking mode').selectOption('off');await expect(effort).toHaveValue('');
  await expect(mtp).toBeDisabled();
  await layers.selectOption(capable==='gpu'?'all':'0');
  await expect(e.locator('.command pre')).toContainText('--reasoning');
  await expect(e.locator('.command pre')).not.toContainText('--spec-');
});

test('Custom layer count stays a draft until valid, uses Vulkan and shows actual placement',async({page})=>{
  const {w}=await workspaceFixture(page);w.workspace.cpu.state='missing';
  await page.goto('/');await addModel(page);
  const e=editor(page), mode=e.getByLabel('GPU layers'), count=e.getByLabel('Layer count');
  await expect(mode.locator('option')).toHaveText(['0 (CPU)','all (Vulkan)','Custom']);
  await mode.selectOption('custom');await expect(count).toHaveValue('');
  for(const invalid of ['01','0','10000','1.2','']){
    await count.fill(invalid);await expect(e.getByRole('button',{name:'Launch model'})).toBeDisabled();
  }
  expect(w.requests.map(r=>r.path)).toEqual(['/library/add']);
  await count.fill('12');await expect(e.locator('.command pre')).toContainText('Vulkan0');
  await e.getByRole('button',{name:'Save As'}).click();await page.getByLabel('Preset name').fill('Partial');
  await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(e.getByLabel('Saved preset')).toHaveValue('saved');await page.reload();
  await expect(count).toHaveValue('12');await e.getByRole('button',{name:'Launch model'}).click();
  await expect(page.getByRole('region',{name:'Active runtime'})).toContainText('Fixture Vulkan GPU · 12/25 layers');
  await expect(page.getByRole('region',{name:'Active runtime'})).toContainText('Actual context: 1024');
  expect(w.requests.find(r=>r.path==='/launch')?.data.options.gpu_layers).toBe('12');
  await count.fill('13');await e.getByRole('button',{name:'Switch model'}).click();
  await expect(page.getByRole('dialog')).toContainText('13 layers');
  await expect(e.getByLabel('Top K')).toBeDisabled();
});

test('Windows refreshes projector siblings without attaching one or resetting edits',async({page})=>{
  const {f}=await workspaceFixture(page);
  const path='C:\\My Models\\vision λ.gguf';
  let choices=[path];
  await page.route('**/api/library/added/refresh',r=>{f.models[0].projectors=choices;return r.fulfill({json:{}});});
  await page.goto('/');await addModel(page);
  const e=editor(page),projector=e.getByLabel('Vision projector'),refresh=e.getByRole('button',{name:'Refresh projectors'});
  await e.getByLabel('Min P').fill('0');await refresh.click();
  await expect(projector.locator('option')).toHaveText(['None (text only)','vision λ.gguf']);
  await expect(projector).toHaveValue('');await projector.selectOption(path);
  await expect(e.locator('.command pre')).toContainText('--mmproj');
  choices=[];await refresh.click();
  await expect(projector.locator('option:checked')).toHaveText('Unavailable: vision λ.gguf');
  await expect(e.getByRole('button',{name:'Launch model'})).toBeDisabled();
  await projector.selectOption('');await expect(e.locator('.command pre')).toContainText('--no-mmproj');
  await expect(e.getByLabel('Min P')).toHaveValue('0');
});

test('Windows reopens the selected ID, rejects a dropped default and preserves edits during Save',async({page})=>{
  const {f,w}=await workspaceFixture(page);f.models.push({...large});
  await page.goto('/');const e=editor(page),temp=e.getByLabel('Temperature'),select=e.getByLabel('Saved preset');
  await temp.fill('0');await e.getByRole('button',{name:'Save As'}).click();
  await page.getByLabel('Preset name').fill('Zero');await page.getByRole('button',{name:'Save as new preset'}).click();
  await expect(select).toHaveValue('saved');await page.reload();await expect(select).toHaveValue('saved');
  await expect(temp).toHaveValue('0');await temp.fill('');
  let drop=true;
  await page.route('**/api/presets/large',async r=>{
    const rows=structuredClone(f.presets.large);
    if(drop)Reflect.deleteProperty(rows.find(row=>row.id==='saved')!.options,'temperature');
    await r.fulfill({json:{presets:rows}});
  });
  const save=e.getByRole('button',{name:'Save',exact:true});await save.click();
  await expect(e.getByRole('alert')).toContainText('Could not verify');await expect(e.getByText('Modified')).toBeVisible();
  drop=false;
  let release!:()=>void;const gate=new Promise<void>(resolve=>release=resolve);
  await page.route('**/api/presets/large/saved',async route=>{await gate;await route.fallback();});
  await save.click();await expect(save).toBeDisabled();await temp.fill('0.5');release();
  await expect(save).toBeEnabled();await expect(temp).toHaveValue('0.5');
  await save.click();await expect(select).toBeEnabled();await expect(save).toBeDisabled();
  await select.selectOption('std');await page.reload();await expect(select).toHaveValue('std');
  expect(w.requests.some(r=>r.path==='/launch')).toBe(false);
});

for(const width of [1920,1180,390])test(`Windows fields and launch bar fit at ${width}×720`,async({page})=>{
  await page.setViewportSize({width,height:720});await workspaceFixture(page);await page.goto('/');await addModel(page);
  const e=editor(page);await e.getByLabel('GPU layers').selectOption('all');
  await e.getByLabel('Thinking mode').selectOption('auto');
  const launch=e.getByRole('button',{name:'Launch model'});await expect(launch).toBeEnabled();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);
  const clipped=await e.locator('select').evaluateAll(selects=>selects.filter(node=>{
    const s=node as HTMLSelectElement,style=getComputedStyle(s),ctx=document.createElement('canvas').getContext('2d')!;
    ctx.font=`${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    return s.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight)<ctx.measureText(s.selectedOptions[0].text).width;
  }).map(s=>s.getAttribute('aria-label')||s.closest('label')?.firstChild?.textContent));
  expect(clipped).toEqual([]);
  await e.getByLabel('Repeat penalty').focus();await page.keyboard.press('Tab');
  await expect(e.getByLabel('Reasoning budget (optional)')).toBeFocused();
  if(width<1180)await launch.scrollIntoViewIfNeeded();
  await expect(launch).toBeInViewport({ratio:1});
});

test('Windows rejects invalid drafts without review and keeps the last valid draft on a failed copy',async({page})=>{
  const {w}=await workspaceFixture(page);await page.goto('/');await addModel(page);
  const e=editor(page),preview=e.locator('.command pre');await expect(preview).toBeVisible();
  await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{value:{writeText:async()=>{throw Error('denied');}}}));
  await e.getByRole('button',{name:'Copy arguments'}).click();await expect(e.getByRole('alert')).toContainText('Clipboard unavailable');
  w.requests.length=0;
  for(const [label,value] of [['Top P','1.1'],['Top K','0.5'],['Repeat penalty','11'],['Temperature','-1']]){
    const field=e.getByLabel(label,{exact:true});await field.fill(value);
    await expect(e.getByRole('button',{name:'Launch model'})).toBeDisabled();
    await expect(e.locator('.block-reason')).toContainText(label);await field.fill('');
  }
  expect(w.requests.some(r=>r.path==='/preview'&&[1.1,0.5,11,-1].some(v=>Object.values(r.data.options).includes(v)))).toBe(false);
});

test('Windows requires confirmation for a device-only switch between same-name GPUs',async({page})=>{
  const {w}=await workspaceFixture(page);
  w.workspace.gpu.devices=[device,{...otherDevice,name:device.name}];
  await page.goto('/');await addModel(page);
  const e=editor(page), picker=e.getByLabel('Vulkan device'), preview=e.locator('.command pre');
  await e.getByLabel('GPU layers').selectOption('all');
  await e.getByRole('button',{name:'Launch model'}).click();
  const next=e.getByRole('button',{name:'Switch model'});
  await expect(next).toBeDisabled();await expect(preview).toContainText('Vulkan0');
  await picker.selectOption(otherDevice.id);
  await expect(preview).toHaveCount(0);await expect(next).toBeDisabled();
  await expect(picker.locator('option:checked')).toContainText('16384 MiB');
  await e.getByRole('button',{name:'Use selected device'}).click();
  await expect(preview).toContainText('Vulkan1');await expect(next).toBeEnabled();
  const launches=()=>w.requests.filter(r=>r.path==='/launch').map(r=>r.data);
  expect(launches()).toHaveLength(1);
  await next.click();await expect(page.getByRole('dialog')).toContainText('Vulkan1');
  await page.getByRole('button',{name:'Confirm switch'}).click();
  await expect(next).toBeDisabled();await expect(preview).toContainText('Vulkan1');
  await expect.poll(launches).toHaveLength(2);
  expect(launches()[1]).toEqual({...launches()[0],expected_run_id:'windows-1'});
});

test('Windows refuses ambiguous GPU records during device confirmation and review',async({page})=>{
  const {w}=await workspaceFixture(page);
  await page.goto('/');await addModel(page);
  const e=editor(page), picker=e.getByLabel('Vulkan device');
  await e.getByLabel('GPU layers').selectOption('all');
  await picker.selectOption(otherDevice.id);
  w.workspace.gpu.devices.push({...device,id:otherDevice.id});
  await e.getByRole('button',{name:'Use selected device'}).click();
  await expect(e.getByRole('alert')).toContainText('device list changed');
  expect(w.requests.filter(r=>r.path.endsWith('/device'))).toEqual([]);
  await expect(picker).toHaveCount(0);
  await expect(e.getByRole('button',{name:'Launch model'})).toBeDisabled();
});

for(const [kind,devices] of Object.entries({notArray:{},empty:[],invalid:[device,null],duplicate:[device,device],
  ambiguous:[device,{...otherDevice,name:device.name,total_mib:device.total_mib}],mismatch:[{...device,key:'new'}]})){
  test(`Windows fails closed on ${kind} Vulkan devices`,async({page})=>{
    const {w}=await workspaceFixture(page); Object.assign(w.workspace.gpu,{devices});
    await page.goto('/');await addModel(page);
    const e=editor(page);await e.getByLabel('GPU layers').selectOption('all');
    await expect(e.getByRole('button',{name:'Verify GPU engine'})).toBeEnabled();
    await expect(e.getByLabel('Vulkan device')).toHaveCount(0);
    await expect(e.locator('.block-reason')).toContainText('verify');
    await expect(e.getByRole('button',{name:'Launch model'})).toBeDisabled();
    expect(w.requests.filter(r=>r.path==='/preview'&&r.data.options.gpu_layers==='all')).toEqual([]);
  });
}

for(const platform of ['Linux','Windows'])test(`${platform} submits all 18 settings and restores defaults on the same preset`,async({page})=>{
  const windows=platform==='Windows';
  const session=windows?await workspaceFixture(page):null;
  const f=session?.f??await fixture(page);
  const projector='C:\\My Models\\vision λ.gguf';
  f.models.splice(0,f.models.length,{...large,projectors:[projector]});
  Object.assign(f.engine,{basic:true,default_port:8080,webui:true});
  if(session)Object.assign(session.w.workspace.gpu.features,{webui:true});
  delete f.presets.large;
  const requests=(path:string)=>session?session.w.requests.filter(r=>r.path===path).map(r=>r.data):f.posts.filter(r=>r.url===path).map(r=>r.data);
  await page.goto('/');
  const e=editor(page),field=(name:string)=>e.getByLabel(name,{exact:true});
  const layers=field('GPU layers'),mtp=e.getByRole('switch',{name:'MTP'}),preset=field('Saved preset');
  const defaults={alias:large.name,context:2048,port:8080,gpu_layers:'0',reasoning:null,mtp:false,draft_max:2,
    projector:'',cache_k:null,cache_v:null,temperature:null,top_k:null,top_p:null,min_p:null,repeat_penalty:null};
  const advanced={webui:true,alias:'Local λ',context:4096,port:8448,gpu_layers:'12',reasoning:'auto',reasoning_effort:'low',mtp:true,
    draft_max:6,projector,cache_k:'f16',cache_v:'f16',temperature:0,top_k:0,top_p:0.8,min_p:0.05,repeat_penalty:1.1,reasoning_budget:0};
  await expect.poll(()=>requests('/preview').at(-1)?.options).toEqual(defaults);
  if(windows){await layers.selectOption('custom');await field('Layer count').fill('12');}else await layers.fill('12');
  await field('Thinking mode').selectOption('auto');await field('Default reasoning effort').selectOption('low');
  const webui=e.getByRole('switch',{name:'llama.cpp WebUI'});
  await expect(webui).not.toBeChecked();await webui.check();
  await mtp.check();await field('Vision projector').selectOption(projector);
  for(const cache of ['Key cache','Value cache'])await field(cache).selectOption('f16');
  const numbers={'Temperature':'0','Top K':'0','Top P':'0.8','Min P':'0.05','Repeat penalty':'1.1','Reasoning budget (optional)':'0'};
  for(const [name,value] of Object.entries({...numbers,'Draft maximum':'6','Context length':'4096','Port':'8448','Served alias':'Local λ'}))await field(name).fill(value);
  await e.getByRole('button',{name:'Save As'}).click();await page.getByLabel('Preset name').fill('Full options');
  await page.getByRole('button',{name:'Save as new preset'}).click();await expect(preset).toHaveValue('saved');
  expect(requests('/presets/large').at(-1)?.options).toEqual(advanced);
  await page.reload();await expect(preset).toHaveValue('saved');
  await expect.poll(()=>requests('/preview').at(-1)?.options).toEqual(advanced);
  await e.getByRole('button',{name:'Launch model'}).click();
  const next=e.getByRole('button',{name:'Switch model'});await expect(next).toBeDisabled();
  expect(requests('/launch')[0].options).toEqual(advanced);
  const chat=page.getByRole('link',{name:'Open chat'});
  if(!windows){await expect(chat).toHaveCount(0);f.run.state='ready';}
  await expect(chat).toHaveAttribute('href','http://127.0.0.1:8448/');
  await webui.uncheck();
  await field('Draft maximum').fill('2');await mtp.uncheck();await field('Vision projector').selectOption('');
  for(const name of ['Default reasoning effort','Thinking mode','Key cache','Value cache'])await field(name).selectOption('');
  for(const name of Object.keys(numbers))await field(name).fill('');
  await field('Served alias').fill(large.name);await field('Context length').fill('2048');await field('Port').fill('8080');
  if(windows)await layers.selectOption('0');else await layers.fill('0');
  await e.getByRole('button',{name:'Save',exact:true}).click();await expect(preset).toBeEnabled();
  expect(requests('/presets/large/saved').at(-1)?.options).toEqual(defaults);
  await expect.poll(()=>requests('/preview').at(-1)?.options).toEqual(defaults);
  expect(requests('/launch')).toHaveLength(1);
  await expect(chat).toHaveAttribute('href','http://127.0.0.1:8448/');
  await next.click();await page.getByRole('button',{name:'Confirm switch'}).click();
  await expect.poll(()=>requests('/launch').at(-1)?.options).toEqual(defaults);
  expect(requests('/launch').map(payload=>payload.preset_id)).toEqual(['saved','saved']);
  await expect(chat).toHaveCount(0);
});


test('Windows reviews a folder before saving and scans only on request',async({page})=>{
  await page.setViewportSize({width:390,height:720});
  const f=await fixture(page), path='C:\\Models λ\\'+'A'.repeat(170);let root:string|null=null, scans=0;
  await page.route('**/api/**',async route=>{
    const req=route.request(),url=new URL(req.url()).pathname;
    const caps={...capabilities,scan:capabilities.starter};
    if(url==='/api/status')return route.fulfill({json:{run:idle,services:[],gpu:null,capabilities:caps}});
    if(url==='/api/setup/status')return route.fulfill({json:{version:1,legacy:false,capabilities:caps}});
    if(url==='/api/library')return route.fulfill({json:{models:[],engine:f.engine,root}});
    if(url==='/api/setup/folder'){
      const body=req.postDataJSON();expect(body.path).toBe(path);
      if(body.review_id===reviewId)root=path;
      return route.fulfill({json:{root:path,review_id:reviewId}});
    }
    if(url==='/api/library/scan'){scans++;return route.fulfill({json:{result:{scanned:0,errors:scans===1?['Skipped unreadable file']:[]}}});}
    return route.fallback();
  });
  await page.goto('/');
  await page.getByRole('button',{name:'Library',exact:true}).click();
  await page.getByRole('button',{name:'Set model folder'}).click({timeout:2500});
  await page.getByLabel('Model folder path').fill(path);
  await page.getByRole('button',{name:'Review folder'}).click();
  const dialog=page.getByRole('dialog');
  await expect(dialog).toContainText(path);expect(root).toBeNull();
  expect(await dialog.evaluate(d=>d.scrollWidth-d.clientWidth)).toBeLessThanOrEqual(1);
  await page.getByRole('button',{name:'Save folder'}).click();
  const scan=page.getByRole('button',{name:'Scan folder'});await expect(scan).toBeEnabled();expect(scans).toBe(0);
  await scan.click();await expect(page.getByText(/Skipped unreadable file/)).toBeVisible();expect(scans).toBe(1);
  await scan.click();await expect(page.getByText('Scan complete · 0 indexed')).toBeVisible();
});


test('Windows local engine review does not execute before Verify',async({page})=>{
  const {w}=await workspaceFixture(page);
  Object.assign(w.workspace.cpu,{state:'missing'});
  let imports=0;
  await page.route('**/api/setup/workspace/local',route=>{
    const data=route.request().postDataJSON();expect(data.backend).toBe('cpu');
    if(data.review_id===reviewId){imports++;Object.assign(w.workspace.cpu,{state:'unchecked'});}
    return route.fulfill({json:{review_id:reviewId,directory:data.path,files:['llama-server.exe','ggml.dll'],build:'b13504'}});
  });
  await page.goto('/');await addModel(page);
  await page.getByLabel('GPU layers',{exact:true}).selectOption('0');
  await page.getByText('Use an existing llama.cpp installation').click({timeout:2500});
  await page.getByLabel('Engine folder').fill('C:\\llama');
  await page.getByRole('button',{name:'Review installation'}).click();
  await expect(page.getByText(/ggml.dll/)).toBeVisible();expect(imports).toBe(0);
  await page.getByRole('button',{name:'Import reviewed files'}).click();
  await expect(page.getByRole('button',{name:'Verify CPU engine'})).toBeEnabled();expect(imports).toBe(1);
  expect(w.requests.some(r=>r.path==='/setup/starter/engine')).toBeFalsy();
});

for(const gpu of [false,true])test(`Windows ${gpu?'Vulkan':'CPU'} cache instructions need explicit stopped recovery`,async({page})=>{
  const {w,f}=await workspaceFixture(page);
  const base=gpu?'/setup/workspace/gpu':'/setup/starter';
  const id=gpu?'llama-vulkan':'llama-cpu';
  const folder='C:\\Private cache', name='fixture-engine';
  const engine=gpu?w.workspace.gpu:w.workspace.cpu;
  engine.state='unchecked';
  await page.route(`**/api${base}/${gpu?'verify':'engine'}`,route=>route.fulfill({status:409,json:{detail:'Cached bytes rejected.',recovery:{asset_id:id}}}));
  let checks=0;
  await page.route(`**/api${base}/recovery`,route=>{
    expect(route.request().postDataJSON()).toEqual(gpu?{}:{asset_id:id});
    checks++;return route.fulfill({json:{asset_id:id,folder,name}});
  });
  await page.goto('/');await addModel(page);
  if(gpu)await page.getByLabel('GPU layers',{exact:true}).selectOption('all');
  await editor(page).getByRole('button',{name:`Verify ${gpu?'GPU':'CPU'} engine`}).click();
  await expect(editor(page)).toContainText('Cached bytes rejected.');
  expect(checks).toBe(0);
  const recovery=editor(page).getByRole('button',{name:'Show recovery steps'});
  await expect(recovery).toBeVisible({timeout:1500});
  await recovery.click();
  await expect(editor(page)).toContainText(folder);
  await expect(editor(page)).toContainText(name);
  expect(checks).toBe(1);
  f.run={...idle,managed:true,run_id:'new-run',state:'loading'};
  await expect(editor(page)).not.toContainText(folder);
  expect(checks).toBe(1);
});


test('WebUI follows the verified engine and chat requires fresh ownership',async({page})=>{
  const {f,w}=await workspaceFixture(page);
  Object.assign(w.workspace.cpu.features,{webui:true});
  Object.assign(w.workspace.gpu.features,{webui:false});
  await page.goto('/');await addModel(page);
  const e=editor(page),ui=e.getByRole('switch',{name:'llama.cpp WebUI'});
  await ui.check();await e.getByLabel('GPU layers').selectOption('all');
  await expect(ui).toBeChecked();await expect(e.locator('.command')).toHaveCount(0);
  await expect(e.getByRole('button',{name:'Launch model'})).toBeDisabled();
  await ui.uncheck();await expect(ui).toBeDisabled();
  await e.getByLabel('GPU layers').selectOption('0');await ui.check();
  await e.getByRole('button',{name:'Launch model'}).click();
  const chat=page.getByRole('link',{name:'Open chat'});
  await expect(chat).toBeVisible();await expect(chat).toHaveAttribute('rel','noopener noreferrer');
  w.statusFail=true;await expect(chat).toHaveCount(0);
  w.statusFail=false; f.run.managed=false;
  await page.waitForResponse(r=>r.url().endsWith('/api/status')&&r.ok());
  await expect(chat).toHaveCount(0);
});

test('Windows DFlash follows verified placement and never downgrades saved sampling',async({page})=>{
  const {f,w}=await workspaceFixture(page);
  const path='C:\\My Models\\draft λ.gguf';
  const model={...large,drafters:[{path,variant:'dflash2',max_tokens:8}]};
  f.models.push(model);
  Object.assign(f.engine,{available:true,dflash:true,dflash2:true,draft_sampling:true});
  Object.assign(w.workspace.cpu.features,{dflash:true,dflash2:true,draft_sampling:false});
  Object.assign(w.workspace.gpu.features,{dflash:true,dflash2:true,draft_sampling:true});
  w.workspace.gpu.state='unchecked';
  await page.goto('/');
  const e=editor(page),toggle=e.getByRole('switch',{name:'DFlash'}),layers=e.getByLabel('GPU layers');
  const sampling=e.getByLabel('Draft sampling'),launch=e.getByRole('button',{name:'Launch model'});
  await expect(toggle).toBeDisabled();await expect(toggle).toHaveAccessibleDescription(/Verify/);
  await layers.selectOption('0');await toggle.check();await expect(sampling).toHaveCount(0);
  await expect(launch).toBeEnabled();
  const preview=()=>w.requests.filter(r=>r.path==='/preview').at(-1)?.data.options;
  expect(preview()).toMatchObject({dflash:path,draft_max:7,gpu_layers:'0'});
  expect(preview()).not.toHaveProperty('draft_sampling');
  w.workspace.gpu.state='verified';await page.reload();
  await toggle.check();await expect(sampling).toHaveValue('probabilistic');
  await layers.selectOption('0');await expect(toggle).toBeChecked();await expect(launch).toBeDisabled();
  await expect(e.locator('.command')).toHaveCount(0);await expect(sampling.locator('option:checked')).toContainText('Unavailable');
  await sampling.selectOption('');await expect(launch).toBeEnabled();
  await layers.selectOption('all');await sampling.selectOption('probabilistic');await expect(launch).toBeEnabled();
  expect(preview()).toMatchObject({dflash:path,draft_sampling:'probabilistic',gpu_layers:'all'});
  await launch.click();await expect(e.getByRole('button',{name:'Switch model'})).toBeDisabled();
  expect(w.requests.find(r=>r.path==='/launch')?.data.options).toEqual(preview());
  Object.assign(w.workspace.gpu.features,{dflash2:false});await page.reload();
  await expect(toggle).toBeChecked();await expect(e.locator('.command')).toHaveCount(0);
  await toggle.uncheck();await expect(toggle).toBeDisabled();await expect(e.getByRole('button',{name:'Switch model'})).toBeEnabled();
});
