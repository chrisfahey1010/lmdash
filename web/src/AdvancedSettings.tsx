import {useEffect,useId,useState} from 'react';
import {Check,Copy,RefreshCw,Terminal} from 'lucide-react';
import {api,errorText,type Engine,type Model,type Options,type Preview} from './api';
import {Alert} from './components';
import './advanced.css';

export function optionIssue(o:Options,m:Model,engine:Engine){
  if(!o.alias?.trim())return 'Enter a served alias in Advanced settings.';
  if(!Number.isInteger(o.context)||Number(o.context)<1)return 'Context length must be a positive whole number.';
  if(!Number.isInteger(o.port)||Number(o.port)<1||Number(o.port)>65535)return 'Port must be a whole number from 1 to 65535.';
  if(!/^(all|\d+)$/.test(o.gpu_layers))return 'GPU layers must be “all” or a nonnegative whole number.';
  if(o.mtp&&(m.mtp!=='present'||!engine.mtp))return 'This model and engine do not both have confirmed MTP support. Turn MTP off.';
  if(o.mtp&&(!Number.isInteger(o.draft_max)||Number(o.draft_max)<1))return 'Enter a positive draft maximum.';
  if(o.projector&&!m.projectors.includes(o.projector))return 'The saved projector is unavailable. Refresh projectors or choose None.';
  if(o.reasoning_effort&&(!engine.reasoning_effort||!m.reasoning_effort?.levels.includes(o.reasoning_effort)))return 'The saved effort is no longer supported. Choose Model default.';
  if(o.reasoning_budget!=null&&(!Number.isInteger(o.reasoning_budget)||Number(o.reasoning_budget)<0||Number(o.reasoning_budget)>Number(o.context)))return 'Reasoning budget must be between 0 and the context length, or blank.';
  for(const [key,label] of [['temperature','Temperature'],['top_k','Top K'],['top_p','Top P'],['min_p','Min P'],['repeat_penalty','Repeat penalty']] as const){if(typeof o[key]!=='number'||!Number.isFinite(o[key]))return `Enter a number for ${label}.`;}
  return '';
}

type Props={model:Model;options:Options;edit:(o:Partial<Options>)=>void;issue:string;locked:boolean;refresh:()=>Promise<void>};
const basename=(path:string)=>path.split('/').at(-1)||path;

export default function AdvancedSettings({model,options:o,edit,issue,locked,refresh}:Props){
  const heading=useId(),projectorHelp=useId(),budgetHelp=useId();
  const key=JSON.stringify(o);
  const [result,setResult]=useState<{key:string;model:Model;value?:Preview;error?:string}|null>(null),[copied,setCopied]=useState(''),[copyError,setCopyError]=useState('');
  const [scanning,setScanning]=useState(false),[scanIssue,setScanIssue]=useState(''),[scanNote,setScanNote]=useState('');
  useEffect(()=>{
    if(issue)return;
    const ctrl=new AbortController();
    const timer=setTimeout(async()=>{
      try{const value=await api<Preview>('/preview',{model_id:model.id,options:JSON.parse(key)},ctrl.signal);if(!ctrl.signal.aborted)setResult({key,model,value});}
      catch(e){if(!ctrl.signal.aborted)setResult({key,model,error:errorText(e)});}
    },180);
    return()=>{clearTimeout(timer);ctrl.abort();};
  },[key,model,issue]);
  const current=result?.key===key&&result.model===model?result:null;
  const command=issue?'':current?.value?.command??'';
  async function rescan(){
    setScanning(true);setScanIssue('');setScanNote('');
    try{await refresh();setScanNote('Projector list refreshed.');}catch(e){setScanIssue(errorText(e));}finally{setScanning(false);}
  }
  const num=(key:keyof Options,label:string,step='any')=><label className="field">{label}<input type="number" step={step} value={String(o[key]??'')} aria-describedby={key==='reasoning_budget'?budgetHelp:undefined} onChange={e=>edit({[key]:e.target.value===''?(key==='reasoning_budget'?undefined:''):Number(e.target.value)})}/></label>;
  const caches=['f32','f16','bf16','q8_0','q5_0','q5_1','q4_0','q4_1','iq4_nl'];
  const cache=(key:'cache_k'|'cache_v',label:string)=><label className="field">{label}<select value={o[key]} onChange={e=>edit({[key]:e.target.value})}>{Array.from(new Set([...caches,o[key]])).map(v=><option key={v}>{v}</option>)}</select></label>;
  return <section className="advanced-settings" aria-labelledby={heading}>
    <div className="group-heading"><h3 id={heading}>Advanced settings</h3><span className="field-help">Next launch only</span></div>
    <div className="vision-settings">
      <div className="projector-row">
        <label className="field">Vision projector<select aria-describedby={projectorHelp} value={o.projector||''} onChange={e=>edit({projector:e.target.value})}><option value="">None (text only)</option>{o.projector&&!model.projectors.includes(o.projector)&&<option value={o.projector}>Unavailable: {basename(o.projector)}</option>}{model.projectors.map(p=><option key={p} value={p} title={p}>{basename(p)}</option>)}</select></label>
        <button type="button" disabled={locked||scanning} onClick={()=>void rescan()}><RefreshCw/>{scanning?'Refreshing…':'Refresh projectors'}</button>
      </div>
      <p className="field-help" id={projectorHelp}>{model.projectors.length?'Choose a matching projector to enable images. Nothing is attached automatically.':'No projector found for this model. Put a matching projector GGUF beside the model, then refresh.'}</p>
      {scanNote&&<p className="field-help" role="status">{scanNote}</p>}{scanIssue&&<Alert>{scanIssue}</Alert>}
    </div>
    <fieldset><legend>Server</legend><div className="field-grid"><label className="field">Served alias<input type="text" value={o.alias} onChange={e=>edit({alias:e.target.value})}/></label>{num('port','Port','1')}</div></fieldset>
    <fieldset><legend>Memory & offload</legend><div className="field-grid">{cache('cache_k','Key cache')}{cache('cache_v','Value cache')}<label className="field">GPU layers<input value={o.gpu_layers} onChange={e=>edit({gpu_layers:e.target.value})}/></label>{num('draft_max','Draft maximum','1')}</div></fieldset>
    <fieldset><legend>Sampling & token limits</legend><div className="field-grid three">{num('temperature','Temperature')}{num('top_k','Top K','1')}{num('top_p','Top P')}{num('min_p','Min P')}{num('repeat_penalty','Repeat penalty')}{num('reasoning_budget','Reasoning budget (optional)','1')}</div><p id={budgetHelp} className="field-help">Reasoning budget caps thinking tokens, independently of effort. Leave blank for the engine default; 0 ends thinking immediately.</p></fieldset>
    <section className="command">
      <div className="command-head"><h3><Terminal/> Exact command</h3><button disabled={!command} onClick={async()=>{try{await navigator.clipboard.writeText(command);setCopied(command);setCopyError('');}catch{setCopyError('Clipboard unavailable. Select and copy the command below.');}}}>{command&&copied===command?<Check/>:<Copy/>}{command&&copied===command?'Copied':'Copy command'}</button></div>
      {issue||current?.error?<Alert>{issue||current?.error}</Alert>:<pre tabIndex={0}>{command||'Validating configuration…'}</pre>}{copyError&&<Alert>{copyError}</Alert>}
    </section>
  </section>;
}
