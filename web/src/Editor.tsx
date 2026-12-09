import {useEffect,useId,useMemo,useState,type ReactNode} from 'react';
import {CircuitBoard,FileBox,Layers3,Save,SquareStack,Unplug} from 'lucide-react';
import {api,defaults,errorText,gib,preferred,presetPath,sameOptions,windowsOptions,type Engine,type LaunchConfiguration,type LlamaModel,type Options,type Preset,type Run,type WindowsOptions,type WindowsPreview,type Workspace} from './api';
import {Alert,Modal,titleCase} from './components';
import AdvancedSettings,{optionIssue} from './AdvancedSettings';
import LaunchBar from './LaunchBar';
import {ExactArguments} from './ExactCommand';
import {previewWindows,runtimeIssue,windowsRunKey,workspaceEngineKey,type LaunchRequest} from './launch';
const sameWindowsOptions=(a:Options,b:Options)=>JSON.stringify(windowsOptions(a))===JSON.stringify(windowsOptions(b));
function launchPreset(config:LaunchConfiguration, fallback:Options, presets:Preset[], same=sameOptions){
  if(config.preset_id!==undefined)return presets.find(p=>p.id===config.preset_id);
  // Older runs have options but no preset ID. Match by values when possible.
  const initial={...fallback,...config.options};
  return preferred(presets.filter(p=>same({...fallback,...p.options},initial)))??preferred(presets);
}
export type LlamaDraft={options:Options;presetId:string};
type Props={model:LlamaModel;modelName:string;engine:Engine;run:Run|null;observedPort?:number;locked:boolean;controlIssue:string;previewIssue:string;libraryError:string;refreshModel:()=>Promise<void>;onLaunch:(payload:LaunchRequest)=>void;engineChoice:ReactNode;rememberedDraft?:LlamaDraft;onDraft:(draft:LlamaDraft)=>void;
  windows?:{workspace?:Workspace;reviewVersion:number;setup:(layers:WindowsOptions['gpu_layers'])=>ReactNode}};
function basicPresetIssue({alias,context,port}:WindowsOptions){
  if(!/^[\p{L}\p{N}_][\p{L}\p{N}_ .:/+\-]{0,127}$/u.test(alias))return 'Enter a served alias of 1–128 characters starting with a letter, number, or underscore.';
  if(!Number.isInteger(context)||Number(context)<1||Number(context)>2097152)return 'Context length must be a whole number from 1 to 2097152.';
  if(!Number.isInteger(port)||Number(port)<1024||Number(port)>65535)return 'Port must be a whole number from 1024 to 65535.';
  return '';
}
export default function Editor({model,modelName,engine,run,observedPort,locked,controlIssue,previewIssue,libraryError,refreshModel,onLaunch,engineChoice,rememberedDraft,onDraft,windows}:Props){
  const modeHelp=useId(),effortHelp=useId(),mtpHelp=useId();
  const [initialLaunch]=useState(()=>(run?.engine??'llama.cpp')==='llama.cpp'&&run?.configuration?.model_id===model.id?run.configuration:undefined);
  const [presets,setPresets]=useState<Preset[]>([]),[presetId,setPresetId]=useState(''),[options,setOptions]=useState<Options|null>(null),[problem,setProblem]=useState(''),[retry,setRetry]=useState(0),[saveAs,setSaveAs]=useState(false),[name,setName]=useState(''),[saveError,setSaveError]=useState(''),[saving,setSaving]=useState(false);
  const [initialDraft]=useState(()=>rememberedDraft);
  const [windowsDefaultPort]=useState(engine.default_port);
  const basic=!!windows||engine.basic, defaultPort=windows?windowsDefaultPort:engine.default_port;
  const fallback=useMemo(()=>defaults(model,basic,defaultPort),[model.name,basic,defaultPort]);
  const same=windows?sameWindowsOptions:sameOptions;
  useEffect(()=>{const ctrl=new AbortController();setProblem('');api<{presets:Preset[]}>(presetPath(model.id),undefined,ctrl.signal).then(r=>{if(ctrl.signal.aborted)return;const p=initialLaunch?launchPreset(initialLaunch,fallback,r.presets,same):preferred(r.presets);setPresets(r.presets);setPresetId(initialDraft?.presetId??p?.id??'');setOptions(initialDraft?.options??{...fallback,...(initialLaunch?.options??p?.options)});}).catch(e=>{if(!ctrl.signal.aborted)setProblem(errorText(e));});return()=>ctrl.abort();},[model.id,retry,initialLaunch,initialDraft,fallback,same]);
  useEffect(()=>{if(options)onDraft({options,presetId});},[options,presetId,onDraft]);
  const base=presets.find(p=>p.id===presetId),dirty=!!options&&!!base&&!same({...fallback,...base.options},options);
  const configuration=run?.configuration;
  const unchanged=!!options&&run?.managed&&(run.engine??'llama.cpp')==='llama.cpp'&&run.state!=='failed'&&configuration?.model_id===model.id
    &&presetId===(launchPreset(configuration,fallback,presets,same)?.id??'')
    &&same(options,{...fallback,...configuration.options});
  const edit=(delta:Partial<Options>)=>setOptions(o=>o?{...o,...delta}:o);
  const issue=options?optionIssue(options,model,engine):'';
  const previewBlock=engine.basic?(libraryError?'Library status is stale. Refresh the model library.':
    !engine.available?'Check engine compatibility in Help → Setup to preview the command.':''):'';
  const block=libraryError?'Library status is stale. Refresh the model library.':!model.available?'This model file is unavailable. Use Recheck this file in the Model library.':!engine.available?engine.detail||engine.error||'llama-server is unavailable. Check the configured engine.':issue||runtimeIssue(run,options?.port??'','llama.cpp',observedPort);
  const projected=options&&windowsOptions(options);
  const presetIssue=projected&&(windows||previewIssue)?basicPresetIssue(projected):issue;
  const saveBlock=presetIssue||(!model.available?'This model file is unavailable.':!windows&&!previewIssue&&!engine.available?'llama-server is unavailable.':'');
  const engineKey=projected&&workspaceEngineKey(windows?.workspace,projected.gpu_layers), runKey=windowsRunKey(run);
  const windowsBlock=controlIssue||saveBlock||(libraryError?'Library status is stale. Refresh the model library.':'')||
    (run?.managed&&run.starter?'Stop the guided CPU starter before launching a workspace model.':'')||
    runtimeIssue(run,projected?.port??'','llama.cpp',observedPort,true)||(!engineKey?'Set up and verify the engine for this mode.':'');
  const previewInput=windows&&projected&&!windowsBlock?JSON.stringify(projected):'';
  const [review,setReview]=useState<{key:string;preview?:WindowsPreview;error?:string}|null>(null);
  const [previewRetry,setPreviewRetry]=useState(0);
  const reviewKey=previewInput?JSON.stringify([model.id,presetId,previewInput,engineKey,runKey,windows?.reviewVersion,previewRetry]):'';
  useEffect(()=>{
    setReview(null);
    if(!reviewKey)return;
    const controller=new AbortController(),{signal}=controller;
    const timer=setTimeout(()=>{void previewWindows(model.id,JSON.parse(previewInput),signal).then(preview=>{
      if(!signal.aborted)setReview({key:reviewKey,preview});
    }).catch(e=>{if(!signal.aborted)setReview({key:reviewKey,error:errorText(e)});});},180);
    return()=>{clearTimeout(timer);controller.abort();};
  },[model.id,previewInput,reviewKey]);
  const shown=reviewKey&&review?.key===reviewKey?review:null;
  const mtpSupport=model.mtp==='present'&&engine.mtp;
  const effort=model.reasoning_effort;
  const levels=engine.reasoning_effort?effort?.levels??[]:[];
  const savedEffort=options?.reasoning_effort;
  function closeSaveAs(){if(!saving){setSaveAs(false);setSaveError('');}}
  async function savePreset(copy:boolean){
    const label=name.trim();
    if(!options||saving||locked||saveBlock||(copy?!label:!dirty||!base))return;
    setSaving(true);setSaveError('');
    try{
      const {alias,context,port}=options;
      const payload=windows?windowsOptions(options):previewIssue?{alias,context,port,gpu_layers:'0'}:options;
      const {preset:saved}=await api<{preset:Preset}>(presetPath(model.id,copy?undefined:base?.id),copy?{name:label,options:payload}:{options:payload});
      const {presets:items}=await api<{presets:Preset[]}>(presetPath(model.id));
      const p=items.find(v=>v.id===saved.id&&v.name===(copy?label:base?.name)
        &&(windows||previewIssue?same({...fallback,...v.options},{...fallback,...payload}):sameOptions(v.options,options)));
      if(!p||(!copy&&p.id!==base?.id))throw new Error('Could not verify the saved preset.');
      setPresets(items);setPresetId(p.id);setSaveAs(false);
      if(previewIssue)setOptions(current=>current===options?{...fallback,...p.options}:current);
    }catch(e){setSaveError(errorText(e));}finally{setSaving(false);}
  }
  const contextField=options&&<label className="field">Context length<div className="unit-input"><input aria-label="Context length" type="number" min="1" step="1" value={options.context} readOnly={!!windows&&locked} onChange={e=>edit({context:e.target.value===''?'':Number(e.target.value)})}/><span>tokens</span></div></label>;
  return <><div className="editor-scroll"><div className="selection"><div className="selection-mark"><Layers3/></div><div className="selection-info"><span className="kicker">Selected model</span><h3>{modelName}</h3><p className="selection-meta"><span><CircuitBoard/>{model.architecture||'Unknown architecture'}</span><span><FileBox/>{gib(model.size_bytes)}</span></p></div><code className="model-path" title={model.path}>{model.path}</code></div>
    {!model.available&&model.error&&<Alert>{model.error} Use <strong>Recheck this file</strong> in the Model library.</Alert>}
    {problem&&<><Alert>{problem}</Alert><button onClick={()=>setRetry(v=>v+1)}>Retry presets</button></>}{!options&&!problem&&<p className="muted">Loading presets…</p>}{options&&
    <div className="form-group"><div className="group-heading"><h3>{previewIssue?'Preset':'Launch preset'}</h3>{dirty&&<span className="modified">Modified</span>}</div>
      <div className="preset-row">
        <label className="preset-select"><SquareStack/><select aria-label="Saved preset" value={presetId} disabled={locked||saving} onChange={e=>{const p=presets.find(v=>v.id===e.target.value);setPresetId(p?.id??'');setOptions({...fallback,...p?.options});setSaveError('');}}>{!presetId&&<option value="">Unsaved configuration</option>}{presets.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        <div className="preset-actions">
          <button className="preset-save" title={base?`Save changes to ${base.name}`:'Select a saved preset to overwrite'} onClick={()=>void savePreset(false)} disabled={!dirty||!!saveBlock||locked||saving}><Save/> Save</button>
          <button className="preset-save" title="Save current options as a new preset" onClick={()=>{setName('');setSaveError('');setSaveAs(true);}} disabled={locked||saving}>Save As</button>
        </div>
      </div>
      {!saveAs&&saveError&&<Alert>{saveError}</Alert>}
    </div>}
    {!previewIssue&&engineChoice}
    {options&&(windows||previewIssue?<><div className="form-group common"><div className="group-heading"><h3>Preset settings</h3></div><div className="field-grid three">
      <label className="field">Served alias<input type="text" value={options.alias} readOnly={!!windows&&locked} onChange={e=>edit({alias:e.target.value})}/></label>
      {contextField}
      <label className="field">Port<input type="number" min="1024" max="65535" step="1" value={options.port} readOnly={!!windows&&locked} onChange={e=>edit({port:e.target.value===''?'':Number(e.target.value)})}/></label>
      {windows&&<label className="field">GPU Layers<select value={projected?.gpu_layers} disabled={locked} onChange={e=>edit({gpu_layers:e.target.value})}><option value="0">0 (CPU)</option><option value="all">all (Vulkan)</option></select></label>}
    </div>{presetIssue&&<p className="field-help">{presetIssue}</p>}</div>
    {windows&&projected&&windows.setup(projected.gpu_layers)}
    {shown?.preview?<ExactArguments args={shown.preview}/>:shown?.error?<div className="form-group"><Alert>{shown.error}</Alert><button disabled={locked} onClick={()=>setPreviewRetry(v=>v+1)}>Review arguments again</button></div>:reviewKey&&<p className="field-help">Reviewing launch arguments…</p>}</>:<>
    <div className="form-group common"><div className="group-heading"><h3>Common overrides</h3></div><div className="field-grid common-fields">
      {contextField}
      <label className="field">Thinking mode<select aria-describedby={modeHelp} value={options.reasoning??''} onChange={e=>{const reasoning=(e.target.value||null) as Options['reasoning'];edit(reasoning==='off'?{reasoning,reasoning_effort:undefined}:{reasoning});}}>{engine.basic&&<option value="">Engine default</option>}<option value="auto">Auto · follow template</option><option value="on">On · enable thinking</option><option value="off">Off · disable thinking</option></select></label>
      <label className="field">Default reasoning effort<select aria-describedby={effortHelp} value={savedEffort??''} disabled={options.reasoning==='off'||(!levels.length&&!savedEffort)} onChange={e=>edit({reasoning_effort:e.target.value||undefined})}><option value="">Model default{effort?` (${effort.default})`:''}</option>{savedEffort&&!levels.includes(savedEffort)&&<option value={savedEffort}>Unavailable: {savedEffort}</option>}{levels.map(level=><option key={level} value={level}>{level==='xhigh'?'XHigh':titleCase(level)}</option>)}</select></label>
      <div className="mtp-field">
        <label className="field">MTP<span className="mtp-switch"><input className="switch" type="checkbox" role="switch" aria-describedby={mtpHelp} checked={options.mtp} disabled={!mtpSupport&&!options.mtp} onChange={e=>edit({mtp:e.target.checked})}/></span></label>
        <p id={mtpHelp} className="field-help">{model.mtp==='absent'?'No MTP tensors in this file.':model.mtp==='unknown'?'File capability is unverified.':!engine.mtp?'Engine support is unconfirmed.':'MTP support detected.'}</p>
      </div>
    </div><p id={modeHelp} className="field-help">{engine.basic?'Engine default leaves the setting unchanged. ':''}Auto follows the chat template; On and Off set the server’s default thinking mode.</p>
    <p id={effortHelp} className="field-help">{options.reasoning==='off'?'Enable thinking (Auto or On) to set an effort.':!engine.reasoning_effort?'This llama.cpp build does not support setting a default effort.':!levels.length?'No explicit effort levels detected in this model’s chat template.':'Used when a client omits effort. Hermes or Codex can override it per request if configured to send an effort.'}</p></div>
    <AdvancedSettings options={options} model={model} edit={edit} issue={issue} previewBlock={previewBlock} locked={locked} refresh={refreshModel} basic={!!engine.basic}/></>)}
    </div>{previewIssue?<div className="launch-bar"><p className="block-reason"><Unplug aria-hidden="true"/>{previewIssue}</p></div>:windows?<LaunchBar preserveFocus run={run} port={options?.port??''} block={windowsBlock} disabled={locked||!shown?.preview} unchanged={!!unchanged} onLaunch={()=>{
      if(projected&&shown?.preview&&engineKey)onLaunch({engine:'llama.cpp',model_id:model.id,name:modelName,options:projected,preset_id:presetId||null,windowsReview:{preview:shown.preview,engineKey,runKey}});
    }}/>:<LaunchBar run={run} port={options?.port??''} block={controlIssue||block} disabled={!options||locked} unchanged={!!unchanged} onLaunch={()=>options&&onLaunch({engine:'llama.cpp',model_id:model.id,name:modelName,options:{...options},preset_id:presetId||null})}/>}
    {saveAs&&<Modal title="Save a new preset" overline="Launch configuration" onClose={closeSaveAs}><form className="dialog-body" onSubmit={e=>{e.preventDefault();void savePreset(true);}}><p>Save these options for <strong>{model.name}</strong>. The selected preset stays unchanged.</p><label className="field">Preset name<input autoFocus required maxLength={80} value={name} onChange={e=>setName(e.target.value)}/></label>{(saveError||saveBlock)&&<Alert>{saveError||saveBlock}</Alert>}<div className="dialog-actions"><button type="button" disabled={saving} onClick={closeSaveAs}>Cancel</button><button className="preset-save" disabled={saving||!name.trim()||!!saveBlock}><Save/> Save as new preset</button></div></form></Modal>}</>;
}
export function NoModel({loaded,openLibrary,strata,canScan}:{loaded:boolean;openLibrary?:()=>void;strata?:boolean;canScan:boolean}){
  return <><p>{canScan?'Add a local GGUF or scan the library to configure a launch.':'Add a local GGUF to the model library to configure a launch.'}</p>{loaded&&openLibrary&&<><p>{strata?'Save a profile in Strata, then refresh the model library.':'Refresh the model library to discover an installed Maya model.'}</p><button className="open-library" onClick={openLibrary}>Open model library</button></>}</>;
}
