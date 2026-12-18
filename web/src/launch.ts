import {api,placement,engineLabel,sameMayaOverrides,type EngineId,type MayaOptions,type MayaPreview,type Options,type Run,type StrataOptions,type StrataPreview,type WindowsPreview,type Workspace} from './api';

type Review={windowsReview:{presetName?:string;preview:WindowsPreview;engineKey:string;runKey:string}};
type Target={model_id:string;name:string;preset_id:string|null}&(
  {engine:'llama.cpp';options:Options}|
  {engine:'strata';options:StrataOptions;preview:StrataPreview}|
  {engine:'maya';options:MayaOptions;preview:MayaPreview}
);
export type LaunchRequest=Target|(Target&Review);
export type LaunchTarget={request:LaunchRequest;port:number|'';servedAs:string};

export const WINDOWS_REVIEW_CHANGED='The Windows launch review changed. Review the exact arguments again.';
export function windowsRunKey(run:Run|null){
  return JSON.stringify(run&&[run.run_id,run.managed,run.starter,run.mode,run.device_key,run.port,
    ['ready','loading'].includes(run.state)?'active':run.state]);
}
// Treat a partial, ambiguous or stale inventory as unverified everywhere,
// including the fresh status read just before submitting a selection.
export function workspaceDevices(gpu:Workspace['gpu']){
  if(!gpu||!['verified','select_device'].includes(gpu.state)||!gpu.revision||!Array.isArray(gpu.devices))return [];
  const {devices,selected}=gpu;
  if(devices.some(d=>!d||![d.id,d.name,d.key].every(v=>typeof v==='string'&&v.trim())||
    !Number.isSafeInteger(d.total_mib)||d.total_mib<=0))return [];
  for(const values of [devices.map(d=>d.id),devices.map(d=>d.key),devices.map(d=>JSON.stringify([d.name,d.total_mib]))]){
    if(new Set(values).size!==devices.length)return [];
  }
  if(gpu.state==='select_device')return !selected&&devices.length>1?devices:[];
  return selected&&devices.some(d=>d.id===selected.id&&d.key===selected.key&&d.name===selected.name&&d.total_mib===selected.total_mib)?devices:[];
}
export function workspaceEngineKey(workspace:Workspace|undefined,layers:Options['gpu_layers']){
  if(placement(layers)==='cpu')return workspace?.cpu.state==='verified'&&workspace.cpu.revision?JSON.stringify([layers,workspace.cpu.asset.sha256,workspace.cpu.revision]):'';
  const gpu=workspace?.gpu;
  return gpu?.state==='verified'&&gpu.selected&&workspaceDevices(gpu).length?JSON.stringify([layers,gpu.revision,gpu.asset.sha256,gpu.selected.id,gpu.selected.key,gpu.selected.name,gpu.selected.total_mib]):'';
}
export async function previewWindows(model_id:string,options:Options,signal?:AbortSignal){
  const preview=await api<WindowsPreview>('/preview',{model_id,engine:'llama.cpp',options},signal);
  requireLiteral(preview);
  return preview;
}
function requireLiteral(preview:Partial<WindowsPreview>){
  if(preview?.command_format!=='argv'||!Array.isArray(preview.argv)||!preview.argv.length||!preview.argv.every(arg=>typeof arg==='string')||
      typeof preview.working_directory!=='string'||!preview.working_directory||typeof preview.review_id!=='string'||!preview.review_id)throw new Error('The Windows launch preview is incomplete.');
}
export async function recheckWindowsPreview(request:Extract<LaunchRequest,{windowsReview:unknown}>){
  const shown=request.windowsReview.preview;
  let next:WindowsPreview;
  if(request.engine==='llama.cpp')next=await previewWindows(request.model_id,request.options);
  else{
    const fresh=request.engine==='strata'?await previewStrata(request.model_id,request.options,undefined,true):await previewMaya(request.model_id,request.options,undefined,true);
    if(fresh.command_format!=='argv'||fresh.port!==request.preview.port||fresh.model_name!==request.preview.model_name||
       JSON.stringify(fresh.settings)!==JSON.stringify(request.preview.settings))throw new Error(WINDOWS_REVIEW_CHANGED);
    next=fresh;
  }
  if(next.review_id!==shown.review_id||next.working_directory!==shown.working_directory||JSON.stringify(next.argv)!==JSON.stringify(shown.argv))
    throw new Error(WINDOWS_REVIEW_CHANGED);
}

export function runtimeIssue(run:Run|null,port:number|'',engine:EngineId='llama.cpp',observedPort?:number,windows=false){
  if(!run||run.state==='unknown')return 'Runtime status is unavailable. Wait for a successful status check.';
  if(port===observedPort)return 'This port is reserved for an observe-only connection. Choose another port to launch a separate model.';
  if(engine==='maya'&&run.state==='external'&&run.engine==='maya')return 'Standalone Maya is using the GPU or can reload on demand. Stop it outside LMDash before launching Maya.';
  if(['external','conflict'].includes(run.state)){
    if(!run.managed&&run.port&&port&&run.port!==port)return '';
    if(run.managed)return 'Listener ownership is unverified. Resolve the conflict before switching.';
    return windows?'This port is in use. Choose an unused port.':engine==='llama.cpp'?'This endpoint is observe-only. Choose an unused port in Advanced settings.':'This endpoint is observe-only. Choose an unused port in Launch overrides.';
  }
  if(run.managed&&!run.run_id||(!run.managed&&['ready','loading'].includes(run.state)))return 'Run ownership is unverified. Launch is locked.';
  return '';
}

function matchesOverrides(options:StrataOptions|MayaOptions,preview:StrataPreview|MayaPreview){
  if(!preview.settings||preview.port<1024)return false;
  return Object.entries(options).every(([key,value])=>{
    if(key==='revision'||(key==='drafting'&&value==='auto'))return true;
    if(key==='port')return value===preview.port;
    return value===(preview.settings as Record<string,unknown>)[key];
  });
}

export async function previewStrata(model_id:string,options:StrataOptions,signal?:AbortSignal,windows=false){
  const preview=await api<StrataPreview>('/preview',{model_id,options},signal);
  if(windows)requireLiteral(preview);
  if(preview?.engine!=='strata'||!Number.isInteger(preview.port)||preview.port<1||preview.port>65535||!preview.model_name||!preview.settings||(windows?!matchesOverrides(options,preview):!preview.command))throw new Error('The Strata launch preview is incomplete. Refresh the library and try again.');
  return preview;
}

export async function previewMaya(model_id:string,options:MayaOptions,signal?:AbortSignal,windows=false){
  const preview=await api<MayaPreview>('/preview',{model_id,options},signal);
  if(windows)requireLiteral(preview);
  if(preview?.engine!=='maya'||!Number.isInteger(preview.port)||preview.port<1024||preview.port>65535||!preview.model_name||(windows?!matchesOverrides(options,preview):!preview.command)||!preview.working_directory||!preview.settings)throw new Error('The Maya launch preview is incomplete. Refresh the library and try again.');
  return preview;
}

export async function prepareLaunch(request:LaunchRequest):Promise<LaunchTarget>{
  const {model_id,options}=request;
  if(request.engine!=='llama.cpp'){
    if('windowsReview' in request)return {request,port:request.preview.port,servedAs:request.preview.model_name};
    const next=request.engine==='maya'?await previewMaya(model_id,request.options):await previewStrata(model_id,request.options);
    const shown=request.preview;
    const mayaChanged=next.engine==='maya'&&shown.engine==='maya'&&(next.working_directory!==shown.working_directory||!sameMayaOverrides(next.settings,shown.settings));
    if(mayaChanged||next.port!==shown.port||next.model_name!==shown.model_name||next.command!==shown.command)throw new Error(`The ${engineLabel[request.engine]} launch preview changed. Refresh the library and review the profile before launching.`);
    return {request,port:next.port,servedAs:next.model_name};
  }
  if(!('windowsReview' in request))await api('/preview',{model_id,options});
  return {request,port:request.options.port,servedAs:request.options.alias};
}
