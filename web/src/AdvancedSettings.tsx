import {useEffect,useId,useState,type ReactNode} from 'react';
import {RefreshCw} from 'lucide-react';
import {api,errorText,type Engine,type LlamaModel,type Options,type Preview} from './api';
import {Alert} from './components';
import ExactCommand from './ExactCommand';
import {draftIssue,draftLimit} from './DFlash';
import './advanced.css';

const tuningNumbers=[['batch_size','Batch size',1],['ubatch_size','Microbatch size',1],
  ['cache_ram','Cache RAM (MiB)',0],['image_max_tokens','Image max tokens',1]] as const;
const tuningSwitches=[['flash_attention','Flash attention'],['fit_off','Disable auto-fit'],
  ['jinja','Jinja templates'],['auto_threads','Automatic threads']] as const;
const tuningMax=1048576;

export function optionIssue(o:Options,m:LlamaModel,engine:Engine){
  if(!o.alias?.trim())return 'Enter a served alias in Advanced settings.';
  if(!Number.isInteger(o.context)||Number(o.context)<1)return 'Context length must be a positive whole number.';
  if(!Number.isInteger(o.port)||Number(o.port)<1||Number(o.port)>65535)return 'Port must be a whole number from 1 to 65535.';
  if(!/^(all|\d+)$/.test(o.gpu_layers))return 'GPU layers must be “all” or a nonnegative whole number.';
  if(o.webui&&!engine.webui)return 'Verify a llama.cpp build with WebUI support or turn WebUI off.';
  if(o.mtp&&(m.mtp!=='present'||!engine.mtp))return 'This model and engine do not both have confirmed MTP support. Turn MTP off.';
  const draftError=draftIssue(o,m.drafters,engine);
  if(draftError)return draftError;
  for(const [key,label,min] of tuningNumbers){
    const value=o[key];
    if(value!==undefined&&(!Number.isInteger(value)||value<min||value>tuningMax))
      return `${label} must be a whole number from ${min} to ${tuningMax}, or blank.`;
  }
  if(o.batch_size!==undefined&&o.ubatch_size!==undefined&&o.ubatch_size>o.batch_size)
    return 'Microbatch size cannot exceed batch size.';
  if(o.projector&&!m.projectors.includes(o.projector))return 'The saved projector is unavailable. Refresh projectors or choose None.';
  if(o.reasoning_effort&&(!engine.reasoning_effort||!m.reasoning_effort?.levels.includes(o.reasoning_effort)))return 'The saved effort is no longer supported. Choose Model default.';
  if(o.reasoning_budget!=null&&(!Number.isInteger(o.reasoning_budget)||Number(o.reasoning_budget)<0||Number(o.reasoning_budget)>Number(o.context)))return 'Reasoning budget must be between 0 and the context length, or blank.';
  const bounds=[['temperature','Temperature',10],['top_k','Top K',1000000],['top_p','Top P',1],
    ['min_p','Min P',1],['repeat_penalty','Repeat penalty',10]] as const;
  for(const [key,label,max] of bounds){
    const value=o[key];
    if(engine.basic&&value===null)continue;
    if(typeof value!=='number'||!Number.isFinite(value))return `Enter a number for ${label}.`;
    if(value<0||value>max||key==='top_k'&&!Number.isInteger(value))
      return `${label} must be a ${key==='top_k'?'whole number':'number'} from 0 to ${max}.`;
  }
  return '';
}

type Props={webui?:boolean;model:LlamaModel;options:Options;edit:(o:Partial<Options>)=>void;issue:string;previewBlock:string;locked:boolean;refresh:()=>Promise<void>;basic:boolean;preview?:ReactNode;placement?:ReactNode;setup?:ReactNode};
const basename=(path:string)=>path.split(/[\\/]/).at(-1)||path;

export default function AdvancedSettings({webui,model,options:o,edit,issue,previewBlock,locked,refresh,basic,placement,setup,preview}:Props){
  const heading=useId(),webuiHelp=useId(),projectorHelp=useId(),budgetHelp=useId();
  const [scanning,setScanning]=useState(false),[scanIssue,setScanIssue]=useState(''),[scanNote,setScanNote]=useState('');
  async function rescan(){
    setScanning(true);setScanIssue('');setScanNote('');
    try{await refresh();setScanNote('Projector list refreshed.');}catch(e){setScanIssue(errorText(e));}finally{setScanning(false);}
  }
  const num=(key:keyof Options,label:string,step='any')=>{
    const optional=basic&&key!=='port'&&key!=='draft_max';
    const draft=key==='draft_max';
    return <label className="field">{label}<input type="number" step={step} disabled={locked||draft&&!o.mtp&&!o.dflash}
      min={draft?1:key==='port'&&placement?1024:undefined} max={draft?draftLimit(model.drafters?.find(d=>d.path===o.dflash)):undefined}
      value={String(o[key]??'')} placeholder={optional?'Engine default':undefined} aria-describedby={key==='reasoning_budget'?budgetHelp:undefined}
      onChange={e=>edit({[key]:e.target.value===''?(key==='reasoning_budget'?undefined:optional?null:''):Number(e.target.value)})}/></label>;
  };
  const projectorName=(path:string)=>model.projectors.some(p=>p!==path&&basename(p)===basename(path))?path:basename(path);
  const caches=['f32','f16','bf16','q8_0','q5_0','q5_1','q4_0','q4_1','iq4_nl'];
  const cache=(key:'cache_k'|'cache_v',label:string)=><label className="field">{label}<select disabled={locked} aria-label={label} value={o[key]??''} onChange={e=>edit({[key]:e.target.value||null})}>{basic&&<option value="">Engine default</option>}{Array.from(new Set(o[key]?[...caches,o[key]]:caches)).map(v=><option key={v}>{v}</option>)}</select></label>;
  return <section className="advanced-settings" aria-labelledby={heading}>
    <div className="group-heading"><h3 id={heading}>Advanced settings</h3><span className="field-help">Next launch only</span></div>
    <div className="vision-settings">
      <div className="projector-row">
        <label className="field">Vision projector<select disabled={locked} aria-label="Vision projector" aria-describedby={projectorHelp} value={o.projector||''} onChange={e=>edit({projector:e.target.value})}><option value="">None (text only)</option>{o.projector&&!model.projectors.includes(o.projector)&&<option value={o.projector}>Unavailable: {basename(o.projector)}</option>}{model.projectors.map(p=><option key={p} value={p} title={p}>{projectorName(p)}</option>)}</select></label>
        <button type="button" disabled={locked||scanning} onClick={()=>void rescan()}><RefreshCw/>{scanning?'Refreshing…':'Refresh projectors'}</button>
      </div>
      <p className="field-help" id={projectorHelp}>{model.projectors.length?'Choose a matching projector to enable images. Nothing is attached automatically.':'No projector found for this model. Put a matching projector GGUF beside the model, then refresh.'}</p>
      {scanNote&&<p className="field-help" role="status">{scanNote}</p>}{scanIssue&&<Alert>{scanIssue}</Alert>}
    </div>
    <fieldset><legend>Server</legend><div className="field-grid"><label className="field">Served alias<input type="text" disabled={locked} value={o.alias} onChange={e=>edit({alias:e.target.value})}/></label>{num('port','Port','1')}</div>
      <div className="webui-option">
        <label>llama.cpp WebUI<input className="switch" type="checkbox" role="switch" aria-describedby={webuiHelp}
          checked={!!o.webui} disabled={locked||(!webui&&!o.webui)} onChange={e=>edit({webui:e.target.checked||undefined})}/></label>
        <p id={webuiHelp} className="field-help">{webui?'Chat on this computer using the inference port. Choose Open chat when the model is ready.':webui===false?'This llama.cpp build does not advertise WebUI support.':'Verify the selected engine to check WebUI support.'}</p>
      </div>
    </fieldset>
    <fieldset><legend>Memory & offload</legend><div className="field-grid">{cache('cache_k','Key cache')}{cache('cache_v','Value cache')}{placement??<label className="field">GPU layers<input disabled={locked} value={o.gpu_layers} onChange={e=>edit({gpu_layers:e.target.value})}/></label>}{num('draft_max','Draft maximum','1')}</div>{setup}</fieldset>
    <fieldset><legend>Sampling & token limits</legend><div className="field-grid three">{num('temperature','Temperature')}{num('top_k','Top K','1')}{num('top_p','Top P')}{num('min_p','Min P')}{num('repeat_penalty','Repeat penalty')}{num('reasoning_budget','Reasoning budget (optional)','1')}</div><p id={budgetHelp} className="field-help">Reasoning budget caps thinking tokens, independently of effort. Leave blank for the engine default; 0 ends thinking immediately.</p></fieldset>
    <LaunchTuning options={o} edit={edit} locked={locked}/>
    {preview!==undefined?preview:<CommandPreview options={o} model={model} issue={issue} previewBlock={previewBlock}/>}
  </section>;
}

function LaunchTuning({options:o,edit,locked}:Pick<Props,'options'|'edit'|'locked'>){
  const count=[...tuningNumbers,...tuningSwitches].filter(([key])=>o[key]!==undefined).length+Number(!!o.load_mode);
  return <details className="launch-tuning">
    <summary>Launch tuning <span className="field-help">{count?`${count} override${count===1?'':'s'}`:'Defaults'}</span></summary>
    <div className="field-grid">
      {tuningNumbers.map(([key,label,min])=><label key={key} className="field">{label}
        <input type="number" step="1" min={min} max={tuningMax} disabled={locked} value={o[key]??''} placeholder="Default"
          onChange={e=>edit({[key]:e.target.value===''?undefined:Number(e.target.value)})}/>
      </label>)}
      <label className="field">Load mode<select aria-label="Load mode" disabled={locked} value={o.load_mode??''}
        onChange={e=>edit({load_mode:(e.target.value||undefined) as Options['load_mode']})}>
        <option value="">Default</option><option value="dio">Direct I/O</option><option value="mmap">mmap</option>
      </select></label>
    </div>
    <div className="field-grid">
      {tuningSwitches.map(([key,label])=><label key={key}>{label}
        <input className="switch" type="checkbox" role="switch" checked={!!o[key]} disabled={locked}
          onChange={e=>edit({[key]:e.target.checked||undefined})}/>
      </label>)}
    </div>
    <p className="field-help">Blank fields and off switches leave defaults unchanged. Automatic threads lets the engine choose thread counts.</p>
  </details>;
}

function CommandPreview({options:o,model,issue,previewBlock}:Pick<Props,'model'|'options'|'issue'|'previewBlock'>){
  const key=JSON.stringify(o);
  const [result,setResult]=useState<{key:string;model:LlamaModel;value?:Preview;error?:string}|null>(null);
  useEffect(()=>{
    if(previewBlock){setResult(null);return;}
    if(issue)return;
    const ctrl=new AbortController();
    const timer=setTimeout(async()=>{
      try{const value=await api<Preview>('/preview',{model_id:model.id,options:JSON.parse(key)},ctrl.signal);if(!ctrl.signal.aborted)setResult({key,model,value});}
      catch(e){if(!ctrl.signal.aborted)setResult({key,model,error:errorText(e)});}
    },180);
    return()=>{clearTimeout(timer);ctrl.abort();};
  },[key,model,issue,previewBlock]);
  const current=result?.key===key&&result.model===model?result:null;
  const command=issue?'':current?.value?.command??'';
  return previewBlock?<p className="field-help">{previewBlock}</p>:<ExactCommand command={command} issue={issue||current?.error}/>;
}
