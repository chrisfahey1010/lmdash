import {Play,Unplug} from 'lucide-react';
import type {Run} from './api';

type Props={run:Run|null;port:number|'';block:string;disabled:boolean;unchanged:boolean;onLaunch:()=>void};
export default function LaunchBar({run,port,block,disabled,unchanged,onLaunch}:Props){
  return <div className="launch-bar">{block&&<div className="block-reason"><Unplug/>{block}</div>}<div className="launch-bottom"><div><span className="kicker">Launch target</span><code>127.0.0.1:{port||'—'}</code></div><button className="primary launch" disabled={disabled||!!block||unchanged} title={unchanged?'No changes since the current launch':undefined} onClick={onLaunch}><Play/>{run?.managed?(run.state==='failed'?'Retry launch':'Switch model'):'Launch model'}</button></div></div>;
}
