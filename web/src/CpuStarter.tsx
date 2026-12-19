import {useEffect,useLayoutEffect,useRef,useState,type ReactNode} from 'react';
import {api,errorText,launchSupervisorIssue,starterRecoveryHint,StarterAssetError,supervisorIssue,type Preview,type ReviewedStarterLaunch,type Run,type Starter,type StarterAsset,type StarterJob,type StarterLaunch,type StarterRecoveryLocation,type Status} from './api';
import {Alert} from './components';
import ExactCommand,{ExactArguments,type LiteralArguments} from './ExactCommand';
import {runtimeIssue} from './launch';

const quote=(s:string)=>`'${s.replaceAll("'", "'\\''")}'`;
const verify=({sha256,filename}:StarterAsset)=>`printf '%s  %s\\n' ${quote(sha256)} ${quote(filename)} | sha256sum --check -`;
const size=(bytes:number)=>`${(bytes/1_000_000).toLocaleString(undefined,{maximumFractionDigits:1})} MB`;

function Source({href,children}:{href:string;children:ReactNode}){
  return <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>;
}

export function StarterTest({model}:{model:StarterAsset}){
  const starterRequest=`curl -q --noproxy '*' --fail --silent --show-error --max-time 30 \\
  'http://127.0.0.1:PORT/v1/chat/completions' \\
  -H 'Content-Type: application/json' \\
  --data-binary ${quote(JSON.stringify({model:model.filename.replace(/\.gguf$/i,''),messages:[{role:'user',content:'Say hello in one word.'}],max_tokens:16,temperature:0,stream:false}))}`;
  return <details className="setup-instructions">
    <summary>Try the pinned CPU starter after launch</summary>
    <p>Use this only for the pinned GGUF with its default CPU starter alias. When your server is ready, replace <code>PORT</code> with the number after <code>--port</code> in the launch command. Running this sends one short request to your model on this computer.</p>
    <ExactCommand title="Test the pinned CPU starter" command={starterRequest}/>
    <p>Look for the answer in <code>choices[0].message.content</code>. A model list or a ready status alone is not a response.</p>
  </details>;
}

function EngineRecipe({engine}:{engine:StarterAsset}){
  const installEngine=`(
set -eu
${verify(engine)}
case "\${XDG_DATA_HOME:-}" in
  /*) data="$XDG_DATA_HOME" ;;
  *) data="$HOME/.local/share" ;;
esac
mkdir -p "$data/lmdash/engines"
tar --no-same-owner -xzf ${quote(engine.filename)} -C "$data/lmdash/engines"
)`;
  return <>
    <p><Source href={engine.url}>Download llama.cpp {engine.revision}</Source> ({engine.license}; {size(engine.size)}). Install <code>libgomp1</code> with Ubuntu’s package manager if it is missing.</p>
    <details className="setup-instructions">
      <summary>Terminal instructions to check and unpack the download</summary>
      <p>Open a terminal in the folder containing the archive (usually <code>~/Downloads</code>). If <code>libgomp1</code> is missing, run <code>sudo apt install libgomp1</code>, then run the command below. It verifies the download before unpacking the whole build.</p>
      <ExactCommand title="Check and unpack llama.cpp" command={installEngine}/>
      <p>Leave the bundled libraries beside <code>llama-server</code> in <code>~/.local/share/lmdash/engines/llama-{engine.revision}/</code> (or under your XDG data folder). Return here and choose <strong>Check again</strong>.</p>
    </details>
  </>;
}

function ModelRecipe({model}:{model:StarterAsset}){
  return <>
    <p><Source href={model.url}>Download the starter GGUF</Source> from <Source href={model.source_url}>the publisher</Source>: <code>{model.filename}</code> ({model.size.toLocaleString()} bytes; {model.license}). Save it in a local folder, then add its path to the Model library.</p>
    <p>The download size is not a RAM requirement. Allow extra RAM for the engine and context, as well as your desktop and other apps.</p>
    <details className="setup-instructions">
      <summary>Check the model download</summary>
      <p>Run this in the folder where you saved the file:</p>
      <ExactCommand title="Check the GGUF download" command={verify(model)}/>
    </details>
    <StarterTest model={model}/>
  </>;
}

const activeJob=(job:StarterJob|null|undefined)=>job?.state==='downloading'||job?.state==='cancelling';
export function starterStartIssue(runtime:Status|null,port?:number){
  const managerIssue=launchSupervisorIssue(runtime?.supervisor);
  if(managerIssue)return managerIssue;
  if(!runtime||runtime.run.state==='unknown')return 'Wait for the dashboard to check the runtime.';
  if(runtime.run.managed)return 'Stop the current managed model before starting the CPU starter.';
  if(port!==undefined&&runtime.run.port===port&&['external','conflict'].includes(runtime.run.state))
    return `Local port ${port} is in use. Choose a different local port or free this port before starting.`;
  return port===undefined?'':runtimeIssue(runtime.run,port,'llama.cpp',runtime.observation?.port);
}
export function isOwnedStarterRun(run:Run|null|undefined):run is Run&{run_id:string;starter:true}{
  return run?.starter===true&&run.managed&&!!run.run_id&&run.state!=='unknown'&&run.state!=='external';
}

function RecoverySteps({location,windows}:{location:StarterRecoveryLocation;windows:boolean}){
  const title=useRef<HTMLHeadingElement>(null);
  const [copyStatus,setCopyStatus]=useState('');
  useLayoutEffect(()=>{title.current?.focus();},[]);
  async function copy(){
    try{await navigator.clipboard.writeText(location.folder);setCopyStatus('Starter folder copied.');}
    catch{setCopyStatus('Clipboard unavailable. Select and copy the starter folder above.');}
  }
  return <section className="setup-instructions" aria-labelledby="starter-recovery-title">
    <h5 id="starter-recovery-title" ref={title} tabIndex={-1}>Recover the CPU starter</h5>
    <p>In {windows?'File Explorer':'Files'}, press <kbd>Ctrl+L</kbd> and paste this starter folder: <code style={{overflowWrap:'anywhere'}}>{location.folder}</code></p>
    <div className="setup-actions"><button onClick={()=>void copy()}>Copy starter folder</button></div>
    <p role="status">{copyStatus}</p>
    <p>After stopping any server that uses it, rename or move the {location.asset_id==='llama-cpu'?'engine directory':'model file'} <code>{location.name}</code> out of the way. Leave the other starter asset in place. LMDash will not move or delete either asset.</p>
    <p>Then choose <strong>Check again</strong> below and <strong>Download CPU starter</strong>.</p>
  </section>;
}

type Props={starter:Starter;windows?:boolean;locked:boolean;visible:boolean;refreshSetup:()=>Promise<unknown>;recheckVersion:number;onPrepare:(asset:'engine'|'model')=>Promise<void>;runtime:Status|null;onStart:(request:ReviewedStarterLaunch)=>Promise<void>;onTest:(id:string,invocation:string)=>Promise<string>;onStop:(id:string)=>void};
type Review={source:StarterLaunch;request:ReviewedStarterLaunch;display:string|LiteralArguments};
type Action='download'|'cancel'|'engine'|'model'|'recovery'|'review'|'start'|'test';
export default function CpuStarter({starter,windows=false,locked,visible,refreshSetup,recheckVersion,onPrepare,runtime,onStart,onTest,onStop}:Props){
  const {engine,model}=starter;
  const [job,setJob]=useState<StarterJob|null|undefined>(),[retry,setRetry]=useState(0);
  const [jobIssue,setJobIssue]=useState(''),[failure,setFailure]=useState<unknown>(null),[busy,setBusy]=useState<Action|null>(null);
  const [location,setLocation]=useState<StarterRecoveryLocation|null>(null),[recoveryIssue,setRecoveryIssue]=useState('');
  const [dismissedJob,setDismissedJob]=useState<string>();
  const [review,setReview]=useState<Review|null>(null);
  const [portText,setPortText]=useState<string|null>(null);
  const [completion,setCompletion]=useState<{id:string;response?:string;issue?:string}|null>(null);
  const observedSession=useRef<{id:string;invocation?:string}|null>(null);
  const recoverySession=useRef({canShow:false});
  const guard=useRef(false),epoch=useRef(0);
  const lastRecheck=useRef(recheckVersion),downloadButton=useRef<HTMLButtonElement>(null);
  const active=activeJob(job),downloaded=starter.engine_downloaded&&starter.model_downloaded;
  const run=isOwnedStarterRun(runtime?.run)?runtime.run:null;
  const runId=run?.run_id??null;
  const instance=run?.starter_invocation;
  const invocation=typeof instance==='string'&&instance.length===32&&/^[0-9a-f]{32}$/.test(instance)&&instance!=='0'.repeat(32)?instance:undefined;
  const knownRuntime=!!runtime&&runtime.run.state!=='unknown';
  // A settled failure can still be shown as managed. Only the recovery API
  // can distinguish it from an unresolved failed claim.
  const canShowLocation=!!runtime&&knownRuntime&&(!runtime.run.managed||!windows&&runtime.run.state==='failed');
  const error=failure===null?'':errorText(failure);
  const failedJob=job?.state==='failed'&&job.id!==dismissedJob?job:null;
  const recovery=failure instanceof StarterAssetError?failure.recovery:starterRecoveryHint(failedJob?.recovery);

  useLayoutEffect(()=>{
    if(lastRecheck.current===recheckVersion)return;
    lastRecheck.current=recheckVersion;
    if(!recovery)return;
    const stillPresent=recovery.asset_id==='llama-cpu'?starter.engine_downloaded:starter.model_downloaded;
    if(stillPresent)return;
    setFailure(null);setLocation(null);setRecoveryIssue('');setDismissedJob(failedJob?.id);
    if(!active&&job!==undefined)downloadButton.current?.focus();
  },[recheckVersion,recovery,failedJob?.id,active,job,starter.engine_downloaded,starter.model_downloaded]);

  useLayoutEffect(()=>{
    // Don't reuse a recovery approval once the guide, asset or observed run changes.
    recoverySession.current={canShow:canShowLocation&&visible};
    setLocation(null);
  },[canShowLocation,visible,recovery?.asset_id,runtime?.run.state,runtime?.run.run_id,runtime?.run.starter_invocation]);

  useLayoutEffect(()=>{
    // The backend reserves the profile during Test. A busy/unknown poll is not a run change.
    if(knownRuntime&&((observedSession.current?.id??null)!==runId||observedSession.current?.invocation!==invocation)){
      observedSession.current=runId?{id:runId,invocation}:null;
      setCompletion(null);
    }
  },[knownRuntime,runId,invocation]);

  useEffect(()=>{
    if(!visible)return;
    const controller=new AbortController(),{signal}=controller;
    const version=epoch.current;
    setJob(undefined);setJobIssue('');
    void api<StarterJob|null>('/setup/starter/job',undefined,signal).then(result=>{
      if(!signal.aborted&&version===epoch.current&&!guard.current)setJob(result);
    }).catch(e=>{if(!signal.aborted)setJobIssue(errorText(e));});
    return ()=>controller.abort();
  },[visible,retry]);

  useEffect(()=>{
    if(!visible||!active)return;
    const controller=new AbortController(),{signal}=controller;
    let timer:ReturnType<typeof setTimeout>;
    const tick=async()=>{
      if(!guard.current){
        const version=epoch.current;
        try{
          const result=await api<StarterJob|null>('/setup/starter/job',undefined,signal);
          if(!signal.aborted&&version===epoch.current){setJob(result);setJobIssue('');if(!activeJob(result))return;}
        }catch(e){if(!signal.aborted&&version===epoch.current)setJobIssue(errorText(e));}
      }
      if(!signal.aborted)timer=setTimeout(tick,1000);
    };
    timer=setTimeout(tick,1000);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[visible,active]);

  useEffect(()=>{
    if(visible&&!downloaded&&job?.state==='complete')void refreshSetup().catch(()=>{/* Setup shows the refresh error. */});
  },[visible,downloaded,job?.state,refreshSetup]);

  async function perform(action:Action,work:()=>Promise<void>){
    if(!visible||locked||guard.current)return;
    guard.current=true;setBusy(action);setRecoveryIssue('');setLocation(null);
    if(action!=='recovery')setFailure(null);
    try{await work();}catch(e){if(action==='recovery')setRecoveryIssue(errorText(e));else setFailure(e);}
    finally{guard.current=false;setBusy(null);}
  }
  async function changeJob(action:'download'|'cancel'){
    if(job===undefined||(action==='cancel'?job?.state!=='downloading':active||downloaded))return;
    await perform(action,async()=>{
      epoch.current++;setJobIssue('');
      const body=action==='cancel'?{job_id:job!.id}:{asset_ids:[engine.id,model.id]};
      try{setJob(await api<StarterJob>(`/setup/starter/${action}`,body));}
      catch(e){setRetry(n=>n+1);throw e;}
    });
  }
  const engineBlocked=!starter.engine_downloaded||starter.blocked_engine||starter.engine_verified;
  const modelBlocked=!starter.model_downloaded||!!starter.model_id;
  const workBlocked=!visible||locked||job===undefined||active;
  async function prepare(asset:'engine'|'model'){
    if(workBlocked||(asset==='engine'?engineBlocked:modelBlocked))return;
    await perform(asset,()=>onPrepare(asset));
  }
  async function showRecovery(){
    if(!recovery||workBlocked)return;
    const session=recoverySession.current;
    await perform('recovery',async()=>{
      const result=await api<StarterRecoveryLocation>('/setup/starter/recovery',recovery);
      if(result.asset_id!==recovery.asset_id||!result.folder||!result.name)throw new Error('Starter recovery steps were unavailable.');
      if(session!==recoverySession.current||!session.canShow)
        throw new Error('Runtime changed or could not be confirmed. Choose Show recovery steps again after checking the active runtime.');
      setLocation(result);
    });
  }
  const request=starter.launch;
  const customPort=portText===null?undefined:/^[0-9]{1,5}$/.test(portText)?Number(portText):NaN;
  const portInvalid=customPort!==undefined&&!(customPort>=1024&&customPort<=65535);
  const reviewed=review?.source===request?review:null;
  const reviewBlock=starterStartIssue(runtime);
  const startBlock=starterStartIssue(runtime,reviewed?.request.starter_port);
  function editPort(value:string|null){
    setPortText(value);setReview(null);
    if(!(failure instanceof StarterAssetError))setFailure(null);
  }
  async function reviewCommand(){
    if(!request||workBlocked||reviewBlock||portInvalid)return;
    await perform('review',async()=>{
      setReview(null);
      const payload=customPort===undefined?request:{...request,starter_port:customPort};
      const result=await api<(Preview|({command_format:'argv'}&LiteralArguments))&{port:number}>('/preview',payload);
      if(!result?.argv?.length||!result.argv.every(arg=>typeof arg==='string')||!Number.isInteger(result.port)||result.port<1024||result.port>65535)
        throw new Error('The CPU starter preview is incomplete. Check setup and try again.');
      const display=windows
        ?'command_format' in result&&result.command_format==='argv'&&result.working_directory?.trim()?result:null
        :'command' in result&&result.command?.trim()?result.command:null;
      if(!display)throw new Error('The CPU starter preview did not return the expected format.');
      if(customPort!==undefined&&result.port!==customPort)
        throw new Error('The CPU starter preview returned a different port. Review the command again.');
      // Pin the resolved port even if Preview used the default; Start never
      // silently substitutes a new default after the command was reviewed.
      setReview({source:request,request:{...payload,starter_port:result.port},display});
    });
  }
  async function start(){
    if(workBlocked||!reviewed||startBlock)return;
    await perform('start',async()=>{
      setReview(null);
      await onStart(reviewed.request);
    });
  }
  const ready=run?.state==='ready';
  const controlBlocked=!visible||locked||!!supervisorIssue(runtime?.supervisor);
  async function test(){
    const session=observedSession.current;
    if(controlBlocked||!ready||!invocation||!session||session.id!==runId||session.invocation!==invocation)return;
    await perform('test',async()=>{
      setCompletion(null);
      try{
        const response=await onTest(session.id,invocation);
        if(session===observedSession.current)setCompletion({id:session.id,response});
      }catch(e){if(session===observedSession.current)setCompletion({id:session.id,issue:errorText(e)});}
    });
  }
  return <section className="tour-stop" aria-labelledby="cpu-starter-title">
    <h4 id="cpu-starter-title">CPU starter</h4>
    <p>{windows?'A small text model and a CPU-only engine for the Windows x64 preview. No GPU driver is needed.':'A small text model and a CPU-only engine tested on Ubuntu 24.04 (64-bit Intel or AMD). No GPU driver is needed.'}</p>
    <p>Thinking and MTP are off for this test. To try multi-token prediction (MTP), use the Launch workspace with a verified compatible engine.</p>
    {starter.engine_downloaded&&!starter.model_downloaded&&<p>Downloading this starter keeps your previous model and presets. The cached engine is checked and reused.</p>}
    <ul className="observed-models">
      <li><strong>Engine:</strong> <code>{engine.filename}</code> · {size(engine.size)} · {engine.license} · <Source href={engine.source_url}>Engine source</Source></li>
      <li><strong>Model:</strong> <code>{model.filename}</code> · {size(model.size)} · {model.license} · <Source href={model.source_url}>Model source</Source></li>
    </ul>
    <div className="setup-actions">
      <button ref={downloadButton} className="primary" aria-disabled={locked||!!busy||job===undefined||active||downloaded} onClick={()=>void changeJob('download')}>Download CPU starter</button>
      {active&&<button aria-disabled={locked||!!busy||job?.state==='cancelling'} onClick={()=>void changeJob('cancel')}>Cancel download</button>}
      {job===undefined&&jobIssue&&<button onClick={()=>setRetry(n=>n+1)}>Check download status</button>}
    </div>
    {job&&active&&<progress aria-label="CPU starter download progress" max={job.total} value={job.received}/>}
    <p className="setup-result" role="status">{busy==='download'?'Requesting download…':busy==='cancel'?'Requesting cancellation…':
      busy==='engine'?'Checking starter engine compatibility…':busy==='model'?'Adding starter model…':busy==='recovery'?'Checking recovery steps…':busy==='review'?'Preparing the exact command…':busy==='start'?'Starting the CPU model…':busy==='test'?'Waiting for a model response…':job?.state==='cancelling'?'Cancelling download…':
      job?.state==='downloading'?`Downloading · ${size(job.received)} of ${size(job.total)}`:job?.state==='complete'?'Download complete.':job?.state==='cancelled'?'Download cancelled.':
      job===undefined&&!jobIssue?'Checking for a download…':''}</p>
    {(jobIssue||error||failedJob)&&<Alert>{error||jobIssue||failedJob?.error||'Download failed. Try again.'}</Alert>}
    {recovery&&!(location&&canShowLocation)&&<div className="setup-actions"><button aria-disabled={workBlocked||!!busy} onClick={()=>void showRecovery()}>Show recovery steps</button></div>}
    {recovery&&recoveryIssue&&<Alert>{recoveryIssue}</Alert>}
    {recovery&&location&&canShowLocation&&<RecoverySteps location={location} windows={windows}/>}
    <p aria-live="polite">{starter.blocked_engine?'Your configured llama.cpp engine won’t be replaced. You can add the starter model and use your existing engine from the workspace.':
      starter.engine_verified?'Starter engine verified.':starter.engine_downloaded?'Engine download ready to verify.':'Download the starter engine before verifying it.'}</p>
    <div className="setup-actions"><button aria-disabled={workBlocked||!!busy||engineBlocked} onClick={()=>void prepare('engine')}>Verify / Use starter engine</button></div>
    <p aria-live="polite">{starter.model_id?'Starter model added to the library.':starter.model_downloaded?'Model file ready to add.':'Download the starter model before adding it.'}</p>
    <div className="setup-actions"><button aria-disabled={workBlocked||!!busy||modelBlocked} onClick={()=>void prepare('model')}>Add starter model</button></div>
    {request&&!run&&<>
      <p>Review the exact CPU-only launch {windows?'arguments':'command'}. LMDash starts nothing until you choose <strong>Start CPU starter</strong>.</p>
      <label><input type="checkbox" checked={portText!==null} disabled={locked||!!busy} onChange={e=>editPort(e.target.checked?'':null)}/> Use a different local port</label>
      {portText!==null&&<>
        <label className="field setup-port">Local starter port<input type="text" inputMode="numeric" value={portText} readOnly={locked||!!busy}
          aria-invalid={!!portText&&portInvalid} aria-describedby="starter-port-help" onChange={e=>editPort(e.target.value)}/></label>
        <p id="starter-port-help">Enter an unused whole-number port from 1024 to 65535. This does not change your default port or saved presets.</p>
      </>}
      <div className="setup-actions"><button aria-disabled={workBlocked||!!busy||!!reviewBlock||portInvalid} onClick={()=>void reviewCommand()}>Review starter {windows?'arguments':'command'}</button></div>
      {reviewed&&(typeof reviewed.display==='string'?<ExactCommand title="Exact CPU starter command" command={reviewed.display}/>:<ExactArguments title="Exact CPU starter arguments" args={reviewed.display}/>)}
      {startBlock&&!error&&<p>{startBlock}</p>}
      <div className="setup-actions"><button className="primary" aria-disabled={workBlocked||!!busy||!reviewed||!!startBlock} onClick={()=>void start()}>Start CPU starter</button></div>
    </>}
    {run&&<>
      <p>{ready?(invocation?'The starter is ready. Test sends one short prompt to the local model.':'Waiting for verified starter invocation before testing.'):
        run.state==='loading'?'Loading the CPU starter…':run.detail||'Check the active runtime for the starter’s current status.'}</p>
      <div className="setup-actions">
        <button className="primary" aria-disabled={controlBlocked||!!busy||!ready||!invocation} onClick={()=>void test()}>Test starter</button>
        <button className="destructive" aria-disabled={controlBlocked||!!busy} onClick={()=>{if(!controlBlocked&&!guard.current)onStop(run.run_id);}}>Stop starter</button>
      </div>
      {ready&&invocation&&completion?.id===run.run_id&&(completion.issue?<Alert>{completion.issue}</Alert>:<div className="setup-result" role="status"><strong>Model response</strong><p>{completion.response}</p></div>)}
    </>}
    {!windows&&<details className="setup-instructions">
      <summary>Advanced: manual CPU starter setup</summary>
      <EngineRecipe engine={engine}/>
      <ModelRecipe model={model}/>
    </details>}
  </section>;
}
