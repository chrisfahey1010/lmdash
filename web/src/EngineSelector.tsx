import {useId,useState,type ReactNode} from 'react';
import {TourStop} from './WorkspaceTour';
import {Layers3,RefreshCw,SlidersHorizontal} from 'lucide-react';
import {api,engineIds,engineLabel,errorText,type Engine,type EngineId,type ModelEntry,type Run,type StrataModel} from './api';
import {Alert} from './components';
import LaunchBar from './LaunchBar';

type SelectorProps={entry:ModelEntry;engine:EngineId;profiles:StrataModel[];target?:string;locked:boolean;
  onEngine:(id:EngineId)=>void;onProfile:(id:string)=>void};
export default function EngineSelector({entry,engine,profiles,target,locked,onEngine,onProfile}:SelectorProps){
  const reasons=useId();
  return <div className="form-group engine-choice">
    <label className="field">Inference engine<select aria-label="Inference engine" aria-describedby={reasons} value={engine} disabled={locked} onChange={e=>onEngine(e.target.value as EngineId)}>
      {engineIds.map(id=><option key={id} value={id} disabled={!!entry.incompatible?.[id]}>{engineLabel[id]}{entry.incompatible?.[id]?' (incompatible)':''}</option>)}
    </select></label>
    <div id={reasons}>{engineIds.map(id=>entry.incompatible?.[id]&&<p key={id} className="field-help">{entry.incompatible[id]}</p>)}</div>
    {engine==='strata'&&profiles.length>0&&(profiles.length>1||!profiles.some(p=>p.id===target))&&<label className="field">Strata profile<select value={target??''} disabled={locked} onChange={e=>onProfile(e.target.value)}>
      {!profiles.some(p=>p.id===target)&&<option value="">Choose a prepared profile</option>}
      {profiles.map(p=><option key={p.id} value={p.id}>{p.profile}{p.available?'':' (unavailable)'}</option>)}
    </select></label>}
  </div>;
}

type SetupProps={entry:ModelEntry;engine:EngineId;status?:Engine;choice:ReactNode;run:Run|null;locked:boolean;refresh:()=>Promise<unknown>};
export function SetupLaunch({entry,engine,status,choice,run,locked,refresh}:SetupProps){
  const [working,setWorking]=useState(false),[issue,setIssue]=useState(''),[result,setResult]=useState('');
  const incompatible=entry.incompatible?.[engine];
  const explanation=engine==='strata'?'No prepared Strata profile uses this exact model. Prepare a matching profile in Strata, then refresh the library.'
    :engine==='maya'?'No prepared Maya installation uses this exact model. LMDash’s Maya adapter needs a prepared Inkling 2 Mini installation.'
    :entry.gguf_path?'This GGUF has not been checked with the installed llama.cpp build. Add these same weights to configure a test launch.'
    :'There is no standalone GGUF launch target for this checkpoint. llama.cpp cannot use a Strata profile as-is.';
  const detail=incompatible||status?.detail||status?.error||explanation;
  async function update(action:'add'|'refresh'|'check'){
    setWorking(true);setIssue('');setResult('');
    try{
      if(action==='check'){
        const report=await api<{detail:string}>(`/library/${encodeURIComponent(entry.id)}/strata-check`,{});
        setResult(report.detail);
      }else{
        if(action==='add')await api('/library/add',{path:entry.gguf_path});
        await refresh();
      }
    }
    catch(e){setIssue(errorText(e));}finally{setWorking(false);}
  }
  return <section className="panel editor" aria-label="Launch configuration" tabIndex={-1}>
    <div className="panel-top editor-head"><div><p className="kicker"><SlidersHorizontal/> Configuration</p><h2>Launch workspace</h2></div><span className="engine-tag">{engineLabel[engine]}</span></div>
    <TourStop pane="configure"/>
    <div className="editor-scroll">
      <div className="selection"><div className="selection-mark"><Layers3/></div><div className="selection-info"><span className="kicker">Selected model</span><h3>{entry.name}</h3></div></div>
      <div className="form-group"><div className="group-heading"><h3>Launch preset</h3></div><p className="field-help">Select a launch target to load its presets.</p></div>
      {choice}
      <div className="form-group engine-setup"><div className="group-heading"><h3>{incompatible?'Incompatible':'Setup required'}</h3></div>
        <p className="field-help">{detail}</p>{issue&&<Alert>{issue}</Alert>}{result&&<p className="field-help" role="status">{result}</p>}
        {!incompatible&&engine==='llama.cpp'&&entry.gguf_path&&status?.available&&<button disabled={locked||working} onClick={()=>void update('add')}>Use this GGUF with llama.cpp</button>}
        {!incompatible&&engine==='strata'&&entry.gguf_path&&status?.available&&<button disabled={locked||working} onClick={()=>void update('check')}>Check with Strata</button>}
        <button disabled={locked||working} onClick={()=>void update('refresh')}><RefreshCw/> Refresh launch targets</button>
      </div>
    </div>
    <LaunchBar run={run} port="" block="" disabled unchanged={false} onLaunch={()=>{}}/>
  </section>;
}
