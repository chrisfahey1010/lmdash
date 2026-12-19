import {useLayoutEffect,useRef,useState} from 'react';
import {api,errorText,launchSupervisorIssue,type Observation,type ReviewedStarterLaunch,type SetupStatus,type Status} from './api';
import {Alert} from './components';
import {ReportedModels} from './Observation';
import CpuStarter,{StarterTest} from './CpuStarter';
import ExactCommand from './ExactCommand';
import LocalSetupPlan,{ModelFolderPlan} from './LocalSetupPlan';
import './onboarding.css';

export type SetupDestination='add'|'scan'|'preview';
type Props={
  findEngine?:()=>void; startConnect?:boolean; startLocal:boolean; data:SetupStatus|null; error:string; canScan:boolean; needsModelFolder:boolean; canPreview:boolean; locked:boolean;
  visible:boolean; waitingPlatform:boolean; previewIssue?:string; refreshSetup:()=>Promise<unknown>; onPrepareStarter:(asset:'engine'|'model')=>Promise<void>;
  runtime:Status|null; onStartStarter:(request:ReviewedStarterLaunch)=>Promise<void>; onTestStarter:(id:string,invocation:string)=>Promise<string>; onStopStarter:(id:string)=>void;
  refreshObservation:()=>Promise<number|undefined>; onCheck:()=>Promise<unknown>; onUseEngine:(id:string)=>Promise<SetupStatus>;
  onJump:(destination:SetupDestination)=>void; onSkip:()=>void;
};

export function engineRegistrationIssue(reason:string){
  switch(reason){
    case 'engine_candidate_missing':return 'This candidate is no longer installed.';
    case 'engine_candidate_unexecutable':return 'This candidate is no longer executable.';
    case 'engine_candidate_unsupported':return 'This candidate did not pass the llama.cpp compatibility check.';
    case 'engine_candidate_not_trusted':return 'LMDash could not verify this candidate’s source. Review it before registering it from the terminal.';
    case 'engine_probe_timed_out':return 'This candidate did not respond before the engine check timed out.';
    case 'engine_candidate_changed':return 'This candidate changed during the check. Review it and try again.';
    case 'config_busy':return 'LMDash configuration is busy. Try registering the engine again.';
    case 'config_not_accessible':case 'config_not_editable':case 'config_not_writable':
      return 'LMDash could not update its configuration to register this engine.';
    case 'plan_stale':return 'Setup changed before this engine could be registered. Check again.';
    default:return 'LMDash could not register this engine. Try another candidate or check again.';
  }
}

function ConnectServer({saved,refreshObservation,windows}:{windows:boolean;saved:Observation|null;refreshObservation:Props['refreshObservation']}){
  const [entered,setEntered]=useState<string|undefined>(),[tested,setTested]=useState<Observation|null>(null);
  const [busy,setBusy]=useState<'test-connection'|'connect'|'disconnect'|null>(null),[error,setError]=useState('');
  const [confirmed,setConfirmed]=useState(false);
  const input=useRef<HTMLInputElement>(null);
  useLayoutEffect(()=>{input.current?.focus();},[]);
  const value=entered??(saved?String(saved.port):'');
  const port=Number(value);
  const valid=/^\d{1,5}$/.test(value)&&port>=1024&&port<=65535;
  const recheck=windows&&saved?.port===port;
  const unverified=windows&&(confirmed&&!recheck||recheck&&saved?.state!=='reachable'&&(!tested||tested.state==='reachable'));
  const canConfirm=!recheck&&tested?.port===port&&tested.state==='reachable'&&!confirmed;
  async function request(action:'test-connection'|'connect'|'disconnect'){
    if(busy||!valid||action==='connect'&&!canConfirm)return;
    setError('');setTested(null);setConfirmed(false);setBusy(action);
    try{
      if(action==='disconnect'){
        if(!recheck)return;
        await api('/setup/disconnect',{port});
        if(await refreshObservation()!==undefined)throw new Error('Disconnect not confirmed.');
        setEntered('');return;
      }
      const result=await api<Observation>(`/setup/${action}`,{port});
      if(result.port!==port)throw new Error('Unexpected connection port. Try again.');
      const readback=await refreshObservation();
      if(windows&&action==='connect'&&result.state==='reachable'&&readback!==port)throw new Error('Could not verify the saved connection.');
      setTested(result);
      setConfirmed(action==='connect'&&result.state==='reachable');
    }catch(e){setError(errorText(e));}finally{setBusy(null);}
  }
  return <section className="setup-route" aria-labelledby="setup-server-title">
    <h3 id="setup-server-title">Connect a running server</h3>
    <p>Use the port of a running llama.cpp or Ollama server on this computer (127.0.0.1). LMDash can read an OpenAI-compatible model list but cannot start or stop the server.</p>
    <form onSubmit={e=>{e.preventDefault();void request('test-connection');}}>
      <label className="field setup-port">Local server port<input ref={input} type="text" inputMode="numeric" placeholder="e.g. 8080" value={value} aria-describedby="setup-port-help" onChange={e=>{setEntered(e.target.value);setTested(null);setConfirmed(false);setError('');}} readOnly={!!busy}/></label>
      <p id="setup-port-help" className="field-help">Enter a number from 1024 to 65535, not a URL.</p>
      <div className="setup-actions">
        <button disabled={!!busy||!valid}>{recheck?'Recheck connection':'Test connection'}</button>
        {recheck&&<button type="button" disabled={!!busy} onClick={()=>void request('disconnect')}>Disconnect server</button>}
        <button className="primary" type="button" disabled={!!busy||!valid||!canConfirm} onClick={()=>void request('connect')}>Connect (observe-only)</button>
      </div>
    </form>
    {error&&<Alert>{error}</Alert>}
    <div className="setup-result" role="status">
      {busy?<p>{busy==='connect'?'Saving and checking the connection…':'Checking the model list…'}</p>:
      unverified?<p>Recheck this saved connection. The current listener is unverified.</p>:tested&&<>
        {tested.state==='reachable'&&<strong>{confirmed||recheck?'Saved (observe-only) · Last check succeeded':'Model API found. Select Connect to save this check.'}</strong>}
        <ReportedModels observation={recheck&&tested.state==='reachable'&&saved?saved:tested}/>
      </>}
    </div>
  </section>;
}

function localTitle(data:SetupStatus|null){
  const caps=data?.capabilities;
  return caps?.platform==='windows'&&!caps.model_launch.available&&!caps.starter.available
    ?'Set up the model library':'Run a model on this computer';
}

function LocalModel({data,findEngine,error,canScan,needsModelFolder,canPreview,locked,visible,refreshSetup,onPrepareStarter,runtime,onStartStarter,onTestStarter,onStopStarter,onCheck,onUseEngine,onJump,onConnectRoute}:
  Props&{onConnectRoute:()=>void}){
  const title=useRef<HTMLHeadingElement>(null),recheck=useRef<HTMLButtonElement>(null);
  const [busy,setBusy]=useState(false),[issue,setIssue]=useState(''),[notice,setNotice]=useState('');
  const [recheckVersion,setRecheckVersion]=useState(0);
  const windows=data?.capabilities?.platform==='windows';
  useLayoutEffect(()=>{title.current?.focus();},[]);
  const engineReady=data?.engine.state==='available'&&data.engine.reason==='engine_capabilities_verified';
  const existingEngine=data?.legacy&&data.engine.reason==='legacy_engine_configured';
  const unchecked=data?.engine.reason==='engine_registered_unchecked';
  const modelReady=data?.model.state==='available';
  const launchIssue=launchSupervisorIssue(data?.supervisor);

  async function check(candidate?:string){
    if(busy)return;
    setIssue('');setNotice('');setBusy(true);
    try{
      if(candidate!==undefined){
        const {engine}=await onUseEngine(candidate);
        if(engine.state==='available'&&engine.reason==='engine_capabilities_verified')setNotice('Engine check complete.');
        else setIssue(engineRegistrationIssue(engine.reason));
      }else{await onCheck();setRecheckVersion(n=>n+1);setNotice('Setup and model library checked.');}
    }catch(e){setIssue(errorText(e));}
    finally{setBusy(false);}
  }

  return <section className="setup-route" aria-labelledby="setup-local-title">
    <h3 id="setup-local-title" ref={title} tabIndex={-1}>{localTitle(data)}</h3>
    <p>The engine runs the model. A GGUF is the model file. You need one of each, and you can add them in either order.</p>
    {findEngine&&<div className="setup-actions"><button disabled={locked||busy} onClick={findEngine}>Use existing llama.cpp</button><p>Find a local build without downloading the starter.</p></div>}
    {data?.starter&&data.capabilities?.starter.available!==false&&<CpuStarter windows={windows} starter={data.starter} locked={locked||busy} visible={visible} refreshSetup={refreshSetup} recheckVersion={recheckVersion} onPrepare={onPrepareStarter} runtime={runtime} onStart={onStartStarter} onTest={onTestStarter} onStop={onStopStarter}/>}
    {windows&&data.diagnostics&&<div>
      <p>CPU: {data.diagnostics.cpu} · Vulkan: {data.diagnostics.vulkan} · Default port: {data.diagnostics.inference_port}</p>
      <p>Available models: {data.diagnostics.available_models} · Model folder: {data.diagnostics.folder_configured?'configured':'not set'}</p>
      {data.diagnostics.model_root&&<p><code>{data.diagnostics.model_root}</code></p>}
      {data.diagnostics.dashboard_port&&<p>Dashboard: 127.0.0.1:{data.diagnostics.dashboard_port}</p>}
      {Object.entries(data.diagnostics.connections??{}).map(([name,port])=><p key={name}>{name==='llm'?'Running server':name} · Saved port: {port}</p>)}
      <p>{data.diagnostics.next}</p>
      {data.diagnostics.blocked_engines&&Object.keys(data.diagnostics.blocked_engines).length>0&&<details>
        <summary>Other inference engines</summary>
        {Object.entries(data.diagnostics.blocked_engines).map(([id,reason])=><p key={id}>{reason}</p>)}
        <p>Use a prepared Linux installation for these workflows.</p>
      </details>}
    </div>}
    {windows&&<div className="setup-actions">
      {needsModelFolder&&<p>Choose Set model folder in the Model library to scan a local NTFS folder.</p>}
      {canScan&&<button disabled={locked||busy} onClick={()=>onJump('scan')}>Scan configured folder</button>}
      {data.capabilities?.model_launch.available?<><p>To run your own GGUF, choose CPU or Vulkan in the Launch workspace. Download and verify just the engine you need there; you do not need the starter model.</p>
        <button disabled={locked||busy||!canPreview} onClick={()=>onJump('preview')}>Open Launch workspace</button></>:
        <p>{data.capabilities?.starter.available?'Imported GGUFs can be added to the library and used to save presets, but only the pinned CPU starter can run in this preview.':data.capabilities?.model_launch.detail}</p>}
      <button disabled={locked||busy} onClick={()=>onJump('add')}>Add a GGUF you already have</button></div>}
    {data&&!windows&&<ol className="setup-steps">
      <li>
        <h4>{engineReady?'Engine ready':existingEngine?'Existing engine configuration':unchecked?'Engine registered — not checked':'Get llama.cpp'}</h4>
        {engineReady?<p>The selected llama.cpp binary passed the compatibility check.</p>:<>
          {existingEngine&&<p>You can keep using your existing launch configuration.</p>}
          {data.engine.candidates.length>0?<>
            <p>{unchecked?'Check the configured binary before previewing or starting a model.':'Choose a candidate to check its compatibility.'}</p>
            <ul className="setup-candidates">{data.engine.candidates.map(({id,label})=><li key={id}>
              <span>{label}</span><button aria-disabled={busy} aria-description={label} onClick={()=>{if(!busy){recheck.current?.focus();void check(id);}}}>{id==='configured'?'Check engine compatibility':'Use this engine'}</button>
            </li>)}</ul>
          </>:!existingEngine&&<>
            {data.engine.state==='unsupported'&&<p>This engine cannot be used here. Check the build and platform before trying again.</p>}
            {data.engine.state==='needs_input'&&<p>LMDash needs a working llama.cpp engine.</p>}
            <p><a href="https://github.com/ggml-org/llama.cpp/blob/master/docs/install.md" target="_blank" rel="noopener noreferrer">Official llama.cpp install instructions</a></p>
          </>}
          <LocalSetupPlan installKind={data.install_kind} target="engine"/>
        </>}
      </li>
      <li>
        <h4>{modelReady?'Model ready':'Get a model'}</h4>
        {modelReady?<p>The library has a usable GGUF file.</p>:<>
          <p>Add a local GGUF in place. For a split model, put every part (shard) in the same folder. A vision projector is an attachment, not the model file. See <a href="https://huggingface.co/docs/hub/gguf-llamacpp" target="_blank" rel="noopener noreferrer">Hugging Face’s llama.cpp guide</a> for other models.</p>
          <div className="setup-actions">
            <button disabled={locked||busy} onClick={()=>onJump('add')}>Add a GGUF you already have</button>
            {canScan&&<button disabled={locked||busy} onClick={()=>onJump('scan')}>Scan configured folder</button>}
          </div>
          {needsModelFolder&&<ModelFolderPlan installKind={data.install_kind}/>}
        </>}
      </li>
      <li>
        <h4>{launchIssue?'Start the server in a terminal':'Preview & launch'}</h4>
        {launchIssue&&<p>{data.supervisor?.available?launchIssue:'Managed Start/Stop is unavailable in this session.'} You can still start a server yourself and connect without giving LMDash control.</p>}
        {!(engineReady||existingEngine&&!launchIssue)||!modelReady?<p>Add a model file and check engine compatibility before starting a model.</p>:!launchIssue?
          <>
            <p>Review the launch preset and exact command in the workspace. A model only starts when you choose <strong>Launch model</strong>. Check the runtime for loading, ready, or errors.</p>
            <div className="setup-actions"><button className="primary" disabled={locked||busy||!canPreview} onClick={()=>onJump('preview')}>Preview &amp; launch</button></div>
          </>:<>
            {data.manual_command?<><p>Copy this command into a terminal and leave it running. When the server is ready, enter the number after <code>--port</code> on the connection screen.</p><ExactCommand title="Run in a terminal" command={data.manual_command}/>{data.starter&&<StarterTest model={data.starter.model}/>}</>:<p>Choose <strong>Check again</strong> to check for a known CPU starter and show its command. If no command appears, follow your engine’s instructions to start it on 127.0.0.1, then enter its port here.</p>}
            <div className="setup-actions"><button onClick={onConnectRoute}>Connect the server from your terminal</button></div>
          </>}
      </li>
    </ol>}
    {!data&&!error&&<p role="status">Checking what is installed…</p>}
    {(issue||error)&&<Alert>{issue||error}</Alert>}
    <div className="setup-actions"><button ref={recheck} aria-disabled={busy} onClick={()=>void check()}>Check again</button></div>
    <p className="setup-result" role="status">{busy?'Checking setup…':notice}</p>
  </section>;
}

function PreviewSetup({previewIssue,locked,error,onCheck,onJump,onSkip}:Props){
  const [checking,setChecking]=useState(false),[notice,setNotice]=useState(''),[issue,setIssue]=useState('');
  async function check(){
    if(checking)return;
    setChecking(true);setIssue('');setNotice('');
    try{await onCheck();setNotice('Setup and model library checked.');}
    catch(e){setIssue(errorText(e));}finally{setChecking(false);}
  }
  return <>
    <p>{previewIssue} You can add a local GGUF file in place and save a launch preset.</p>
    <div className="setup-actions">
      <button className="primary" disabled={locked||checking} onClick={()=>onJump('add')}>Add a GGUF you already have</button>
      <button aria-disabled={checking} onClick={()=>void check()}>Check again</button>
      <button onClick={onSkip}>Skip for now</button>
    </div>
    {(issue||error)&&<Alert>{issue||error}</Alert>}
    <p className="setup-result" role="status">{checking?'Checking setup…':notice}</p>
  </>;
}

export default function Onboarding(props:Props){
  const {startLocal,startConnect,data,waitingPlatform,previewIssue,refreshObservation,onSkip}=props;
  const title=useRef<HTMLHeadingElement>(null);
  const [route,setRoute]=useState<'connect'|'local'|null>(startConnect?'connect':startLocal?'local':null);
  const observe=data?.capabilities?.observe.available;
  const windows=data?.capabilities?.platform==='windows';
  const saved=windows?props.runtime?.observation??null:data?.observation??null;
  const windowsCpu=data?.capabilities?.platform==='windows'&&data.capabilities.starter.available;
  const windowsWorkspace=data?.capabilities?.platform==='windows'&&data.capabilities.model_launch.available;
  useLayoutEffect(()=>{if(!startConnect&&(!startLocal||previewIssue))title.current?.focus();},[startConnect,startLocal,previewIssue]);
  return <section className="setup-panel" aria-labelledby="setup-title" id="setup-guide">
    <h2 id="setup-title" ref={title} tabIndex={-1}>Get started</h2>
    {waitingPlatform?<p role="status">Checking setup…</p>:!observe&&(windowsCpu||windowsWorkspace)?<>
      <LocalModel {...props} onConnectRoute={()=>{}}/>
      <div className="setup-actions"><button onClick={onSkip}>Skip for now</button></div>
    </>:previewIssue&&!observe?<PreviewSetup {...props}/>:<>
    {data?.config_read_only?<Alert>Setup can’t safely edit this configuration. The workspace still uses the settings it read at startup. To enable Setup changes, use a regular, user-owned <code>config.toml</code> and restart LMDash.</Alert>:<p>Connect a server you already run, or set up a model on this computer. Nothing starts just by opening this guide.</p>}
    <div className="setup-actions">
      {!data?.config_read_only&&<>
        <button aria-pressed={route==='connect'} onClick={()=>setRoute('connect')}>Connect a running server</button>
        <button aria-pressed={route==='local'} onClick={()=>setRoute('local')}>{localTitle(data)}</button>
      </>}
      <button onClick={onSkip}>Skip for now</button>
    </div>
    {!data?.config_read_only&&route==='connect'&&<ConnectServer windows={windows} saved={saved} refreshObservation={refreshObservation}/>}
    {!data?.config_read_only&&route==='local'&&<LocalModel {...props} onConnectRoute={()=>setRoute('connect')}/>}
    </>}
  </section>;
}
