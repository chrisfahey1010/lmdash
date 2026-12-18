import type { Page } from '@playwright/test';
import type { EngineId, PreviousRun } from '../src/api';
export const opts = { alias:'local-nine', context:65000, reasoning:'off', mtp:false, draft_max:3, cache_k:'q4_0', cache_v:'q4_0', gpu_layers:'all', temperature:0.7, top_k:20, top_p:0.8, min_p:0.05, repeat_penalty:1.05, projector:'', port:8222 };
const model = (id:string,name:string,mtp:string) => ({id,name,path:`/fixtures/models/${name}.gguf`,size_bytes:6400000000,architecture:'qwen35',mtp,available:true,projectors:[] as string[]});
export const small = model('nine','Qwen3.5-9B-HauhauCS-Q4_K_M','absent');
export const large = {...model('large','Qwen3.8-27B-UD-Q4_K_M','present'),size_bytes:18600000000,reasoning_effort:{levels:['low','medium','xhigh'],default:'xhigh'}};
export const idle = {state:'idle',name:null as string|null,run_id:null as string|null,port:null as number|null,managed:false,detail:'No managed run.'};
export const active = {state:'ready',name:'Existing model',run_id:'owned-42',port:8222,managed:true,detail:'Health probe passed.'};
const unavailableOnWindows=(detail:string)=>({available:false,reason:'windows_boot_only',detail} as const);
export const windowsCapabilities={
  platform:'windows',
  model_launch:unavailableOnWindows('Model launch is not available in this Windows preview.'),
  starter:unavailableOnWindows('Starter downloads and inference tests are not available in this Windows preview.'),
  observe:unavailableOnWindows('Connecting to other servers is not available in this Windows preview.'),
  integrations:unavailableOnWindows('Integrations are not available in this Windows preview.'),
  scan:unavailableOnWindows('Folder scanning is not available in this Windows preview. Add a GGUF by path.'),
  telemetry:unavailableOnWindows('Hardware monitoring is not available in this Windows preview.'),
  presets:{available:true,reason:null,detail:null},
} as const;
export async function fixture(page:Page) {
  const f = {models:[{...large},{...small}], engine:{available:true,version:'fixture-10523',mtp:true,reasoning_effort:true}, run:{...idle} as typeof idle & {engine?:EngineId;device?:string;device_key?:string;previous?:PreviousRun;configuration?:{model_id:string;preset_id?:string|null;options:unknown}}, services:[{id:'higgs',name:'Higgs Audio',kind:'TTS',state:'ready',label:'Ready on demand',detail:'Socket listening; worker idle.',actions:['stop']},{id:'parakeet',name:'Parakeet',kind:'STT',state:'stopped',label:'Stopped',detail:'Launcher available.',actions:['start']},{id:'kokoro',name:'Kokoro',kind:'TTS',state:'unknown',label:'Unknown',detail:'Launcher not found.',actions:[]}], lines:[] as string[], fail:'', logsFail:false, statusFail:false, posts:[] as {url:string, data:any,marker:string|undefined,content:string|undefined}[], presets:Object.fromEntries([['nine',[{id:'base',name:'Verified 9B baseline',options:{...opts}}]],['large',[{id:'std',name:'Suggested 27B · untested',options:{...opts,alias:'local-large',context:8192}}]]])};
  await page.route('**/api/**', async route=>{
    const req=route.request(), url=new URL(req.url()).pathname.slice(4), post=req.method()==='POST';
    const data=post?req.postDataJSON():null;
    if(post){f.posts.push({url,data,marker:req.headers()['x-lmdash-request'],content:req.headers()['content-type']});}
    const send=(body:unknown,status=200)=>route.fulfill({json:body,status});
    if(url==='/status')return f.statusFail?send({detail:'Status probe timed out.'},503):send({run:f.run,services:f.services,gpu:{name:'Test GPU',used_bytes:6442450944,total_bytes:25769803776}});
    if(url==='/library')return send({models:f.models,root:'/fixtures/models',engine:f.engine});
    if(url==='/library/scan')return send({});
    if(url==='/library/large/refresh'){f.models.find(m=>m.id==='large')!.projectors=['/fixtures/models/mmproj-F16.gguf'];return send({});}
    if(url==='/library/add'){f.models.push({...model('added','Added GGUF','unknown'),path:data.path});return send({});}
    if(url==='/logs')return f.logsFail?send({detail:'Journal unavailable.'},503):send({lines:f.lines});
    if(url.startsWith('/presets/')){
      const [,,id,presetId]=url.split('/');const rows=f.presets[id]??(f.presets[id]=[]);
      if(!post)return send({presets:rows});
      if(presetId){const preset=rows.find(p=>p.id===presetId);if(!preset)return send({detail:'Preset not found'},404);preset.options=data.options;return send({preset});}
      if(rows.some(p=>p.name.toLowerCase()===data.name.toLowerCase()))return send({detail:'A preset already has that name.'},409);
      const preset={id:rows.some(p=>p.id==='saved')?`saved-${rows.length}`:'saved',name:data.name,options:data.options};rows.push(preset);return send({preset});
    }
    if(url==='/preview'){const o=data.options;return send({argv:['llama-server','--alias',o.alias,'-c',String(o.context)],command:`llama-server --alias '${o.alias}' -c ${o.context}${o.projector?` --mmproj '${o.projector}'`:''}${o.reasoning_effort?` --reasoning-effort ${o.reasoning_effort}`:''}${o.reasoning_budget!=null?` --reasoning-budget ${o.reasoning_budget}`:''}`});}
    if(url==='/launch'){if(f.fail)return send({detail:f.fail},409);if(data.expected_run_id!==f.run.run_id)return send({detail:'The managed run changed.'},409);const {model_id,preset_id,options}=data;f.run={...active,state:'loading',run_id:'fresh',name:options.alias,port:options.port,configuration:{model_id,preset_id,options}};return send(f.run);}
    if(url==='/restore'){const previous=f.run.previous;if(f.run.state!=='failed'||!previous||data.expected_run_id!==f.run.run_id)return send({detail:'The failed run changed.'},409);f.run={...active,...previous,state:'loading',run_id:'restored'};return send(f.run);}
    if(url==='/stop'){if(data.expected_run_id!==f.run.run_id)return send({detail:'The managed run changed.'},409);f.run={...idle};return send({});}
    if(url.startsWith('/services/')){const [, ,id,act]=url.split('/');const s=f.services.find(v=>v.id===id)!; s.label=act==='start'?'Running':'Stopped';s.actions=[act==='start'?'stop':'start'];return send({});}
    return send({detail:'Unknown fixture endpoint'},404);
  });
  return f;
}
