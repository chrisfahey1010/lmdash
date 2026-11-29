import {useRef,useState,type Ref} from 'react';
import {TourStop} from './WorkspaceTour';
import {Folder,FolderSearch,Plus,ScanLine,Search,Box,Check,RefreshCw} from 'lucide-react';
import {api,errorText,gib,isLlamaModel,type Library as Data,type LlamaModel,type ModelEntry,type SetupStatus} from './api';
import {Alert,Modal} from './components';
import {ModelFolderPlan} from './LocalSetupPlan';
import './library-recovery.css';
type Props={data:Data|null;entries:ModelEntry[];error:string;refresh:()=>Promise<Data>;selected?:string;onSelect:(id:string)=>void;onAdded:(id:string)=>void;locked:boolean;addButton:Ref<HTMLButtonElement>;scanButton:Ref<HTMLButtonElement>;onCatalogChange:()=>void;installKind?:SetupStatus['install_kind']};
type Update='add'|'scan'|'retry'|'refresh'|'recheck';
const fileIssue={changed:'File changed since it was added.',missing:'A model file is missing.',unreadable:'A model file cannot be read.'};
export default function Library({data,entries,error,refresh,selected,onSelect,onAdded,locked,addButton,scanButton,onCatalogChange,installKind}:Props){
  const [query,setQuery]=useState(''),[add,setAdd]=useState(false),[path,setPath]=useState(''),[issue,setIssue]=useState(''),[note,setNote]=useState(''),[working,setWorking]=useState<Update|null>(null);
  const busy=working!==null;
  const pathField=useRef<HTMLInputElement>(null);
  const canScan=!!data?.root;
  const models=data?.models??[],hasProfiles=models.some(m=>m.engine==='strata'),strata=data?.engines?.strata,maya=data?.engines?.maya;
  const indexed=(entry:ModelEntry)=>models.find(m=>entry.targets['llama.cpp']?.includes(m.id)&&isLlamaModel(m));
  const filtered=entries.filter(entry=>{
    const model=indexed(entry),detail=isLlamaModel(model)?`${model.path} ${model.architecture}`:entry.gguf_path??'';
    return `${entry.name} ${detail}`.toLowerCase().includes(query.trim().toLowerCase());
  });
  async function update(mode:Update, target?:{id:string;button:HTMLButtonElement}){
    if(busy||locked)return;
    setWorking(mode);setIssue('');setNote('');
    try{
      const added=mode==='add'?await api<{model?:{id:string}}>('/library/add',{path}):null;
      if(mode==='scan')await api('/library/scan',{});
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
        setNote(r.models.some(m=>m.id===id&&!m.available)?'Added, but this model cannot launch yet. Check its files in the workspace.':'Library updated.');
      }
      if(mode==='scan')setNote(`Scan complete · ${r.models.filter(isLlamaModel).length} indexed`);
      if(mode==='refresh')setNote('Library refreshed.');
      if(mode==='recheck'&&target){
        const model=r.models.find(m=>m.id===target.id&&isLlamaModel(m));
        if(model?.available)setNote('Model file rechecked.');
        else setIssue(model?.error||'The model file is still unavailable. Check its files and try again.');
      }
      onCatalogChange();
    }catch(e){setIssue(errorText(e));}finally{setWorking(null);}
  }
  return <section className="panel library" aria-label="Model library" tabIndex={-1}><div className="panel-top"><span className="kicker"><Folder/> Catalog</span><h2>Model library <span className="count">{data?entries.length:'—'}</span></h2></div><TourStop pane="library"/><div className="library-tools"><label className="search"><Search/><input aria-label="Search models" placeholder="Search models…" type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label><div className="tools"><button ref={addButton} disabled={busy||locked} onClick={()=>{setIssue('');setAdd(true);}}><Plus/> Add GGUF</button><button ref={scanButton} disabled={!canScan||busy||locked} onClick={()=>void update('scan')}><ScanLine/>{working==='scan'?'Working…':'Scan folder'}</button></div>
    {data?.root===null&&!error&&<ModelFolderPlan installKind={installKind}/>}
    <div className="library-refresh"><button disabled={busy||locked} aria-busy={working==='refresh'} onClick={()=>void update('refresh')}><RefreshCw/> Refresh library</button></div></div><div className="list-label"><span>Installed models</span></div>
    {error&&<div className="inset"><Alert>{error}</Alert><button onClick={()=>void update('retry')}><RefreshCw/> Retry library</button></div>}{issue&&!add&&<div className="inset"><Alert>{issue}</Alert></div>}
    <div className="model-list">{filtered.map(entry=>{
      const model=indexed(entry),present=Object.values(entry.targets).flat().some(id=>models.some(m=>m.id===id&&m.available));
      const needsRecheck=isLlamaModel(model)&&!model.available;
      return <div key={entry.id} className="model-item"><button disabled={locked} className={`model-row ${entry.id===selected?'selected':''}`} aria-pressed={entry.id===selected} title={isLlamaModel(model)?model.path:entry.gguf_path??entry.name} onClick={()=>onSelect(entry.id)}><span className="file-icon"><Box/></span><span className="model-cell"><strong>{entry.name}</strong><small>{isLlamaModel(model)?<>{model.architecture||'Unknown architecture'}<em>·</em>{gib(model.size_bytes)}</>:entry.gguf_path?'GGUF checkpoint':'Prepared checkpoint'}{!present&&<span className="missing"> · Unavailable</span>}</small></span>{entry.id===selected&&<Check className="row-check"/>}</button>
        {needsRecheck&&<div className="model-recheck"><p>{model.file_issue?fileIssue[model.file_issue]:'Check the GGUF and any required parts.'}</p><button type="button" aria-disabled={busy||locked} aria-label={`Recheck this file: ${entry.name}`} onClick={e=>void update('recheck',{id:model.id,button:e.currentTarget})}><RefreshCw aria-hidden="true"/> Recheck this file</button></div>}
      </div>;
    })}{!filtered.length&&!error&&<div className="empty"><FolderSearch/><strong>{!data?'Reading library…':entries.length?'No matching models':'Your library is empty'}</strong><p>{!data?'Loading local records.':entries.length?'Try another model name or quant.':canScan?'Scan the model folder or add a GGUF by path.':'If you have a GGUF model file, add it by path.'}</p></div>}</div>
    <div className="library-foot">{note&&<span role="status" className="success-note">{note}</span>}{strata&&!strata.available&&<p className="strata-onboarding">{strata.error||strata.detail||'Strata is unavailable.'}</p>}{strata&&!hasProfiles&&<p className="strata-onboarding">Save a profile in Strata, then choose <strong>Refresh library</strong>.</p>}{maya&&!maya.available&&<p className="strata-onboarding">{maya.error||maya.detail||'Maya is unavailable.'}</p>}<span className="kicker">GGUF folder</span><code title={data?.root??undefined}><Folder/>{data?.root||(error?'Unavailable':data?'Not configured':'Checking…')}</code></div>
    {add&&<Modal title="Add GGUF" overline="Model library" initialFocus={pathField} onClose={()=>{if(!busy)setAdd(false);}}><form className="dialog-body" onSubmit={e=>{e.preventDefault();void update('add');}}><p>Enter the local path to a GGUF model file. The file stays in place.</p><label className="field">GGUF path<input ref={pathField} required type="text" placeholder="/path/to/model.gguf" value={path} onChange={e=>setPath(e.target.value)}/></label>{issue&&<Alert>{issue}</Alert>}<div className="dialog-actions"><button type="button" disabled={busy} onClick={()=>setAdd(false)}>Cancel</button><button className="primary" disabled={busy||!path.trim()}><Plus/>Add to library</button></div></form></Modal>}</section>;
}
