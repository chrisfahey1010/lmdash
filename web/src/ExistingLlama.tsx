import {useEffect,useLayoutEffect,useRef,useState} from 'react';
import {api,errorText,localEngine,type LocalBackend,type LocalReview,type SetupStatus,type Workspace} from './api';
import {Alert,Modal} from './components';
import {engineRegistrationIssue} from './Onboarding';

type Candidate={path:string;issue?:string;review_id?:string;directory?:string;backends?:LocalBackend[]};
type Search={configured:string|null;candidates:Candidate[]};
type Props={windows:boolean;workspace?:Workspace;change:(path:string,body:object)=>Promise<SetupStatus>;
  onConnect?:()=>void;onClose:()=>void;next:string|null;onNext:()=>void};

export default function ExistingLlama({windows,workspace,change,onConnect,onClose,next,onNext}:Props){
  const [path,setPath]=useState(''),[result,setResult]=useState<Search|null>(null);
  const [busy,setBusy]=useState('Searching common locations…'),[error,setError]=useState('');
  const [ready,setReady]=useState('');
  const done=useRef<HTMLButtonElement>(null);
  const [review,setReview]=useState<(LocalReview&{backend:LocalBackend})|null>(null);
  const [needsDevice,setNeedsDevice]=useState(false);
  const confirm=useRef<HTMLButtonElement>(null);
  useLayoutEffect(()=>{if(review&&!busy)confirm.current?.focus();},[review,busy]);
  useLayoutEffect(()=>{if(ready)done.current?.focus();},[ready]);

  async function search(value:string,signal?:AbortSignal){
    setResult(null);setError('');setBusy(value?'Checking that location…':'Searching common locations…');
    try{
      const found=await api<Search>('/setup/llama/find',value?{path:value}:{},signal);
      if(!signal?.aborted)setResult(found);
    }catch(e){if(!signal?.aborted)setError(errorText(e));}
    finally{if(!signal?.aborted)setBusy('');}
  }
  useEffect(()=>{
    const controller=new AbortController();
    void search('',controller.signal);
    return()=>controller.abort();
  },[]);

  async function useBuild(row:Candidate){
    if(busy||!row.review_id)return;
    setBusy('Checking compatibility…');setError('');
    try{
      const {engine}=await change('/setup/llama/use',{path:row.path,review_id:row.review_id});
      if(engine.state!=='available'||engine.reason!=='engine_capabilities_verified')throw new Error(engineRegistrationIssue(engine.reason));
      setReady(row.path);
    }catch(e){setError(errorText(e));}
    finally{setBusy('');}
  }

  async function inspect(backend:LocalBackend,directory:string){
    if(busy)return;
    setBusy('Checking the executable and DLLs…');setError('');
    try{setReview({...await localEngine(backend,directory),backend});}
    catch(e){setError(errorText(e));}
    finally{setBusy('');}
  }

  async function verifyWindows(backend:LocalBackend){
    if(busy)return;
    setError('');setBusy('Verifying the Windows engine…');
    try{
      if(review){
        await localEngine(backend,review.directory,review.review_id);
        setReview(null);
      }
      const gpu=backend==='vulkan';
      const status=await change(gpu?'/setup/workspace/gpu/verify':'/setup/starter/engine',{});
      const state=gpu?status.workspace?.gpu?.state:status.workspace?.cpu.state;
      if(state!=='verified'&&state!=='select_device')throw new Error((gpu&&status.workspace?.gpu?.detail)||'Engine verification failed. Check the engine in the Launch workspace.');
      setNeedsDevice(state==='select_device');
      setReady(gpu?'Windows · Vulkan':'Windows · CPU');
    }catch(e){setError(errorText(e));}
    finally{setBusy('');}
  }

  return <Modal title="Use existing llama.cpp" overline="Inference engine" onClose={()=>{if(!busy||!result)onClose();}}>
    <div className="dialog-body existing-llama">
      {ready?<>
        <p role="status"><strong>{needsDevice?'Choose a Vulkan device in the Launch workspace.':'Engine ready'}</strong> · Verified for this session.</p>
        <code>{ready}</code>
        <p>No model was started. {next==='Add GGUF'?'Add a GGUF model file to get started.':'Review your model settings before launching.'}</p>
        <div className="setup-actions"><button ref={done} onClick={onClose}>Done</button>{next&&<button className="primary" onClick={onNext}>{next}</button>}</div>
      </>:<>
        {windows?<p>Use an extracted llama.cpp {workspace?.cpu.asset?.revision??'b12359'} x64 CPU or Vulkan folder. Review checks the files without running them. Other builds can be monitored if you start the server yourself.</p>:<p>Choose a build you trust. Verification runs <code>llama-server --version</code> and <code>--help</code>. LMDash saves the path for all models only if the check passes.</p>}
        {review?<>
          <div className="transition"><strong>{review.build}</strong><code>{review.directory}</code>
            <details><summary>Verified files ({review.files.length})</summary><p>{review.files.join(', ')}</p></details>
          </div>
          <p>Copy only these matching files to the private cache and run compatibility checks there. No download. The original folder stays untouched.</p>
          <div className="setup-actions"><button disabled={!!busy} onClick={()=>{setReview(null);setError('');}}>Back</button><button ref={confirm} className="primary" disabled={!!busy} onClick={()=>void verifyWindows(review.backend)}>Import &amp; verify</button></div>
        </>:<>
        {windows&&workspace?.cpu.state==='unchecked'&&<button disabled={!!busy} onClick={()=>void verifyWindows('cpu')}>Verify cached CPU engine</button>}
        {windows&&workspace?.gpu?.state==='unchecked'&&<button disabled={!!busy} onClick={()=>void verifyWindows('vulkan')}>Verify cached Vulkan engine</button>}
        {result?.configured&&<p>Current engine: <code>{result.configured}</code></p>}
        {result?.candidates.map(row=><div key={row.path} className="transition">
          <code>{row.path}</code>
          {row.issue?<p>{row.issue}</p>:windows?<div className="setup-actions">
            {row.backends?.map(backend=><button key={backend} disabled={!!busy||!row.directory} aria-description={row.path} onClick={()=>void inspect(backend,row.directory!)}>Review {backend==='cpu'?'CPU':'Vulkan'}</button>)}
          </div>:<button className="primary" disabled={!!busy} aria-description={row.path} onClick={()=>void useBuild(row)}>
            {result.configured===row.path?'Verify again':result.configured?'Verify & replace current engine':'Verify & use'}
          </button>}
        </div>)}
        {result&&!result.candidates.length&&<p role="status">No llama-server found. Paste the path to the server or its installation folder below.</p>}
        <form onSubmit={e=>{e.preventDefault();if(!busy)void search(path.trim());}}>
          <label className="field">Folder or executable<input placeholder={windows?'C:\\Tools\\llama.cpp\\llama-server.exe':'~/llama.cpp/build/bin/llama-server'} value={path} disabled={!!busy} onChange={e=>{setPath(e.target.value);setResult(null);setError('');}}/></label>
          <div className="setup-actions"><button disabled={!!busy}>{path.trim()?'Find here':'Search again'}</button></div>
        </form>
        </>}
        {busy&&<p role="status">{busy}</p>}
        {error&&<Alert>{error}</Alert>}
        {!busy&&!review&&onConnect&&<div className="setup-actions"><p>Already running?</p><button onClick={onConnect}>Connect a running server</button></div>}
      </>}
    </div>
  </Modal>;
}
