import {useEffect,useId,useState,type ReactNode} from 'react';
import {Layers3,Save,SquareStack} from 'lucide-react';
import {api,errorText,presetPath,type Engine,type Run,type StrataModel,type StrataOptions,type StrataOverrides,type StrataPreset,type StrataPreview} from './api';
import {Alert,Modal} from './components';
import ExactCommand,{ExactArguments} from './ExactCommand';
import LaunchBar from './LaunchBar';
import {previewStrata,runtimeIssue,windowsRunKey,type LaunchRequest} from './launch';

const defaultPort=8080;
const kvChoices=['fp16','int8','q4_0','k8v4'] as const;
const draftingChoices=['off','auto','dflash2','mtp'] as const;
const numbers={
  context:{label:'Context length',unit:'tokens',min:1},
  parallel:{label:'Parallel slots',min:1},
  port:{label:'Port',min:1,max:65535},
  vram_reserve_mib:{label:'VRAM reserve',unit:'MiB',min:0},
  conversation_cache_mib:{label:'Conversation cache',unit:'MiB',min:0},
};
type NumberKey=keyof typeof numbers;
const numberKeys=Object.keys(numbers) as NumberKey[];
type Draft=Partial<Record<NumberKey,string>>&{kv?:StrataOverrides['kv']|'';drafting?:StrataOverrides['drafting']|''};
export type StrataDraft={fields:Draft;presetId:string};
function draftOf(options:StrataOverrides|undefined):Draft{
  if(!options)return {};
  const draft:Draft={kv:options.kv,drafting:options.drafting};
  for(const key of numberKeys){if(options[key]!=null)draft[key]=String(options[key]);}
  return draft;
}
function validate(draft:Draft):{overrides:StrataOverrides;issue:string}{
  const overrides:StrataOverrides={};
  for(const key of numberKeys){
    const raw=draft[key];
    if(!raw)continue;
    const {label,min,max}: {label:string;min:number;max?:number}=numbers[key];
    const value=Number(raw);
    if(!/^\d+$/.test(raw)||!Number.isSafeInteger(value)||value<min||(max!==undefined&&value>max)){
      return {overrides,issue:`${label} must be a whole number ${max!==undefined?`from ${min} to ${max}`:min===1?'greater than zero':'of zero or more'}, or blank.`};
    }
    overrides[key]=value;
  }
  if(draft.kv)overrides.kv=draft.kv;
  if(draft.drafting)overrides.drafting=draft.drafting;
  return {overrides,issue:''};
}

type Result={model:StrataModel;request:string;version?:number}&({preview:StrataPreview;error?:never}|{error:string;preview?:never});
// The serialized request is stable for equivalent edits; a library refresh invalidates it immediately.
function useStrataPreview(model:StrataModel,request:string,version:number|undefined,delay=0){
  const [result,setResult]=useState<Result|null>(null);
  useEffect(()=>{
    if(!request)return;
    const ctrl=new AbortController();
    const timer=setTimeout(()=>{
      previewStrata(model.id,JSON.parse(request) as StrataOptions,ctrl.signal,version!==undefined).then(preview=>{
        if(!ctrl.signal.aborted)setResult({model,request,version,preview});
      }).catch(e=>{if(!ctrl.signal.aborted)setResult({model,request,version,error:errorText(e)});});
    },delay);
    return()=>{clearTimeout(timer);ctrl.abort();};
  },[model,request,delay,version]);
  return request&&result?.model===model&&result.request===request&&result.version===version?result:null;
}

function sameOverrides(a:StrataOverrides,b:StrataOverrides){
  return numberKeys.every(key=>a[key]===b[key])&&a.kv===b.kv&&a.drafting===b.drafting;
}

type Props={windowsReviewVersion?:number;model:StrataModel;modelName:string;engine?:Engine;libraryError:string;run:Run|null;observedPort?:number;locked:boolean;controlIssue:string;onLaunch:(target:LaunchRequest)=>void;rememberedDraft?:StrataDraft;onDraft:(draft:StrataDraft)=>void;engineChoice:ReactNode};
export default function StrataEditor({windowsReviewVersion,model,modelName,engine,libraryError,run,observedPort,locked,controlIssue,onLaunch,rememberedDraft,onDraft,engineChoice}:Props){
  const helpId=useId();
  const [draft,setDraft]=useState<StrataDraft>(()=>{
    const initial=run?.managed&&run.engine==='strata'&&run.configuration?.model_id===model.id?run.configuration:undefined;
    return rememberedDraft??{fields:draftOf(initial?.options as StrataOptions|undefined),presetId:initial?.preset_id??''};
  });
  const [presets,setPresets]=useState<StrataPreset[]|null>(null),[presetError,setPresetError]=useState(''),[retry,setRetry]=useState(0);
  const [saveAs,setSaveAs]=useState(false),[name,setName]=useState(''),[saveError,setSaveError]=useState(''),[saving,setSaving]=useState(false);
  useEffect(()=>{
    const ctrl=new AbortController();
    api<{presets:StrataPreset[]}>(presetPath(model.id),undefined,ctrl.signal).then(({presets})=>{
      if(ctrl.signal.aborted)return;
      setPresets(presets);
    }).catch(e=>{if(!ctrl.signal.aborted)setPresetError(errorText(e));});
    return()=>ctrl.abort();
  },[model.id,retry]);
  const issue=libraryError?'Library status is stale. Refresh the model library.'
    :!model.available||!model.revision?model.error||'This Strata profile is unavailable. Check it in Strata and refresh the library.'
    :!engine?.available?engine?.error||engine?.detail||'Strata is unavailable. Check the Strata installation and refresh the library.':'';
  const {overrides,issue:validation}=validate(draft.fields);
  const revision=!issue?model.revision:null;
  const options=revision&&!validation?{revision,...overrides}:null;
  const base=presets?.find(p=>p.id===draft.presetId);
  const presetId=base?.id??'';
  const dirty=!!validation||!sameOverrides(overrides,base?.options??{});
  const hasOverrides=Object.keys(overrides).length>0;
  const native=useStrataPreview(model,revision?JSON.stringify({revision}):'',windowsReviewVersion);
  const edited=useStrataPreview(model,options&&hasOverrides?JSON.stringify(options):'',windowsReviewVersion,200);
  const current=options?(hasOverrides?edited:native):null;
  const preview=current?.preview;
  const settings=native?.preview?.settings;
  const previewIssue=issue||validation||current?.error;
  const block=controlIssue||(preview?runtimeIssue(run,preview.port,'strata',observedPort,windowsReviewVersion!==undefined):'');
  const configuration=run?.configuration;
  const unchanged=!!run?.managed&&run.engine==='strata'&&run.state!=='failed'&&configuration?.model_id===model.id&&configuration.options.revision===revision
    &&run.port===preview?.port&&presetId===(configuration.preset_id??'')&&sameOverrides(overrides,configuration.options as StrataOverrides);
  const disableFields=locked||saving||!!issue||!presets;
  const saveBlocked=disableFields||!preview;
  function updateDraft(next:StrataDraft){setDraft(next);onDraft(next);}
  function edit(delta:Draft){updateDraft({presetId,fields:{...draft.fields,...delta}});}
  function selectPreset(id:string){
    const preset=presets?.find(p=>p.id===id);
    updateDraft({presetId:preset?.id??'',fields:draftOf(preset?.options)});setSaveError('');
  }
  function closeSaveAs(){if(!saving){setSaveAs(false);setSaveError('');}}
  async function savePreset(copy:boolean){
    const label=name.trim();
    if(saveBlocked||!options||(copy?!label:!dirty||!base))return;
    setSaving(true);setSaveError('');
    try{
      const {preset:saved}=await api<{preset:StrataPreset}>(presetPath(model.id,copy?undefined:base?.id),copy?{name:label,options}:{options});
      const {presets:items}=await api<{presets:StrataPreset[]}>(presetPath(model.id));
      const p=items.find(v=>v.id===saved.id&&v.name===(copy?label:base?.name)
        &&Object.keys(v.options).length===Object.keys(overrides).length&&sameOverrides(v.options,overrides));
      if(!p||(!copy&&p.id!==base?.id))throw new Error('Could not verify the saved preset.');
      setPresets(items);
      if(copy)updateDraft({...draft,presetId:p.id});
      setSaveAs(false);
    }catch(e){setSaveError(errorText(e));}finally{setSaving(false);}
  }
  const nativeLabel=(value:string|null|undefined)=>`Native · ${value??(native||issue?'not reported':'loading…')}`;
  function numberField(key:NumberKey,baseline:number|null|undefined){
    const {label,unit}: {label:string;unit?:string}=numbers[key];
    return <label className="field"><span>{label}{unit&&<small className="field-help"> ({unit})</small>}</span><input aria-describedby={helpId} inputMode="numeric" value={draft.fields[key]??''} disabled={disableFields} placeholder={baseline?.toLocaleString(undefined,{useGrouping:key!=='port'})??(native||issue?'Not reported':'Loading…')} onChange={e=>edit({[key]:e.target.value})}/></label>;
  }
  return <>
    <div className="editor-scroll">
      <div className="selection"><div className="selection-mark"><Layers3/></div><div className="selection-info"><span className="kicker">Selected model</span><h3>{modelName}</h3></div></div>
      <div className="form-group">
        <div className="group-heading"><h3>Launch preset</h3>{presets&&dirty&&<span className="modified">Modified</span>}</div>
        {presetError?<><Alert>{presetError}</Alert><button onClick={()=>{setPresetError('');setRetry(v=>v+1);}}>Retry presets</button></>:!presets?<p className="muted">Loading presets…</p>:<>
          <div className="preset-row">
            <label className="preset-select"><SquareStack/><select aria-label="Saved preset" value={presetId} disabled={locked||saving} onChange={e=>selectPreset(e.target.value)}><option value="">Native profile</option>{presets.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
            <div className="preset-actions">
              <button className="preset-save" title={base?`Save changes to ${base.name}`:'Select a saved preset to overwrite'} disabled={saveBlocked||!base||!dirty} onClick={()=>void savePreset(false)}><Save/> Save</button>
              <button className="preset-save" disabled={saveBlocked} onClick={()=>{setName('');setSaveError('');setSaveAs(true);}}>Save As</button>
            </div>
          </div>
          {dirty&&<button disabled={locked||saving} onClick={()=>selectPreset(presetId)}>Reset changes</button>}
          {!saveAs&&saveError&&<Alert>{saveError}</Alert>}
        </>}
      </div>
      {engineChoice}
      <div className="form-group">
        <div className="group-heading"><h3>Launch overrides</h3></div>
        <p id={helpId} className="field-help">Leave blank to inherit the native profile, or select Native. A blank port uses the shared default of 8080.</p>
        <div className="field-grid">
          {numberField('context',settings?.context)}
          <label className="field">KV cache<select aria-describedby={helpId} value={draft.fields.kv??''} disabled={disableFields} onChange={e=>edit({kv:e.target.value as Draft['kv']})}><option value="">{nativeLabel(settings?.kv)}</option>{kvChoices.map(kv=><option key={kv}>{kv}</option>)}</select></label>
          {numberField('parallel',settings?.parallel)}
          <label className="field">Drafting<select aria-describedby={helpId} value={draft.fields.drafting??''} disabled={disableFields} onChange={e=>edit({drafting:e.target.value as Draft['drafting']})}><option value="">{nativeLabel(settings?.drafting)}</option>{draftingChoices.map(mode=><option key={mode}>{mode}</option>)}</select></label>
          {numberField('vram_reserve_mib',settings?.vram_reserve_mib)}
          {numberField('conversation_cache_mib',settings?.conversation_cache_mib)}
          {numberField('port',defaultPort)}
        </div>
        {preview&&<dl className="engine-settings">
          <div><dt>Served model</dt><dd>{preview.model_name}</dd></div>
          <div><dt>API endpoint</dt><dd>{`http://127.0.0.1:${preview.port}/v1`}</dd></div>
        </dl>}
      </div>
      {windowsReviewVersion===undefined?<ExactCommand command={preview?.command??''} issue={previewIssue}/>:
        preview?.command_format==='argv'?<ExactArguments args={preview}/>:previewIssue?<Alert>{previewIssue}</Alert>:<p>Validating launch arguments…</p>}
    </div>
    <LaunchBar run={run} port={preview?.port??''} block={block} disabled={disableFields||!preview} unchanged={unchanged} onLaunch={()=>{
      if(!preview||!options)return;
      const target={engine:'strata' as const,model_id:model.id,name:model.name,options,preset_id:presetId||null};
      if(preview.command_format==='argv')onLaunch({...target,preview,windowsReview:{preview,presetName:base?.name,engineKey:options.revision,runKey:windowsRunKey(run)}});
      else if(windowsReviewVersion===undefined)onLaunch({...target,preview});
    }}/>
    {saveAs&&<Modal title="Save a new preset" overline="Launch configuration" onClose={closeSaveAs}><form className="dialog-body" onSubmit={e=>{e.preventDefault();void savePreset(true);}}><p>Save these overrides for <strong>{model.name}</strong>. The native profile stays unchanged.</p><label className="field">Preset name<input autoFocus required maxLength={80} value={name} onChange={e=>setName(e.target.value)}/></label>{(saveError||previewIssue)&&<Alert>{saveError||previewIssue}</Alert>}<div className="dialog-actions"><button type="button" disabled={saving} onClick={closeSaveAs}>Cancel</button><button className="preset-save" disabled={saveBlocked||!name.trim()}><Save/> Save as new preset</button></div></form></Modal>}
  </>;
}
