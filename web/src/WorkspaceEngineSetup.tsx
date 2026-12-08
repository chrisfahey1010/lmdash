import {useEffect,useId,useRef,useState} from 'react';
import {api,errorText,type SetupStatus,type StarterJob,type Workspace,type WindowsOptions} from './api';
import {Alert} from './components';

type Props={layers:WindowsOptions['gpu_layers'];workspace?:Workspace;locked:boolean;
  refresh:()=>Promise<unknown>;change:(path:string,body:object)=>Promise<SetupStatus>};
const activeJob=(job:StarterJob|null|undefined)=>job?.state==='downloading'||job?.state==='cancelling';

export default function WorkspaceEngineSetup({layers,workspace,locked,refresh,change}:Props){
  const isGpu=layers==='all', label=isGpu?'GPU':'CPU', gpu=isGpu?workspace?.gpu:undefined;
  const asset=isGpu?gpu:workspace?.cpu;
  const path=isGpu?'/setup/workspace/gpu':'/setup/starter';
  const state=asset?.state;
  const [job,setJob]=useState<StarterJob|null|undefined>(),[jobIssue,setJobIssue]=useState(''),[retry,setRetry]=useState(0);
  const [issue,setIssue]=useState(''),[busy,setBusy]=useState(false),[choice,setChoice]=useState('');
  const guard=useRef(false),jobRevision=useRef(0);
  const verify=useRef<HTMLButtonElement>(null),transfer=useRef<HTMLButtonElement>(null);
  const title=useId();
  const active=activeJob(job),jobAvailable=!!asset&&state!=='unsupported';
  const devices=gpu?.devices??[], selected=gpu?.selected?.id??'';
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
    try{await work();}catch(e){setIssue(errorText(e));}finally{setBusy(false);guard.current=false;}
  }
  const transferDisabled=locked||busy||job===undefined||!!jobIssue||job?.state==='cancelling'||!active&&state!=='missing';
  const verifyDisabled=locked||busy||active||state==='missing'||!jobAvailable||(!isGpu&&state==='verified');
  const deviceDisabled=locked||busy||active||!chosen||chosen===selected&&state==='verified';
  const description=gpu?.detail||(!state?'Engine status is unavailable.':state==='unsupported'?'This engine is not supported here.':
    state==='missing'?`Download the pinned llama.cpp ${label} engine. This does not download a model.`:
    state==='unchecked'?'The engine is downloaded. Verify it before launching.':state==='select_device'?'Choose a Vulkan device for this session. Presets do not store a device.':
    state==='no_device'?'No usable Vulkan device found. Check your graphics driver or choose CPU.':state==='failed'?'Vulkan verification failed. Check your graphics driver or choose CPU.':
    gpu?.selected?`Verified for this session: ${gpu.selected.name}.`:'CPU engine verified for this session.');

  return <section className="form-group engine-setup" aria-labelledby={title}>
    <div className="group-heading"><h3 id={title}>{isGpu?'llama.cpp GPU engine (Vulkan)':'llama.cpp CPU engine'}</h3></div>
    <p className="field-help" role="status">{description}</p>
    {state==='missing'&&asset&&<p className="field-help">{asset.asset.filename} · {(asset.asset.size/1048576).toFixed(1)} MiB</p>}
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
        <option value="" disabled>Choose a device</option>{devices.map(device=><option key={device.id} value={device.id}>{device.name}</option>)}
      </select></label>
      <button aria-disabled={deviceDisabled} onClick={()=>{
        if(!deviceDisabled)void perform(async()=>{await change(`${path}/device`,{device_id:chosen});setChoice('');});
      }}>Use selected device</button>
    </div>}
    {(issue||jobIssue||job?.state==='failed')&&<Alert>{issue||jobIssue||job?.error||'The engine download failed.'}</Alert>}
    {jobIssue&&!active&&<button disabled={locked||busy} onClick={()=>setRetry(v=>v+1)}>Retry download status</button>}
  </section>;
}
