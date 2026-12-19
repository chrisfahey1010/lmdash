import {expect,test,type Page} from '@playwright/test';
import {active,fixture,idle,small,windowsCapabilities} from './fixture';
import type {Observation,Service,SetupStatus,Starter,StarterJob,StarterLaunch} from '../src/api';

const cpuPreset={id:'cpu',name:'CPU starter',options:{alias:'fixture-starter',context:2048,gpu_layers:'0',port:8222}};
const starterManifest:Starter={
  engine:{id:'fixture-engine',filename:'llama-b12359-bin-ubuntu-x64.tar.gz',url:'https://github.com/ggml-org/llama.cpp/releases/download/b12359/llama-b12359-bin-ubuntu-x64.tar.gz',source_url:'https://github.com/ggml-org/llama.cpp/releases/tag/b12359',revision:'b12359',source_revision:'b1b770d90d94cad9e9ea5b993bdbc383a522fb28',sha256:'0bc1f091e8916102b6d8f2cf944233a620e90a0f856c72d0ce41150c65c2e72e',size:23_311_084,license:'MIT'},
  model:{id:'fixture-model',filename:'Qwen3.5-0.8B-Q4_K_M.gguf',url:'https://huggingface.co/unsloth/Qwen3.5-0.8B-MTP-GGUF/resolve/cf8a611f6ed2c2060046219a19f12cd3d5ecd67c/Qwen3.5-0.8B-Q4_K_M.gguf?download=true',source_url:'https://huggingface.co/unsloth/Qwen3.5-0.8B-MTP-GGUF/tree/cf8a611f6ed2c2060046219a19f12cd3d5ecd67c',revision:'cf8a611f6ed2c2060046219a19f12cd3d5ecd67c',sha256:'ac7c9d7a1b3e3695bb3bd50f8ceaa97f9c93e99ccc3d3d1a620301b6dd6d3d86',size:549_698_976,license:'Apache-2.0'},
  engine_downloaded:false,model_downloaded:false,engine_verified:false,model_id:null,blocked_engine:false,launch:null,
};
const starterCard=(page:Page)=>guide(page).getByRole('region',{name:'CPU starter',exact:true});
const starterLaunch:StarterLaunch={model_id:'starter-gguf',engine:'llama.cpp',options:{},starter:true};
const starterArgv=['/fixture/CPU starter/llama-server','-m',starterManifest.model.filename,'--host','127.0.0.1','--port','8222','-ngl','0','--device','none','--no-kv-offload','--no-op-offload','--no-mmproj','--offline','--no-webui','--reasoning','off'];
const starterCommand=`cd '/fixture/CPU starter' && '${starterArgv[0]}' ${starterArgv.slice(1).join(' ')}`;
function downloadJob(state:StarterJob['state']='downloading',received=0,error:string|null=null):StarterJob{
  return {id:'starter-job-1',state,received,total:starterManifest.engine.size+starterManifest.model.size,error};
}
type IntegrationRow=Service&{mode:'observed'|'managed'|'not_connected';port:number};

const windowsCpuCapabilities={...windowsCapabilities,starter:{available:true,reason:null,detail:null}} as const;
const windowsCwd='C:\\LMDash Profil λ & 空\\Engine';
const windowsArgv=[`${windowsCwd}\\llama-server.exe`,'-m',`C:\\LMDash Profil λ & 空\\${starterManifest.model.filename}`,...starterArgv.slice(3)];

async function setupFixture(page:Page, {legacy=false,engine=false,model=false,root=null,windows=false,windowsCpu=false,connections=false}:{connections?:boolean;legacy?:boolean;engine?:boolean;model?:boolean;root?:string|null;windows?:boolean;windowsCpu?:boolean}={}) {
  windows ||= windowsCpu;
  const available={available:true,reason:null,detail:null} as const;
  const capabilities=connections?{...(windowsCpu?windowsCpuCapabilities:windowsCapabilities),observe:available,integrations:available,model_launch:windowsCpu?available:windowsCapabilities.model_launch}:windowsCpu?windowsCpuCapabilities:windowsCapabilities;
  const dashboard=await fixture(page);
  const setup:SetupStatus={version:1,legacy,install_kind:'source',engine:{state:'not_configured',reason:'no_engine',candidates:[]},model:{state:'not_configured',reason:'no_model'},supervisor:{available:true,reason:null},observation:null};
  const setupBody=()=>{
    if(!windows)return setup;
    const {supervisor,...rest}=setup;
    return {...rest,capabilities};
  };
  const requests:string[]=[];
  const setupPosts:{path:string;body:unknown;marker:string|undefined}[]=[];
  const libraryPosts:{path:string;body:unknown}[]=[];
  const starterLaunchPosts:typeof setupPosts=[];
  const occupiedStarterPorts=new Set<number>();
  let engineFailure:SetupStatus['engine']|null=null;
  let reviewedCommand:string|undefined;
  let probe:Observation={port:11434,state:'reachable',reason:'model_list_verified',model_ids:['fixture/chat','fixture/other'],verified:true};
  const integrations=new Map<string,Service>();
  let integrationCheck:((id:string,port:number,action:string)=>IntegrationRow)|undefined;
  let servicesBusy=false;
  let job:ReturnType<typeof downloadJob>|null=null;
  let starterReply:()=>Promise<string>=async()=>'Hello from the local model.';
  await page.route('**/*', async route=>{
    const request=route.request(),url=new URL(request.url());
    requests.push(`${request.method()} ${url.pathname}`);
    if(url.origin!==new URL(test.info().project.use.baseURL!).origin){requests.push(`Network: ${url.origin}`);return route.abort();}
    if(url.pathname==='/api/setup/status'&&request.method()==='GET')return route.fulfill({json:setupBody()});
    if(url.pathname==='/api/setup/starter/job'&&request.method()==='GET')return route.fulfill({json:job});
    if(url.pathname==='/api/status')return route.fulfill({json:{run:dashboard.run,services_status:servicesBusy?'busy':'ready',services:servicesBusy?[]:[...dashboard.services.filter(s=>!integrations.has(s.id)),...integrations.values()],gpu:null,...(windows?{capabilities,...(connections?{observation:setup.observation}:{})}:{supervisor:setup.supervisor,observation:setup.observation})}});
    if(['POST /api/preview','POST /api/launch'].includes(`${request.method()} ${url.pathname}`)&&request.postDataJSON().starter===true){
      const body:StarterLaunch=request.postDataJSON();
      const port=body.starter_port??8222;
      starterLaunchPosts.push({path:url.pathname,body,marker:request.headers()['x-lmdash-request']});
      if(url.pathname==='/api/preview')return route.fulfill({json:{argv:(windowsCpu?windowsArgv:starterArgv).map((arg,i)=>i===starterArgv.indexOf('--port')+1?String(port):arg),...(windowsCpu?{command_format:'argv',working_directory:windowsCwd}:{command:starterCommand.replace('--port 8222',`--port ${port}`)}),port,engine:'llama.cpp'}});
      if(dashboard.run.managed)return route.fulfill({status:409,json:{detail:'A run is already managed.'}});
      if(occupiedStarterPorts.has(port))return route.fulfill({status:409,json:{detail:`Local port ${port} is occupied; refusing launch.`}});
      const run={...active,state:'loading',run_id:'starter-run-1',name:'Starter CPU model',port,starter:true,starter_invocation:'a'.repeat(32)};
      dashboard.run=run;
      return route.fulfill({json:run});
    }
    if(url.pathname==='/api/library'&&!legacy){
      const engine={...dashboard.engine,basic:true};
      return route.fulfill({json:{models:dashboard.models,root,engine,...(windows?{engines:{'llama.cpp':engine}}:{})}});
    }
    if(url.pathname.startsWith('/api/presets/')&&request.method()==='GET'&&!legacy)return route.fulfill({json:{presets:[cpuPreset]}});
    if(url.pathname==='/api/library/scan'&&request.method()==='POST'&&root&&!legacy){
      libraryPosts.push({path:url.pathname,body:request.postDataJSON()});
      dashboard.models=[{...small,path:`${root}/${small.name}.gguf`}];
      setup.model={state:'available',reason:'gguf_available'};
      return route.fulfill({json:{result:{indexed:1}}});
    }
    if(url.pathname==='/api/library/add'&&!legacy){
      const {path}=request.postDataJSON();
      libraryPosts.push({path:url.pathname,body:{path}});
      const error=path.includes('00001-of-00002')?'Example-00002-of-00002.gguf: No such file or directory.':'';
      const added={...small,id:'added',name:'Added GGUF',path,available:!error,error};
      dashboard.models.push(added);
      if(added.available)setup.model={state:'available',reason:'usable_gguf'};
      return route.fulfill({json:{model:added}});
    }
    if(url.pathname.startsWith('/api/setup/')&&request.method()==='POST'){
      const body=request.postDataJSON();
      setupPosts.push({path:url.pathname,body,marker:request.headers()['x-lmdash-request']});
      if(url.pathname==='/api/setup/starter/download'){
        job=downloadJob();
        return route.fulfill({json:job});
      }
      if(url.pathname==='/api/setup/starter/cancel'){
        job=downloadJob('cancelling',job?.received);
        return route.fulfill({json:job});
      }
      if(url.pathname==='/api/setup/starter/engine'&&setup.starter){
        setup.starter={...setup.starter,engine_verified:true};
        setup.engine={state:'available',reason:'engine_capabilities_verified',candidates:[]};
        dashboard.engine.available=true;
        return route.fulfill({json:setupBody()});
      }
      if(url.pathname==='/api/setup/starter/model'&&setup.starter){
        setup.starter={...setup.starter,model_id:'starter-gguf',...(windowsCpu&&setup.starter.engine_verified?{launch:starterLaunch}:{})};
        setup.model={state:'available',reason:'usable_gguf'};
        dashboard.models=[{...small,id:'starter-gguf',name:setup.starter.model.filename}];
        return route.fulfill({json:setupBody()});
      }
      if(url.pathname==='/api/setup/starter/test')return route.fulfill({json:{response:await starterReply()}});
      const selected=url.pathname.match(/^\/api\/setup\/integrations\/(comfyui|kokoro|parakeet)\/(test|connect)$/);
      if(selected&&integrationCheck){
        const [,id,action]=selected;
        const row=integrationCheck(id,body.port,action);
        if(action==='connect'&&row.state==='running')integrations.set(id,row);
        else if(action==='test'&&integrations.get(id)?.mode==='observed'&&integrations.get(id)?.port===body.port)integrations.set(id,{...row,mode:'observed'});
        return route.fulfill({json:row});
      }
      if(url.pathname==='/api/setup/test-connection'){
        const observation={...probe,port:body.port};
        if(setup.observation?.port===body.port)setup.observation=observation;
        return route.fulfill({json:observation});
      }
      if(url.pathname==='/api/setup/connect'){
        setup.observation={...probe,port:body.port};
        return route.fulfill({json:setup.observation});
      }
      if(url.pathname==='/api/setup/recheck')return route.fulfill({json:{...setupBody(),manual_command:reviewedCommand??setup.manual_command}});
      if(url.pathname==='/api/setup/engine'){
        if(engineFailure){
          setup.engine=engineFailure;
          return route.fulfill({status:200,json:setup});
        }
        setup.engine={state:'available',reason:'engine_capabilities_verified',candidates:[]};
        dashboard.engine.available=true;
        return route.fulfill({json:setup});
      }
    }
    return route.fallback();
  });
  if(!legacy){
    dashboard.models=model?[small]:[];dashboard.services=[];dashboard.engine.available=engine;
    if(engine)setup.engine={state:'available',reason:'engine_capabilities_verified',candidates:[]};
    if(model)setup.model={state:'available',reason:'usable_gguf'};
  }
  if(windows){
    setup.engine={state:'unsupported',reason:'windows_boot_only',candidates:[]};
    dashboard.run.detail=windowsCapabilities.model_launch.detail;
  }
  if(windowsCpu){
    setup.engine={state:'not_configured',reason:'engine_not_configured',candidates:[]};
    setup.starter={...starterManifest,engine:{...starterManifest.engine,id:'llama-cpu',filename:'llama-b12359-bin-win-cpu-x64.zip',url:starterManifest.engine.url.replace('ubuntu-x64.tar.gz','win-cpu-x64.zip'),size:25_097_509},model:{...starterManifest.model,id:'qwen-cpu'}};
  }
  return {dashboard,setup,requests,setupPosts,libraryPosts,starterLaunchPosts,occupiedStarterPorts,integrations,setServicesBusy:(busy:boolean)=>{servicesBusy=busy;},setIntegrationCheck:(check:typeof integrationCheck)=>{integrationCheck=check;},failEngine:(failure:SetupStatus['engine']|null)=>{engineFailure=failure;},setProbe:(next:Observation)=>{probe=next;},reviewCommand:(command:string)=>{reviewedCommand=command;},setJob:(next:StarterJob)=>{job=next;},setStarterReply:(reply:typeof starterReply)=>{starterReply=reply;},setRun:(run:typeof dashboard.run&{starter?:boolean;starter_invocation?:string})=>{dashboard.run=run;}};
}
const guide=(page:Page)=>page.getByRole('region',{name:'Get started'});
const open=(page:Page)=>page.getByRole('button',{name:'Get started',exact:true}).click({timeout:4000});
const resume=(page:Page)=>page.getByRole('button',{name:'Resume setup',exact:true});
async function openFromHelp(page:Page){
  await page.getByRole('button',{name:'Help',exact:true}).click({timeout:4000});
  await page.getByRole('button',{name:'Setup',exact:true}).click({timeout:4000});
}
const local=(page:Page)=>guide(page).getByRole('button',{name:'Run a model on this computer'}).click({timeout:4000});

test('Windows downloads, reviews literal arguments, tests and stops only the pinned starter',async({page})=>{
  const f=await setupFixture(page,{windowsCpu:true});
  await page.goto('/');
  await open(page);
  const card=starterCard(page);
  await expect(card).toContainText('llama-b12359-bin-win-cpu-x64.zip');
  await expect(card).toContainText('Qwen3.5-0.8B-Q4_K_M.gguf');
  await expect(card).toContainText('549.7 MB');
  await expect(card).toContainText('Thinking and MTP are off');
  await expect(guide(page).getByRole('button',{name:/Connect a running server|Scan folder/})).toHaveCount(0);
  await expect(guide(page).getByText(/Ubuntu|manual CPU starter setup|Official llama.cpp install instructions/)).toHaveCount(0);
  const download=card.getByRole('button',{name:'Download CPU starter'});
  await expect(download).toBeEnabled();
  expect(f.setupPosts).toEqual([]);
  await download.click();
  await expect(card.getByRole('progressbar')).toBeVisible();
  expect(f.setupPosts[0]).toEqual({path:'/api/setup/starter/download',body:{asset_ids:['llama-cpu','qwen-cpu']},marker:'1'});
  Object.assign(f.setup.starter!,{engine_downloaded:true,model_downloaded:true});
  f.setJob(downloadJob('complete'));
  const verify=card.getByRole('button',{name:'Verify / Use starter engine'});
  await expect(verify).toBeEnabled();
  await verify.click();
  await card.getByRole('button',{name:'Add starter model'}).click();
  await card.getByRole('button',{name:'Review starter arguments'}).click();
  await expect(card.getByText('Exact CPU starter arguments')).toBeVisible();
  await expect(card.locator('pre')).toContainText('Profil λ & 空');
  await expect(card.getByText('Working directory:',{exact:false})).toContainText(windowsCwd);
  await expect(card.getByRole('button',{name:'Copy command'})).toHaveCount(0);
  await card.getByRole('button',{name:'Start CPU starter'}).click();
  await expect(card).toContainText('Loading the CPU starter');
  f.setRun({...f.dashboard.run,state:'ready'});
  const testButton=card.getByRole('button',{name:'Test starter'});
  await expect(testButton).toBeEnabled();
  await testButton.click();
  await expect(card).toContainText('Hello from the local model.');
  await card.getByRole('button',{name:'Stop starter'}).click();
  await page.getByRole('dialog',{name:'Stop managed model?'}).getByRole('button',{name:'Confirm stop'}).click();
  await expect(card.getByRole('button',{name:'Test starter'})).toHaveCount(0);
  expect(f.dashboard.posts.filter(post=>post.url==='/stop').map(post=>post.data)).toEqual([{expected_run_id:'starter-run-1'}]);
  expect(f.requests.filter(r=>r.startsWith('Network:')||r==='GET /api/logs')).toEqual([]);
});

test('a fresh dashboard offers both routes without scanning, probing or starting anything',async({page})=>{
  const {requests}=await setupFixture(page);
  await page.goto('/');
  await open(page);
  await expect(guide(page).getByRole('button',{name:'Connect a running server'})).toBeVisible();
  await expect(guide(page).getByRole('button',{name:'Run a model on this computer'})).toBeVisible();
  await expect.poll(()=>requests.filter(request=>request==='GET /api/status').length).toBeGreaterThan(1);
  expect(requests.filter(request=>request.includes(' /api/')||request.startsWith('Network:')).filter(request=>
    !['GET /api/setup/status','GET /api/status','GET /api/library','GET /api/logs'].includes(request))).toEqual([]);
});

test('Windows preview setup leads to Add GGUF without offering unsupported workflows',async({page})=>{
  await page.setViewportSize({width:390,height:780});
  const f=await setupFixture(page,{windows:true});
  let releasePlatform!:()=>void;
  const platformResponse=new Promise<void>(resolve=>{releasePlatform=resolve;});
  await page.route(/\/api\/(?:status|setup\/status)$/,async route=>{
    await platformResponse;
    await route.fallback();
  });
  await page.goto('/');
  await expect(page.getByRole('heading',{name:'LMDash'})).toBeVisible();
  await expect(page.getByText(/GPU memory|System RAM|Set up integrations|Scan folder/)).toHaveCount(0);
  releasePlatform();
  await open(page);
  await expect(guide(page).getByRole('heading',{name:'Get started'})).toBeFocused();
  await expect(guide(page)).toContainText(windowsCapabilities.model_launch.detail);
  await expect(page.getByRole('button',{name:/Connect a running server|Run a model on this computer|Scan folder|Set up integrations|Stop model/})).toHaveCount(0);
  await expect(page.getByText(/GPU memory|System RAM|No GPU telemetry|No RAM telemetry|CPU starter|Get llama\.cpp|Configure a model folder/)).toHaveCount(0);
  await expect(page.getByRole('link',{name:/llama\.cpp install instructions|Hugging Face/})).toHaveCount(0);
  await expect(page.getByRole('region',{name:'Integrations',exact:true})).toHaveCount(0);
  await expect(page.getByRole('region',{name:'Running server connection'})).toHaveCount(0);
  await expect.poll(()=>f.requests.filter(r=>r==='GET /api/status').length).toBeGreaterThan(1);
  const initialReads=['GET /api/setup/status','GET /api/status','GET /api/library'];
  expect(f.requests.filter(r=>r.startsWith('Network:')||r.includes(' /api/')&&!initialReads.includes(r))).toEqual([]);

  await guide(page).getByRole('button',{name:'Check again'}).press('Enter');
  await expect(guide(page).getByRole('status')).toHaveText('Setup and model library checked.');
  expect(f.setupPosts).toEqual([{path:'/api/setup/recheck',body:{},marker:'1'}]);

  await page.getByRole('button',{name:'Help',exact:true}).click();
  await expect(page.getByRole('button',{name:'Optional integrations'})).toHaveCount(0);
  await page.getByRole('button',{name:'Replay tour'}).press('Enter');
  const tour=page.getByRole('region',{name:'Workspace tour'});
  await expect(page.getByRole('region',{name:'Model library'})).toBeFocused();
  await tour.getByRole('button',{name:'Next'}).press('Enter');
  await expect(page.getByRole('region',{name:'Launch configuration'})).toBeFocused();
  await expect(tour).toContainText('Step 2 of 3: Launch workspace');
  await tour.getByRole('button',{name:'Next'}).press('Enter');
  await expect(page.getByRole('region',{name:'Preview monitor'})).toBeFocused();
  await tour.getByRole('button',{name:'Finish tour'}).press('Enter');
  await expect(page.getByRole('button',{name:'Help',exact:true})).toBeFocused();

  const path='C:\\Models\\Example.gguf';
  await guide(page).getByRole('button',{name:'Add a GGUF you already have'}).press('Enter');
  const add=page.getByRole('button',{name:'Add GGUF',exact:true});
  await expect(add).toBeFocused();
  await add.press('Enter');
  const dialog=page.getByRole('dialog',{name:'Add GGUF'});
  await expect(dialog.getByLabel('GGUF path')).toBeFocused();
  await dialog.getByLabel('GGUF path').fill(path);
  await dialog.getByRole('button',{name:'Add to library'}).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('heading',{name:'Added GGUF'})).toBeVisible();
  await expect(resume(page)).toBeInViewport();
  await resume(page).press('Enter');
  await expect(guide(page)).toContainText(windowsCapabilities.model_launch.detail);
  await expect(guide(page).getByRole('heading',{name:'Get started'})).toBeFocused();
  expect(f.libraryPosts).toEqual([{path:'/api/library/add',body:{path}}]);
  expect(f.requests.filter(r=>r.startsWith('Network:')||r.startsWith('POST /api/'))).toEqual(['POST /api/setup/recheck','POST /api/library/add']);
});

test('CPU starter engine verification timeout offers retry without recovery or refresh',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest,engine_downloaded:true};
  const timed:unknown[]=[];
  await page.route('**/api/setup/starter/engine',async route=>{
    timed.push(route.request().postDataJSON());
    await route.fulfill({json:{...f.setup,engine:{state:'needs_input',reason:'starter_verification_timed_out',candidates:[]}}});
  },{times:1});
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page),verify=card.getByRole('button',{name:'Verify / Use starter engine'});
  await expect(card).toContainText('keeps your previous model and presets');
  await expect(card.getByRole('button',{name:'Download CPU starter'})).toBeEnabled();
  await expect(verify).toBeEnabled();
  const before=f.requests.length;
  await verify.press('Enter');
  await expect(card.getByRole('alert')).toHaveText('Starter engine verification timed out. Choose Verify / Use starter engine to try again.');
  await expect(card.getByRole('button',{name:'Show recovery steps'})).toHaveCount(0);
  await expect(verify).toBeEnabled();
  await expect(verify).toBeFocused();
  expect(timed).toEqual([{}]);
  expect(f.requests.slice(before).filter(r=>r.includes(' /api/'))).toEqual([]);

  await verify.press('Enter');
  await expect(card.getByText('Starter engine verified.',{exact:true})).toBeVisible();
  expect(f.setupPosts).toEqual([{path:'/api/setup/starter/engine',body:{},marker:'1'}]);
});

test('CPU starter shows manifest sources and sizes before an explicit mobile download',async({page})=>{
  await page.setViewportSize({width:390,height:780});
  const f=await setupFixture(page);
  Object.assign(f.setup,{starter:starterManifest});
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  await expect(card.getByRole('link',{name:'Engine source'})).toHaveAttribute('href',starterManifest.engine.source_url);
  await expect(card.getByRole('link',{name:'Model source'})).toHaveAttribute('href',starterManifest.model.source_url);
  await expect(card).toContainText('23.3 MB');
  await expect(card).toContainText('549.7 MB');
  await expect(card).toContainText('Apache-2.0');
  const reads=new Set(['GET /api/setup/status','GET /api/setup/starter/job','GET /api/status','GET /api/library','GET /api/logs']);
  await expect.poll(()=>f.requests.filter(r=>r==='GET /api/status').length).toBeGreaterThan(1);
  expect(f.requests.filter(r=>r.includes(' /api/')||r.startsWith('Network:')).filter(r=>!reads.has(r))).toEqual([]);
  await guide(page).getByRole('button',{name:'Check again'}).press('Enter');
  await expect(guide(page).getByText('Setup and model library checked.')).toBeVisible();
  expect(f.requests.filter(r=>(r.includes(' /api/')||r.startsWith('Network:'))&&!reads.has(r))).toEqual(['POST /api/setup/recheck']);
  const download=card.getByRole('button',{name:'Download CPU starter'});
  await expect(download).toBeEnabled();
  await download.press('Enter');
  await expect(card.getByRole('status')).toContainText('Downloading');
  await expect(download).toBeDisabled();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  expect(f.setupPosts).toEqual([
    {path:'/api/setup/recheck',body:{},marker:'1'},
    {path:'/api/setup/starter/download',body:{asset_ids:[starterManifest.engine.id,starterManifest.model.id]},marker:'1'},
  ]);
  expect(f.requests.filter(r=>r.startsWith('Network:'))).toEqual([]);
});

test('CPU starter resumes a detached download, cancels its exact job and stops polling',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest};
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  const download=card.getByRole('button',{name:'Download CPU starter'});
  const cancel=card.getByRole('button',{name:'Cancel download'});
  const reads=()=>f.requests.filter(r=>r==='GET /api/setup/starter/job').length;
  // Keyboard press does not wait for the initial asynchronous job lookup.
  await expect(download).toBeEnabled();
  await download.press('Enter');
  await expect(card.getByRole('status')).toContainText('Downloading');
  await guide(page).getByRole('button',{name:'Connect a running server'}).press('Enter');
  const detached=reads();
  f.setJob(downloadJob('downloading',31_000_000));
  await page.clock.runFor(4000);
  expect(reads()).toBe(detached);
  await local(page);
  await expect(card.getByRole('progressbar',{name:'CPU starter download progress'})).toHaveAttribute('value','31000000');
  await cancel.press('Space');
  await expect(card.getByRole('status')).toContainText('Cancelling');
  await expect(cancel).toBeDisabled();
  expect(f.setupPosts.at(-1)).toEqual({path:'/api/setup/starter/cancel',body:{job_id:'starter-job-1'},marker:'1'});
  f.setJob(downloadJob('cancelled'));
  await page.clock.runFor(2500);
  await expect(card.getByRole('status')).toContainText('Download cancelled');
  const settled=reads();
  await page.clock.runFor(4000);
  expect(reads()).toBe(settled);
  await expect(download).toBeEnabled();
  expect(f.setupPosts).toHaveLength(2);
});

test('CPU starter reports a failed download and only retries with explicit approval',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest};
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  const download=card.getByRole('button',{name:'Download CPU starter'});
  await expect(download).toBeEnabled();
  await download.press('Enter');
  await expect(card.getByRole('status')).toContainText('Downloading');
  f.setJob(downloadJob('failed',0,'Checksum mismatch.'));
  await expect(card.getByRole('alert')).toContainText('Checksum mismatch.');
  expect(f.setupPosts.map(p=>p.path)).toEqual(['/api/setup/starter/download']);
  await expect(download).toBeEnabled();
  await download.press('Enter');
  await expect(card.getByRole('status')).toContainText('Downloading');
  f.setup.starter={...starterManifest,engine_downloaded:true,model_downloaded:true};
  f.setJob(downloadJob('complete',downloadJob().total));
  await expect(card.getByRole('status')).toContainText('Download complete');
  await expect(card.getByText(/Engine download ready to verify/)).toBeVisible();
  expect(f.setupPosts.map(p=>p.path)).toEqual(Array(2).fill('/api/setup/starter/download'));
});

for(const [source,settled] of [['download',false],['model',false],['download',true]] as const){
  test(`CPU starter keyboard recovery after rejected ${source}${settled?' with a settled failed run':''}`,async({page,context})=>{
    const f=await setupFixture(page);
    if(settled)f.setRun({...active,state:'failed',name:'Settled failed run'});
    await context.grantPermissions(['clipboard-read','clipboard-write']);
    await page.setViewportSize({width:390,height:844});
    const asset_id=source==='download'?'llama-cpu':'qwen-cpu';
    const name=source==='download'?'llama-b12359':starterManifest.model.filename;
    const folder='/test/private data/lmdash/starter-assets';
    const detail='The existing starter asset failed verification. LMDash left it untouched.';
    const recovery={asset_id} as const;
    const shows:unknown[]=[];
    f.setup.starter={...starterManifest,engine_downloaded:true,model_downloaded:true};
    if(source==='download'){
      // Resume a rejected background job without having to start it again.
      f.setJob({...downloadJob('failed',0,detail),recovery});
    }else await page.route('**/api/setup/starter/model',route=>route.fulfill({status:409,json:{detail,recovery}}));
    await page.route('**/api/setup/starter/recovery',route=>{
      const request=route.request();
      expect(request.method()).toBe('POST');
      expect(request.headers()['x-lmdash-request']).toBe('1');
      shows.push(request.postDataJSON());
      return route.fulfill({json:{asset_id,folder,name}});
    });
    await page.goto('/');
    await page.getByRole('button',{name:'Get started',exact:true}).press('Enter');
    await guide(page).getByRole('button',{name:'Run a model on this computer'}).press('Enter');
    const card=starterCard(page);
    const download=card.getByRole('button',{name:'Download CPU starter'});
    if(source==='model'){
      const add=card.getByRole('button',{name:'Add starter model'});
      await expect(add).toBeEnabled();
      await add.press('Enter');
      await expect(add).toBeFocused();
    }
    await expect(card.getByRole('alert')).toHaveText(detail);
    await expect(download).toBeDisabled();
    await expect(page.getByText(folder,{exact:true})).toHaveCount(0);
    expect(shows).toEqual([]);

    const show=card.getByRole('button',{name:'Show recovery steps'});
    await expect(show).toBeEnabled();
    await show.press('Enter');
    await expect.poll(()=>shows).toEqual([{asset_id}]);
    const steps=card.getByRole('region',{name:'Recover the CPU starter'});
    await expect(steps.getByRole('heading',{name:'Recover the CPU starter'})).toBeFocused();
    await expect(steps.getByText(name,{exact:true})).toBeVisible();
    await expect(steps.getByText(folder,{exact:true})).toBeVisible();
    await expect(steps.getByText(/rename or move/i)).toBeVisible();
    await expect(steps.getByRole('link')).toHaveCount(0);
    await page.keyboard.press('Tab');
    await expect(steps.getByRole('button',{name:'Copy starter folder'})).toBeFocused();
    await page.keyboard.press('Enter');
    await expect.poll(()=>page.evaluate(()=>navigator.clipboard.readText())).toBe(folder);
    await expect(guide(page).getByRole('button',{name:'Add a GGUF you already have'})).toBeEnabled();
    await expect(guide(page).getByRole('button',{name:'Skip for now'})).toBeEnabled();

    f.setup.starter={...f.setup.starter,[source==='download'?'engine_downloaded':'model_downloaded']:false};
    await guide(page).getByRole('button',{name:'Check again',exact:true}).press('Enter');
    await expect(download).toBeEnabled();
    await expect(download).toBeFocused();
    await expect(steps).toHaveCount(0);
    expect(f.setupPosts.map(p=>p.path)).toEqual(['/api/setup/recheck']);
    await page.keyboard.press('Enter');
    await expect.poll(()=>f.setupPosts.map(p=>p.path)).toEqual(['/api/setup/recheck','/api/setup/starter/download']);
  });
}

test('CPU starter discards a delayed recovery approval when the run changes',async({page})=>{
  const f=await setupFixture(page);
  const asset_id='qwen-cpu',name=starterManifest.model.filename,folder='/test/private data/lmdash/starter-assets';
  const detail='Stop any managed model in LMDash and check again before moving starter files.';
  f.setup.starter={...starterManifest,engine_downloaded:true,model_downloaded:true};
  f.setJob({...downloadJob('failed',0,'The existing starter asset failed verification.'),recovery:{asset_id}});
  f.setRun({...active,state:'failed',run_id:'first-failed',name:'First failed run'});
  let release!:()=>void;
  const pending=new Promise<void>(resolve=>{release=resolve;});
  const requests:unknown[]=[];
  await page.route('**/api/setup/starter/recovery',async route=>{
    requests.push(route.request().postDataJSON());
    if(f.dashboard.run.state==='ready')return route.fulfill({status:409,json:{detail}});
    if(requests.length===1)await pending; // Hold a previously approved reply across the poll.
    return route.fulfill({json:{asset_id,folder,name}});
  });
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  try{
    await page.goto('/');
    await open(page);
    await local(page);
    const card=starterCard(page),show=card.getByRole('button',{name:'Show recovery steps'});
    const steps=card.getByRole('region',{name:'Recover the CPU starter'});
    await expect(page.getByRole('heading',{name:'First failed run'})).toBeVisible();
    await expect(show).toBeEnabled();
    await show.press('Enter');
    await expect.poll(()=>requests).toEqual([{asset_id}]);
    f.setRun({...active,state:'failed',run_id:'replacement-failed',name:'Replacement failed run'});
    await page.clock.runFor(2600);
    await expect(page.getByRole('heading',{name:'Replacement failed run'})).toBeVisible();
    release();
    await expect(card.getByRole('alert').filter({hasText:'Runtime changed'})).toBeVisible();
    await expect(show).toBeFocused();
    await expect(steps).toHaveCount(0);
    await expect(card.getByText(folder,{exact:true})).toHaveCount(0);

    await show.press('Enter');
    await expect(steps.getByRole('heading',{name:'Recover the CPU starter'})).toBeFocused();
    f.setRun({...active,run_id:'active-run',name:'Active run'});
    await page.clock.runFor(2600);
    await expect(page.getByRole('heading',{name:'Active run',exact:true})).toBeVisible();
    await expect(steps).toHaveCount(0);
    await show.press('Enter');
    await expect(card.getByRole('alert').filter({hasText:detail})).toBeVisible();
    await expect(card.getByText(folder,{exact:true})).toHaveCount(0);
    expect(requests).toEqual([{asset_id},{asset_id},{asset_id}]);
  }finally{release();}
});

test('CPU starter verifies the engine and adds the model only by separate approval',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest,engine_downloaded:true,model_downloaded:true};
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  const verify=card.getByRole('button',{name:'Verify / Use starter engine'});
  const add=card.getByRole('button',{name:'Add starter model'});
  await expect(verify).toBeEnabled();
  await expect(add).toBeEnabled();
  expect(f.setupPosts).toEqual([]);
  await verify.press('Enter');
  await expect(card.getByText('Starter engine verified.',{exact:true})).toBeVisible();
  await expect(verify).toBeDisabled();
  expect(f.setupPosts).toEqual([{path:'/api/setup/starter/engine',body:{},marker:'1'}]);
  await add.press('Enter');
  await expect(card.getByText('Starter model added to the library.',{exact:true})).toBeVisible();
  await expect(page.getByRole('region',{name:'Model library'}).getByText(starterManifest.model.filename,{exact:true}).first()).toBeVisible();
  await expect(add).toBeDisabled();
  await guide(page).getByRole('button',{name:'Check again'}).press('Enter');
  await expect(guide(page).getByText('Setup and model library checked.')).toBeVisible();
  expect(f.setupPosts).toEqual([
    {path:'/api/setup/starter/engine',body:{},marker:'1'},
    {path:'/api/setup/starter/model',body:{},marker:'1'},
    {path:'/api/setup/recheck',body:{},marker:'1'},
  ]);
  expect(f.requests.filter(r=>/^POST \/api\/(preview|launch|stop)$/.test(r))).toEqual([]);
});

test('CPU starter cannot replace a custom engine',async({page})=>{
  const f=await setupFixture(page,{engine:true});
  f.setup.starter={...starterManifest,engine_downloaded:true,model_downloaded:true,blocked_engine:true};
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  await expect(card.getByText(/configured llama.cpp engine won’t be replaced/)).toBeVisible();
  await expect(card.getByRole('button',{name:'Verify / Use starter engine'})).toBeDisabled();
  await expect(card.getByRole('button',{name:'Add starter model'})).toBeEnabled();
  expect(f.setupPosts).toEqual([]);
});

test('CPU starter reviews the exact command and pins the reviewed default port in Start',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest,engine_downloaded:true,model_downloaded:true,engine_verified:true,model_id:starterLaunch.model_id,launch:starterLaunch};
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  const review=card.getByRole('button',{name:'Review starter command'});
  const start=card.getByRole('button',{name:'Start CPU starter'});
  await expect(start).toBeDisabled();
  await guide(page).getByRole('button',{name:'Check again'}).press('Enter');
  await expect(guide(page).getByText('Setup and model library checked.')).toBeVisible();
  expect(f.starterLaunchPosts).toEqual([]);
  await expect(review).toBeEnabled();
  await review.press('Enter');
  await expect(card.locator('pre:visible')).toHaveText(starterCommand);
  await expect(start).toBeEnabled();
  expect(f.starterLaunchPosts).toEqual([{path:'/api/preview',body:starterLaunch,marker:'1'}]);
  await start.press('Space');
  await expect(page.getByRole('region',{name:'Active runtime'}).getByRole('heading',{name:'Starter CPU model'})).toBeVisible();
  expect(f.starterLaunchPosts).toEqual([{path:'/api/preview',body:starterLaunch,marker:'1'},
    {path:'/api/launch',body:{...starterLaunch,starter_port:8222},marker:'1'}]);
  expect(f.dashboard.posts).toEqual([]);
});

test('CPU starter can review, start, test and stop on a different local port',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest,engine_downloaded:true,model_downloaded:true,engine_verified:true,model_id:starterLaunch.model_id,launch:starterLaunch};
  const conflict={...idle,state:'conflict',port:8222,detail:'Port is in use by an unverified listener.'};
  f.setRun(conflict);
  await page.setViewportSize({width:390,height:844});
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  const review=card.getByRole('button',{name:'Review starter command'});
  const start=card.getByRole('button',{name:'Start CPU starter'});
  const command=card.locator('pre:visible');
  await expect(review).toBeEnabled();
  await review.press('Enter');
  await expect(command).toHaveText(starterCommand);
  await expect(start).toBeDisabled();
  await expect(card.getByText(/port 8222 is in use/i)).toBeVisible();

  await card.getByRole('checkbox',{name:'Use a different local port'}).press('Space');
  const port=card.getByRole('textbox',{name:'Local starter port'});
  await expect(command).toHaveCount(0);
  await port.fill('65536');
  await expect(review).toBeDisabled();
  await expect(card.getByText(/1024.*65535/)).toBeVisible();
  await port.fill('18322');
  await review.press('Enter');
  await expect(command).toHaveText(starterCommand.replace('--port 8222','--port 18322'));
  await expect(start).toBeEnabled();
  await port.fill('18323');
  await expect(command).toHaveCount(0);
  await expect(start).toBeDisabled();
  await review.press('Enter');
  await expect(command).toHaveText(starterCommand.replace('--port 8222','--port 18323'));

  f.occupiedStarterPorts.add(18323);
  await start.press('Enter');
  await expect(card.getByRole('alert')).toContainText('Local port 18323 is occupied');
  expect(f.dashboard.run).toBe(conflict);
  expect(f.dashboard.posts).toEqual([]);

  await port.fill('18324');
  await review.press('Enter');
  await expect(command).toHaveText(starterCommand.replace('--port 8222','--port 18324'));
  await start.press('Enter');
  await expect(page.getByRole('region',{name:'Active runtime'}).getByRole('heading',{name:'Starter CPU model'})).toBeVisible();
  const submitted=f.starterLaunchPosts.map(({path,body})=>[path,(body as {starter_port?:number}).starter_port]);
  expect(submitted).toEqual([['/api/preview',undefined],['/api/preview',18322],['/api/preview',18323],['/api/launch',18323],['/api/preview',18324],['/api/launch',18324]]);
  expect(f.dashboard.run.port).toBe(18324);

  f.setRun({...f.dashboard.run,state:'ready'});
  await page.clock.runFor(2600);
  const tryModel=card.getByRole('button',{name:'Test starter'});
  await expect(tryModel).toBeEnabled();
  await tryModel.press('Enter');
  await expect(card.getByText('Hello from the local model.',{exact:true})).toBeVisible();
  expect(f.setupPosts).toMatchObject([{path:'/api/setup/starter/test',body:{expected_run_id:'starter-run-1'},marker:'1'}]);
  await card.getByRole('button',{name:'Stop starter'}).press('Space');
  await page.getByRole('dialog',{name:'Stop managed model?'}).getByRole('button',{name:'Confirm stop'}).press('Enter');
  await expect(page.getByRole('heading',{name:'No model running'})).toBeVisible();
  expect(f.dashboard.posts).toEqual([{url:'/stop',data:{expected_run_id:'starter-run-1'},marker:'1',content:'application/json'}]);
});

test('CPU starter Start refuses a run that became managed after review without switching it',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest,engine_downloaded:true,model_downloaded:true,engine_verified:true,model_id:starterLaunch.model_id,launch:starterLaunch};
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  const review=card.getByRole('button',{name:'Review starter command'});
  const start=card.getByRole('button',{name:'Start CPU starter'});
  // A keyboard press does not wait for the asynchronous starter job check.
  await expect(review).toBeEnabled();
  await review.press('Enter');
  await expect(card.locator('pre:visible')).toHaveText(starterCommand);
  await expect(start).toBeEnabled();
  f.dashboard.run={...active};
  await start.press('Enter');
  await expect(card.getByText(/Stop the current managed model before starting the CPU starter/).first()).toBeVisible();
  expect(f.starterLaunchPosts.map(p=>p.path)).toEqual(['/api/preview']);
  expect(f.dashboard.posts).toEqual([]);
  f.dashboard.run={...idle};
});

test('CPU starter tests only an owned ready run and stops the exact run by confirmation',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest,model_id:starterLaunch.model_id,engine_verified:true,launch:starterLaunch};
  const starterRun={...active,name:'Starter CPU model',run_id:'1'.repeat(32),starter:true,starter_invocation:'a'.repeat(32)};
  f.setRun({...starterRun,state:'loading'});
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  await open(page);
  await local(page);
  const card=starterCard(page);
  const tryModel=card.getByRole('button',{name:'Test starter'});
  const stop=card.getByRole('button',{name:'Stop starter'});
  await expect(tryModel).toBeDisabled();
  await expect(stop).toBeEnabled();
  expect(f.setupPosts).toEqual([]);
  f.setRun(starterRun);
  await page.clock.runFor(2600);
  await expect(tryModel).toBeEnabled();
  await tryModel.press('Enter');
  await expect(card.getByText('Hello from the local model.',{exact:true})).toBeVisible();
  expect(f.setupPosts).toEqual([{path:'/api/setup/starter/test',body:{expected_run_id:starterRun.run_id,expected_invocation_id:starterRun.starter_invocation},marker:'1'}]);
  await stop.press('Space');
  const dialog=page.getByRole('dialog',{name:'Stop managed model?'});
  await expect(dialog.getByRole('button',{name:'Cancel'})).toBeFocused();
  expect(f.dashboard.posts).toEqual([]);
  await dialog.getByRole('button',{name:'Confirm stop'}).press('Enter');
  await expect(page.getByRole('heading',{name:'No model running'})).toBeVisible();
  await expect(card.getByText('Hello from the local model.',{exact:true})).toHaveCount(0);
  await expect(stop).toHaveCount(0);
  await expect(guide(page).getByRole('heading',{name:'Get started'})).toBeFocused();
  expect(f.dashboard.posts).toEqual([{url:'/stop',data:{expected_run_id:starterRun.run_id},marker:'1',content:'application/json'}]);
});

for(const [label,starter_invocation] of [['missing',undefined],['zero','0'.repeat(32)],['malformed','a'.repeat(31)+'\n']] as const){
  test(`CPU starter disables Test with ${label} invocation evidence`,async({page})=>{
    const f=await setupFixture(page);
    f.setup.starter={...starterManifest,model_id:starterLaunch.model_id,engine_verified:true,launch:starterLaunch};
    f.setRun({...active,run_id:'1'.repeat(32),starter:true,starter_invocation});
    await page.goto('/');
    await open(page);
    await local(page);
    const card=starterCard(page);
    const tryModel=card.getByRole('button',{name:'Test starter'});
    await expect(tryModel).toBeDisabled();
    await expect(card.getByText(/waiting for verified starter invocation/i)).toBeVisible();
    await tryModel.press('Enter');
    expect(f.setupPosts).toEqual([]);
    await expect(card.getByRole('button',{name:'Stop starter'})).toBeEnabled();
  });
}

test('CPU starter keeps a slow response through unknown status only for the same run',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest,model_id:starterLaunch.model_id,engine_verified:true,launch:starterLaunch};
  const starterRun={...active,run_id:'1'.repeat(32),starter:true,starter_invocation:'a'.repeat(32)};
  f.setRun(starterRun);
  let settle!:(response:string)=>void;
  const pending=new Promise<string>(resolve=>{settle=resolve;});
  f.setStarterReply(()=>pending);
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  try{
    await page.goto('/');
    await open(page);
    await local(page);
    const card=starterCard(page);
    const tryModel=card.getByRole('button',{name:'Test starter'});
    await expect(tryModel).toBeEnabled();
    await tryModel.press('Enter');
    await expect.poll(()=>f.setupPosts.map(p=>p.body)).toEqual([{expected_run_id:starterRun.run_id,expected_invocation_id:starterRun.starter_invocation}]);
    f.setRun({...idle,state:'unknown'});
    await page.clock.runFor(2600);
    await expect(page.getByRole('heading',{name:'Runtime unverified'})).toBeVisible();
    const reply=page.waitForResponse('**/api/setup/starter/test');
    settle('Slow same-run response.');
    await (await reply).finished();
    await expect(card.getByText('Slow same-run response.',{exact:true})).toHaveCount(0);
    f.setRun(starterRun);
    await page.clock.runFor(2600);
    await expect(card.getByText('Slow same-run response.',{exact:true})).toBeVisible();
    f.setRun({...starterRun,starter_invocation:'b'.repeat(32)});
    await page.clock.runFor(2600);
    await expect(card.getByText('Slow same-run response.',{exact:true})).toHaveCount(0);
    await expect(tryModel).toBeEnabled();
  }finally{settle('Slow same-run response.');}
});

test('CPU starter discards an in-flight completion after the run identity changes',async({page})=>{
  const f=await setupFixture(page);
  f.setup.starter={...starterManifest,model_id:starterLaunch.model_id,engine_verified:true,launch:starterLaunch};
  const starterRun={...active,run_id:'1'.repeat(32),starter:true,starter_invocation:'a'.repeat(32)};
  f.setRun(starterRun);
  let settle!:(response:string)=>void;
  const pending=new Promise<string>(resolve=>{settle=resolve;});
  f.setStarterReply(()=>pending);
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  try{
    await page.goto('/');
    await open(page);
    await local(page);
    const card=starterCard(page);
    const tryModel=card.getByRole('button',{name:'Test starter'});
    await expect(tryModel).toBeEnabled();
    await tryModel.press('Enter');
    await expect.poll(()=>f.setupPosts.map(p=>p.body)).toEqual([{expected_run_id:starterRun.run_id,expected_invocation_id:starterRun.starter_invocation}]);
    f.setRun({...active,run_id:'unrelated-current',name:'Unrelated server'});
    await page.clock.runFor(2600);
    await expect(page.getByRole('heading',{name:'Unrelated server'})).toBeVisible();
    await expect(tryModel).toHaveCount(0);
    const reply=page.waitForResponse('**/api/setup/starter/test');
    settle('Stale model response.');
    await (await reply).finished();
    f.setRun({...starterRun,run_id:'2'.repeat(32),starter_invocation:'b'.repeat(32)});
    await page.clock.runFor(2600);
    await expect(tryModel).toBeEnabled();
    await expect(card.getByText('Stale model response.',{exact:true})).toHaveCount(0);
  }finally{settle('Stale model response.');}
});

for(const selector of ['.model-list','.editor-scroll','.service-list','.log-view']){
  test(`the page scrolls over ${selector} while Setup is open`,async({page})=>{
    await setupFixture(page,{legacy:true});
    await page.goto('/');
    await openFromHelp(page);
    await expect(guide(page)).toBeVisible();

    const pane=page.locator(selector);
    await pane.evaluate(el=>el.scrollIntoView({block:'center'}));
    await pane.hover();
    const pageY=()=>page.evaluate(()=>window.scrollY);
    const start=await pageY();
    expect(start).toBeGreaterThan(0);
    await page.mouse.wheel(0,-60);
    await expect.poll(pageY).toBeLessThan(start);
    const above=await pageY();
    await page.mouse.wheel(0,60);
    await expect.poll(pageY).toBeGreaterThan(above);
  });
}

test('existing users open Setup on demand and can skip and resume using the keyboard',async({page})=>{
  await setupFixture(page,{legacy:true});
  await page.goto('/');
  await expect(page.getByRole('heading',{name:'Launch workspace'})).toBeVisible();
  await expect(guide(page)).toHaveCount(0);
  await expect(resume(page)).toHaveCount(0);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const help=page.getByRole('button',{name:'Help',exact:true});
  await help.focus();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Tab');
  await expect(page.getByRole('button',{name:'Setup',exact:true})).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(guide(page).getByRole('heading',{name:'Get started'})).toBeFocused();
  const skip=guide(page).getByRole('button',{name:'Skip for now'});
  await skip.focus();
  await page.keyboard.press('Space');
  await expect(guide(page)).toHaveCount(0);
  await expect(help).toBeFocused();
  await page.reload();
  await help.click();
  await page.getByRole('button',{name:'Setup',exact:true}).click();
  await expect(guide(page)).toBeVisible();
});

test('Help shows a read-only explanation for an existing unsafe-to-edit config',async({page})=>{
  const f=await setupFixture(page,{legacy:true});
  Object.assign(f.setup,{config_read_only:true});
  await page.goto('/');
  await page.getByRole('button',{name:'Help',exact:true}).click();
  await page.getByRole('button',{name:'Setup',exact:true}).click();
  await expect(guide(page).getByText(/Setup can’t safely edit this configuration/)).toBeVisible();
  await expect(guide(page).getByRole('button',{name:'Connect a running server'})).toHaveCount(0);
  await expect(guide(page).getByRole('button',{name:'Run a model on this computer'})).toHaveCount(0);
  await guide(page).getByRole('button',{name:'Skip for now'}).click();
  await expect(page.getByRole('button',{name:'Help',exact:true})).toBeFocused();
});

test('a fresh user who skips can resume even after a reload',async({page})=>{
  await setupFixture(page);
  await page.goto('/');
  await open(page);
  await guide(page).getByRole('button',{name:'Skip for now'}).click();
  const checked=page.waitForResponse('**/api/setup/status');
  await page.reload();
  await checked;
  await expect(page.getByRole('button',{name:'Get started',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'Help',exact:true}).click();
  await page.getByRole('button',{name:'Setup',exact:true}).click();
  await expect(guide(page)).toBeVisible();
});

test('tests a localhost port without saving, then explicitly connects without control or inference',async({page})=>{
  const f=await setupFixture(page);
  await page.goto('/');
  await open(page);
  const runtime=page.getByRole('region',{name:'Running server connection'});
  await expect(runtime.getByText('Not connected',{exact:true})).toBeVisible();
  await guide(page).getByRole('button',{name:'Connect a running server'}).click();
  const port=guide(page).getByRole('textbox',{name:'Local server port'});
  await expect(port).toBeFocused();
  const connect=guide(page).getByRole('button',{name:'Connect (observe-only)'});
  await expect(connect).toBeDisabled();
  await port.fill('11434');
  await guide(page).getByRole('button',{name:'Test connection'}).click();
  await expect(guide(page).getByText('fixture/chat')).toBeVisible();
  await expect(guide(page).getByText(/has not generated a response/)).toBeVisible();
  await expect(runtime.getByText('Not connected',{exact:true})).toBeVisible();
  await port.fill('11435');
  await expect(connect).toBeDisabled();
  await guide(page).getByRole('button',{name:'Test connection'}).click();
  await connect.click();
  await expect(runtime.getByText('Connected (observe-only)',{exact:true})).toBeVisible();
  await expect(runtime.getByText('127.0.0.1:11435')).toBeVisible();
  await expect(runtime.getByText('fixture/chat')).toBeVisible();
  await expect(runtime.getByText(/latest explicit check/i)).toBeVisible();
  await expect(runtime.getByRole('button',{name:/start|stop/i})).toHaveCount(0);
  expect(f.setupPosts).toEqual([
    {path:'/api/setup/test-connection',body:{port:11434},marker:'1'},
    {path:'/api/setup/test-connection',body:{port:11435},marker:'1'},
    {path:'/api/setup/connect',body:{port:11435},marker:'1'},
  ]);
  expect(f.dashboard.posts).toEqual([]);
  await page.reload();
  await expect(runtime.getByText('Connected (observe-only)',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Get started',exact:true})).toHaveCount(0);
});

test('reports connection failures and a saved connection whose last check failed',async({page})=>{
  const f=await setupFixture(page);
  f.setup.observation={port:11434,state:'unreachable',reason:'Could not reach the saved server.',model_ids:[],verified:false};
  await page.goto('/');
  const runtime=page.getByRole('region',{name:'Running server connection'});
  await expect(runtime.getByText('Saved connection is not verified',{exact:true})).toBeVisible();
  await expect(runtime.getByText('Could not reach the saved server.')).toBeVisible();
  await open(page);
  await guide(page).getByRole('button',{name:'Connect a running server'}).click();
  const port=guide(page).getByRole('textbox',{name:'Local server port'});
  await expect(port).toHaveValue('11434');
  const testConnection=guide(page).getByRole('button',{name:'Test connection'});
  await port.fill('http://127.0.0.1:11434');
  await expect(testConnection).toBeDisabled();
  await port.fill('1023');
  await expect(testConnection).toBeDisabled();
  await port.fill('11434');
  for(const [state,reason,copy] of [
    ['unreachable','unreachable','Could not reach a server on this port.'],
    ['invalid_response','wrong_api','The server did not return a compatible model list.'],
    ['skipped','socket_activated','This port is socket-activated and won’t be contacted.'],
  ]){
    f.setProbe({port:11434,state,reason,model_ids:[],verified:false});
    await testConnection.click();
    await expect(guide(page).getByRole('status').getByText(copy)).toBeVisible();
    await expect(guide(page).getByRole('button',{name:'Connect (observe-only)'})).toBeDisabled();
  }
  expect(f.setupPosts.map(p=>p.path)).toEqual(Array(3).fill('/api/setup/test-connection'));
});

test('a failed retest of a connected port immediately updates the Runtime without polling',async({page})=>{
  const f=await setupFixture(page);
  f.setup.observation={port:11434,state:'reachable',reason:'model_list_verified',model_ids:['fixture/chat'],verified:true};
  // Stop the dashboard's scheduled status poll; the new status must come from the retest.
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  const runtime=page.getByRole('region',{name:'Running server connection'});
  await expect(runtime.getByText('Connected (observe-only)',{exact:true})).toBeVisible();
  await expect(runtime.getByText('fixture/chat')).toBeVisible();
  await openFromHelp(page);
  const setup=guide(page);
  await setup.getByRole('button',{name:'Connect a running server'}).click();
  await expect(setup.getByRole('textbox',{name:'Local server port'})).toHaveValue('11434');
  f.setProbe({port:11434,state:'unreachable',reason:'unreachable',model_ids:[],verified:false});
  const start=f.requests.length;
  await setup.getByRole('button',{name:'Test connection'}).click();
  await expect(setup.getByRole('status').getByText('Could not reach a server on this port.')).toBeVisible();
  await expect(runtime.getByText('Saved connection is not verified',{exact:true})).toBeVisible();
  await expect(runtime.getByText('Could not reach a server on this port.')).toBeVisible();
  await expect(runtime.getByText('fixture/chat')).toHaveCount(0);
  expect(f.requests.slice(start).filter(request=>request.includes('/api/')).sort()).toEqual([
    'GET /api/setup/status','GET /api/status','POST /api/setup/test-connection',
  ]);
  expect(f.setupPosts).toEqual([{path:'/api/setup/test-connection',body:{port:11434},marker:'1'}]);
});

test('can save an empty model list without marking onboarding as verified',async({page})=>{
  const f=await setupFixture(page);
  f.setProbe({port:11434,state:'reachable',reason:'no_models',model_ids:[],verified:false});
  await page.goto('/');
  await open(page);
  const setup=guide(page);
  await setup.getByRole('button',{name:'Connect a running server'}).click();
  await setup.getByRole('textbox',{name:'Local server port'}).fill('11434');
  await setup.getByRole('button',{name:'Test connection'}).click();
  await expect(setup.getByRole('status').getByText('The server did not list any models.')).toBeVisible();
  const connect=setup.getByRole('button',{name:'Connect (observe-only)'});
  await expect(connect).toBeEnabled();
  await connect.click();
  const runtime=page.getByRole('region',{name:'Running server connection'});
  await expect(runtime.getByText('Connected (observe-only)',{exact:true})).toBeVisible();
  await expect(runtime.getByText('The server did not list any models.')).toBeVisible();
  expect(f.setup.observation?.verified).toBe(false);
});

test('guides a missing engine and missing model independently, with pinned CPU starter links',async({page})=>{
  const f=await setupFixture(page);
  Object.assign(f.setup,{starter:starterManifest});
  await page.goto('/');
  await open(page);
  await local(page);
  const setup=guide(page);
  await expect(setup.getByRole('heading',{name:'Run a model on this computer'})).toBeFocused();
  await expect(setup.getByRole('heading',{name:'Get llama.cpp'})).toBeVisible();
  await expect(setup.getByRole('heading',{name:'Get a model'})).toBeVisible();
  await setup.getByText('Advanced: manual CPU starter setup',{exact:true}).press('Enter');
  await expect(setup.getByText(/549,698,976 bytes/)).toBeVisible();
  await expect(setup.getByText(/extra RAM for the engine and context/)).toBeVisible();
  await expect(setup.getByText(/680 MiB|2 GiB and 4 GiB/)).toHaveCount(0);
  const tryStarter=setup.getByText('Try the pinned CPU starter after launch',{exact:true});
  await tryStarter.click({timeout:4000});
  await expect(setup.locator('pre').filter({hasText:'/v1/chat/completions'})).toContainText('http://127.0.0.1:PORT/v1/chat/completions');
  await tryStarter.click();
  await expect(setup.getByRole('link',{name:'Download llama.cpp b12359'})).toHaveAttribute('href','https://github.com/ggml-org/llama.cpp/releases/download/b12359/llama-b12359-bin-ubuntu-x64.tar.gz');
  await expect(setup.getByRole('link',{name:'Download the starter GGUF'})).toHaveAttribute('href','https://huggingface.co/unsloth/Qwen3.5-0.8B-MTP-GGUF/resolve/cf8a611f6ed2c2060046219a19f12cd3d5ecd67c/Qwen3.5-0.8B-Q4_K_M.gguf?download=true');
  const command=(name:string)=>setup.locator('section.command').filter({has:page.getByRole('heading',{name,exact:true})}).locator('pre');
  await setup.getByText('Terminal instructions to check and unpack the download',{exact:true}).click();
  await expect(command('Check and unpack llama.cpp')).toContainText('0bc1f091e8916102b6d8f2cf944233a620e90a0f856c72d0ce41150c65c2e72e');
  await expect(command('Check and unpack llama.cpp')).toContainText('tar --no-same-owner -xzf');
  await expect(setup.getByText('~/.local/share/lmdash/engines/llama-b12359/',{exact:true})).toBeVisible();
  await setup.getByText('Terminal instructions to check and unpack the download',{exact:true}).click();
  await setup.getByText('Check the model download',{exact:true}).click();
  await expect(command('Check the GGUF download')).toContainText('ac7c9d7a1b3e3695bb3bd50f8ceaa97f9c93e99ccc3d3d1a620301b6dd6d3d86');
  await expect(setup.getByRole('button',{name:'Preview & launch'})).toHaveCount(0);
  expect(f.setupPosts).toEqual([]);
  expect(f.requests.filter(request=>request.startsWith('Network:'))).toEqual([]);
});

test('checks a configured engine explicitly and enables preview without reloading',async({page})=>{
  const f=await setupFixture(page,{model:true});
  const configured={id:'configured',label:'Locally configured llama.cpp'};
  const unchecked:SetupStatus['engine']={state:'candidate',reason:'engine_registered_unchecked',candidates:[configured]};
  f.setup.engine=unchecked;
  await page.goto('/');
  await open(page);
  await local(page);
  const setup=guide(page);
  const check=setup.getByRole('button',{name:'Check engine compatibility'});
  const recheck=setup.getByRole('button',{name:'Check again'});
  await expect(setup.getByRole('heading',{name:'Engine registered — not checked'})).toBeVisible();
  await expect(page.getByText(/Help → Setup/).first()).toBeVisible();
  await recheck.click();
  await expect(setup.getByText('Setup and model library checked.')).toBeVisible();
  expect(f.requests).not.toContain('POST /api/preview');
  expect(f.setupPosts.map(post=>post.path)).toEqual(['/api/setup/recheck']);

  f.failEngine({state:'unsupported',reason:'engine_candidate_unsupported',candidates:[configured]});
  await check.press('Enter');
  await expect(setup.getByRole('alert')).toContainText('did not pass the llama.cpp compatibility check');
  await expect(recheck).toBeFocused();
  await expect(check).toBeEnabled();

  f.failEngine(null);
  await check.press('Space');
  await expect(setup.getByRole('heading',{name:'Engine ready'})).toBeVisible();
  await expect.poll(()=>f.requests.filter(request=>request==='POST /api/preview').length).toBeGreaterThan(0);
  expect(f.setupPosts.slice(1).map(post=>post.body)).toEqual([{candidate_id:'configured'},{candidate_id:'configured'}]);

  f.setup.engine=unchecked;
  f.dashboard.engine.available=false;
  await recheck.click();
  await expect(setup.getByRole('heading',{name:'Engine registered — not checked'})).toBeVisible();
  await expect(page.getByText(/Help → Setup/).first()).toBeVisible();
  await expect(page.getByRole('heading',{name:'Exact command',exact:true})).toHaveCount(0);
});

for(const kind of ['source','bundle','deb'] as const)test(`${kind} setup shows the commands for its installed CLI`,async({page})=>{
  const f=await setupFixture(page);
  f.setup.install_kind=kind;
  await page.goto('/');
  await open(page);
  await local(page);
  const setup=guide(page);
  const cli=kind==='deb'?'/usr/bin/lmdash':kind==='source'?'.venv/bin/python -B -m lmdash':'~/.local/bin/lmdash';
  await expect(setup.locator('pre:visible')).toHaveText([
    `${cli} setup plan --json --details --llama-binary '/absolute/path/to/llama-server'`,
    `${cli} setup apply 'PLAN_ID'`,
  ]);
  const source=/same checkout that.s serving this dashboard/;
  const bundle=/from any directory/;
  const enginePlan=setup.locator('.local-setup-plan').filter({has:page.getByRole('heading',{name:'Plan a custom llama.cpp registration'})});
  await expect(enginePlan.getByText(kind==='source'?source:bundle)).toBeVisible();
  await expect(enginePlan.getByText(kind==='source'?bundle:source)).toHaveCount(0);
  await expect(enginePlan.getByText(/same profile environment/)).toBeVisible();
  if(kind==='deb'){
    await setup.getByText('Set a model folder',{exact:true}).click();
    await expect(setup.getByText(`${cli} setup plan --json --details --model-root '/absolute/path/to/model folder'`,{exact:true})).toBeVisible();
  }
});

test('rechecks a missing engine without starting anything and registers only an explicit candidate',async({page})=>{
  const f=await setupFixture(page,{model:true});
  await page.goto('/');
  await open(page);
  await local(page);
  const setup=guide(page);
  await expect(setup.getByRole('heading',{name:'Get llama.cpp'})).toBeVisible();
  await expect(setup.getByRole('heading',{name:'Get a model'})).toHaveCount(0);

  const starter={id:'pinned',label:'llama.cpp CPU starter (b12359)'}, alternate={id:'system',label:'System llama.cpp package'};
  f.setup.engine={state:'candidate',reason:'engine_candidate_found',candidates:[starter,alternate]};
  const start=f.requests.length;
  await setup.getByRole('button',{name:'Check again'}).click();
  await expect(setup.getByText(starter.label,{exact:true})).toBeVisible();
  await expect.poll(()=>f.requests.slice(start)).toEqual(expect.arrayContaining(['POST /api/setup/recheck','GET /api/library']));
  const recheck={path:'/api/setup/recheck',body:{},marker:'1'};
  expect(f.setupPosts).toEqual([recheck]);
  f.failEngine({state:'needs_input',reason:'engine_candidate_unexecutable',candidates:[alternate]});
  const useEngine=(label:string)=>setup.getByRole('button',{name:'Use this engine',description:label});
  await useEngine(starter.label).press('Enter');
  await expect(setup.getByRole('alert')).toContainText('This candidate is no longer executable.');
  await expect(setup.getByText('Engine check complete.',{exact:true})).toHaveCount(0);
  await expect(setup.getByRole('button',{name:'Check again'})).toBeFocused();
  await expect(useEngine(starter.label)).toHaveCount(0);
  await expect(useEngine(alternate.label)).toBeEnabled();
  f.failEngine(null);
  await useEngine(alternate.label).press('Enter');
  await expect(setup.getByRole('button',{name:'Preview & launch'})).toBeVisible();
  await expect(setup.getByRole('status')).toHaveText('Engine check complete.');
  expect(f.setupPosts).toEqual([recheck,...[starter,alternate].map(({id})=>({path:'/api/setup/engine',body:{candidate_id:id},marker:'1'}))]);
  expect(f.requests.filter(request=>/POST \/api\/(library\/scan|launch|stop|services\/)/.test(request))).toEqual([]);
});

test('uses the real Add GGUF on mobile with an unchanged path containing spaces',async({page})=>{
  await page.setViewportSize({width:390,height:780});
  const f=await setupFixture(page,{engine:true});
  await page.goto('/');
  await open(page);
  await local(page);
  const setup=guide(page);
  await expect(setup.getByRole('heading',{name:'Get a model'})).toBeVisible();
  await expect(setup.getByRole('heading',{name:'Get llama.cpp'})).toHaveCount(0);
  await expect(setup.getByRole('button',{name:'Scan configured folder'})).toHaveCount(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await setup.getByRole('button',{name:'Add a GGUF you already have'}).press('Enter');
  await expect(setup).toHaveCount(0);
  const add=page.getByRole('region',{name:'Model library'}).getByRole('button',{name:'Add GGUF'});
  await expect(add).toBeFocused();
  await page.keyboard.press('Enter');
  const path='/home/test/My Models/Qwen Instruct.gguf';
  const input=page.getByRole('textbox',{name:'GGUF path'});
  await expect(input).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(add).toBeFocused();
  await page.keyboard.press('Enter');
  await input.fill(path);
  await page.getByRole('button',{name:'Add to library'}).click();
  await expect(page.getByRole('heading',{name:'Added GGUF'})).toBeVisible();
  await expect(page.getByRole('region',{name:'Launch configuration'})).toBeFocused();
  expect(f.libraryPosts).toEqual([{path:'/api/library/add',body:{path}}]);
  await expect(resume(page)).toBeInViewport();
  await resume(page).press('Enter');
  await expect(setup.getByRole('heading',{name:'Run a model on this computer'})).toBeFocused();
  await expect(setup.getByRole('heading',{name:'Model ready'})).toBeVisible();
  await setup.getByRole('button',{name:'Skip for now'}).press('Space');
  await expect(resume(page)).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Help',exact:true})).toBeFocused();
});

test('a partially added split GGUF reports its missing shard and cannot launch',async({page})=>{
  const f=await setupFixture(page,{engine:true});
  await page.goto('/');
  await open(page);
  await local(page);
  await guide(page).getByRole('button',{name:'Add a GGUF you already have'}).click();
  await page.keyboard.press('Enter');
  const path='/home/test/Downloads/Example-00001-of-00002.gguf';
  await page.getByRole('textbox',{name:'GGUF path'}).fill(path);
  await page.getByRole('button',{name:'Add to library'}).click();
  await expect(page.getByText(/Example-00002-of-00002\.gguf: No such file/)).toBeVisible();
  await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  await openFromHelp(page);
  await local(page);
  await expect(guide(page).getByRole('heading',{name:'Get a model'})).toBeVisible();
  expect(f.libraryPosts).toEqual([{path:'/api/library/add',body:{path}}]);
});

test('explains how to set a model folder in the library and local guide without mutating',async({page,context})=>{
  const f=await setupFixture(page);
  f.setup.install_kind='bundle';
  await context.grantPermissions(['clipboard-read','clipboard-write']);
  await page.setViewportSize({width:1180,height:900});
  let releaseLibrary!:()=>void;
  const libraryGate=new Promise<void>(resolve=>{releaseLibrary=resolve;});
  await page.route('**/api/library',async route=>{await libraryGate;await route.fallback();},{times:1});
  await page.goto('/');
  const library=page.getByRole('region',{name:'Model library'});
  try{
    await expect(library.getByText('Reading library…')).toBeVisible();
    await expect(library.getByText('Not configured',{exact:true})).toHaveCount(0);
    await expect(library.getByText('Set a model folder',{exact:true})).toHaveCount(0);
  }finally{releaseLibrary();}
  await expect(library.getByRole('button',{name:'Scan folder'})).toBeDisabled();
  await expect(library.getByRole('button',{name:'Add GGUF'})).toBeEnabled();
  const preview="~/.local/bin/lmdash setup plan --json --details --model-root '/absolute/path/to/model folder'";
  async function readPlan(parent:ReturnType<typeof guide>){
    const disclosure=parent.locator('details').filter({has:page.getByText('Set a model folder',{exact:true})});
    await disclosure.locator('summary').press('Enter');
    await expect(disclosure.locator('pre:visible')).toHaveText([preview,"~/.local/bin/lmdash setup apply 'PLAN_ID'"]);
    await expect(disclosure.getByText(/restart only this dashboard instance/i)).toBeVisible();
    await disclosure.getByRole('button',{name:'Copy command'}).first().press('Enter');
    await expect(disclosure.getByRole('button',{name:'Copied',exact:true})).toBeVisible();
    expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(preview);
    await disclosure.locator('summary').press('Space');
    await expect(disclosure.locator('pre:visible')).toHaveCount(0);
  }
  await readPlan(library);
  await open(page);
  await local(page);
  await readPlan(guide(page));
  expect(f.requests.filter(request=>request.startsWith('POST '))).toEqual([]);
});

test('shows folder CLI guidance instead of guessing when setup status is unavailable',async({page})=>{
  await setupFixture(page);
  await page.route('**/api/setup/status',route=>route.fulfill({status:503,json:{detail:'Setup unavailable'}}));
  await page.goto('/');
  const library=page.getByRole('region',{name:'Model library'});
  await library.getByText('Set a model folder',{exact:true}).press('Enter');
  await expect(library.getByText(/SETUP\.md/)).toBeVisible();
  await expect(library.locator('pre')).toHaveCount(0);
});

test('focuses the existing Scan folder control without scanning unless activated',async({page})=>{
  const f=await setupFixture(page,{engine:true,root:'/fixtures/models'});
  await page.goto('/');
  await open(page);
  await local(page);
  await guide(page).getByRole('button',{name:'Scan configured folder'}).click();
  await expect(page.getByRole('button',{name:'Scan folder'})).toBeFocused();
  await expect(page.getByRole('button',{name:'Scan folder'})).toBeEnabled();
  await expect(page.getByText('Set a model folder',{exact:true})).toHaveCount(0);
  expect(f.libraryPosts).toEqual([]);
  await expect(page.getByText('Scan complete')).toHaveCount(0);
  await page.keyboard.press('Enter');
  await expect(page.getByText(/Scan complete/)).toBeVisible();
  expect(f.libraryPosts).toEqual([{path:'/api/library/scan',body:{}}]);
});

for(const [destination,detour] of [['Add GGUF','Optional integrations'],['Scan folder','Replay tour']] as const){
  test(`${detour} preserves the ready model guide after ${destination}`,async({page})=>{
    await page.setViewportSize({width:390,height:780});
    await setupFixture(page,{engine:true,root:'/fixtures/models'});
    await page.goto('/');
    await open(page);
    await local(page);
    const adding=destination==='Add GGUF';
    await guide(page).getByRole('button',{name:adding?'Add a GGUF you already have':'Scan configured folder'}).press('Enter');
    await expect(page.getByRole('button',{name:destination,exact:true})).toBeFocused();
    await page.keyboard.press('Enter');
    if(adding){
      await page.getByRole('textbox',{name:'GGUF path'}).fill('/fixtures/models/Added GGUF.gguf');
      await page.getByRole('button',{name:'Add to library'}).press('Enter');
      await expect(page.getByRole('heading',{name:'Added GGUF'})).toBeVisible();
    }else await expect(page.getByText(/Scan complete/)).toBeVisible();
    await expect(resume(page)).toBeInViewport();

    const help=page.getByRole('button',{name:'Help',exact:true});
    await help.press('Enter');
    await page.getByRole('button',{name:detour,exact:true}).press('Enter');
    if(adding){
      const integrations=page.getByRole('region',{name:'Optional integrations'});
      await expect(integrations.getByRole('heading')).toBeFocused();
      await integrations.getByRole('button',{name:'Skip integrations'}).press('Enter');
    }else{
      await expect(page.getByRole('region',{name:'Model library'})).toBeFocused();
      await page.getByRole('button',{name:'Dismiss tour'}).press('Enter');
    }
    await expect(help).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(resume(page)).toBeFocused();
    await expect(resume(page)).toBeInViewport();
    await page.keyboard.press('Enter');
    await expect(guide(page).getByRole('heading',{name:'Run a model on this computer'})).toBeFocused();
    await expect(guide(page).getByRole('heading',{name:'Model ready'})).toBeVisible();
  });
}

test('ready local prerequisites open the real preview workspace without launching',async({page})=>{
  const f=await setupFixture(page,{model:true,engine:true});
  await page.goto('/');
  await expect(page.getByRole('heading',{name:'Launch workspace'})).toBeVisible();
  await expect(page.getByRole('button',{name:'Get started',exact:true})).toHaveCount(0);
  await openFromHelp(page);
  await local(page);
  await expect(guide(page).getByRole('heading',{name:'Get llama.cpp'})).toHaveCount(0);
  await expect(guide(page).getByRole('heading',{name:'Get a model'})).toHaveCount(0);
  await guide(page).getByRole('button',{name:'Preview & launch'}).click();
  await expect(page.getByRole('region',{name:'Launch configuration'})).toBeFocused();
  await expect(page.getByRole('button',{name:'Launch model'})).toBeEnabled();
  await expect(page.getByRole('combobox',{name:'Saved preset'})).toHaveValue('cpu');
  await expect(page.getByRole('spinbutton',{name:'Context length'})).toHaveValue('2048');
  await expect(page.getByRole('textbox',{name:'GPU layers'})).toHaveValue('0');
  await expect(page.getByRole('heading',{name:'Exact command'})).toBeVisible();
  expect(f.requests.filter(request=>request.startsWith('POST /api/launch'))).toEqual([]);
});

test('without a user service manager, copies an exact foreground command and connects observe-only',async({page,context})=>{
  const f=await setupFixture(page,{engine:true,root:'/test/models'});
  f.setup.supervisor={available:false,reason:'user_manager_unavailable'};
  const command="'/test/CPU Starter/llama-server' -m '/test/My Model.gguf' --host 127.0.0.1 --port 11434 -ngl 0";
  f.reviewCommand(command);
  await page.goto('/');
  await open(page);
  await local(page);
  const setup=guide(page);
  await expect(setup.getByText(/Managed Start\/Stop is unavailable/)).toBeVisible();
  await setup.getByRole('button',{name:'Scan configured folder'}).press('Enter');
  await expect(page.getByRole('button',{name:'Scan folder'})).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByText('Scan complete · 1 indexed')).toBeVisible();
  expect(f.libraryPosts).toEqual([{path:'/api/library/scan',body:{}}]);
  await expect(resume(page)).toBeVisible();
  await resume(page).press('Enter');
  await expect(setup.getByRole('heading',{name:'Run a model on this computer'})).toBeFocused();
  await expect(setup.getByRole('heading',{name:'Model ready'})).toBeVisible();
  await expect(setup.getByText(command,{exact:true})).toHaveCount(0);
  expect(f.setupPosts).toEqual([]);
  await setup.getByRole('button',{name:'Check again'}).click();
  await expect(setup.getByText(command,{exact:true})).toBeVisible();
  await context.grantPermissions(['clipboard-read','clipboard-write']);
  await setup.getByRole('button',{name:'Copy command',exact:true}).click();
  await expect(setup.getByRole('button',{name:'Copied',exact:true})).toBeVisible();
  expect(await page.evaluate(()=>navigator.clipboard.readText())).toBe(command);
  await expect(setup.getByRole('button',{name:'Preview & launch'})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Launch model'})).toBeDisabled();
  await setup.getByRole('button',{name:'Connect the server from your terminal'}).click();
  const port=setup.getByRole('textbox',{name:'Local server port'});
  await expect(port).toBeFocused();
  await port.fill('11434');
  await setup.getByRole('button',{name:'Test connection'}).click();
  await setup.getByRole('button',{name:'Connect (observe-only)'}).click();
  await expect(page.getByRole('region',{name:'Running server connection'}).getByText('Connected (observe-only)',{exact:true})).toBeVisible();
  expect(f.requests.filter(request=>/POST \/api\/(launch|stop|services\/)/.test(request))).toEqual([]);
});

test('the separately observed port cannot be used as a managed launch target',async({page})=>{
  const f=await setupFixture(page,{engine:true,model:true});
  f.setup.observation={port:8222,state:'reachable',reason:'model_list_verified',model_ids:['separate/model'],verified:true};
  await page.goto('/');
  await expect(page.getByRole('heading',{name:'No managed model running'})).toBeVisible();
  const launch=page.getByRole('button',{name:'Launch model'});
  await expect(launch).toBeDisabled();
  await expect(page.getByText(/This port is reserved for an observe-only connection/)).toBeVisible();
  await page.getByRole('spinbutton',{name:'Port',exact:true}).fill('8223');
  await expect(launch).toBeEnabled();
  expect(f.requests.filter(request=>request.startsWith('POST /api/launch'))).toEqual([]);
});

test('optional integration guidance is inert and can be declined',async({page})=>{
  const f=await setupFixture(page);
  await page.goto('/');
  const help=page.getByRole('button',{name:'Help',exact:true});
  const optional=page.getByRole('region',{name:'Optional integrations'});
  await expect(optional).toHaveCount(0);
  const monitor=page.getByRole('region',{name:'Integrations',exact:true});
  await expect(monitor.getByText('No integrations connected.')).toBeVisible();
  await help.click();
  await page.getByRole('button',{name:'Optional integrations',exact:true}).press('Enter',{timeout:4000});
  await expect(optional.getByRole('heading',{name:'Optional integrations'})).toBeFocused();
  const service=optional.getByRole('combobox',{name:'Integration'});
  await expect(service.getByRole('option')).toHaveText(['ComfyUI','Kokoro','Parakeet']);
  await expect(optional.getByRole('link',{name:'ComfyUI installation docs'})).toHaveAttribute('href','https://docs.comfy.org/installation/manual_install');
  await service.selectOption('kokoro');
  await expect(optional.getByText(/compatible local wrapper/i)).toBeVisible();
  await expect(optional.getByRole('link',{name:'Kokoro-FastAPI project'})).toHaveAttribute('href','https://github.com/remsky/Kokoro-FastAPI');
  await service.selectOption('parakeet');
  await expect(optional.getByText(/model, not an HTTP service/i)).toBeVisible();
  await expect(optional.getByRole('link',{name:'NVIDIA Parakeet model docs'})).toHaveAttribute('href','https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3');
  await expect(optional.locator('pre, code')).toHaveCount(0);
  await optional.getByRole('button',{name:'Skip integrations'}).press('Space');
  await expect(optional).toHaveCount(0);
  await expect(help).toBeFocused();
  await expect(monitor.getByText('No integrations connected.')).toBeVisible();
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect.poll(()=>f.requests.filter(request=>request==='GET /api/status').length).toBeGreaterThan(1);
  expect(f.requests.filter(request=>request.includes(' /api/')||request.startsWith('Network:')).filter(request=>
    !['GET /api/setup/status','GET /api/status','GET /api/library','GET /api/logs'].includes(request))).toEqual([]);
});

test('connects only a tested integration port and rechecks that saved port without control',async({page})=>{
  const f=await setupFixture(page);
  let ready=true;
  f.setIntegrationCheck((id,port)=>({id,port,name:'ComfyUI',kind:'Image',state:ready?'running':'stopped',
    label:ready?'Running':'Not reachable',detail:ready?'Verified read-only metadata on localhost.':'Nothing is listening on this localhost port.',
    mode:ready?'observed':'not_connected',actions:ready?['start','stop']:[],url:`http://127.0.0.1:${port}/`}));
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  await page.getByRole('button',{name:'Help',exact:true}).click();
  await page.getByRole('button',{name:'Optional integrations',exact:true}).click();
  const setup=page.getByRole('region',{name:'Optional integrations'});
  const port=setup.getByRole('textbox',{name:'Local service port'});
  const check=setup.getByRole('button',{name:'Test connection'});
  const connect=setup.getByRole('button',{name:'Connect (observe-only)'});
  const monitor=page.getByRole('region',{name:'Integrations',exact:true});
  const link=monitor.getByRole('link',{name:'Open ComfyUI (last verified)',exact:true});
  for(const invalid of ['http://127.0.0.1:8188','1023','1e4','65536']){
    await port.fill(invalid,{timeout:4000});
    await expect(check).toBeDisabled();
  }
  await port.fill('18381');
  await expect(connect).toBeDisabled();
  await check.press('Enter');
  await expect(setup.getByRole('status')).toContainText('Select Connect to save');
  await expect(monitor.getByText('No integrations connected.')).toBeVisible();
  await port.fill('18382');
  await expect(connect).toBeDisabled();
  await check.click();
  await setup.getByRole('combobox',{name:'Integration'}).selectOption('kokoro');
  await expect(connect).toBeDisabled();
  await setup.getByRole('combobox',{name:'Integration'}).selectOption('comfyui');
  await port.fill('18382');
  await check.click();
  await expect(connect).toBeEnabled();
  await connect.press('Enter');
  await expect(link).toHaveAttribute('href','http://127.0.0.1:18382/');
  await expect(monitor.getByText('Reachable at last check',{exact:true})).toBeVisible();
  await expect(monitor.getByText('127.0.0.1:18382',{exact:true})).toBeVisible();
  await expect(monitor.getByText('Running',{exact:true})).toHaveCount(0);
  await expect(monitor.getByRole('button',{name:/start|stop/i})).toHaveCount(0);
  await expect(setup.getByRole('status')).toContainText('Connected (observe-only)');
  await setup.getByRole('button',{name:'Done'}).click();
  await monitor.getByRole('button',{name:'Recheck connection for ComfyUI'}).press('Enter');
  await expect(port).toHaveValue('18382');
  ready=false;
  await check.press('Space');
  await expect(setup.getByRole('status')).toContainText('Nothing is listening on this localhost port.');
  await expect(setup.getByRole('status')).toContainText('check the port and try again');
  await expect(monitor.getByText('Needs attention',{exact:true})).toBeVisible();
  await expect(link).toHaveCount(0);
  await expect(connect).toBeDisabled();
  await expect(setup.getByRole('alert')).toHaveCount(0);
  expect(f.setupPosts).toEqual([[18381,'test'],[18382,'test'],[18382,'test'],[18382,'connect'],[18382,'test']].map(([port,action])=>
    ({path:`/api/setup/integrations/comfyui/${action}`,body:{port},marker:'1'})));
  expect(f.requests.filter(request=>request.startsWith('Network:'))).toEqual([]);
  expect(f.dashboard.posts).toEqual([]);
});

test('an observed row opens its own saved port for explicit recheck without probing',async({page})=>{
  const f=await setupFixture(page);
  const kokoro:IntegrationRow={id:'kokoro',name:'Kokoro',kind:'TTS',port:18384,state:'running',label:'Running',detail:'Metadata matched.',mode:'observed',actions:[]};
  f.integrations.set(kokoro.id,kokoro);
  f.setIntegrationCheck((id,port)=>({...kokoro,id,port}));
  await page.goto('/');
  await expect.poll(()=>f.requests.filter(request=>request==='GET /api/status').length).toBeGreaterThan(1);
  expect(f.setupPosts).toEqual([]);
  const recheck=page.getByRole('button',{name:'Recheck connection for Kokoro'});
  await recheck.press('Enter');
  const optional=page.getByRole('region',{name:'Optional integrations'});
  await expect(optional.getByRole('heading')).toBeFocused();
  await expect(optional.getByRole('combobox',{name:'Integration'})).toHaveValue('kokoro');
  await expect(optional.getByRole('textbox',{name:'Local service port'})).toHaveValue('18384');
  expect(f.setupPosts).toEqual([]);
  await optional.getByRole('button',{name:'Test connection'}).press('Enter');
  await expect(optional.getByRole('status')).toContainText('This port is already saved');
  await optional.getByRole('button',{name:'Done'}).press('Enter');
  await expect(recheck).toBeFocused();
  expect(f.setupPosts).toEqual([{path:'/api/setup/integrations/kokoro/test',body:{port:18384},marker:'1'}]);
});

test('reopening an observed row resets edited service, port and test result',async({page})=>{
  const f=await setupFixture(page);
  const kokoro:IntegrationRow={id:'kokoro',name:'Kokoro',kind:'TTS',port:18384,state:'running',label:'Running',detail:'Metadata matched.',mode:'observed',actions:[]};
  f.integrations.set(kokoro.id,kokoro);
  f.setIntegrationCheck((id,port)=>({...kokoro,id,port}));
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  const recheck=page.getByRole('button',{name:'Recheck connection for Kokoro'});
  const optional=page.getByRole('region',{name:'Optional integrations'});
  const service=optional.getByRole('combobox',{name:'Integration'});
  const input=optional.getByRole('textbox',{name:'Local service port'});
  const testConnection=optional.getByRole('button',{name:'Test connection'});
  const connect=optional.getByRole('button',{name:'Connect (observe-only)'});
  await recheck.press('Enter');
  await service.selectOption('parakeet');
  await input.fill('18385');
  await testConnection.press('Enter');
  await expect(connect).toBeEnabled();
  await recheck.press('Enter');
  await expect(optional.getByRole('heading')).toBeFocused();
  await expect(service).toHaveValue('kokoro');
  await expect(input).toHaveValue('18384');
  await expect(optional.getByRole('status',{includeHidden:true})).toBeEmpty();
  await expect(connect).toBeDisabled();
  expect(f.setupPosts).toHaveLength(1);
  await testConnection.press('Enter');
  await expect(optional.getByRole('status')).toContainText('This port is already saved');
  expect(f.setupPosts).toEqual([
    {path:'/api/setup/integrations/parakeet/test',body:{port:18385},marker:'1'},
    {path:'/api/setup/integrations/kokoro/test',body:{port:18384},marker:'1'},
  ]);
});

test('reopening the same row supersedes a pending saved-port response',async({page})=>{
  const f=await setupFixture(page);
  const kokoro:IntegrationRow={id:'kokoro',name:'Kokoro',kind:'TTS',port:18384,state:'running',label:'Running',detail:'Current check.',mode:'observed',actions:[]};
  f.integrations.set(kokoro.id,kokoro);
  f.setIntegrationCheck((id,port)=>({...kokoro,id,port}));
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  let release!:()=>void;
  const hold=new Promise<void>(resolve=>{release=resolve;});
  let received!:()=>void;
  const pending=new Promise<void>(resolve=>{received=resolve;});
  const path='/api/setup/integrations/kokoro/test';
  await page.route(`**${path}`,async route=>{
    received();
    await hold;
    await route.fulfill({json:{...kokoro,detail:'Superseded check.'}});
  },{times:1});
  try{
    await page.goto('/');
    const recheck=page.getByRole('button',{name:'Recheck connection for Kokoro'});
    const optional=page.getByRole('region',{name:'Optional integrations'});
    const result=optional.getByRole('status',{includeHidden:true});
    const check=optional.getByRole('button',{name:'Test connection'});
    const statusPolls=()=>f.requests.filter(request=>request==='GET /api/status').length;
    await recheck.press('Enter');
    await check.press('Enter');
    await pending;
    await expect(result).toContainText('Checking read-only');
    await recheck.press('Enter');
    await expect(check).toBeEnabled();
    await expect(result).toBeEmpty();
    const superseded=page.waitForResponse(response=>response.url().endsWith(path));
    const before=statusPolls();
    release();
    await (await superseded).finished();
    await check.press('Enter');
    await expect(result).toContainText('Current check.');
    expect(statusPolls()).toBe(before+1);
    expect(f.setupPosts).toEqual([{path,body:{port:18384},marker:'1'}]);
  }finally{release();}
});

test('a legacy integration keeps its controls but cannot be replaced by an observe-only connection',async({page})=>{
  const f=await setupFixture(page,{legacy:true});
  const legacy:Service={id:'comfyui',name:'ComfyUI',kind:'Image',port:8188,state:'running',label:'Running',detail:'Healthy.',actions:['stop']};
  f.integrations.set(legacy.id,legacy);
  f.setIntegrationCheck((id,port)=>({...legacy,id,port,mode:'observed',actions:[]}));
  await page.goto('/');
  const monitor=page.getByRole('region',{name:'Integrations',exact:true});
  await expect(monitor.getByRole('button',{name:'Stop ComfyUI'})).toBeEnabled();
  await monitor.getByRole('button',{name:'Set up integrations'}).click();
  const optional=page.getByRole('region',{name:'Optional integrations'});
  await optional.getByRole('textbox',{name:'Local service port'}).fill('18383');
  await optional.getByRole('button',{name:'Test connection'}).press('Enter');
  const connect=optional.getByRole('button',{name:'Connect (observe-only)'});
  await expect(optional.getByRole('status')).toContainText('existing legacy integration cannot be replaced');
  await expect(connect).toBeDisabled();
  await connect.press('Enter');
  expect(f.setupPosts).toEqual([{path:'/api/setup/integrations/comfyui/test',body:{port:18383},marker:'1'}]);
});

test('a busy integration poll keeps the last rows and legacy guard but disables actions',async({page})=>{
  const f=await setupFixture(page);
  const legacy:Service={id:'comfyui',name:'ComfyUI',kind:'Image',port:8188,state:'running',label:'Running',detail:'Healthy.',actions:['stop'],url:'http://127.0.0.1:8188/'};
  const kokoro:IntegrationRow={id:'kokoro',name:'Kokoro',kind:'TTS',port:18384,state:'running',label:'Running',detail:'Metadata matched.',mode:'observed',actions:[]};
  f.integrations.set(legacy.id,legacy);
  f.integrations.set(kokoro.id,kokoro);
  f.setIntegrationCheck((id,port)=>({...legacy,id,port,mode:'observed',actions:[]}));
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  const monitor=page.getByRole('region',{name:'Integrations',exact:true});
  const stop=monitor.getByRole('button',{name:'Stop ComfyUI'});
  const recheck=monitor.getByRole('button',{name:'Recheck connection for Kokoro'});
  const link=monitor.getByRole('link',{name:'Open ComfyUI'});
  const busy=monitor.getByText('Integration status is busy.',{exact:false});
  const optional=page.getByRole('region',{name:'Optional integrations'});
  const check=optional.getByRole('button',{name:'Test connection'});
  const connect=optional.getByRole('button',{name:'Connect (observe-only)'});
  const service=optional.getByRole('combobox',{name:'Integration'});
  const port=optional.getByRole('textbox',{name:'Local service port'});
  await expect(stop).toBeEnabled();
  await expect(recheck).toBeEnabled();
  await expect(link).toBeVisible();
  await monitor.getByRole('button',{name:'Set up integrations'}).click();
  const legacyGuard=optional.getByText(/existing legacy integration cannot be replaced/);
  await expect(legacyGuard).toBeVisible();
  await expect(connect).toBeDisabled();
  await service.selectOption('parakeet');
  await port.fill('18383');
  await check.press('Enter');
  await expect(connect).toBeEnabled();

  // Responses change only at controlled clock ticks. No test or save is needed to recover.
  f.setServicesBusy(true);
  await page.clock.runFor(2500);
  await expect(busy).toBeVisible();
  await expect(monitor.getByText('No integrations connected.')).toHaveCount(0);
  await expect(monitor.getByText('127.0.0.1:18384')).toBeVisible();
  await expect(stop).toBeDisabled();
  await expect(recheck).toBeDisabled();
  await expect(link).toHaveCount(0);
  await expect(check).toBeDisabled();
  await expect(connect).toBeDisabled();
  await connect.press('Enter');
  await check.press('Enter');
  await service.selectOption('comfyui');
  await expect(legacyGuard).toBeVisible();
  await expect(port).toHaveValue('8188');

  f.integrations.set(kokoro.id,{...kokoro,port:18386});
  f.setServicesBusy(false);
  await page.clock.runFor(2500);
  await expect(monitor.getByText('127.0.0.1:18386')).toBeVisible();
  await expect(busy).toHaveCount(0);
  await expect(stop).toBeEnabled();
  await expect(recheck).toBeEnabled();
  await expect(link).toBeVisible();
  await expect(check).toBeEnabled();
  await expect(connect).toBeDisabled();
  await recheck.press('Enter');
  await expect(port).toHaveValue('18386');
  expect(f.setupPosts).toEqual([{path:'/api/setup/integrations/parakeet/test',body:{port:18383},marker:'1'}]);
  expect(f.dashboard.posts).toEqual([]);
});

test('an initial busy poll is not treated as a confirmed empty integration list',async({page})=>{
  const f=await setupFixture(page);
  f.setServicesBusy(true);
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  const monitor=page.getByRole('region',{name:'Integrations',exact:true});
  const empty=monitor.getByText('No integrations connected.');
  await expect(monitor.getByText('Integration status is busy.',{exact:false})).toBeVisible();
  await expect(empty).toHaveCount(0);
  f.setServicesBusy(false);
  await page.clock.runFor(2500);
  await expect(empty).toBeVisible();
  expect(f.setupPosts).toEqual([]);
});

test('closing a row Recheck returns keyboard focus to setup if the row became busy',async({page})=>{
  const f=await setupFixture(page);
  const kokoro:IntegrationRow={id:'kokoro',name:'Kokoro',kind:'TTS',port:18384,state:'running',label:'Running',detail:'Last check.',mode:'observed',actions:[]};
  f.integrations.set(kokoro.id,kokoro);
  await page.setViewportSize({width:390,height:780});
  await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-01-01T00:01:00Z'));
  await page.goto('/');
  await page.getByRole('button',{name:'Monitor',exact:true}).press('Enter');
  const monitor=page.getByRole('region',{name:'Integrations',exact:true});
  const recheck=monitor.getByRole('button',{name:'Recheck connection for Kokoro'});
  await recheck.press('Enter');
  const optional=page.getByRole('region',{name:'Optional integrations'});
  await expect(optional.getByRole('heading')).toBeFocused();
  f.setServicesBusy(true);
  await page.clock.runFor(2500);
  await expect(recheck).toBeDisabled();
  await optional.getByRole('button',{name:'Done'}).press('Enter');
  await expect(optional).toHaveCount(0);
  await expect(monitor.getByRole('button',{name:'Set up integrations'})).toBeFocused();
  expect(f.setupPosts).toEqual([]);
});

test('a tested managed integration is not offered as a new observe-only connection',async({page})=>{
  const f=await setupFixture(page);
  const managed:IntegrationRow={id:'comfyui',name:'ComfyUI',kind:'Image',mode:'managed',port:18383,state:'running',label:'Running',detail:'Healthy.',actions:['stop'],action_token:'target-verified-1'};
  f.integrations.set(managed.id,managed);
  f.setIntegrationCheck((id,port)=>({...managed,id,port,mode:'observed',actions:[],action_token:undefined}));
  await page.goto('/');
  const monitor=page.getByRole('region',{name:'Integrations',exact:true});
  const openIntegrations=monitor.getByRole('button',{name:'Set up integrations'});
  await expect(monitor.getByRole('button',{name:'Stop ComfyUI'})).toBeEnabled();
  await openIntegrations.click();
  const setup=page.getByRole('region',{name:'Optional integrations'});
  await expect(setup.getByRole('textbox',{name:'Local service port'})).toHaveValue('18383');
  await setup.getByRole('button',{name:'Test connection'}).click();
  await expect(setup.getByRole('status')).toContainText('already managed',{timeout:4000});
  await expect(setup.getByRole('button',{name:'Connect (observe-only)'})).toBeDisabled();
  await setup.getByRole('button',{name:'Done'}).press('Enter');
  await expect(openIntegrations).toBeFocused();
  expect(f.setupPosts).toEqual([{path:'/api/setup/integrations/comfyui/test',body:{port:18383},marker:'1'}]);
});

for(const [device,width,height] of [['desktop',1180,820],['mobile',390,780]] as const){
  test(`tour step 2 retains keyboard focus when the launch editor loads late on ${device}`,async({page})=>{
    await page.setViewportSize({width,height});
    const f=await setupFixture(page,{engine:true,model:true});
    let release!:()=>void;
    const held=new Promise<void>(resolve=>{release=resolve;});
    await page.route(/\/api\/(library|status)$/,async route=>{await held;await route.fallback();});
    await page.goto('/');
    await replay(page);
    const tour=page.getByRole('region',{name:'Workspace tour'});
    await page.keyboard.press('Tab');
    await expect(tour.getByRole('button',{name:'Next'})).toBeFocused();
    await page.keyboard.press('Enter');
    const configuration=page.getByRole('region',{name:'Launch configuration'});
    await expect(configuration).toBeFocused();
    await expect(configuration.getByRole('heading',{name:'Waiting for the library'})).toBeVisible();
    release();
    await expect(configuration.getByRole('heading',{name:'Launch workspace'})).toBeVisible();
    await expect(configuration).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(tour.getByRole('button',{name:'Back'})).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(tour.getByRole('button',{name:'Next'})).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('region',{name:'Integrations',exact:true})).toBeFocused();
    expect(f.requests.filter(request=>request.startsWith('POST ')||request.startsWith('Network:'))).toEqual([]);
  });

  test(`keyboard tour follows the real workspace panels on ${device}`,async({page})=>{
    await page.setViewportSize({width,height});
    const f=await setupFixture(page,device==='desktop'?{legacy:true}:{});
    await page.goto('/');
    if(device==='desktop')await expect(page.getByRole('region',{name:'Launch configuration'}).locator('pre')).toContainText('llama-server');
    const tour=page.getByRole('region',{name:'Workspace tour'});
    const announcement=page.getByRole('status',{name:'Tour progress'});
    const help=page.getByRole('button',{name:'Help',exact:true});
    const pane=(name:string)=>page.getByRole('region',{name,exact:true});
    await expect(tour).toHaveCount(0);
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.locator('body')).toBeFocused();
    const start=f.requests.length;
    await help.focus();
    await page.keyboard.press('Enter');
    for(const name of ['Setup','Optional integrations','Replay tour']){
      await page.keyboard.press('Tab');
      await expect(page.getByRole('button',{name,exact:true})).toBeFocused({timeout:4000});
    }
    await page.keyboard.press('Space');
    await expect(pane('Model library')).toBeFocused();
    await expect(pane('Model library')).toBeInViewport();
    await expect(announcement).toHaveText('Step 1 of 3: Model library');
    await page.keyboard.press('Tab');
    await expect(tour.getByRole('button',{name:'Next'})).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(pane('Launch configuration')).toBeFocused();
    await expect(pane('Launch configuration')).toBeInViewport();
    await expect(announcement).toHaveText('Step 2 of 3: Launch preview');
    await page.keyboard.press('Tab');
    await expect(tour.getByRole('button',{name:'Back'})).toBeFocused();
    await page.keyboard.press('Space');
    await expect(pane('Model library')).toBeFocused();
    await page.keyboard.press('Tab');
    await page.keyboard.press('Enter');
    await page.keyboard.press('Tab');
    await page.keyboard.press('Tab');
    await expect(tour.getByRole('button',{name:'Next'})).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(pane('Integrations')).toBeFocused();
    await expect(pane('Integrations')).toBeInViewport();
    await expect(announcement).toHaveText('Step 3 of 3: Runtime & integrations');
    await page.keyboard.press('Tab');
    await page.keyboard.press('Tab');
    await expect(tour.getByRole('button',{name:'Finish tour'})).toBeFocused();
    await page.keyboard.press('Space');
    await expect(tour).toHaveCount(0);
    await expect(help).toBeFocused();
    await expect(pane('Launch configuration')).toBeVisible();
    if(device==='mobile')await expect(pane('Integrations')).toHaveCount(0);
    expect(f.requests.slice(start).filter(request=>request.startsWith('POST ')||request.startsWith('Network:'))).toEqual([]);
  });
}

async function replay(page:Page){
  await page.getByRole('button',{name:'Help',exact:true}).click();
  await page.getByRole('button',{name:'Replay tour'}).press('Enter');
}

test('persists only the versioned tour dismissal or completion flag, never the current stop',async({page})=>{
  await setupFixture(page);
  await page.goto('/');
  const invite=page.getByRole('button',{name:'Take a tour'});
  const tour=page.getByRole('region',{name:'Workspace tour'});
  const stored=()=>page.evaluate(()=>Object.entries(localStorage));
  await expect(invite).toBeVisible({timeout:4000});
  await expect(tour).toHaveCount(0);
  await invite.click();
  await tour.getByRole('button',{name:'Next'}).click();
  expect(await stored()).toEqual([]);
  await page.reload();
  await expect(invite).toBeVisible();
  await expect(tour).toHaveCount(0);
  await invite.click();
  await tour.getByRole('button',{name:'Dismiss tour'}).press('Space');
  await expect(page.getByRole('button',{name:'Help',exact:true})).toBeFocused();
  expect(await stored()).toEqual([['lmdash.tour.v1','1']]);
  await page.reload();
  await expect(page.getByRole('button',{name:'Get started',exact:true})).toBeVisible();
  await expect(invite).toHaveCount(0);
  await expect(tour).toHaveCount(0);
  await replay(page);
  await expect(tour).toContainText('Step 1 of 3: Model library');
  await page.evaluate(()=>localStorage.removeItem('lmdash.tour.v1'));
  await tour.getByRole('button',{name:'Next'}).click();
  await tour.getByRole('button',{name:'Next'}).click();
  await tour.getByRole('button',{name:'Finish tour'}).press('Enter');
  expect(await stored()).toEqual([['lmdash.tour.v1','1']]);
  await page.reload();
  await expect(page.getByRole('button',{name:'Get started',exact:true})).toBeVisible();
  await expect(invite).toHaveCount(0);
  await expect(tour).toHaveCount(0);
});

test('can dismiss and replay the tour when browser storage is blocked',async({page})=>{
  await page.addInitScript(()=>Object.defineProperty(window,'localStorage',{get(){throw new DOMException('Blocked','SecurityError');}}));
  await setupFixture(page);
  await page.goto('/');
  const invite=page.getByRole('button',{name:'Take a tour'});
  const tour=page.getByRole('region',{name:'Workspace tour'});
  await expect(invite).toBeVisible({timeout:4000});
  await expect(tour).toHaveCount(0);
  await replay(page);
  await tour.getByRole('button',{name:'Dismiss tour'}).press('Enter');
  await expect(invite).toHaveCount(0);
  await expect(tour).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Help',exact:true})).toBeFocused();
  await replay(page);
  await expect(tour).toContainText('Step 1 of 3: Model library');
  await page.reload();
  await expect(invite).toBeVisible();
  await expect(tour).toHaveCount(0);
  await replay(page);
  await expect(tour).toContainText('Step 1 of 3: Model library');
});


test('Windows connects and rechecks an external model server without Stop',async({page})=>{
  const f=await setupFixture(page,{windowsCpu:true,connections:true});
  await page.goto('/');await open(page);
  await guide(page).getByRole('button',{name:'Connect a running server'}).click({timeout:2000});
  await guide(page).getByLabel('Local server port').fill('11434');
  await guide(page).getByRole('button',{name:'Test connection'}).click();
  await guide(page).getByRole('button',{name:'Connect (observe-only)'}).click();
  const runtime=page.getByRole('region',{name:'Running server connection'});
  await expect(runtime.getByText('fixture/chat')).toBeVisible();
  f.setup.observation={port:11434,state:'skipped',reason:'endpoint_configured_not_checked',verified:false,model_ids:[]};
  await expect(runtime).toContainText('Saved connection is not verified');
  await expect(guide(page).getByText('fixture/chat')).toHaveCount(0,{timeout:1200});
  await expect(guide(page)).toContainText('Recheck this saved connection');
  f.setProbe({port:11434,state:'reachable',reason:'no_models',verified:false,model_ids:[]});
  await guide(page).getByRole('button',{name:'Recheck connection'}).click();
  await expect(runtime).toContainText('did not list any models');
  await expect(page.getByRole('button',{name:'Stop model'})).toHaveCount(0);
});


test('Windows removes only the saved connection and never stops ComfyUI',async({page})=>{
  const f=await setupFixture(page,{windowsCpu:true,connections:true});
  f.integrations.set('comfyui',{id:'comfyui',name:'ComfyUI',kind:'Image',port:8188,mode:'observed',state:'running',label:'Running',detail:'Last check',actions:[],url:'http://127.0.0.1:8188/'});
  await page.route('**/api/setup/integrations/comfyui/disconnect',route=>{
    expect(route.request().postDataJSON()).toEqual({port:8188});
    f.integrations.delete('comfyui');return route.fulfill({json:{disconnected:8188}});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'Recheck connection for ComfyUI'}).click();
  await page.getByRole('button',{name:'Disconnect ComfyUI'}).click({timeout:2000});
  await expect(page.getByText('No integrations connected.')).toBeVisible();
  expect(f.requests.filter(p=>p.includes('/api/services/'))).toEqual([]);
});


test('Windows never treats a busy readback as proof of disconnection',async({page})=>{
  const f=await setupFixture(page,{windowsCpu:true,connections:true});
  f.integrations.set('comfyui',{id:'comfyui',name:'ComfyUI',kind:'Image',port:8188,mode:'observed',state:'running',label:'Running',detail:'Last check',actions:[]});
  await page.route('**/api/setup/integrations/comfyui/disconnect',route=>{
    f.setServicesBusy(true);return route.fulfill({json:{disconnected:8188}});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'Recheck connection for ComfyUI'}).click();
  await page.getByRole('button',{name:'Disconnect ComfyUI'}).click();
  await expect(page.getByText('Integration status is busy.',{exact:false}).first()).toBeVisible();
  f.setServicesBusy(false);
  await expect(page.getByRole('button',{name:'Disconnect ComfyUI'})).toBeEnabled();
  await expect(page.getByText('Disconnected. The service was not stopped.')).toHaveCount(0);
});

test('Windows checks saved server port after Connect before claiming success',async({page})=>{
  await setupFixture(page,{windowsCpu:true,connections:true});
  await page.route('**/api/setup/connect',route=>route.fulfill({json:{port:11434,state:'reachable',reason:'ok',verified:true,model_ids:['fixture']}}));
  await page.goto('/');await open(page);
  const guidePanel=guide(page);
  await guidePanel.getByRole('button',{name:'Connect a running server'}).click();
  await guidePanel.getByLabel('Local server port').fill('11434');
  await guidePanel.getByRole('button',{name:'Test connection'}).click();
  await guidePanel.getByRole('button',{name:'Connect (observe-only)'}).click();
  await expect(guidePanel).toContainText('Could not verify the saved connection.',{timeout:1800});
  await expect(guidePanel.getByText(/Saved \(observe-only\)/)).toHaveCount(0);
});

test('Windows observation remains usable without a managed launcher',async({page})=>{
  const f=await setupFixture(page,{windows:true,connections:true});
  await page.goto('/');await open(page);
  await expect(guide(page).getByRole('button',{name:'Run a model on this computer'})).toHaveCount(0,{timeout:1500});
  await guide(page).getByRole('button',{name:'Connect a running server'}).click();
  await guide(page).getByLabel('Local server port').fill('11434');
  await guide(page).getByRole('button',{name:'Test connection'}).click();
  await expect(guide(page).getByText('fixture/chat')).toBeVisible();
  await guide(page).getByRole('button',{name:'Set up the model library'}).click();
  await expect(guide(page)).toContainText(windowsCapabilities.model_launch.detail);
  await expect(guide(page).getByRole('button',{name:'Add a GGUF you already have'})).toBeVisible();
  expect(f.setupPosts.map(p=>p.path)).toEqual(['/api/setup/test-connection']);
});

test('Windows integration readback with a replaced listener keeps the port but withdraws success',async({page})=>{
  const f=await setupFixture(page,{windowsCpu:true,connections:true});
  const good:IntegrationRow={id:'comfyui',port:8188,name:'ComfyUI',kind:'Image',state:'running',label:'Running',detail:'Last check',mode:'observed',actions:[]};
  f.setIntegrationCheck(()=>good);
  await page.route('**/api/setup/integrations/comfyui/connect',route=>{
    f.integrations.set('comfyui',{...good,state:'unknown',label:'Not checked',detail:'Listener changed.'});
    return route.fulfill({json:good});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'Set up integrations'}).click();
  const panel=page.getByRole('region',{name:'Optional integrations'});
  await panel.getByRole('button',{name:'Test connection'}).click();
  await panel.getByRole('button',{name:'Connect (observe-only)'}).click();
  await expect(panel.getByRole('button',{name:'Disconnect ComfyUI'})).toBeVisible();
  await expect(panel.getByRole('status')).toContainText('Recheck this saved connection',{timeout:1500});
  await expect(page.getByRole('link',{name:/Open ComfyUI/})).toHaveCount(0);
});


test('Windows identifies unqualified prepared engines in Setup without registration actions',async({page})=>{
  const f=await setupFixture(page,{windowsCpu:true,connections:true});
  f.setup.diagnostics={cpu:'missing',vulkan:'missing',inference_port:8080,folder_configured:false,available_models:0,
    next:'Add GGUF.',blocked_engines:{strata:'Strata profile isolation needs verification.',maya:'No qualified Maya Inkling 2 Mini runner.'}};
  await page.goto('/');await open(page);await local(page);
  await guide(page).getByText('Other inference engines').click({timeout:2200});
  await expect(guide(page)).toContainText('Strata profile isolation needs verification.');
  await expect(guide(page)).toContainText('No qualified Maya Inkling 2 Mini runner.');
  await expect(guide(page).getByRole('button',{name:/Strata|Maya/})).toHaveCount(0);
  expect(f.setupPosts).toEqual([]);
});

test('existing llama.cpp: review one Linux build and retry without a download',async({page})=>{
  const f=await setupFixture(page,{model:true});
  f.dashboard.engine.available=false;
  Object.assign(f.dashboard.engine,{detail:'No llama.cpp executable configured.'});
  const calls:unknown[]=[];
  const build={path:'/home/me/Applications/llama.cpp-vulkan/build/bin/llama-server',review_id:'b'.repeat(64)};
  await page.route('**/api/setup/llama/*',route=>{
    const req=route.request(),body=req.postDataJSON();calls.push(body);
    if(req.url().endsWith('/find'))return route.fulfill({json:{configured:null,candidates:body.path?[build]:[]}});
    if(calls.length===3)return route.fulfill({json:{...f.setup,engine:{state:'unsupported',reason:'engine_candidate_unsupported',candidates:[]}}});
    f.setup.engine={state:'available',reason:'engine_capabilities_verified',candidates:[]};
    f.dashboard.engine.available=true;
    return route.fulfill({json:f.setup});
  });
  await page.goto('/');
  const bar=page.locator('.block-reason');
  await expect(bar).toContainText('No llama.cpp executable configured.');
  expect(calls).toEqual([]);
  await bar.getByRole('button',{name:'Find llama.cpp'}).click({timeout:2500});
  const dialog=page.getByRole('dialog');
  await expect(dialog).toContainText('No llama-server found');
  await dialog.getByLabel('Folder or executable').fill('/home/me/Applications/llama.cpp-vulkan');
  await dialog.getByRole('button',{name:'Find here'}).click();
  await expect(dialog).toContainText(build.path);
  const use=dialog.getByRole('button',{name:'Verify & use'});
  await use.press('Enter');
  await expect(dialog.getByRole('alert')).toContainText('compatibility');
  await use.click();
  await expect(dialog).toContainText('Engine ready');
  await dialog.getByRole('button',{name:'Done'}).click();
  await expect(bar).toHaveCount(0);
  expect(calls).toEqual([{}, {path:'/home/me/Applications/llama.cpp-vulkan'},build,build]);
  expect(f.setupPosts).toEqual([]);
});

test('existing llama.cpp: Windows discovery and import before adding a model',async({page})=>{
  const f=await setupFixture(page,{windowsCpu:true,connections:true});
  await page.setViewportSize({width:390,height:830});
  const directory='C:\\Users\\Alex\\Downloads\\llama-b12359-bin-win-vulkan-x64';
  const files=['llama-server.exe','ggml-vulkan.dll'];
  const calls:unknown[]=[];
  const review_id='c'.repeat(64);
  await page.route('**/api/setup/llama/find',route=>route.fulfill({json:{configured:null,candidates:[{directory,path:directory+'\\llama-server.exe',backends:['cpu','vulkan']}]}}));
  await page.route('**/api/setup/workspace/local',route=>{
    calls.push(route.request().postDataJSON());
    return route.fulfill({json:{directory,review_id,files,build:'llama-b12359-win-vulkan-x64'}});
  });
  await page.route('**/api/setup/workspace/gpu/verify',route=>{
    calls.push('verify');
    return route.fulfill({json:{...f.setup,workspace:{cpu:{state:'missing'},gpu:{state:'verified'}}}});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'Use existing llama.cpp'}).click({timeout:2500});
  const dialog=page.getByRole('dialog');
  await dialog.getByRole('button',{name:'Review Vulkan'}).click({timeout:2500});
  await expect(dialog).toContainText('ggml-vulkan.dll');
  expect(calls).toEqual([{backend:'vulkan',path:directory}]);
  expect(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth)).toBeTruthy();
  await dialog.getByRole('button',{name:'Import & verify'}).click();
  await expect(dialog).toContainText('Engine ready');
  expect(calls).toEqual([{backend:'vulkan',path:directory},{backend:'vulkan',path:directory,review_id},'verify']);
  expect(f.setupPosts).toEqual([]);
  await dialog.getByRole('button',{name:'Add GGUF'}).click();
  await expect(page.getByRole('button',{name:'Add GGUF',exact:true})).toBeFocused();
});

test('existing llama.cpp: other Windows builds can go straight to observe-only setup',async({page})=>{
  const f=await setupFixture(page,{windowsCpu:true,connections:true});
  await page.route('**/api/setup/llama/find',route=>route.fulfill({json:{configured:null,candidates:[{
    path:'C:\\Tools\\llama-server.exe',issue:'Different llama.cpp build.'
  }]}}));
  await page.goto('/');await open(page);await local(page);
  await guide(page).getByRole('button',{name:'Use existing llama.cpp'}).click();
  const dialog=page.getByRole('dialog');
  await expect(dialog).toContainText('Different llama.cpp build.');
  await dialog.getByRole('button',{name:'Connect a running server'}).click({timeout:2000});
  await expect(guide(page).getByLabel('Local server port')).toBeFocused();
  expect(f.setupPosts).toEqual([]);
});
