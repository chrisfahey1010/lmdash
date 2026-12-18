import {useLayoutEffect,useRef,useState} from 'react';
import {api,errorText,type Service} from './api';

const integrations={
  comfyui:{name:'ComfyUI',port:8188,description:'Image workflows. Use a ComfyUI instance already running on this computer.',docs:'https://docs.comfy.org/installation/manual_install',link:'ComfyUI installation docs'},
  kokoro:{name:'Kokoro',description:'Text to speech. LMDash needs a compatible local wrapper; the upstream project is a reference, not a drop-in integration.',docs:'https://github.com/remsky/Kokoro-FastAPI',link:'Kokoro-FastAPI project'},
  parakeet:{name:'Parakeet',description:'Speech to text. Parakeet is a model, not an HTTP service. LMDash needs a compatible local wrapper.',docs:'https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3',link:'NVIDIA Parakeet model docs'},
} as const;
export type IntegrationId=keyof typeof integrations;
export type IntegrationTarget={id:IntegrationId;port:number};
export function isIntegrationId(id:string):id is IntegrationId{return Object.hasOwn(integrations,id);}
type Props={windows:boolean;target?:IntegrationTarget;services:Service[];statusIssue:string;refreshStatus:()=>Promise<Service[]>;onClose:()=>void};
type Request='test'|'connect'|'disconnect';

export default function OptionalIntegrations({windows,target,services,statusIssue,refreshStatus,onClose}:Props){
  const title=useRef<HTMLHeadingElement>(null),active=useRef(false);
  const [id,setId]=useState(target?.id??'comfyui');
  const [entered,setEntered]=useState(target?String(target.port):undefined),[busy,setBusy]=useState<Request|null>(null);
  const [testedPort,setTestedPort]=useState<number|null>(null),[result,setResult]=useState(''),[saved,setSaved]=useState(false);
  const service=integrations[id],current=services.find(row=>row.id===id);
  const value=entered??String(current?.port??('port' in service?service.port:'')),port=Number(value);
  const valid=/^\d{1,5}$/.test(value)&&port>=1024&&port<=65535;
  const alreadySaved=current?.mode==='observed'&&current.port===port;
  const replacementIssue=current?.mode==='managed'?'This integration is already managed. See its status in Integrations.':
    current&&current.mode===undefined?'An existing legacy integration cannot be replaced with an observe-only connection. See its status in Integrations.':'';
  const canConnect=valid&&testedPort===port&&!alreadySaved&&!saved&&!replacementIssue;
  const staleCheck=windows&&(saved||alreadySaved&&testedPort===port)&&(!alreadySaved||current?.state!=='running');
  useLayoutEffect(()=>{
    active.current=true;title.current?.focus();
    return()=>{active.current=false;};
  },[]);
  function clearResult(){setTestedPort(null);setResult('');setSaved(false);}
  async function request(action:Request){
    if(busy||statusIssue||!valid||(action==='connect'&&!canConnect))return;
    setEntered(value);setBusy(action);clearResult();
    try{
      if(action==='disconnect'){
        if(!windows||!alreadySaved)return;
        await api(`/setup/integrations/${id}/disconnect`,{port});
        if(!active.current)return;
        const rows=await refreshStatus();
        if(active.current){
          if(rows.some(r=>r.id===id&&r.port===port))throw new Error('Disconnect not confirmed.');
          setResult('Disconnected. The service was not stopped.');
        }
        return;
      }
      const row=await api<Service>(`/setup/integrations/${id}/${action}`,{port});
      if(!active.current)return;
      if(windows&&(row.id!==id||row.port!==port))throw new Error('Unexpected integration or port.');
      const reachable=row.id===id&&(row.port===undefined||row.port===port)&&row.state==='running'&&row.mode==='observed';
      if(action==='connect'&&reachable){
        const updated=await refreshStatus();
        if(!active.current)return;
        if(!updated.some(row=>row.id===id&&row.port===port&&row.mode==='observed'))throw new Error('Could not verify the saved connection.');
        setSaved(true);setResult(windows?'Saved (observe-only) · Last check succeeded.':'Connected (observe-only).');
      }else{
        if(action==='test'&&alreadySaved)await refreshStatus();
        if(!active.current)return;
        if(action==='test'&&reachable)setTestedPort(port);
        const next=replacementIssue||(
          reachable?(alreadySaved?'This port is already saved (observe-only).':'Select Connect to save this port.'):
          `If needed, start a compatible ${service.name} instance locally, then check the port and try again.`);
        setResult(`${row.detail} ${next}`);
      }
    }catch(e){if(active.current)setResult(`${errorText(e)} Check the port and try again.`);}finally{if(active.current)setBusy(null);}
  }
  return <section className="setup-panel" aria-labelledby="integration-setup-title">
    <h2 id="integration-setup-title" ref={title} tabIndex={-1}>Optional integrations</h2>
    <p>Connect services already running on this computer. LMDash can check their status but cannot start or stop these connections. You can skip all of them.</p>
    <form className="setup-route" onSubmit={e=>{e.preventDefault();void request('test');}}>
      <label className="field setup-port">Integration<select value={id} disabled={!!busy} onChange={e=>{setId(e.target.value as IntegrationId);setEntered(undefined);clearResult();}}>
        {Object.entries(integrations).map(([id,{name}])=><option key={id} value={id}>{name}</option>)}
      </select></label>
      <p>{service.description} <a href={service.docs} target="_blank" rel="noopener noreferrer">{service.link}</a></p>
      <label className="field setup-port">Local service port<input type="text" inputMode="numeric" value={value} readOnly={!!busy}
        aria-describedby="integration-port-help" onChange={e=>{setEntered(e.target.value);clearResult();}}/></label>
      <p id="integration-port-help" className="field-help">Enter the port on 127.0.0.1 (1024 to 65535), not a URL.</p>
      <div className="setup-actions">
        <button aria-disabled={!!busy||!!statusIssue||!valid}>Test connection</button>
        <button className="primary" type="button" aria-disabled={!!busy||!!statusIssue||!canConnect} onClick={()=>void request('connect')}>Connect (observe-only)</button>
        {windows&&alreadySaved&&<button type="button" disabled={!!busy||!!statusIssue} onClick={()=>void request('disconnect')}>Disconnect {service.name}</button>}
        <button type="button" aria-disabled={!!busy} onClick={()=>{if(!busy)onClose();}}>{saved||alreadySaved||replacementIssue?'Done':'Skip integrations'}</button>
      </div>
    </form>
    <p className="setup-result" role="status">{busy==='disconnect'?'Removing saved port…':busy==='test'?'Checking read-only service information…':busy==='connect'?'Checking and saving the port…':statusIssue?[statusIssue,replacementIssue].filter(Boolean).join(' '):staleCheck?'Recheck this saved connection. The current listener is unverified.':result||replacementIssue}</p>
  </section>;
}
