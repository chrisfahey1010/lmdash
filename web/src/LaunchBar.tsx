import {Play,Unplug} from 'lucide-react';
import type {Run} from './api';

type Props={run:Run|null;port:number|'';block:string;disabled:boolean;unchanged:boolean;onLaunch:()=>void;preserveFocus?:boolean;setupLink?:boolean;findEngine?:()=>void};
export default function LaunchBar({run,port,block,disabled,unchanged,onLaunch,preserveFocus,setupLink,findEngine}:Props){
  const unavailable=disabled||!!block||unchanged;
  return <div className="launch-bar">{block&&<div className="block-reason"><Unplug/><span>{block}{findEngine&&<> <button className="find-engine" onClick={findEngine}>Find llama.cpp</button></>}{setupLink&&<> <a href="#workspace-engine" onClick={event=>{
    event.preventDefault();const section=document.getElementById('workspace-engine');
    (section?.querySelector<HTMLElement>('button:not([aria-disabled="true"]),select:not(:disabled)')??section)?.focus();
  }}>Engine setup</a></>}</span></div>}<div className="launch-bottom"><div><span className="kicker">Launch target</span><code>127.0.0.1:{port||'—'}</code></div><button className="primary launch" disabled={!preserveFocus&&unavailable} aria-disabled={preserveFocus?unavailable:undefined} title={unchanged?'No changes since the current launch':undefined} onClick={()=>{if(!unavailable)onLaunch();}}><Play/>{run?.managed&&!(preserveFocus&&run.starter)?(run.state==='failed'?'Retry launch':'Switch model'):'Launch model'}</button></div></div>;
}
