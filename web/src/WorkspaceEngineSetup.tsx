import {useEffect,useId,useRef,useState} from 'react';
import {api,placement,errorText,StarterAssetError,VulkanCacheError,type SetupStatus,type StarterJob,type Workspace,type Options} from './api';
import {Alert} from './components';
import {workspaceDevices} from './launch';

type Props={recoveryKey:string|null;choice:string;setChoice:(id:string)=>void;layers:Options['gpu_layers'];workspace?:Workspace;locked:boolean;
  refresh:()=>Promise<unknown>;change:(path:string,body:object)=>Promise<SetupStatus>};
const activeJob=(job:StarterJob|null|undefined)=>job?.state==='downloading'||job?.state==='cancelling';

// The parent unmounts this request and its private reply when the runtime changes.
function EngineRecovery({gpu,locked}:{gpu:boolean;locked:boolean}){
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const [location,setLocation]=useState<{folder:string;name:string}|null>(null);
  const steps=useRef<HTMLParagraphElement>(null);
  useEffect(()=>{if(location)steps.current?.focus();},[location]);
  async function show(){
    if(busy||locked)return;
    setBusy(true);setError('');
    try{
      const result=await api<{asset_id:string;folder:string;name:string}>(
        gpu?'/setup/workspace/gpu/recovery':'/setup/starter/recovery',gpu?{}:{asset_id:'llama-cpu'});
      if(result.asset_id!==(gpu?'llama-vulkan':'llama-cpu')||!result.folder||!result.name)
        throw new Error('Engine recovery instructions could not be verified.');
      setLocation(result);
    }catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  return location?<p className="field-help" tabIndex={-1} ref={steps}>After stopping any server using this engine, open <code>{location.folder}</code> in File Explorer. Move only <code>{location.name}</code> aside, then reload the dashboard and download or import the engine again. Keep your models and other engines in place.</p>:
    <>{error&&<Alert>{error}</Alert>}<button type="button" disabled={locked||busy} onClick={()=>void show()}>Show recovery steps</button></>;
}

export default function WorkspaceEngineSetup({recoveryKey,choice,setChoice,layers,workspace,locked,refresh,change}:Props){
  const isGpu=placement(layers)!=='cpu', label=isGpu?'GPU':'CPU', gpu=isGpu?workspace?.gpu:undefined;
  const asset=isGpu?gpu:workspace?.cpu;
  const path=isGpu?'/setup/workspace/gpu':'/setup/starter';
  const state=asset?.state;
  const [job,setJob]=useState<StarterJob|null|undefined>(),[jobIssue,setJobIssue]=useState(''),[retry,setRetry]=useState(0);
  const [issue,setIssue]=useState(''),[busy,setBusy]=useState(false);
  const [rejected,setRejected]=useState(false);
  const recovery=rejected||job?.state==='failed'&&job.recovery?.asset_id===(isGpu?'llama-vulkan':'llama-cpu');
  const [folder,setFolder]=useState('');
  const [review,setReview]=useState<{review_id:string;build:string;directory:string;files:string[]}|null>(null);
  const guard=useRef(false),jobRevision=useRef(0);
  const verify=useRef<HTMLButtonElement>(null),transfer=useRef<HTMLButtonElement>(null);
  const title=useId();
  const active=activeJob(job),jobAvailable=!!asset&&state!=='unsupported';
  const devices=workspaceDevices(gpu), selected=gpu?.selected?.id??'';
  const invalid=gpu&&(state==='verified'||state==='select_device')&&!devices.length;
  const chosen=devices.some(device=>device.id===choice)?choice:selected;
  useEffect(()=>{
    if(!jobAvailable)return;
    const controller=new AbortController(),{signal}=controller;
    const version=jobRevision.current;
    void api<StarterJob|null>(`${path}/job`,undefined,signal).then(result=>{
      if(!signal.aborted&&jobRevision.current===version){setJob(result);setJobIssue('');}
    }).catch(e=>{if(!signal.aborted&&jobRevision.current===version)setJobIssue(errorText(e));});
    return()=>controller.abort();
  },[jobAvailable,path,retry]);
  useEffect(()=>{
    if(!active)return;
    const controller=new AbortController(),{signal}=controller;
    let timer:ReturnType<typeof setTimeout>;
    async function poll(){
      if(!guard.current){
        const version=jobRevision.current;
        try{
          const result=await api<StarterJob|null>(`${path}/job`,undefined,signal);
          if(!signal.aborted&&jobRevision.current===version){
            if(result?.state==='complete'&&document.activeElement===transfer.current)verify.current?.focus();
            setJob(result);setJobIssue('');
            if(result?.state==='complete')await refresh();
            if(!activeJob(result))return;
          }
        }catch(e){if(!signal.aborted&&jobRevision.current===version)setJobIssue(errorText(e));}
      }
      if(!signal.aborted)timer=setTimeout(poll,1000);
    }
    timer=setTimeout(poll,1000);
    return()=>{clearTimeout(timer);controller.abort();};
  },[active,path,refresh]);
  async function perform(work:()=>Promise<void>){
    if(locked||guard.current)return;
    guard.current=true;setBusy(true);setIssue('');
    setRejected(false);
    try{await work();}catch(e){
      setRejected(isGpu?e instanceof VulkanCacheError:e instanceof StarterAssetError&&e.recovery.asset_id==='llama-cpu');
      setIssue(errorText(e));
    }finally{setBusy(false);guard.current=false;}
  }
  const transferDisabled=locked||busy||job===undefined||!!jobIssue||job?.state==='cancelling'||!active&&state!=='missing';
  const verifyDisabled=locked||busy||active||state==='missing'||!jobAvailable||(!isGpu&&state==='verified');
  const deviceDisabled=locked||busy||active||!chosen||chosen===selected&&state==='verified';
  const description=invalid?'The Vulkan device list is invalid. Verify the GPU engine again.':gpu?.detail||(!state?'Engine status is unavailable.':state==='unsupported'?'This engine is not supported here.':
    state==='missing'?`Download the pinned llama.cpp ${label} engine. This does not download a model.`:
    state==='unchecked'?'The engine is downloaded. Verify it before launching.':state==='select_device'?'Choose a Vulkan device for this session. Presets do not store a device.':
    state==='no_device'?'No usable Vulkan device found. Check your graphics driver or choose CPU.':state==='failed'?'Vulkan verification failed. Check your graphics driver or choose CPU.':
    gpu?.selected?`Verified for this session: ${gpu.selected.name}.`:'CPU engine verified for this session.');

  return <section className="form-group engine-setup" id="workspace-engine" tabIndex={-1} aria-labelledby={title}>
    <div className="group-heading"><h3 id={title}>{isGpu?'llama.cpp GPU engine (Vulkan)':'llama.cpp CPU engine'}</h3></div>
    <p className="field-help" role="status">{description}</p>
    {state==='missing'&&asset&&<p className="field-help">{asset.asset.filename} · {(asset.asset.size/1048576).toFixed(1)} MiB</p>}
    {state==='missing'&&!active&&<details><summary>Use an existing llama.cpp installation</summary>
      <p className="field-help">Select the extracted b12359 Windows x64 {isGpu?'Vulkan':'CPU'} folder. Only matching files are copied into the private cache. Verify separately to run the engine.</p>
      <label className="field">Engine folder<input value={folder} disabled={locked||busy} onChange={e=>{setFolder(e.target.value);setReview(null);}}/></label>
      {review&&<p className="field-help">{review.build} · {review.directory} · {review.files.join(', ')}</p>}
      <button type="button" disabled={locked||busy||!folder.trim()} onClick={()=>void perform(async()=>{
        const result=await api<NonNullable<typeof review>>('/setup/workspace/local',{backend:isGpu?'vulkan':'cpu',path:folder,review_id:review?.review_id});
        if(!review)setReview(result);
        else{setReview(null);await refresh();}
      })}>{review?'Import reviewed files':'Review installation'}</button>
    </details>}
    {active&&job&&<p className="field-help" role="status">{job.state==='cancelling'?'Cancelling download…':`Downloading: ${job.received.toLocaleString()} / ${job.total.toLocaleString()} bytes`}</p>}
    {(state==='missing'||active||job?.state==='complete')&&<div className="setup-actions"><button ref={transfer} aria-disabled={transferDisabled} onClick={()=>{
      if(transferDisabled)return;
      void perform(async()=>{
        jobRevision.current++;setJobIssue('');
        try{setJob(await api<StarterJob>(`${path}/${active?'cancel':'download'}`,active?{job_id:job!.id}:isGpu?{}:{asset_ids:[asset!.asset.id]}));}
        catch(e){setRetry(v=>v+1);throw e;}
      });
    }}>{active?`Cancel ${label} engine download`:`Download ${label} engine`}</button></div>}
    {jobAvailable&&<div className="setup-actions"><button ref={verify} aria-disabled={verifyDisabled} onClick={()=>{
      if(verifyDisabled)return;
      void perform(async()=>{
        setChoice('');
        const result=await change(isGpu?`${path}/verify`:`${path}/engine`,{});
        if(!isGpu&&result.workspace?.cpu.state!=='verified')throw new Error(result.engine.reason==='starter_verification_timed_out'?'CPU engine verification timed out. Try again.':'The CPU engine could not be verified. Check Setup and try again.');
      });
    }}>Verify {label} engine</button></div>}
    {(state==='select_device'||state==='verified')&&devices.length>1&&<div className="setup-actions">
      <label className="field">Vulkan device<select value={chosen} disabled={locked||busy||active} onChange={e=>setChoice(e.target.value)}>
        <option value="" disabled>Choose a device</option>{devices.map(device=><option key={device.id} value={device.id}>{device.name}{devices.some(d=>d.id!==device.id&&d.name===device.name)&&` · ${device.total_mib} MiB`}</option>)}
      </select></label>
      <button aria-disabled={deviceDisabled} onClick={()=>{
        if(!deviceDisabled)void perform(async()=>{await change(`${path}/device`,{device_id:chosen});setChoice('');});
      }}>Use selected device</button>
    </div>}
    {(issue||jobIssue||job?.state==='failed')&&<Alert>{issue||jobIssue||job?.error||'The engine download failed.'}</Alert>}
    {recovery&&!busy&&!active&&(recoveryKey?<EngineRecovery key={recoveryKey} gpu={isGpu} locked={locked}/>:
      <p className="field-help">Stop the managed model and wait for a current status before recovering the engine.</p>)}
    {jobIssue&&!active&&<button disabled={locked||busy} onClick={()=>setRetry(v=>v+1)}>Retry download status</button>}
  </section>;
}
