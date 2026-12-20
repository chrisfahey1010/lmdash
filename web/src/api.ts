export type EngineId = 'llama.cpp'|'strata'|'maya';
export const engineIds:readonly EngineId[]=['llama.cpp','strata','maya'];
export const engineLabel:Record<EngineId,string>={'llama.cpp':'llama.cpp',strata:'Strata',maya:'Maya'};
export type Drafter = {path:string;variant:'dflash'|'dflash2';max_tokens:number};
export type DraftFeatures = {dflash?:boolean;dflash2?:boolean;draft_sampling?:boolean};
export type DraftOptions = {mtp:boolean;dflash?:string;draft_sampling?:'greedy'|'probabilistic';draft_max:number|''};
export type LlamaModel = { drafters?:Drafter[]; suggestion?:{label:string;options:Partial<Options>}; engine?:'llama.cpp'; id:string; name:string; path:string; size_bytes:number; architecture:string; block_count?:number; mtp:'present'|'absent'|'unknown'; available:boolean; error?:string; file_issue?:'missing'|'changed'|'unreadable'; projectors:string[]; reasoning_effort?:{levels:string[];default:string}|null };
export type StrataModel = { engine:'strata'; id:string; name:string; profile:string; revision:string|null; available:boolean; error?:string };
export type MayaModel = {engine:'maya';id:string;name:string;revision:string|null;available:boolean;error?:string;profiles:Partial<Record<MayaProfile,MayaSettings>>};
export type Model = LlamaModel|StrataModel|MayaModel;
export function isLlamaModel(model:Model|undefined):model is LlamaModel{
  return !!model&&(model.engine??'llama.cpp')==='llama.cpp';
}
export type Engine = DraftFeatures & {available:boolean;can_verify?:boolean; version:string|null; mtp?:boolean; webui?:boolean; reasoning_effort?:boolean; detail?:string; error?:string; basic?:boolean; default_port?:number};
export type ModelEntry = {id:string;name:string;targets:Partial<Record<EngineId,string[]>>;gguf_path?:string;incompatible?:Partial<Record<EngineId,string>>};
export type Library = {models:Model[];model_entries?:ModelEntry[];root:string|null;engine:Engine;engines?:Partial<Record<EngineId,Engine>>};
export function catalogEntries(data:Library|null):ModelEntry[]{
  return data?.model_entries??data?.models.map(model=>({id:model.id,name:model.name,targets:{[model.engine??'llama.cpp']:[model.id]}}))??[];
}
export function includesTarget(entry:ModelEntry,id:string|null|undefined){return !!id&&engineIds.some(engine=>entry.targets[engine]?.includes(id));}
type RunMode = 'cpu'|'vulkan';
export function placement(layers:string){
  return layers==='0'?'cpu':layers==='all'?'full':'custom';
}
type LayerReport={placed_layers?:number;total_layers?:number;full_offload?:boolean};
export type PreviousRun = LayerReport&{gpu_layers?:string;name:string;port:number;engine?:EngineId;mode?:RunMode;device?:string;device_key?:string};
export type LaunchConfiguration = {model_id:string;engine?:EngineId;options:Partial<Options>|StrataOptions|MayaOptions;preset_id?:string|null;starter_port?:number};
export type Run = LayerReport&{actual_context?:number;state:'idle'|'loading'|'ready'|'failed'|'external'|'conflict'|'unknown'; name:string|null; run_id:string|null; port:number|null; managed:boolean; detail:string|null; engine?:EngineId; previous?:PreviousRun; configuration?:LaunchConfiguration; starter?:boolean;starter_invocation?:string;mode?:RunMode;device?:string;device_key?:string};
export const runModeLabel=(mode:RunMode)=>mode==='cpu'?'CPU':'GPU (Vulkan)';
export type Service = {id:string;name:string;kind:'TTS'|'STT'|'Image';state:string;label:string;detail:string;actions:string[];url?:string;port?:number;mode?:'not_connected'|'observed'|'managed';reason?:string;action_token?:string};
export type Supervisor = {available:boolean;reason:'user_manager_unavailable'|'literal_argv_unsupported'|null};
type Capability = {available:false;reason:'windows_boot_only'|'native_runtime_required'|'linux_only'|'observe_only';detail:string}|{available:true;reason:null;detail:null};
export type Capabilities = {
  platform:'windows';model_launch:Capability;starter:Capability;observe:Capability;integrations:Capability;
  scan:Capability;telemetry:Capability;presets:Capability;
};
export function modelLaunchIssue(capabilities?:Capabilities){
  const launch=capabilities?.model_launch;
  return launch?.available===false?launch.detail:'';
}
export type StarterAsset = {id:string;filename:string;url:string;source_url:string;revision:string;source_revision?:string;sha256:string;size:number;license:string};
export type LocalBackend='cpu'|'vulkan';
export type LocalReview={review_id:string;build:string;directory:string;files:string[]};
export function localEngine(backend:LocalBackend,path:string,review_id?:string){
  return api<LocalReview>('/setup/workspace/local',{backend,path,review_id});
}
export type WorkspaceDevice = {id:string;key:string;name:string;total_mib:number};
type WorkspaceAssetState = 'missing'|'unchecked'|'verified'|'unsupported';
type EngineEvidence={revision?:string;features?:Partial<Record<keyof Options,boolean>>};
export type Workspace = {
  cpu:EngineEvidence&{asset:StarterAsset;state:WorkspaceAssetState};
  gpu?:EngineEvidence&{asset:StarterAsset;state:WorkspaceAssetState|'no_device'|'select_device'|'failed';detail?:string|null;devices?:WorkspaceDevice[];selected?:WorkspaceDevice|null};
};
export type StarterLaunch = {model_id:string;engine:'llama.cpp';options:Record<string,never>;starter:true;starter_port?:number};
export type ReviewedStarterLaunch = StarterLaunch & {starter_port:number};
export type Starter = {engine:StarterAsset;model:StarterAsset;engine_downloaded:boolean;model_downloaded:boolean;engine_verified:boolean;model_id:string|null;blocked_engine:boolean;launch:StarterLaunch|null};
export type StarterRecoveryHint = {asset_id:'llama-cpu'|'qwen-cpu'};
export type StarterRecoveryLocation = StarterRecoveryHint & {folder:string;name:string};
export type StarterJob = {id:string;state:'downloading'|'cancelling'|'cancelled'|'failed'|'complete';received:number;total:number;error:string|null;recovery?:StarterRecoveryHint|{asset_id:'llama-vulkan'}};
export class VulkanCacheError extends Error {}
export class StarterAssetError extends Error {
  constructor(message:string,readonly recovery:StarterRecoveryHint){super(message);}
}
export function starterRecoveryHint(value:unknown):StarterRecoveryHint|null{
  const id=(value as Partial<StarterRecoveryHint>|null|undefined)?.asset_id;
  return id==='llama-cpu'||id==='qwen-cpu'?{asset_id:id}:null;
}
export type SetupStatus = {
  version:1;
  legacy:boolean;
  config_read_only?:boolean;
  engine:{state:'not_configured'|'candidate'|'available'|'needs_input'|'unsupported';reason:string;candidates:{id:string;label:string}[]};
  model:{state:'not_configured'|'available';reason:string};
  supervisor?:Supervisor;
  observation?:Observation|null;
  capabilities?:Capabilities;
  diagnostics?:{blocked_engines?:Partial<Record<EngineId,string>>;cpu:string;vulkan:string;inference_port:number;folder_configured:boolean;model_root?:string|null;dashboard_port?:number;connections?:Record<string,number>;available_models:number;next:string};
  manual_command?:string|null;
  starter?:Starter|null;
  workspace?:Workspace;
  install_kind:'source'|'bundle'|'deb';
};
export type Observation = {port:number;state:string;reason:string;model_ids:string[];verified:boolean};
export type Status = {run:Run;services:Service[];services_status?:'ready'|'busy'|'unavailable';supervisor?:Supervisor;capabilities?:Capabilities;workspace?:Workspace;observation?:Observation|null;observed_runtime?:boolean;gpu:{name:string;kind?:'dedicated';shared_capacity_bytes?:number;used_bytes:number;total_bytes:number}|null;ram?:{total_bytes:number;available_bytes:number;used_bytes:number}|null};
export function supervisorIssue(supervisor?:Supervisor){
  if(supervisor?.available!==false)return '';
  return 'Managed Start/Stop unavailable · no working systemd user manager.';
}
export function launchSupervisorIssue(supervisor?:Supervisor){
  return supervisor?.reason==='literal_argv_unsupported'
    ?'Managed model launch unavailable · systemd-run lacks literal argument support.'
    :supervisorIssue(supervisor);
}
// A basic preset uses null (engine default) for optional server overrides.
// The backend chooses the launch policy; options never select it.
type OptionalNumber = number|''|null;
type LaunchTuning = {
  batch_size?:number;ubatch_size?:number;cache_ram?:number;image_max_tokens?:number;
  load_mode?:'dio'|'mmap';flash_attention?:true;fit_off?:true;jinja?:true;auto_threads?:true;
};
export type Options = DraftOptions & LaunchTuning & {alias:string;context:number|'';reasoning:'off'|'on'|'auto'|null;reasoning_effort?:string|null;webui?:boolean;cache_k:string|null;cache_v:string|null;gpu_layers:string;temperature:OptionalNumber;top_k:OptionalNumber;top_p:OptionalNumber;min_p:OptionalNumber;repeat_penalty:OptionalNumber;projector:string;port:number|'';reasoning_budget?:OptionalNumber; [key:string]:unknown};
export type StrataOverrides = {context?:number;kv?:'fp16'|'int8'|'q4_0'|'k8v4';parallel?:number;drafting?:'off'|'auto'|'dflash2'|'mtp';port?:number;vram_reserve_mib?:number;conversation_cache_mib?:number};
export type StrataOptions = StrataOverrides & {revision:string};
export type StrataPreset = {id:string;name:string;options:StrataOverrides};
export type MayaProfile = 'plain'|'dspark';
export type MayaSettings = {context:number;kv:'fp8'|'fp8-global'|'f16';reasoning_effort:'none'|'minimal'|'low'|'medium'|'high'|'xhigh'|'max';max_output_tokens:number;vision:boolean;idle_unload_s:number;port:number;profile:MayaProfile};
export type MayaOverrides = Partial<MayaSettings>;
export type MayaOptions = MayaOverrides & {revision:string};
export type MayaPreset = {id:string;name:string;options:MayaOverrides};
const mayaOptionKeys=['profile','context','kv','reasoning_effort','max_output_tokens','vision','idle_unload_s','port'] as const;
export function sameMayaOverrides(a:MayaOverrides,b:MayaOverrides){return mayaOptionKeys.every(key=>a[key]===b[key]);}
export type Preset = {id:string; name:string; options:Options};
export type Preview = {argv:string[];command:string};
export type WindowsPreview = {command_format:'argv';argv:string[];working_directory:string;review_id:string};
type PreparedPreview = (Preview & {command_format?:never}) | (WindowsPreview & {command?:never});
export type StrataPreview = PreparedPreview & {engine:'strata';port:number;model_name:string;settings:{context:number|null;kv:string|null;parallel:number|null;drafting:string|null;vram_reserve_mib:number|null;conversation_cache_mib:number|null}};
export type MayaPreview = PreparedPreview & {engine:'maya';port:number;model_name:string;settings:MayaSettings;working_directory:string};
export const presetPath=(id:string,preset?:string)=>'/presets/'+encodeURIComponent(id)+(preset?'/'+encodeURIComponent(preset):'');
export function defaults(m:LlamaModel,basic=false,port=8080):Options{
  const alias=m.name.replace(/\.gguf$/i,'');
  if(basic){
    const safeAlias=Array.from(alias.replace(/[^\p{L}\p{N}_.+-]+/gu,'-').replace(/^[.+-]+|[.+-]+$/g,'')).slice(0,128).join('')||'local-model';
    return {alias:safeAlias,context:2048,reasoning:null,mtp:false,draft_max:2,cache_k:null,cache_v:null,gpu_layers:'0',temperature:null,top_k:null,top_p:null,min_p:null,repeat_penalty:null,projector:'',port};
  }
  return {alias,context:4096,reasoning:'auto',mtp:false,draft_max:3,cache_k:'f16',cache_v:'f16',gpu_layers:'all',temperature:0.7,top_k:40,top_p:0.95,min_p:0.05,repeat_penalty:1,projector:'',port};
}
export function sameOptions(a:Options,b:Options){
  // Launch fields are scalars; absent and null optional values use the engine default.
  return [...new Set([...Object.keys(a),...Object.keys(b)])].every(k=>
    k==='webui'?!!a.webui===!!b.webui:(a[k]??null)===(b[k]??null));
}
export const errorText=(e:unknown)=>e instanceof Error?e.message:String(e);
export async function api<T=unknown>(path:string, body?:unknown, signal?:AbortSignal):Promise<T>{
  const timeout=AbortSignal.timeout(body===undefined?15000:120000);
  const res=await fetch('/api'+path,{method:body===undefined?'GET':'POST',headers:body===undefined?undefined:{'Content-Type':'application/json','X-LMDash-Request':'1'},body:body===undefined?undefined:JSON.stringify(body),signal:signal?AbortSignal.any([timeout,signal]):timeout,cache:'no-store'});
  const text=await res.text(); let result; try{result=text?JSON.parse(text):null;}catch{throw new Error(res.ok?'The dashboard API returned an unreadable response.':`Request failed (HTTP ${res.status}).`);}
  if(!res.ok){
    const message=typeof result?.detail==='string'?result.detail:`Request failed (HTTP ${res.status}).`;
    if(res.status===409&&result?.recovery?.asset_id==='llama-vulkan')throw new VulkanCacheError(message);
    const recovery=res.status===409?starterRecoveryHint(result?.recovery):null;
    throw recovery?new StarterAssetError(message,recovery):new Error(message);
  }
  return result as T;
}
export function remembered(){try{return localStorage.getItem('lmdash.selected-model');}catch{return null;}}
export function remember(id:string){try{localStorage.setItem('lmdash.selected-model',id);}catch{/* storage can be disabled */}}
export function choose(models:Model[],prev:string|null){
  const ggufs=models.filter(isLlamaModel);
  const available=ggufs.filter(m=>m.available);
  return models.find(m=>m.id===prev)?.id
    ??available.find(m=>/Qwen3\.5-9B-HauhauCS-Q4_K_M/i.test(m.name+' '+m.path))?.id
    ??available.find(m=>/\b9B\b/i.test(m.name))?.id
    ??available[0]?.id??models.find(m=>m.available)?.id??ggufs[0]?.id??models[0]?.id??null;
}
export function preferred(presets:Preset[]){return presets.find(p=>/\b(verified|imported|baseline)\b/i.test(p.name)&&!/untested|unverified/i.test(p.name))??presets[0];}
export const gib=(bytes:number)=>Number.isFinite(bytes)?`${(bytes/(1024**3)).toLocaleString(undefined,{maximumFractionDigits:1})} GiB`:'Unavailable';
