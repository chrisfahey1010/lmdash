import {useEffect,useRef,useState} from 'react';
import {Activity,ArrowDown,ArrowRight,Check,Folder,MonitorDot,RotateCcw,SlidersHorizontal,Terminal,X} from 'lucide-react';
import {api,choose,errorText,remember,remembered,type Library as Catalog,type PreviousRun,type Run,type Service,type Status} from './api';
import {useFeed} from './useFeed';
import {Alert,Modal,titleCase} from './components';
import Library from './Library';
import Editor,{NoModel,runtimeIssue,type LaunchRequest} from './Editor';
import Monitor,{serviceActions} from './Monitor';
import Runtime from './Runtime';

type Action={kind:'switch';run:Run;target:LaunchRequest}|{kind:'stop';run:Run}|{kind:'service';service:Service;verb:string}|{kind:'restore';run:Run;previous:PreviousRun};
const RUN_CHANGED='The active run changed. Review the runtime before trying again.';
const LAUNCH_NOTICE='Launch request submitted.';
const tabs=[{id:'library',name:'Library',Icon:Folder},{id:'configure',name:'Configure',Icon:SlidersHorizontal},{id:'monitor',name:'Monitor',Icon:Activity}];
function sameRun(before:Run,now:Run){return before.run_id===now.run_id&&before.managed===now.managed;}
function recoverable(run:Run|null){return run?.managed&&run.run_id&&run.state==='failed'?run.previous:undefined;}
export default function Dashboard(){
  const lib=useFeed<Catalog>('/library'),status=useFeed<Status>('/status',2500);
  const [last,setLast]=useState<string|null>(remembered),[tab,setTab]=useState('configure');const selected=choose(lib.data?.models??[],last),model=lib.data?.models.find(m=>m.id===selected);
  const [action,setAction]=useState<Action|null>(null),[busy,setBusy]=useState(false),[message,setMessage]=useState(''),[notice,setNotice]=useState('');const guard=useRef(false);
  useEffect(()=>{
    if(notice!==LAUNCH_NOTICE)return;
    const timer=setTimeout(()=>setNotice(current=>current===LAUNCH_NOTICE?'':current),5000);
    return()=>clearTimeout(timer);
  },[notice]);
  const run=status.data?.run??null;
  async function act(fn:()=>Promise<void>){if(guard.current)return;guard.current=true;setBusy(true);setMessage('');setNotice('');try{await fn();}catch(e){setMessage(errorText(e));setAction(null);try{await status.refresh();}catch{/* error in status strip */}}finally{guard.current=false;setBusy(false);}}
  const chooseModel=(id:string)=>{if(guard.current||action)return;setLast(id);remember(id);setTab('configure');setMessage('');setNotice('');};
  async function launch({model_id,options,preset_id}:LaunchRequest,old:Run){const current=(await status.refresh()).run;if(!sameRun(old,current))throw new Error(RUN_CHANGED);const block=runtimeIssue(current,options.port);if(block)throw new Error(block);await api('/launch',{model_id,options,preset_id,expected_run_id:current.managed?current.run_id:null});setAction(null);await status.refresh();setNotice(LAUNCH_NOTICE);}
  function beginLaunch(target:LaunchRequest){if(!run||status.error)return;void act(async()=>{await api('/preview',{model_id:target.model_id,options:target.options});const current=(await status.refresh()).run;if(!sameRun(run,current))throw new Error(RUN_CHANGED);const block=runtimeIssue(current,target.options.port);if(block)throw new Error(block);if(current.managed)setAction({kind:'switch',run:current,target});else await launch(target,current);});}
  const connected=!!status.data&&!status.error;const locked=busy||!!action;
  const previous=connected?recoverable(run):undefined;
  function confirm(){
    if(!action)return;
    const a=action;
    void act(async()=>{
      if(a.kind==='switch'){await launch(a.target,a.run);return;}
      const s=await status.refresh();
      let notice:string;
      if(a.kind==='restore'){
        const saved=recoverable(s.run);
        if(!sameRun(a.run,s.run)||!saved||saved.name!==a.previous.name||saved.port!==a.previous.port)throw new Error(RUN_CHANGED);
        await api('/restore',{expected_run_id:a.run.run_id});
        notice='Restore request submitted.';
      }else if(a.kind==='stop'){
        if(!sameRun(a.run,s.run)||!s.run.managed||!s.run.run_id||['unknown','external'].includes(s.run.state))throw new Error(RUN_CHANGED);
        await api('/stop',{expected_run_id:a.run.run_id});notice='Stop request submitted.';
      }else{
        const now=s.services.find(v=>v.id===a.service.id);
        if(!serviceActions.has(a.verb)||!now?.actions.includes(a.verb))throw new Error('Service actions changed. Review the current service status.');
        await api(`/services/${encodeURIComponent(now.id)}/${encodeURIComponent(a.verb)}`,{});
        notice=`${titleCase(a.verb)} requested for ${a.service.name}.`;
      }
      setAction(null);await status.refresh();setNotice(notice);
    });
  }
  return <div className="app"><a className="skip" href="#workspace">Skip to workspace</a><header className="masthead"><div className="brand"><img src="/mark.svg" alt=""/><h1>LMDash</h1><span className="brand-divider"/><span className="brand-descriptor">Inference console</span></div><span className={'connection '+(connected?'connected':'')}><i/>{connected?'Connected':status.error?'Disconnected':'Connecting'}</span></header><main><Runtime status={status.data} stale={!!status.error} busy={locked} onStop={()=>{if(run)setAction({kind:'stop',run});}}/>
    {(message||notice||status.error||previous)&&<div className="notifications">{status.error&&<Alert>Runtime status: {status.error}</Alert>}{message&&<Alert>{message}<button className="inline-close" aria-label="Dismiss error" onClick={()=>setMessage('')}><X/></button></Alert>}{notice&&<div role="status" className="notice"><Check/>{notice}<button className="inline-close" aria-label="Dismiss notification" onClick={()=>setNotice('')}><X/></button></div>}{run&&previous&&<div className="notice recovery"><span>Previous configuration: <strong>{previous.name}</strong></span><button disabled={locked} onClick={()=>setAction({kind:'restore',run,previous})}><RotateCcw/> Restore previous configuration</button></div>}</div>}
    <nav className="pane-nav" aria-label="Workspace panels">{tabs.map(({id,name,Icon})=><button key={id} aria-pressed={tab===id} onClick={()=>setTab(id)}><Icon/>{name}</button>)}</nav>
    <div className="workspace" id="workspace" tabIndex={-1} data-panel={tab}><Library data={lib.data} error={lib.error} refresh={lib.refresh} selected={selected} onSelect={chooseModel} locked={locked}/>{model&&lib.data&&(status.data||status.error)?<Editor key={model.id} model={model} engine={lib.data.engine} run={status.error?null:run} libraryError={lib.error} refreshModel={async()=>{await api(`/library/${encodeURIComponent(model.id)}/refresh`,{});await lib.refresh();}} onLaunch={beginLaunch} locked={locked}/>:<NoModel loaded={!!lib.data&&!model}/>}<Monitor services={status.data?.services} run={run} stale={!connected} locked={locked} onService={(service,verb)=>setAction({kind:'service',service,verb})}/></div></main>
    <footer className="app-foot"><span><Terminal/> llama.cpp <em>/</em> {lib.data?.engine.available?lib.data.engine.version||'Version unreported':'Engine unavailable'}</span><span><MonitorDot/> Local workspace</span></footer>
    {action&&<Modal overline={action.kind==='service'?'Integration':'Managed runtime'} title={action.kind==='switch'?'Switch running model?':action.kind==='stop'?'Stop managed model?':action.kind==='restore'?'Restore previous configuration?':`${titleCase(action.verb)} ${action.service.name}?`} onClose={()=>{if(!busy)setAction(null);}}><div className="dialog-body">
      {action.kind==='switch'?<><p>The current managed run will stop before the selected configuration launches.</p><div className="transition"><div><span className="kicker">Running now</span><strong>{action.run.name||action.run.run_id}</strong></div><ArrowDown/><div><span className="kicker">Replacement</span><strong>{action.target.name}</strong><small>Served as {action.target.options.alias}</small></div></div></>
      :action.kind==='restore'?<><p>Launch the last configuration in place of the failed run. This does not change any saved presets.</p><div className="transition"><div><span className="kicker">Failed run</span><strong>{action.run.name||action.run.run_id}</strong></div><ArrowDown/><div><span className="kicker">Restore</span><strong>{action.previous.name}</strong><small>127.0.0.1:{action.previous.port}</small></div></div></>
      :action.kind==='stop'?<p>This stops <strong>{action.run.name||action.run.run_id}</strong> and interrupts active requests. No other service will be changed.</p>:<p>Send a <strong>{action.verb}</strong> request to the local <strong>{action.service.name}</strong> integration. No model settings will change.</p>}
      <div className="dialog-actions"><button autoFocus disabled={busy} onClick={()=>setAction(null)}>Cancel</button><button className={action.kind==='stop'||action.kind==='service'&&action.verb==='stop'?'destructive':'primary'} disabled={busy} onClick={confirm}>Confirm {action.kind==='service'?action.verb:action.kind}<ArrowRight/></button></div></div></Modal>}</div>;
}
