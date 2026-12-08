import {Play,Unplug} from 'lucide-react';
import type {Run} from './api';

type Props={run:Run|null;port:number|'';block:string;disabled:boolean;unchanged:boolean;onLaunch:()=>void;preserveFocus?:boolean};
export default function LaunchBar({run,port,block,disabled,unchanged,onLaunch,preserveFocus}:Props){
  const unavailable=disabled||!!block||unchanged;
  return <div className="launch-bar">{block&&<div className="block-reason"><Unplug/>{block}</div>}<div className="launch-bottom"><div><span className="kicker">Launch target</span><code>127.0.0.1:{port||'—'}</code></div><button className="primary launch" disabled={!preserveFocus&&unavailable} aria-disabled={preserveFocus?unavailable:undefined} title={unchanged?'No changes since the current launch':undefined} onClick={()=>{if(!unavailable)onLaunch();}}><Play/>{run?.managed&&!(preserveFocus&&run.starter)?(run.state==='failed'?'Retry launch':'Switch model'):'Launch model'}</button></div></div>;
}
