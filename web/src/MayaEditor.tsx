import {useEffect,useId,useState,type ReactNode} from 'react';
import {Layers3,Save,SquareStack} from 'lucide-react';
import {api,errorText,presetPath,sameMayaOverrides,type Engine,type MayaModel,type MayaOptions,type MayaOverrides,type MayaPreset,type MayaPreview,type MayaSettings,type Run} from './api';
import {Alert,Modal} from './components';
import ExactCommand,{ExactArguments} from './ExactCommand';
import LaunchBar from './LaunchBar';
import {previewMaya,runtimeIssue,windowsRunKey,type LaunchRequest} from './launch';

const profiles={plain:'Plain',dspark:'DSpark'} as const;
const choices={kv:['fp8','fp8-global','f16'],reasoning_effort:['none','minimal','low','medium','high','xhigh','max']} as const;
const numbers={
  context:{label:'Context length',min:1024,max:131072},
  max_output_tokens:{label:'Maximum output tokens',min:1,max:131072},
  idle_unload_s:{label:'Idle unload',min:0,max:86400},
  port:{label:'Port',min:1024,max:65535},
};
type NumberKey=keyof typeof numbers;
const numberKeys=Object.keys(numbers) as NumberKey[];

type Fields=Partial<Record<NumberKey,string>>&Pick<MayaOverrides,'profile'|'kv'|'reasoning_effort'|'vision'>;
export type MayaDraft={fields:Fields;presetId:string};
function fieldsOf(options:MayaOverrides|undefined):Fields{
  if(!options)return {};
  const {profile,kv,reasoning_effort,vision}=options;
  const fields:Fields={profile,kv,reasoning_effort,vision};
  for(const key of numberKeys)if(options[key]!==undefined)fields[key]=String(options[key]);
  return fields;
}
function validate(fields:Fields,settings:MayaSettings|undefined):{overrides:MayaOverrides;error?:string}{
  const overrides:MayaOverrides={};
  for(const key of numberKeys){
    const raw=fields[key];
    if(!raw)continue;
    const {label,min,max}=numbers[key],value=Number(raw);
    if(!/^\d+$/.test(raw)||!Number.isSafeInteger(value)||value<min||value>max)return {overrides,error:`${label} must be a whole number from ${min} to ${max}, or blank.`};
    overrides[key]=value;
  }
  if(fields.profile!==undefined)overrides.profile=fields.profile;
  if(fields.kv!==undefined)overrides.kv=fields.kv;
  if(fields.reasoning_effort!==undefined)overrides.reasoning_effort=fields.reasoning_effort;
  if(fields.vision!==undefined)overrides.vision=fields.vision;
  const context=overrides.context??settings?.context;
  if(overrides.max_output_tokens!==undefined&&context!==undefined&&overrides.max_output_tokens>context){
    return {overrides,error:'Maximum output tokens cannot exceed context length.'};
  }
  return {overrides};
}

function lastPreset(modelId:string){try{return localStorage.getItem(`lmdash.maya-preset:${modelId}`);}catch{return null;}}
function rememberPreset(modelId:string,id:string){try{localStorage.setItem(`lmdash.maya-preset:${modelId}`,id);}catch{/* storage can be disabled */}}

type Result={model:MayaModel;request:string;version?:number}&({preview:MayaPreview;error?:never}|{error:string;preview?:never});
function useMayaPreview(model:MayaModel,request:string,version:number|undefined,delay:number){
  const [result,setResult]=useState<Result>();
  useEffect(()=>{
    if(!request)return;
    const ctrl=new AbortController();
    const timer=setTimeout(()=>{
      previewMaya(model.id,JSON.parse(request) as MayaOptions,ctrl.signal,version!==undefined).then(preview=>{
        if(!ctrl.signal.aborted)setResult({model,request,version,preview});
      }).catch(e=>{if(!ctrl.signal.aborted)setResult({model,request,version,error:errorText(e)});});
    },delay);
    return()=>{clearTimeout(timer);ctrl.abort();};
  },[model,request,delay,version]);
  return request&&result?.model===model&&result.request===request&&result.version===version?result:undefined;
}

type Props={windowsReviewVersion?:number;model:MayaModel;modelName:string;engine?:Engine;libraryError:string;run:Run|null;observedPort?:number;locked:boolean;controlIssue:string;onLaunch:(target:LaunchRequest)=>void;rememberedDraft?:MayaDraft;onDraft:(draft:MayaDraft)=>void;engineChoice:ReactNode};
export default function MayaEditor({windowsReviewVersion,model,modelName,engine,libraryError,run,observedPort,locked,controlIssue,onLaunch,rememberedDraft,onDraft,engineChoice}:Props){
  const helpId=useId();
  const [initialRun]=useState(()=>run?.managed&&run.engine==='maya'&&run.configuration?.model_id===model.id?run.configuration:undefined);
  const [draft,setDraft]=useState<MayaDraft|null>(rememberedDraft??null);
  const [presets,setPresets]=useState<MayaPreset[]|null>(null),[presetError,setPresetError]=useState(''),[retry,setRetry]=useState(0);
  const [saveAs,setSaveAs]=useState(false),[name,setName]=useState(''),[saveError,setSaveError]=useState(''),[saving,setSaving]=useState(false);
  useEffect(()=>{
    const ctrl=new AbortController();
    api<{presets:MayaPreset[]}>(presetPath(model.id),undefined,ctrl.signal).then(({presets})=>{
      if(ctrl.signal.aborted)return;
      const id=lastPreset(model.id)??initialRun?.preset_id??'';
      const saved=presets.find(p=>p.id===id);
      // Reload a saved selection from the catalog, not from the running process's snapshot.
      const snapshot=id===(initialRun?.preset_id??'')?(initialRun?.options as MayaOptions|undefined):undefined;
      setDraft(current=>current??{fields:fieldsOf(saved?.options??snapshot),presetId:saved?.id??''});
      setPresets(presets);
    }).catch(e=>{if(!ctrl.signal.aborted)setPresetError(errorText(e));});
    return()=>ctrl.abort();
  },[model.id,retry,initialRun]);

  const issue=libraryError?'Library status is stale. Refresh the model library.'
    :!model.available||!model.revision?model.error||'This Maya model is unavailable. Check the installation and refresh the library.'
    :!engine?.available?engine?.error||engine?.detail||'Maya is unavailable. Check the installation and refresh the library.':'';
  const fields=draft?.fields??{};
  const profile=fields.profile??'plain',settings=model.profiles[profile];
  const {overrides,error:validation}=validate(fields,settings);
  const localIssue=issue||(!settings?`The ${profiles[profile]} decode profile is unavailable. Choose another profile or refresh the library.`:validation);
  const options:MayaOptions|null=draft&&model.revision&&!localIssue?{revision:model.revision,...overrides}:null;
  const current=useMayaPreview(model,options?JSON.stringify(options):'',windowsReviewVersion,Object.keys(overrides).length?200:0);
  const preview=current?.preview;
  const previewIssue=localIssue||current?.error;
  const base=presets?.find(p=>p.id===draft?.presetId),presetId=base?.id??'';
  const dirty=!!validation||!sameMayaOverrides(overrides,base?.options??{});
  const block=controlIssue||(preview?runtimeIssue(run,preview.port,'maya',observedPort,windowsReviewVersion!==undefined):'');
  const configuration=run?.configuration;
  const unchanged=!!run?.managed&&run.engine==='maya'&&run.state!=='failed'&&configuration?.model_id===model.id&&!!options
    &&configuration.options.revision===options.revision&&run.port===preview?.port&&presetId===(configuration.preset_id??'')
    &&sameMayaOverrides(overrides,configuration.options as MayaOptions);
  const disableFields=locked||saving||!!issue||!presets;
  const saveBlocked=disableFields||!preview;

  function updateDraft(next:MayaDraft){setDraft(next);onDraft(next);}
  function edit(delta:Fields){updateDraft({presetId,fields:{...fields,...delta}});}
  function selectPreset(id:string){
    const preset=presets?.find(p=>p.id===id);
    const next={presetId:preset?.id??'',fields:fieldsOf(preset?.options)};
    updateDraft(next);rememberPreset(model.id,next.presetId);setSaveError('');
  }
  async function savePreset(copy:boolean){
    const label=name.trim();
    if(saveBlocked||!options||(copy?!label:!dirty||!base))return;
    setSaving(true);setSaveError('');
    try{
      const {preset:saved}=await api<{preset:MayaPreset}>(presetPath(model.id,copy?undefined:base?.id),copy?{name:label,options}:{options});
      const {presets:items}=await api<{presets:MayaPreset[]}>(presetPath(model.id));
      const p=items.find(v=>v.id===saved.id&&v.name===(copy?label:base?.name)
        &&Object.keys(v.options).length===Object.keys(overrides).length&&sameMayaOverrides(v.options,overrides));
      if(!p||(!copy&&p.id!==base?.id))throw new Error('Could not verify the saved preset.');
      setPresets(items);
      if(copy)updateDraft({fields,presetId:p.id});
      rememberPreset(model.id,p.id);
      setSaveAs(false);
    }catch(e){setSaveError(errorText(e));}finally{setSaving(false);}
  }

  const native=(value:string|undefined)=>`Native · ${value??'not reported'}`;
  const vision=fields.vision===undefined?'':fields.vision?'on':'off';
  const capReduced=!!(preview&&settings&&overrides.max_output_tokens===undefined&&preview.settings.max_output_tokens<settings.max_output_tokens);
  function numberField(key:NumberKey){
    return <label className="field">{numbers[key].label}<input aria-describedby={helpId} inputMode="numeric" value={fields[key]??''} disabled={disableFields} placeholder={settings?.[key].toLocaleString(undefined,{useGrouping:key!=='port'})??'Not reported'} onChange={e=>edit({[key]:e.target.value})}/></label>;
  }
  function choiceField<K extends keyof typeof choices>(key:K,label:string){
    return <label className="field">{label}<select aria-describedby={helpId} value={fields[key]??''} disabled={disableFields} onChange={e=>edit({[key]:e.target.value||undefined})}><option value="">{native(settings?.[key])}</option>{choices[key].map(value=><option key={value}>{value}</option>)}</select></label>;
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
        <p id={helpId} className="field-help">Leave blank or select Native to inherit. Plain is the default decode profile; the default port is 8080. Idle unload is in seconds (0 disables it).</p>
        <div className="field-grid">
          <label className="field">Decode profile<select aria-describedby={helpId} value={fields.profile??''} disabled={disableFields} onChange={e=>edit({profile:(e.target.value||undefined) as Fields['profile']})}><option value="">Native · Plain</option><option value="plain" disabled={!model.profiles.plain}>Plain</option><option value="dspark" disabled={!model.profiles.dspark}>DSpark{model.profiles.dspark?'':' (unavailable)'}</option></select></label>
          {numberField('context')}
          {choiceField('kv','KV cache')}
          {choiceField('reasoning_effort','Default reasoning effort')}
          {numberField('max_output_tokens')}
          <label className="field">Vision<select aria-describedby={helpId} value={vision} disabled={disableFields} onChange={e=>edit({vision:e.target.value?e.target.value==='on':undefined})}><option value="">{native(settings?settings.vision?'on':'off':undefined)}</option><option value="on">On</option><option value="off">Off</option></select></label>
          {numberField('idle_unload_s')}
          {numberField('port')}
        </div>
        {capReduced&&<p className="field-help">Inherited output cap reduced to {preview.settings.max_output_tokens.toLocaleString()} tokens to fit this context.</p>}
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
      const target={engine:'maya' as const,model_id:model.id,name:model.name,options,preset_id:presetId||null};
      if(preview.command_format==='argv')onLaunch({...target,preview,windowsReview:{preview,presetName:base?.name,engineKey:options.revision,runKey:windowsRunKey(run)}});
      else if(windowsReviewVersion===undefined)onLaunch({...target,preview});
    }}/>
    {saveAs&&<Modal title="Save a new preset" overline="Launch configuration" onClose={()=>{if(!saving){setSaveAs(false);setSaveError('');}}}><form className="dialog-body" onSubmit={e=>{e.preventDefault();void savePreset(true);}}><p>Save these overrides for <strong>{model.name}</strong>. The native configuration stays unchanged.</p><label className="field">Preset name<input autoFocus required maxLength={80} value={name} onChange={e=>setName(e.target.value)}/></label>{(saveError||previewIssue)&&<Alert>{saveError||previewIssue}</Alert>}<div className="dialog-actions"><button type="button" disabled={saving} onClick={()=>setSaveAs(false)}>Cancel</button><button className="preset-save" disabled={saveBlocked||!name.trim()}><Save/> Save as new preset</button></div></form></Modal>}
  </>;
}
