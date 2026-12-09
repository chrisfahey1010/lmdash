import {expect,test,type Page} from '@playwright/test';
import {fixture,idle,large,windowsCapabilities} from './fixture';
import type {StarterJob} from '../src/api';

const capabilities={...windowsCapabilities,model_launch:{available:true,reason:null,detail:null},starter:{available:true,reason:null,detail:null}};
const device={id:'vk0-token',name:'Fixture Vulkan GPU'};
const otherDevice={id:'vk1-token',name:'Other Vulkan GPU'};
const asset=(id:string)=>({id,filename:`${id}.zip`,url:'https://example.test/release.zip',source_url:'https://example.test/source',revision:'fixture',sha256:'0'.repeat(64),size:100,license:'MIT'});
const modelPath='C:\\My Models\\Imported λ $[x].gguf';
const cwd='C:\\LMDash Assets\\vulkan';
const reviewId='a'.repeat(64);
const argv=[`${cwd}\\llama-server.exe`,'-m',modelPath,'--alias','imported local','-c','3072','--port','8241','--host','127.0.0.1','--no-mmproj','--offline','-ngl','all','--fit','off','--device','Vulkan0','--split-mode','none'];
async function workspaceFixture(page:Page){
  const f=await fixture(page);
  f.models.length=0;
  Object.assign(f.engine,{available:false,basic:true,default_port:8080});
  const w={workspace:{cpu:{state:'verified',asset:asset('llama-cpu')},gpu:{state:'verified',asset:asset('llama-vulkan'),detail:null as string|null,devices:[device,otherDevice],selected:device as typeof device|null}},jobs:new Map<string,StarterJob>(),reviewId,statusFail:false,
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
      const options=data.options,gpu=options.gpu_layers==='all',directory=gpu?cwd:'C:\\LMDash Assets\\cpu';
      const target=f.models.find(model=>model.id===data.model_id);
      const flags=gpu?['--fit','off','--device','Vulkan0','--split-mode','none']:['--device','none','--no-kv-offload','--no-op-offload'];
      return send({command_format:'argv',argv:[`${directory}\\llama-server.exe`,'-m',target?.path,'--alias',options.alias,'-c',String(options.context),
        '--port',String(options.port),'--host','127.0.0.1','--no-mmproj','--offline','-ngl',options.gpu_layers,...flags],working_directory:directory,review_id:w.reviewId});
    }
    if(path==='/launch'){
      const old=f.run, gpu=data.options.gpu_layers==='all';
      f.run={...idle,managed:true,state:'ready',run_id:`windows-${++serial}`,name:data.options.alias,port:data.options.port,configuration:{model_id:data.model_id,preset_id:data.preset_id,options:data.options},...{mode:gpu?'vulkan':'cpu',device:gpu?w.workspace.gpu.selected?.name:undefined,full_offload:gpu}};
      if(w.failNext&&old.managed){
        w.failNext=false;restoreRun=old;
        f.run={...f.run,managed:false,state:'failed',detail:'Replacement did not load.',...{full_offload:false},previous:{name:old.name!,port:old.port!,engine:'llama.cpp',mode:'vulkan',device:w.workspace.gpu.selected?.name}};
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
  const e=editor(page), mode=e.getByLabel('GPU Layers');
  await expect(e.getByRole('heading',{name:'Launch workspace'})).toBeVisible();
  await expect(e.getByLabel('Inference engine').locator('option')).toHaveText(['llama.cpp']);
  await expect(mode).toHaveValue('0');
  await expect(mode.locator('option')).toHaveText(['0 (CPU)','all (Vulkan)']);
  await expect(e.getByLabel('Thinking mode')).toHaveCount(0);
  const options={alias:'imported local',context:3072,port:8241,gpu_layers:'all'};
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
  const e=editor(page),mode=e.getByLabel('GPU Layers'), launch=e.getByRole('button',{name:'Launch model'});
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
  await e.getByLabel('GPU Layers').selectOption('all');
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
  const e=editor(page),mode=e.getByLabel('GPU Layers'), runtime=page.getByRole('region',{name:'Active runtime'});
  const switchModel=e.getByRole('button',{name:'Switch model'}), confirm=page.getByRole('button',{name:'Confirm switch'});
  await e.getByRole('button',{name:'Launch model'}).click();
  await expect(runtime.getByText('CPU',{exact:true})).toBeVisible();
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
  await expect(runtime.getByText('CPU',{exact:true})).toBeVisible();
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
    await e.getByLabel('GPU Layers').selectOption('all');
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
  await e.getByLabel('GPU Layers').selectOption('all');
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
  const e=editor(page),alias=e.getByLabel('Served alias'), mode=e.getByLabel('GPU Layers');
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
