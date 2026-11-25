import {api,engineLabel,sameMayaOverrides,type EngineId,type MayaOptions,type MayaPreview,type Options,type Run,type StrataOptions,type StrataPreview} from './api';

export type LaunchRequest={model_id:string;name:string}&(
  {engine:'llama.cpp';options:Options;preset_id:string|null}|
  {engine:'strata';options:StrataOptions;preset_id:string|null;preview:StrataPreview}|
  {engine:'maya';options:MayaOptions;preset_id:string|null;preview:MayaPreview}
);
export type LaunchTarget={request:LaunchRequest;port:number|'';servedAs:string};

export function runtimeIssue(run:Run|null,port:number|'',engine:EngineId='llama.cpp',observedPort?:number){
  if(!run||run.state==='unknown')return 'Runtime status is unavailable. Wait for a successful status check.';
  if(port===observedPort)return 'This port is reserved for an observe-only connection. Choose another port to launch a separate model.';
  if(engine==='maya'&&run.state==='external'&&run.engine==='maya')return 'Standalone Maya is using the GPU or can reload on demand. Stop it outside LMDash before launching Maya.';
  if(['external','conflict'].includes(run.state)){
    if(!run.managed&&run.port&&port&&run.port!==port)return '';
    if(run.managed)return 'Listener ownership is unverified. Resolve the conflict before switching.';
    return engine==='llama.cpp'?'This endpoint is observe-only. Choose an unused port in Advanced settings.':'This endpoint is observe-only. Choose an unused port in Launch overrides.';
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
  await api('/preview',{model_id,options});
  return {request,port:request.options.port,servedAs:request.options.alias};
}
