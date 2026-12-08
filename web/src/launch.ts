import {api,engineLabel,sameMayaOverrides,type EngineId,type MayaOptions,type MayaPreview,type Options,type Run,type StrataOptions,type StrataPreview,type WindowsOptions,type WindowsPreview,type Workspace} from './api';

export type LaunchRequest={model_id:string;name:string}&(
  {engine:'llama.cpp';options:Options;preset_id:string|null}|
  {engine:'llama.cpp';options:WindowsOptions;preset_id:string|null;windowsReview:{preview:WindowsPreview;engineKey:string;runKey:string}}|
  {engine:'strata';options:StrataOptions;preset_id:string|null;preview:StrataPreview}|
  {engine:'maya';options:MayaOptions;preset_id:string|null;preview:MayaPreview}
);
export type LaunchTarget={request:LaunchRequest;port:number|'';servedAs:string};

export const WINDOWS_REVIEW_CHANGED='The Windows launch review changed. Review the exact arguments again.';
export function windowsRunKey(run:Run|null){
  return JSON.stringify(run&&[run.run_id,run.managed,run.starter,run.mode,run.device,run.port,
    ['ready','loading'].includes(run.state)?'active':run.state]);
}
export function workspaceEngineKey(workspace:Workspace|undefined,layers:WindowsOptions['gpu_layers']){
  if(layers==='0')return workspace?.cpu.state==='verified'?JSON.stringify([layers,workspace.cpu.asset.sha256]):'';
  const gpu=workspace?.gpu;
  return gpu?.state==='verified'&&gpu.selected?.id?JSON.stringify([layers,gpu.asset.sha256,gpu.selected.id,gpu.selected.name]):'';
}
export async function previewWindows(model_id:string,options:WindowsOptions,signal?:AbortSignal){
  const preview=await api<WindowsPreview>('/preview',{model_id,engine:'llama.cpp',options},signal);
  if(preview?.command_format!=='argv'||!Array.isArray(preview.argv)||!preview.argv.length||!preview.argv.every(arg=>typeof arg==='string')||
      typeof preview.working_directory!=='string'||!preview.working_directory||typeof preview.review_id!=='string'||!preview.review_id)throw new Error('The Windows launch preview is incomplete.');
  return preview;
}
export async function recheckWindowsPreview(request:Extract<LaunchRequest,{windowsReview:unknown}>){
  const next=await previewWindows(request.model_id,request.options), shown=request.windowsReview.preview;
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

export async function previewStrata(model_id:string,options:StrataOptions,signal?:AbortSignal){
  const preview=await api<StrataPreview>('/preview',{model_id,options},signal);
  if(preview?.engine!=='strata'||!Number.isInteger(preview.port)||preview.port<1||preview.port>65535||!preview.model_name||!preview.command)throw new Error('The Strata launch preview is incomplete. Refresh the library and try again.');
  return preview;
}

export async function previewMaya(model_id:string,options:MayaOptions,signal?:AbortSignal){
  const preview=await api<MayaPreview>('/preview',{model_id,options},signal);
  if(preview?.engine!=='maya'||!Number.isInteger(preview.port)||preview.port<1024||preview.port>65535||!preview.model_name||!preview.command||!preview.working_directory||!preview.settings)throw new Error('The Maya launch preview is incomplete. Refresh the library and try again.');
  return preview;
}

export async function prepareLaunch(request:LaunchRequest):Promise<LaunchTarget>{
  const {model_id,options}=request;
  if(request.engine!=='llama.cpp'){
    const next=request.engine==='maya'?await previewMaya(model_id,request.options):await previewStrata(model_id,request.options);
    const shown=request.preview;
    const mayaChanged=next.engine==='maya'&&shown.engine==='maya'&&(next.working_directory!==shown.working_directory||!sameMayaOverrides(next.settings,shown.settings));
    if(mayaChanged||next.port!==shown.port||next.model_name!==shown.model_name||next.command!==shown.command)throw new Error(`The ${engineLabel[request.engine]} launch preview changed. Refresh the library and review the profile before launching.`);
    return {request,port:next.port,servedAs:next.model_name};
  }
  if(!('windowsReview' in request))await api('/preview',{model_id,options});
  return {request,port:request.options.port,servedAs:request.options.alias};
}
