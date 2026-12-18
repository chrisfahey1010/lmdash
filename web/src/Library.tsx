import {useLayoutEffect,useRef,useState,type Ref} from 'react';
import {TourStop} from './WorkspaceTour';
import {Folder,FolderSearch,Plus,ScanLine,Search,Box,Check,RefreshCw,Trash2} from 'lucide-react';
import {api,errorText,gib,isLlamaModel,type Library as Data,type LlamaModel,type ModelEntry,type SetupStatus} from './api';
import {Alert,Modal} from './components';
import {ModelFolderPlan} from './LocalSetupPlan';
import './library-recovery.css';
type Props={data:Data|null;entries:ModelEntry[];error:string;refresh:()=>Promise<Data>;selected?:string;onSelect:(id:string)=>void;onAdded:(id:string)=>void;onRemoved:(entryId:string,modelIds:string[])=>void;locked:boolean;addButton:Ref<HTMLButtonElement>;scanButton:Ref<HTMLButtonElement>;onCatalogChange:()=>void;installKind?:SetupStatus['install_kind'];scanAvailable:boolean;windows:boolean};
type Update='add'|'scan'|'retry'|'refresh'|'recheck'|'remove';
type Removal={id:string;name:string;modelIds:string[];hasOtherEngine:boolean};
const fileIssue={changed:'File changed since it was added.',missing:'A model file is missing.',unreadable:'A model file cannot be read.'};
export default function Library({data,entries,error,refresh,selected,onSelect,onAdded,onRemoved,locked,addButton,scanButton,onCatalogChange,installKind,scanAvailable,windows}:Props){
  const [query,setQuery]=useState(''),[add,setAdd]=useState(false),[path,setPath]=useState(''),[issue,setIssue]=useState(''),[note,setNote]=useState(''),[working,setWorking]=useState<Update|null>(null);
  const [folder,setFolder]=useState(false);
  const [removal,setRemoval]=useState<Removal|null>(null);
  const busy=working!==null;
  const pathField=useRef<HTMLInputElement>(null),searchField=useRef<HTMLInputElement>(null),cancelRemove=useRef<HTMLButtonElement>(null);
  const focusSearch=useRef(false);
  useLayoutEffect(()=>{
    if(!removal&&focusSearch.current){focusSearch.current=false;searchField.current?.focus();}
  },[removal]);
  const canScan=scanAvailable&&!!data?.root;
  const models=data?.models??[],hasProfiles=models.some(m=>m.engine==='strata'),strata=data?.engines?.strata,maya=data?.engines?.maya;
  const indexed=(entry:ModelEntry)=>models.find(m=>entry.targets['llama.cpp']?.includes(m.id)&&isLlamaModel(m));
  const filtered=entries.filter(entry=>{
    const model=indexed(entry),detail=isLlamaModel(model)?`${model.path} ${model.architecture}`:entry.gguf_path??'';
    return `${entry.name} ${detail}`.toLowerCase().includes(query.trim().toLowerCase());
  });
  async function remove(){
    if(!removal||busy||locked||error)return;
    setWorking('remove');setIssue('');setNote('');
    try{
      const {id,modelIds,hasOtherEngine}=removal;
      await api('/library/remove',{model_ids:modelIds});
      onRemoved(id,modelIds);
      onCatalogChange();
      try{await refresh();}catch{/* The feed shows the refresh error separately. */}
      setNote(hasOtherEngine?'GGUF removed from library. Other engine profiles were kept.':'Removed from library. Files kept.');
      focusSearch.current=true;setRemoval(null);
    }catch(e){setIssue(errorText(e));}finally{setWorking(null);}
  }
  async function update(mode:Exclude<Update,'remove'>, target?:{id:string;button:HTMLButtonElement}){
    if(busy||locked||mode==='scan'&&!canScan)return;
    setWorking(mode);setIssue('');setNote('');
    try{
      const added=mode==='add'?await api<{model?:{id:string}}>('/library/add',{path}):null;
      const scan=mode==='scan'?await api<{result?:{scanned?:number;errors?:string[]}}>('/library/scan',{}):null;
      if(mode==='recheck'&&target){
        const {model}=await api<{model:LlamaModel}>(`/library/${encodeURIComponent(target.id)}/refresh`,{});
        // Park focus on the same row before the successful refresh removes this action.
        if(model.available&&model.id===target.id&&document.activeElement===target.button)
          target.button.closest('.model-item')?.querySelector<HTMLButtonElement>('.model-row')?.focus();
      }
      const r=await refresh();
      if(mode==='add'){
        setAdd(false);setPath('');setQuery('');
        const id=added?.model?.id??r.models.find(m=>isLlamaModel(m)&&m.path===path)?.id;
        if(id)onAdded(id);
        setNote(r.models.some(m=>m.id===id&&!m.available)?(windows?'Added, but this model file is unavailable. Check its files in the workspace.':'Added, but this model cannot launch yet. Check its files in the workspace.'):'Library updated.');
      }
      if(mode==='scan'){
        const errors=scan?.result?.errors;
        if(errors?.length)setIssue(`Partial scan · ${errors.length} issues. ${errors[0]}`);
        else setNote(`Scan complete · ${scan?.result?.scanned??r.models.filter(isLlamaModel).length} indexed`);
      }
      if(mode==='refresh')setNote('Library refreshed.');
      if(mode==='recheck'&&target){
        const model=r.models.find(m=>m.id===target.id&&isLlamaModel(m));
        if(model?.available)setNote('Model file rechecked.');
        else setIssue(model?.error||'The model file is still unavailable. Check its files and try again.');
      }
      onCatalogChange();
    }catch(e){setIssue(errorText(e));}finally{setWorking(null);}
  }
  return <section className="panel library" aria-label="Model library" tabIndex={-1}><div className="panel-top"><span className="kicker"><Folder/> Catalog</span><h2>Model library <span className="count">{data?entries.length:'—'}</span></h2></div><TourStop pane="library"/><div className="library-tools"><label className="search"><Search/><input ref={searchField} aria-label="Search models" placeholder="Search models…" type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label><div className="tools"><button ref={addButton} disabled={busy||locked} onClick={()=>{setIssue('');setAdd(true);}}><Plus/> Add GGUF</button>{scanAvailable&&<button ref={scanButton} disabled={!canScan||busy||locked} onClick={()=>void update('scan')}><ScanLine/>{working==='scan'?'Working…':'Scan folder'}</button>}</div>
    {windows&&scanAvailable&&<button disabled={busy||locked||!data} onClick={()=>setFolder(true)}>{data?.root?'Change':'Set'} model folder</button>}
    {folder&&<FolderDialog initial={data?.root??''} locked={locked} close={()=>setFolder(false)} refresh={async()=>{const latest=await refresh();onCatalogChange();return latest;}}/>}
    {!windows&&scanAvailable&&data?.root===null&&!error&&<ModelFolderPlan installKind={installKind}/>}
    <div className="library-refresh"><button disabled={busy||locked} aria-busy={working==='refresh'} onClick={()=>void update('refresh')}><RefreshCw/> Refresh library</button></div></div><div className="list-label"><span>Installed models</span></div>
    {error&&<div className="inset"><Alert>{error}</Alert><button onClick={()=>void update('retry')}><RefreshCw/> Retry library</button></div>}{issue&&!add&&!removal&&<div className="inset"><Alert>{issue}</Alert></div>}
    <div className="model-list">{filtered.map(entry=>{
      const model=indexed(entry),present=Object.values(entry.targets).flat().some(id=>models.some(m=>m.id===id&&m.available));
      const needsRecheck=isLlamaModel(model)&&!model.available;
      const modelIds=entry.targets['llama.cpp']??[];
      const hasOtherEngine=Object.entries(entry.targets).some(([engine,ids])=>engine!=='llama.cpp'&&ids.length);
      const removeLabel=hasOtherEngine?'Remove GGUF from library':'Remove from library';
      return <div key={entry.id} className="model-item"><div className="model-card"><button disabled={locked} className={`model-row ${entry.id===selected?'selected':''}`} aria-pressed={entry.id===selected} title={isLlamaModel(model)?model.path:entry.gguf_path??entry.name} onClick={()=>onSelect(entry.id)}><span className="file-icon"><Box/></span><span className="model-cell"><strong>{entry.name}</strong><small>{isLlamaModel(model)?<>{model.architecture||'Unknown architecture'}<em>·</em>{gib(model.size_bytes)}</>:entry.gguf_path?'GGUF checkpoint':'Prepared checkpoint'}{!present&&<span className="missing"> · Unavailable</span>}</small></span>{entry.id===selected&&<Check className="row-check"/>}</button>
        {!!modelIds.length&&<button type="button" className="model-remove" disabled={busy||locked||!!error} aria-label={`${removeLabel}: ${entry.name}`} title={removeLabel} onClick={()=>{setIssue('');setRemoval({id:entry.id,name:entry.name,modelIds,hasOtherEngine});}}><Trash2 aria-hidden="true"/></button>}</div>
        {needsRecheck&&<div className="model-recheck"><p>{model.file_issue?fileIssue[model.file_issue]:'Check the GGUF and any required parts.'}</p><button type="button" aria-disabled={busy||locked} aria-label={`Recheck this file: ${entry.name}`} onClick={e=>void update('recheck',{id:model.id,button:e.currentTarget})}><RefreshCw aria-hidden="true"/> Recheck this file</button></div>}
      </div>;
    })}{!filtered.length&&!error&&<div className="empty"><FolderSearch/><strong>{!data?'Reading library…':entries.length?'No matching models':'Your library is empty'}</strong><p>{!data?'Loading local records.':entries.length?'Try another model name or quant.':canScan?'Scan the model folder or add a GGUF by path.':'If you have a GGUF model file, add it by path.'}</p></div>}</div>
    <div className="library-foot">{note&&<span role="status" className="success-note">{note}</span>}{strata&&!strata.available&&<p className="strata-onboarding">{strata.error||strata.detail||'Strata is unavailable.'}</p>}{strata&&!hasProfiles&&<p className="strata-onboarding">{windows?'Prepare a matching profile and choose Verify Strata to import it.':<>Save a profile in Strata, then choose <strong>Refresh library</strong>.</>}</p>}{maya&&!maya.available&&<p className="strata-onboarding">{maya.error||maya.detail||'Maya is unavailable.'}</p>}{scanAvailable&&<><span className="kicker">GGUF folder</span><code title={data?.root??undefined}><Folder/>{data?.root||(error?'Unavailable':data?'Not configured':'Checking…')}</code></>}</div>
    {add&&<Modal title="Add GGUF" overline="Model library" initialFocus={pathField} onClose={()=>{if(!busy)setAdd(false);}}><form className="dialog-body" onSubmit={e=>{e.preventDefault();void update('add');}}><p>Enter the local path to a GGUF model file. The file stays in place.</p><label className="field">GGUF path<input ref={pathField} required type="text" placeholder={windows?'C:\\Models\\model.gguf':'/path/to/model.gguf'} value={path} onChange={e=>setPath(e.target.value)}/></label>{issue&&<Alert>{issue}</Alert>}<div className="dialog-actions"><button type="button" disabled={busy} onClick={()=>setAdd(false)}>Cancel</button><button className="primary" disabled={busy||!path.trim()}><Plus/>Add to library</button></div></form></Modal>}
    {removal&&<Modal title={removal.hasOtherEngine?'Remove GGUF from library?':'Remove from library?'} overline="Model library" initialFocus={cancelRemove} onClose={()=>{if(!busy){setIssue('');setRemoval(null);}}}>
      <div className="dialog-body">
        <p>Remove <strong>{removal.name}</strong> from the GGUF library? Its files will not be deleted.{removal.hasOtherEngine?' Other engine profiles will stay in the library.':''}</p>
        <p>{scanAvailable&&'Folder scans will skip it. '}Use <strong>Add GGUF</strong> to bring it and its saved presets back.</p>
        {issue&&<Alert>{issue}</Alert>}
        <div className="dialog-actions"><button ref={cancelRemove} type="button" disabled={busy} onClick={()=>{setIssue('');setRemoval(null);}}>Cancel</button><button type="button" className="destructive" aria-disabled={busy||locked||!!error} onClick={()=>void remove()}>{busy?'Removing…':'Remove from library'}</button></div>
      </div>
    </Modal>}</section>;
}


function FolderDialog({initial,locked,close,refresh}:{initial:string;locked:boolean;close:()=>void;refresh:Props['refresh']}){
  const [path,setPath]=useState(initial),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [review,setReview]=useState<{root:string;review_id:string}|null>(null);
  async function submit(){
    if(busy||locked)return;
    setBusy(true);setError('');
    try{
      const result=await api<{root:string;review_id:string}>('/setup/folder',{path,review_id:review?.review_id});
      if(!review){setReview(result);return;}
      if(result.root!==review.root||(await refresh()).root!==review.root)throw new Error('Folder changed. Review again.');
      close();
    }catch(e){setReview(null);setError(errorText(e));}finally{setBusy(false);}
  }
  return <Modal title="Model folder" overline="Model library" onClose={()=>{if(!busy)close();}}>
    <form className="dialog-body" onSubmit={e=>{e.preventDefault();void submit();}}>
      <label className="field">Model folder path<input autoFocus required disabled={busy||locked} value={path} onChange={e=>{setPath(e.target.value);setReview(null);}}/></label>
      <p>Use a local NTFS folder. Saving does not scan it. Choose Scan folder separately to include subfolders.</p>
      {review&&<p><code>{review.root}</code></p>}{error&&<Alert>{error}</Alert>}
      <div className="dialog-actions"><button type="button" disabled={busy} onClick={close}>Cancel</button>
        <button className="primary" disabled={busy||locked||!path.trim()}>{review?'Save folder':'Review folder'}</button></div>
    </form></Modal>;
}
