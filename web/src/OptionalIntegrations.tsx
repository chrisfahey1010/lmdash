import {useLayoutEffect,useRef,useState} from 'react';
import {api,errorText,type Service} from './api';

const integrations={
  comfyui:{name:'ComfyUI',port:8188,description:'Image workflows. Use a ComfyUI instance already running on this computer.',docs:'https://docs.comfy.org/installation/manual_install',link:'ComfyUI installation docs'},
  kokoro:{name:'Kokoro',description:'Text to speech. LMDash needs a compatible local wrapper; the upstream project is a reference, not a drop-in integration.',docs:'https://github.com/remsky/Kokoro-FastAPI',link:'Kokoro-FastAPI project'},
  parakeet:{name:'Parakeet',description:'Speech to text. Parakeet is a model, not an HTTP service. LMDash needs a compatible local wrapper.',docs:'https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3',link:'NVIDIA Parakeet model docs'},
} as const;
type IntegrationId=keyof typeof integrations;
type Props={services:Service[];refreshStatus:()=>Promise<Service[]>;onClose:()=>void};
type Request='test'|'connect';

export default function OptionalIntegrations({services,refreshStatus,onClose}:Props){
  const title=useRef<HTMLHeadingElement>(null);
  const [id,setId]=useState<IntegrationId>('comfyui');
  const [entered,setEntered]=useState<string>(),[busy,setBusy]=useState<Request|null>(null);
  const [testedPort,setTestedPort]=useState<number|null>(null),[result,setResult]=useState(''),[saved,setSaved]=useState(false);
  const service=integrations[id],current=services.find(row=>row.id===id);
  const value=entered??String(current?.port??('port' in service?service.port:'')),port=Number(value);
  const valid=/^\d{1,5}$/.test(value)&&port>=1024&&port<=65535;
  const alreadySaved=current?.mode==='observed'&&current.port===port;
  const managed=current?.mode==='managed';
  const canConnect=valid&&testedPort===port&&!alreadySaved&&!saved&&!managed;
  useLayoutEffect(()=>{title.current?.focus();},[]);
  function clearResult(){setTestedPort(null);setResult('');setSaved(false);}
  async function request(action:Request){
    if(busy||!valid||(action==='connect'&&!canConnect))return;
    setEntered(value);setBusy(action);clearResult();
    try{
      const row=await api<Service>(`/setup/integrations/${id}/${action}`,{port});
      const reachable=row.id===id&&(row.port===undefined||row.port===port)&&row.state==='running'&&row.mode==='observed';
      if(action==='connect'&&reachable){
        const updated=await refreshStatus();
        if(!updated.some(row=>row.id===id&&row.port===port&&row.mode==='observed'))throw new Error('Could not verify the saved connection.');
        setSaved(true);setResult('Connected (observe-only).');
      }else{
        if(action==='test'&&alreadySaved)await refreshStatus();
        if(action==='test'&&reachable)setTestedPort(port);
        const next=managed?'This integration is already managed. See its status in Integrations.':
          reachable?(alreadySaved?'This port is already saved (observe-only).':'Select Connect to save this port.'):
          `If needed, start a compatible ${service.name} instance locally, then check the port and try again.`;
        setResult(`${row.detail} ${next}`);
      }
    }catch(e){setResult(`${errorText(e)} Check the port and try again.`);}finally{setBusy(null);}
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
        <button aria-disabled={!!busy||!valid}>Test connection</button>
        <button className="primary" type="button" aria-disabled={!!busy||!canConnect} onClick={()=>void request('connect')}>Connect (observe-only)</button>
        <button type="button" aria-disabled={!!busy} onClick={()=>{if(!busy)onClose();}}>{saved||alreadySaved||managed?'Done':'Skip integrations'}</button>
      </div>
    </form>
    <p className="setup-result" role="status">{busy==='test'?'Checking read-only service information…':busy==='connect'?'Checking and saving the port…':result}</p>
  </section>;
}
