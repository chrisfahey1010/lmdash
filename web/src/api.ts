export type Model = { id:string; name:string; path:string; size_bytes:number; architecture:string; mtp:'present'|'absent'|'unknown'; available:boolean; projectors:string[]; reasoning_effort?:{levels:string[];default:string}|null };
export type Engine = {available:boolean; version:string|null; mtp:boolean; reasoning_effort?:boolean; detail?:string; error?:string};
export type Library = {models:Model[];root:string;engine:Engine};
export type PreviousRun = {name:string;port:number};
export type LaunchConfiguration = {model_id:string;options:Partial<Options>;preset_id?:string|null};
export type Run = {state:'idle'|'loading'|'ready'|'failed'|'external'|'conflict'|'unknown'; name:string|null; run_id:string|null; port:number|null; managed:boolean; detail:string|null; previous?:PreviousRun; configuration?:LaunchConfiguration};
export type Service = {id:string;name:string;kind:'TTS'|'STT'|'Image';state:string;label:string;detail:string;actions:string[];url?:string};
export type Status = {run:Run;services:Service[];gpu:{name:string;used_bytes:number;total_bytes:number}|null};
export type Options = {alias:string;context:number|'';reasoning:'off'|'on'|'auto';reasoning_effort?:string|null;mtp:boolean;draft_max:number|'';cache_k:string;cache_v:string;gpu_layers:string;temperature:number|'';top_k:number|'';top_p:number|'';min_p:number|'';repeat_penalty:number|'';projector:string;port:number|'';reasoning_budget?:number|''|null; [key:string]:unknown};
export type Preset = {id:string; name:string; options:Options};
export type Preview = {argv:string[];command:string};
export const presetPath=(id:string,preset?:string)=>'/presets/'+encodeURIComponent(id)+(preset?'/'+encodeURIComponent(preset):'');
export const defaults=(m:Model):Options=>({alias:m.name.replace(/\.gguf$/i,''),context:4096,reasoning:'auto',mtp:false,draft_max:3,cache_k:'f16',cache_v:'f16',gpu_layers:'all',temperature:0.7,top_k:40,top_p:0.95,min_p:0.05,repeat_penalty:1,projector:'',port:8080});
export function sameOptions(a:Options,b:Options){
  // Launch fields are scalars; absent and null optional values use the engine default.
  return [...new Set([...Object.keys(a),...Object.keys(b)])].every(k=>(a[k]??null)===(b[k]??null));
}
export const errorText=(e:unknown)=>e instanceof Error?e.message:String(e);
export async function api<T=unknown>(path:string, body?:unknown, signal?:AbortSignal):Promise<T>{
  const timeout=AbortSignal.timeout(body===undefined?15000:120000);
  const res=await fetch('/api'+path,{method:body===undefined?'GET':'POST',headers:body===undefined?undefined:{'Content-Type':'application/json','X-LMDash-Request':'1'},body:body===undefined?undefined:JSON.stringify(body),signal:signal?AbortSignal.any([timeout,signal]):timeout,cache:'no-store'});
  const text=await res.text(); let result; try{result=text?JSON.parse(text):null;}catch{throw new Error(res.ok?'The dashboard API returned an unreadable response.':`Request failed (HTTP ${res.status}).`);}
  if(!res.ok)throw new Error(typeof result?.detail==='string'?result.detail:`Request failed (HTTP ${res.status}).`);
  return result as T;
}
export function remembered(){try{return localStorage.getItem('lmdash.selected-model');}catch{return null;}}
export function remember(id:string){try{localStorage.setItem('lmdash.selected-model',id);}catch{/* storage can be disabled */}}
export function choose(models:Model[],prev:string|null){return models.find(m=>m.id===prev)?.id??models.find(m=>m.available&&/Qwen3\.5-9B-HauhauCS-Q4_K_M/i.test(m.name+' '+m.path))?.id??models.find(m=>m.available&&/\b9B\b/i.test(m.name))?.id??models.find(m=>m.available)?.id??models[0]?.id??null;}
export function preferred(presets:Preset[]){return presets.find(p=>/\b(verified|imported|baseline)\b/i.test(p.name)&&!/untested|unverified/i.test(p.name))??presets[0];}
export const gib=(bytes:number)=>Number.isFinite(bytes)?`${(bytes/(1024**3)).toLocaleString(undefined,{maximumFractionDigits:1})} GiB`:'Unavailable';
