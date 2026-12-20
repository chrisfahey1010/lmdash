import {useEffect,useId,useMemo,useState,type ReactNode} from 'react';
import {CircuitBoard,FileBox,Layers3,Save,SquareStack,Unplug} from 'lucide-react';
import {api,placement,defaults,errorText,gib,preferred,presetPath,sameOptions,type Engine,type LaunchConfiguration,type LlamaModel,type Options,type Preset,type Run,type WindowsPreview,type Workspace} from './api';
import {Alert,Modal,titleCase} from './components';
import AdvancedSettings,{optionIssue} from './AdvancedSettings';
import LaunchBar from './LaunchBar';
import DFlash from './DFlash';
import {ExactArguments} from './ExactCommand';
import {previewWindows,runtimeIssue,windowsRunKey,workspaceDevices,workspaceEngineKey,type LaunchRequest} from './launch';
function launchPreset(config:LaunchConfiguration, fallback:Options, presets:Preset[]){
  if(config.preset_id!==undefined)return presets.find(p=>p.id===config.preset_id);
  // Older runs have options but no preset ID. Match by values when possible.
  const initial={...fallback,...config.options};
  return preferred(presets.filter(p=>sameOptions({...fallback,...p.options},initial)))??preferred(presets);
}
export type LlamaDraft={options:Options;presetId:string;customInput?:string};
type Props={model:LlamaModel;modelName:string;engine:Engine;run:Run|null;observedPort?:number;locked:boolean;controlIssue:string;previewIssue:string;libraryError:string;refreshModel:()=>Promise<void>;onLaunch:(payload:LaunchRequest)=>void;engineChoice:ReactNode;rememberedDraft?:LlamaDraft;onDraft:(draft:LlamaDraft)=>void;
  findEngine?:()=>void;
  windows?:{workspace?:Workspace;reviewVersion:number;setup:(layers:Options['gpu_layers'],choice:string,setChoice:(id:string)=>void)=>ReactNode}};
function basicPresetIssue({alias,context,port}:Options){
  if(!/^[\p{L}\p{N}_][\p{L}\p{N}_ .:/+\-]{0,127}$/u.test(alias))return 'Enter a served alias of 1–128 characters starting with a letter, number, or underscore.';
  if(!Number.isInteger(context)||Number(context)<1||Number(context)>2097152)return 'Context length must be a whole number from 1 to 2097152.';
  if(!Number.isInteger(port)||Number(port)<1024||Number(port)>65535)return 'Port must be a whole number from 1024 to 65535.';
  return '';
}
export default function Editor({model,modelName,engine,run,observedPort,locked,controlIssue,previewIssue,libraryError,refreshModel,onLaunch,engineChoice,rememberedDraft,onDraft,findEngine,windows}:Props){
  const modeHelp=useId(),effortHelp=useId(),mtpHelp=useId(),suggestionHelp=useId();
  const [initialLaunch]=useState(()=>(run?.engine??'llama.cpp')==='llama.cpp'&&run?.configuration?.model_id===model.id?run.configuration:undefined);
  const [presets,setPresets]=useState<Preset[]>([]),[presetId,setPresetId]=useState(''),[options,setOptions]=useState<Options|null>(null),[problem,setProblem]=useState(''),[retry,setRetry]=useState(0),[saveAs,setSaveAs]=useState(false),[name,setName]=useState(''),[saveError,setSaveError]=useState(''),[saving,setSaving]=useState(false);
  const [initialDraft]=useState(()=>rememberedDraft);
  const [customInput,setCustomInput]=useState(initialDraft?.customInput);
  const [windowsDefaultPort]=useState(engine.default_port);
  const basic=!!windows||engine.basic, defaultPort=windows?windowsDefaultPort:engine.default_port;
  const fallback=useMemo(()=>defaults(model,basic,defaultPort),[model.name,basic,defaultPort]);
  const selectionKey=windows||previewIssue?`lmdash.windows-preset.${model.id}`:null;
  function selectPreset(id:string){
    setPresetId(id);
    if(selectionKey)try{localStorage.setItem(selectionKey,id);}catch{/* Storage may be disabled. */}
  }
  useEffect(()=>{
    const ctrl=new AbortController();setProblem('');
    api<{presets:Preset[]}>(presetPath(model.id),undefined,ctrl.signal).then(({presets:items})=>{
      if(ctrl.signal.aborted)return;
      let selected:string|null=null;
      if(selectionKey)try{selected=localStorage.getItem(selectionKey);}catch{/* Use the normal fallback. */}
      const remembered=items.find(p=>p.id===selected);
      const preset=remembered??(initialLaunch?launchPreset(initialLaunch,fallback,items):preferred(items));
      setPresets(items);setPresetId(initialDraft?.presetId??preset?.id??'');
      setOptions(initialDraft?.options??{...fallback,...(remembered?.options??initialLaunch?.options??preset?.options)});
    }).catch(e=>{if(!ctrl.signal.aborted)setProblem(errorText(e));});
    return()=>ctrl.abort();
  },[model.id,retry,initialLaunch,initialDraft,fallback,selectionKey]);
  useEffect(()=>{if(options)onDraft({options,presetId,customInput});},[options,presetId,customInput,onDraft]);
  const base=presets.find(p=>p.id===presetId),dirty=!!options&&!!base&&!sameOptions({...fallback,...base.options},options);
  const [choice,setChoice]=useState('');
  const gpu=windows?.workspace?.gpu;
  const useGpu=!!windows&&!!options&&placement(options.gpu_layers)!=='cpu';
  const pendingDevice=useGpu&&choice&&choice!==gpu?.selected?.id&&workspaceDevices(gpu).some(d=>d.id===choice);
  const configuration=run?.configuration;
  const unchanged=!!options&&run?.managed&&(run.engine??'llama.cpp')==='llama.cpp'&&run.state!=='failed'&&configuration?.model_id===model.id
    &&(!useGpu||run.device_key===gpu?.selected?.key)
    &&presetId===(launchPreset(configuration,fallback,presets)?.id??'')
    &&sameOptions(options,{...fallback,...configuration.options});
  const edit=(delta:Partial<Options>)=>setOptions(o=>o?{...o,...delta}:o);
  const custom=!!options&&placement(options.gpu_layers)==='custom';
  const selected=options&&placement(options.gpu_layers)==='cpu'?windows?.workspace?.cpu:windows?.workspace?.gpu;
  const features=selected?.state==='verified'?selected.features:undefined;
  const draftFeatures=windows?features:engine.available?engine:undefined;
  const effective=windows?{...engine,basic:true,webui:features?.webui,mtp:features?.mtp,reasoning_effort:features?.reasoning_effort,
    dflash:features?.dflash,dflash2:features?.dflash2,draft_sampling:features?.draft_sampling}:engine;
  const issue=options?optionIssue(options,model,effective):'';
  const previewBlock=engine.basic?(libraryError?'Library status is stale. Refresh the model library.':
    !engine.available?'Check engine compatibility in Help → Setup to preview the command.':''):'';
  const block=libraryError?'Library status is stale. Refresh the model library.':!model.available?'This model file is unavailable. Use Recheck this file in the Model library.':!engine.available?engine.detail||engine.error||'llama-server is unavailable. Check the configured engine.':issue||runtimeIssue(run,options?.port??'','llama.cpp',observedPort);
  // Saving checks the file and values, not installation or verification state.
  const maxLayers=model.block_count?model.block_count+1:undefined;
  const layerIssue=options&&custom&&(!/^[1-9]\d{0,3}$/.test(options.gpu_layers)||maxLayers&&Number(options.gpu_layers)>maxLayers)?
    `Enter a layer count from 1 to ${maxLayers??9999} without leading zeros.`:'';
  const presetIssue=options&&(windows||previewIssue)?basicPresetIssue(options)||layerIssue||
    optionIssue(options,model,{...effective,basic:true,webui:true,mtp:true,reasoning_effort:true}):issue;
  const saveBlock=presetIssue||(!model.available?'This model file is unavailable.':!windows&&!previewIssue&&!engine.available?'llama-server is unavailable.':'');
  const engineKey=options&&workspaceEngineKey(windows?.workspace,options.gpu_layers), runKey=windowsRunKey(run);
  const windowsBlock=controlIssue||saveBlock||(libraryError?'Library status is stale. Refresh the model library.':'')||
    (pendingDevice?'Use selected device before launching or reselect the verified device.':'')||
    (run?.managed&&run.starter?'Stop the guided CPU starter before launching a workspace model.':'')||
    runtimeIssue(run,options?.port??'','llama.cpp',observedPort,true)||(!engineKey?'Set up and verify the engine for this mode.':issue);
  const previewInput=windows&&options&&!windowsBlock?JSON.stringify(options):'';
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
  const mtpSupport=model.mtp==='present'&&effective.mtp&&options?.dflash===undefined;
  const suggestion=model.suggestion;
  const effort=model.reasoning_effort;
  const levels=effective.reasoning_effort?effort?.levels??[]:[];
  const savedEffort=options?.reasoning_effort;
  function closeSaveAs(){if(!saving){setSaveAs(false);setSaveError('');}}
  async function savePreset(copy:boolean){
    const label=name.trim();
    if(!options||saving||locked||saveBlock||(copy?!label:!dirty||!base))return;
    setSaving(true);setSaveError('');
    try{
      const {preset:saved}=await api<{preset:Preset}>(presetPath(model.id,copy?undefined:base?.id),copy?{name:label,options}:{options});
      const {presets:items}=await api<{presets:Preset[]}>(presetPath(model.id));
      const p=items.find(v=>v.id===saved.id&&v.name===(copy?label:base?.name)
        &&sameOptions(v.options,options)
        &&(!selectionKey||Object.keys(options).every(k=>options[k]===undefined||k in v.options)));
      if(!p||(!copy&&p.id!==base?.id))throw new Error('Could not verify the saved preset.');
      setPresets(items);selectPreset(p.id);setSaveAs(false);
    }catch(e){setSaveError(errorText(e));}finally{setSaving(false);}
  }
  const contextField=options&&<label className="field">Context length<div className="unit-input"><input aria-label="Context length" type="number" min="1" step="1" value={options.context} disabled={locked} onChange={e=>edit({context:e.target.value===''?'':Number(e.target.value)})}/><span>tokens</span></div></label>;
  return <><div className="editor-scroll"><div className="selection"><div className="selection-mark"><Layers3/></div><div className="selection-info"><span className="kicker">Selected model</span><h3>{modelName}</h3><p className="selection-meta"><span><CircuitBoard/>{model.architecture||'Unknown architecture'}</span><span><FileBox/>{gib(model.size_bytes)}</span></p></div><code className="model-path" title={model.path}>{model.path}</code></div>
    {!model.available&&model.error&&<Alert>{model.error} Use <strong>Recheck this file</strong> in the Model library.</Alert>}
    {problem&&<><Alert>{problem}</Alert><button onClick={()=>setRetry(v=>v+1)}>Retry presets</button></>}{!options&&!problem&&<p className="muted">Loading presets…</p>}{options&&
    <div className="form-group"><div className="group-heading"><h3>Launch preset</h3>{dirty&&<span className="modified">Modified</span>}</div>
      <div className="preset-row">
        <label className="preset-select"><SquareStack/><select aria-label="Saved preset" value={presetId} disabled={locked||saving} onChange={e=>{const p=presets.find(v=>v.id===e.target.value);selectPreset(p?.id??'');setCustomInput(undefined);setOptions({...fallback,...p?.options});setSaveError('');}}>{!presetId&&<option value="">Unsaved configuration</option>}{presets.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        <div className="preset-actions">
          <button className="preset-save" title={base?`Save changes to ${base.name}`:'Select a saved preset to overwrite'} onClick={()=>void savePreset(false)} disabled={!dirty||!!saveBlock||locked||saving}><Save/> Save</button>
          <button className="preset-save" title="Save current options as a new preset" onClick={()=>{setName('');setSaveError('');setSaveAs(true);}} disabled={locked||saving}>Save As</button>
        </div>
      </div>
      {!saveAs&&saveError&&<Alert>{saveError}</Alert>}
    </div>}
    {engineChoice}
    {options&&<>
    <div className="form-group common"><div className="group-heading"><h3>Common overrides</h3></div><div className="field-grid common-fields">
      {contextField}
      <label className="field">Thinking mode<select aria-label="Thinking mode" disabled={locked} aria-describedby={modeHelp} value={options.reasoning??''} onChange={e=>{const reasoning=(e.target.value||null) as Options['reasoning'];edit(reasoning==='off'?{reasoning,reasoning_effort:undefined}:{reasoning});}}>{basic&&<option value="">Engine default</option>}<option value="auto">Auto · follow template</option><option value="on">On · enable thinking</option><option value="off">Off · disable thinking</option></select></label>
      <label className="field">Default reasoning effort<select aria-label="Default reasoning effort" aria-describedby={effortHelp} value={savedEffort??''} disabled={locked||options.reasoning==='off'||(!levels.length&&!savedEffort)} onChange={e=>edit({reasoning_effort:e.target.value||undefined})}><option value="">Model default{effort?` (${effort.default})`:''}</option>{savedEffort&&!levels.includes(savedEffort)&&<option value={savedEffort}>Unavailable: {savedEffort}</option>}{levels.map(level=><option key={level} value={level}>{level==='xhigh'?'XHigh':titleCase(level)}</option>)}</select></label>
      <div className="mtp-field">
        <label className="field">MTP<span className="mtp-switch"><input className="switch" type="checkbox" role="switch" aria-describedby={mtpHelp} checked={options.mtp} disabled={locked||!mtpSupport&&!options.mtp} onChange={e=>{
          const max=options.draft_max;
          edit({mtp:e.target.checked,draft_max:typeof max==='number'&&Number.isInteger(max)&&max>=1&&max<=64?max:2});
        }}/></span></label>
        <p id={mtpHelp} className="field-help">{options.dflash!==undefined&&model.mtp==='present'?'Turn DFlash off to use MTP.':model.mtp==='absent'?'No MTP tensors in this file.':model.mtp==='unknown'?'File capability is unverified.':windows&&!features?'Verify the chosen engine to check MTP.':!effective.mtp?'This build lacks MTP support.':'MTP support detected.'}</p>
      </div>
    </div><p id={modeHelp} className="field-help">{engine.basic?'Engine default leaves the setting unchanged. ':''}Auto follows the chat template; On and Off set the server’s default thinking mode.</p>
    <p id={effortHelp} className="field-help">{options.reasoning==='off'?'Enable thinking (Auto or On) to set an effort.':windows&&!features?'Verify the chosen engine to check effort support.':!effective.reasoning_effort?'This llama.cpp build does not support setting a default effort.':!levels.length?'No explicit effort levels detected in this model’s chat template.':'Used when a client omits effort. Hermes or Codex can override it per request if configured to send an effort.'}</p>
    <DFlash value={options} refresh={refreshModel} drafters={model.drafters} features={draftFeatures}
      edit={edit} locked={locked} offMax={base?.options.draft_max||fallback.draft_max}/>
    {suggestion&&<div className="draft-row suggestion">
      <button type="button" disabled={locked||!!libraryError} aria-describedby={suggestionHelp} onClick={()=>{
        setCustomInput(undefined);
        edit({...suggestion.options,mtp:false,reasoning_budget:undefined,port:options.port});
      }}>Apply {suggestion.label}</button>
      <p id={suggestionHelp} className="field-help">Full GPU offload (24 GB class) with DFlash and vision. Edits this draft only. Check the preview before launching.</p>
    </div>}
    </div>
    {previewIssue&&presetIssue&&<p className="field-help">{presetIssue}</p>}
    <AdvancedSettings options={options} webui={effective.webui}
      placement={windows||previewIssue?<>
        <label className="field">GPU layers<select aria-label="GPU layers" value={custom?'custom':options.gpu_layers} disabled={locked} onChange={e=>{
          setCustomInput(undefined);edit({gpu_layers:e.target.value==='custom'?'':e.target.value});
        }}><option value="0">0 (CPU)</option><option value="all">all (Vulkan)</option><option value="custom">Custom</option></select></label>
        {custom&&<label className="field">Layer count<input inputMode="numeric" disabled={locked} value={customInput??options.gpu_layers} placeholder={`1–${maxLayers??9999}`} onChange={e=>{
          const value=e.target.value;setCustomInput(value);edit({gpu_layers:/^[1-9]\d{0,3}$/.test(value)?value:''});
        }}/></label>}
      </>:undefined}
      setup={windows?.setup(options.gpu_layers,choice,setChoice)}
      preview={previewIssue?null:windows?(shown?.preview?<ExactArguments args={shown.preview}/>:shown?.error?<div className="form-group"><Alert>{shown.error}</Alert><button disabled={locked} onClick={()=>setPreviewRetry(v=>v+1)}>Review arguments again</button></div>:reviewKey&&<p className="field-help">Reviewing launch arguments…</p>):undefined}
       model={model} edit={edit} issue={issue} previewBlock={previewBlock} locked={locked} refresh={refreshModel} basic={!!basic}/></>}
    </div>{previewIssue?<div className="launch-bar"><p className="block-reason"><Unplug aria-hidden="true"/>{previewIssue}</p></div>:windows?<LaunchBar preserveFocus run={run} port={options?.port??''} block={windowsBlock} setupLink={!engineKey&&!!selected} disabled={locked||saving||!shown?.preview} unchanged={!!unchanged} onLaunch={()=>{
      if(options&&shown?.preview&&engineKey)onLaunch({engine:'llama.cpp',model_id:model.id,name:modelName,options,preset_id:presetId||null,windowsReview:{presetName:base?.name,preview:shown.preview,engineKey,runKey}});
    }}/>:<LaunchBar findEngine={!engine.available?findEngine:undefined} run={run} port={options?.port??''} block={controlIssue||block} disabled={!options||locked} unchanged={!!unchanged} onLaunch={()=>options&&onLaunch({engine:'llama.cpp',model_id:model.id,name:modelName,options:{...options},preset_id:presetId||null})}/>}
    {saveAs&&<Modal title="Save a new preset" overline="Launch configuration" onClose={closeSaveAs}><form className="dialog-body" onSubmit={e=>{e.preventDefault();void savePreset(true);}}><p>Save these options for <strong>{model.name}</strong>. The selected preset stays unchanged.</p><label className="field">Preset name<input autoFocus required maxLength={80} value={name} onChange={e=>setName(e.target.value)}/></label>{(saveError||saveBlock)&&<Alert>{saveError||saveBlock}</Alert>}<div className="dialog-actions"><button type="button" disabled={saving} onClick={closeSaveAs}>Cancel</button><button className="preset-save" disabled={saving||!name.trim()||!!saveBlock}><Save/> Save as new preset</button></div></form></Modal>}</>;
}
export function NoModel({loaded,openLibrary,strata,canScan}:{loaded:boolean;openLibrary?:()=>void;strata?:boolean;canScan:boolean}){
  return <><p>{canScan?'Add a local GGUF or scan the library to configure a launch.':'Add a local GGUF to the model library to configure a launch.'}</p>{loaded&&openLibrary&&<><p>{strata?'Save a profile in Strata, then refresh the model library.':'Refresh the model library to discover an installed Maya model.'}</p><button className="open-library" onClick={openLibrary}>Open model library</button></>}</>;
}
