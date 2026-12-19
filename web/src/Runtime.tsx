import {Activity,Cpu,MemoryStick,Network,Square} from 'lucide-react';
import {engineLabel,gib,launchSupervisorIssue,runModeLabel,supervisorIssue,type Status} from './api';
import {Badge,titleCase} from './components';
import {ReportedModels} from './Observation';
import './runtime-memory.css';

function MemoryInstrument({label,kind,Icon,memory,suffix,detail}:{
  label:string;kind:string;Icon:typeof Cpu;memory:Status['ram'];suffix:'free'|'dedicated free'|'available';detail?:string;
}){
  const percent=memory&&memory.total_bytes>0?Math.max(0,Math.min(100,memory.used_bytes/memory.total_bytes*100)):null;
  return <div className="instrument memory-instrument">
    <p className="kicker"><Icon/> {label}</p>
    {memory&&percent!==null?<>
      <div className="memory-value"><strong>{gib(memory.available_bytes)} <span>{suffix}</span></strong><small>of {gib(memory.total_bytes)}</small></div>
      <div className="memory-meter" role="meter" aria-label={`${label} used`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)}><i style={{width:`${percent}%`}}/></div>
      <small title={detail}>{detail}</small>
    </>:<><strong>Unavailable</strong><small>No {kind} telemetry reported</small></>}
  </div>;
}

export default function Runtime({status,stale,busy,onStop}:{status:Status|null;stale:boolean;busy:boolean;onStop:()=>void}){
  const r=status?.run,g=stale?null:status?.gpu;
  const controlIssue=supervisorIssue(status?.supervisor);
  const launchIssue=launchSupervisorIssue(status?.supervisor);
  const state=stale?'unknown':r?.state;const active=state&&['ready','external','loading'].includes(state);
  const engine=r?.engine??(r?.managed?'llama.cpp':undefined);
  const mode=!stale&&r?.managed&&r.run_id&&!r.starter&&state!=='unknown'&&state!=='conflict'?r.mode:undefined;
  const options=r?.configuration?.options;
  const chat=state==='ready'&&r?.managed&&r.run_id&&!r.starter&&engine==='llama.cpp'&&
    options&&'webui' in options&&options.webui===true&&r.port!=null&&Number.isInteger(r.port)&&r.port>0&&r.port<=65535
    ?`http://127.0.0.1:${r.port}/`:null;
  const observation=status?.observation;
  const idleHeading=observation?'No managed model running':'No model running';
  const samePortConflict=state==='conflict'&&r?.managed===false&&r.run_id===null&&observation?.state==='reachable'&&observation.port===r.port;
  const observedRuntime=samePortConflict&&status?.observed_runtime===true;
  const heading=observedRuntime?'Observe-only server':r?.name||(state==='idle'?idleHeading:state==='conflict'?'Endpoint occupied':state==='unknown'?'Runtime unverified':state==='failed'?'Run failed':'Checking runtime…');
  const detail=stale?'Status unavailable · showing last observation':observedRuntime?'This port is in use by the connected server. LMDash does not control it.':r?.detail||'Waiting for a status response.';
  const observationLabel=stale?'Connection status unavailable':samePortConflict&&!observedRuntime?'Last check succeeded; current listener is unverified':observation?.state==='reachable'?'Connected (observe-only)':observation?'Saved connection is not verified':'Not connected';
  return <><section className="runtime runtime-with-ram" aria-label="Active runtime"><div className="runtime-active"><div className="runtime-symbol"><Activity/></div><div className="runtime-info"><p className="kicker">Active runtime {state&&<Badge label={observedRuntime?'Observe only':titleCase(state)} tone={observedRuntime?'plain':state==='ready'?'ok':['unknown','conflict','external','loading'].includes(state)?'warn':state==='failed'?'danger':'plain'}/>} {engine&&<span className="engine-tag runtime-engine">{engineLabel[engine]}</span>}</p><h2 title={r?.name||''}>{heading}</h2><p className="runtime-detail">{detail}</p>{mode&&<p className="runtime-detail">{runModeLabel(mode)}{mode==='vulkan'&&r?.device&&` · ${r.device}`}{mode==='vulkan'&&state==='ready'&&r?.placed_layers&&r.total_layers&&` · ${r.placed_layers}/${r.total_layers} layers`}{mode==='vulkan'&&state==='ready'&&r?.full_offload&&' · Full layer offload'}{state==='ready'&&r?.actual_context&&` · Actual context: ${r.actual_context}`}</p>}{launchIssue&&<p className="runtime-detail">{launchIssue}</p>}</div>{!controlIssue&&r?.managed&&r.run_id&&!stale&&!['external','unknown'].includes(r.state)&&<button className="destructive stop" aria-label="Stop model" onClick={onStop} disabled={busy}><Square/> Stop</button>}</div>
    <div className="instrument endpoint"><p className="kicker"><Network/> Inference endpoint</p><strong className="mono">{r?.port?`127.0.0.1:${r.port}`:'—'}</strong><small>{stale?'Last observation':observedRuntime?'Observe only':active&&r?.managed?'Managed by LMDash':state==='conflict'?'Identity unverified':active?'Observe only':state==='idle'?'Not serving':'No verified endpoint'}</small>
      {chat&&<a className="open-chat" href={chat} target="_blank" rel="noopener noreferrer">Open chat</a>}
    </div>
    {status?.capabilities?.telemetry.available!==false&&<>
      <MemoryInstrument label="GPU memory" kind="GPU" Icon={Cpu} memory={g&&{...g,available_bytes:Math.max(0,g.total_bytes-g.used_bytes)}} suffix={g?.kind==='dedicated'?'dedicated free':'free'} detail={g?.name}/>
      <MemoryInstrument label="System RAM" kind="RAM" Icon={MemoryStick} memory={stale?null:status?.ram} suffix="available" detail="Excludes swap"/>
    </>}
  </section>
    {observation!==undefined&&<section className="server-connection" aria-labelledby="server-connection-title">
      <h2 id="server-connection-title">Running server connection</h2>
      <p><strong>{observationLabel}</strong>{observation&&<> · <code>127.0.0.1:{observation.port}</code></>}</p>
      {observation&&!stale&&<><p>Showing the latest explicit check. LMDash does not monitor or control this server.</p><ReportedModels observation={observation}/></>}
    </section>}
  </>;
}
