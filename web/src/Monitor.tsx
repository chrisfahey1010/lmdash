import {useEffect,useRef,useState} from 'react';
import {AudioLines,ChevronDown,ExternalLink,Image,Mic2,Pause,Play,Plug,Square,Terminal,Volume2} from 'lucide-react';
import {type Run,type Service} from './api';
import {Alert,titleCase} from './components';
import {isIntegrationId,type IntegrationTarget} from './OptionalIntegrations';
import {useFeed} from './useFeed';
import {TourStop} from './WorkspaceTour';
const serviceActions=new Set(['start','stop']);
export function canControlService(service:Service,action:string){
  // Omitted mode denotes a legacy row; keep its explicitly advertised controls.
  const authorized=service.mode===undefined||service.mode==='managed'&&typeof service.action_token==='string'&&service.action_token.length>0;
  return authorized&&serviceActions.has(action)&&service.actions.includes(action);
}
function comfyLink(service:Service){
  if(service.id!=='comfyui'||service.kind!=='Image'||service.state!=='running'||service.mode==='not_connected')return;
  const match=service.url?.match(/^http:\/\/127\.0\.0\.1:([1-9]\d{0,4})\/$/);
  if(!match)return;
  const port=Number(match[1]);
  if(port<=65535&&(service.port===undefined||service.port===port))return service.url;
}
function Journal({run}:{run:Run|null}){
  const feed=useFeed<{lines:string[]}>('/logs',2500);const [follow,setFollow]=useState(true);const ref=useRef<HTMLDivElement>(null);
  const lines=feed.data?.lines.slice(-160)??[];
  useEffect(()=>{if(follow&&ref.current)ref.current.scrollTop=ref.current.scrollHeight;},[feed.data,follow]);
  return <section className="panel journal" aria-label="Runtime journal"><div className="journal-head"><div><p className="kicker"><Terminal/> Output</p><h2>Runtime journal</h2></div><button className="follow" aria-label="Follow latest log output" aria-pressed={follow} onClick={()=>setFollow(v=>!v)}>{follow?<Pause/>:<ChevronDown/>}{follow?'Following':'Follow'}</button></div><div className="log-source"><i className={run?.managed?'live-dot':''}/>{run?.managed?`Managed · ${run.name||run.run_id}`:'Most recent managed run'}</div>{feed.error&&<Alert>{feed.error}</Alert>}<div className="log-view" ref={ref} tabIndex={0} aria-label="Log output">{lines.map((line,i)=><div className="log-line" key={i}><span aria-hidden="true">›</span><code>{line.length>4096?line.slice(0,4096)+'…':line}</code></div>)}{!lines.length&&!feed.error&&<div className="log-empty"><Terminal/><strong>{feed.data?'No output yet':'Reading journal…'}</strong><p>{feed.data?'Messages from managed runs appear here.':'Waiting for the local journal.'}</p></div>}</div></section>;
}
export default function Monitor({services,run,statusIssue,locked,onService,onSetup,waitingPlatform,previewReason,showJournal}:{services:Service[]|undefined;run:Run|null;statusIssue:string;locked:boolean;onService:(s:Service,a:string)=>void;onSetup:(trigger:HTMLButtonElement,target?:IntegrationTarget)=>void;waitingPlatform:boolean;previewReason?:string;showJournal:boolean}){
  const stale=!!statusIssue;
  const heading=waitingPlatform||previewReason&&showJournal?'Monitor':previewReason?'Preview monitor':'Integrations';
  const speech=services?.filter(s=>s.kind!=='Image'),image=services?.filter(s=>s.kind==='Image');
  function serviceRow(s:Service){
    const acts=s.actions.filter(a=>canControlService(s,a));
    const url=!stale&&comfyLink(s);
    const observed=s.mode==='observed';
    const connection=observed?s.state==='running'?null:'Needs attention':s.mode==='managed'?'Managed':s.mode==='not_connected'?'Not connected':null;
    const label=observed&&s.state==='running'?'Reachable at last check':s.label;
    const recheck=observed&&s.port!==undefined&&isIntegrationId(s.id)?{id:s.id,port:s.port}:undefined;
    return <article className="service-row" key={s.id}>
      <span className="service-icon">{s.kind==='Image'?<Image/>:s.kind==='STT'?<Mic2/>:<Volume2/>}</span>
      <div className="service-info"><div className="service-name"><h3>{s.name}</h3><span>{s.kind}</span></div>
        <div className={`service-state ${!observed&&!stale&&['ready','running','on_demand','ready_on_demand','loaded','listening'].includes(s.state)?'up':''}`}><i/><span>{label}</span>{connection&&<> · <span>{connection}</span></>}</div><p>{s.detail}</p>
        {observed&&s.port!==undefined&&<p>Saved endpoint: <code>127.0.0.1:{s.port}</code></p>}
        {url&&<a className="service-link" href={url} target="_blank" rel="noopener noreferrer">Open ComfyUI{observed?' (last verified)':''}<ExternalLink aria-hidden="true"/></a>}
        {recheck&&<div className="service-recheck"><button disabled={stale||locked} aria-label={`Recheck connection for ${s.name}`} onClick={e=>onSetup(e.currentTarget,recheck)}>Recheck connection</button></div>}
      </div>
      {acts.length>0&&<div className="service-actions">{acts.map(a=><button key={a} disabled={stale||locked} aria-label={`${titleCase(a)} ${s.name}`} title={`${titleCase(a)} ${s.name}`} onClick={()=>onService(s,a)}>{a==='start'?<Play/>:<Square/>}<span>{titleCase(a)}</span></button>)}</div>}
    </article>;
  }
  return <aside className="monitor" aria-label="Runtime monitor">
    <section className="panel services" aria-label={heading} tabIndex={-1}>
      <div className="panel-top"><h2>{heading==='Integrations'&&<Plug aria-hidden="true"/>} {heading}</h2></div>
      <TourStop pane="monitor"/>
      <div className="service-list">
        {waitingPlatform?<p className="service-empty">Waiting for dashboard status…</p>:previewReason?<p className="service-empty">{previewReason}</p>:<>
        {statusIssue&&<p className="service-empty" role="status">{statusIssue}{!!services?.length&&' Showing last known status.'}</p>}
        {!!speech?.length&&<><div className="list-label"><AudioLines aria-hidden="true"/> Speech services</div>{speech.map(serviceRow)}</>}
        {!stale&&!speech?.length&&!image?.length&&<p className="service-empty">{services?'No integrations connected.':'Waiting for service status…'}</p>}
        {!!image?.length&&<><div className="list-label"><Image aria-hidden="true"/> Image services</div>{image.map(serviceRow)}</>}
        <div className="integration-tools"><button id="monitor-integration-setup" onClick={e=>onSetup(e.currentTarget)}>Set up integrations</button></div>
        </>}
      </div>
    </section>
    {showJournal&&<Journal key={run?.run_id??'last'} run={run}/>}
  </aside>;
}
