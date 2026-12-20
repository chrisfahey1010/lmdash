import {useId,useState} from 'react';
import {RefreshCw} from 'lucide-react';
import {errorText,type Drafter,type DraftFeatures,type DraftOptions} from './api';
import {Alert} from './components';

const basename=(path:string)=>path.split(/[\\/]/).at(-1)||path;
export const draftLimit=(drafter?:Drafter)=>Math.min(64,drafter?.max_tokens??64);

function allowsSampling(d:Drafter|undefined,features?:DraftFeatures){
  return !!(d&&features?.[d.variant]&&features.draft_sampling);
}

export function draftIssue(o:DraftOptions,drafters:Drafter[]=[],features?:DraftFeatures){
  const current=drafters.find(d=>d.path===o.dflash);
  if(o.dflash!==undefined){
    if(o.mtp)return 'Use either MTP or DFlash, not both.';
    if(!o.dflash)return 'Choose a DFlash drafter or turn DFlash off.';
    if(!current)return 'The DFlash drafter is unavailable. Refresh drafters or turn DFlash off.';
    if(!features?.[current.variant])return 'This build lacks support for the selected drafter. Turn DFlash off.';
  }
  if(o.draft_sampling&&(!allowsSampling(current,features)||o.draft_sampling==='probabilistic'&&current?.variant!=='dflash2'))
    return 'Draft sampling is unavailable. Choose Engine default or turn DFlash off.';
  const max=draftLimit(current);
  if(!Number.isInteger(o.draft_max)||Number(o.draft_max)<1||Number(o.draft_max)>max)
    return `Draft maximum must be a whole number from 1 to ${max}.`;
  return '';
}

type Props={
  drafters?:Drafter[];features?:DraftFeatures;value:DraftOptions;locked:boolean;
  edit:(changes:Partial<DraftOptions>)=>void;offMax:DraftOptions['draft_max'];refresh:()=>Promise<void>;
};
export default function DFlash({drafters=[],features,value:o,locked,edit,offMax,refresh}:Props){
  const help=useId(),on=o.dflash!==undefined||!!o.draft_sampling;
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  async function rescan(){
    setBusy(true);setError('');
    try{await refresh();}catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  const single=drafters.length===1?drafters[0]:undefined;
  const current=on?drafters.find(d=>d.path===o.dflash):single;
  const sample=allowsSampling(current,features),probabilistic=sample&&current?.variant==='dflash2';
  const reason=o.mtp?'Turn MTP off to use DFlash.':on&&o.dflash&&!current?'Selected drafter unavailable.':
    !drafters.length?'No compatible drafter found.':!features?'Verify the selected engine to check DFlash support.':
    !(current?features[current.variant]:drafters.some(d=>features[d.variant]))?'This build lacks support for the drafter.':'';
  const name=(d:Drafter)=>drafters.some(v=>v.path!==d.path&&basename(v.path)===basename(d.path))?d.path:basename(d.path);
  function choose(d?:Drafter){
    // An empty path means on but awaiting a choice. It never passes validation.
    edit({dflash:d?.path??'',draft_max:d?Math.min(7,draftLimit(d)):offMax,
      draft_sampling:d?.variant==='dflash2'&&features?.draft_sampling?'probabilistic':undefined});
  }
  return <div className="dflash">
    <div className="draft-row">
      <label>DFlash<input className="switch" type="checkbox" role="switch" aria-describedby={help}
        checked={on} disabled={locked||!on&&!!reason} onChange={e=>e.target.checked?choose(single):
          edit({dflash:undefined,draft_sampling:undefined,draft_max:offMax})}/></label>
      <p className="field-help" id={help} title={current?.path}>{reason||(!current?'Choose a drafter to enable DFlash.':
        <>{current.variant==='dflash2'?'DFlash 2':'DFlash'} · {basename(current.path)}{on&&` · up to ${draftLimit(current)} tokens · follows target · f16 draft cache`}</>)}</p>
      <button type="button" className="icon-button" title="Refresh drafters" aria-label="Refresh drafters" disabled={locked||busy} onClick={rescan}><RefreshCw/></button>
    </div>
    {error&&<Alert>{error}</Alert>}
    {on&&<div className="draft-fields">
      {(!single||!current)&&<label className="field">DFlash drafter<select aria-label="DFlash drafter" disabled={locked} value={o.dflash} title={o.dflash}
        onChange={e=>choose(drafters.find(d=>d.path===e.target.value))}>
        {!current&&<option value={o.dflash} disabled>{o.dflash?`Unavailable: ${basename(o.dflash)}`:'Choose a drafter…'}</option>}
        {drafters.map(d=><option value={d.path} key={d.path} title={d.path} disabled={!features?.[d.variant]}>{name(d)} · {d.variant}</option>)}
      </select></label>}
      {(sample||o.draft_sampling)&&<label className="field">Draft sampling<select aria-label="Draft sampling" disabled={locked} value={o.draft_sampling??''}
        onChange={e=>edit({draft_sampling:(e.target.value||undefined) as DraftOptions['draft_sampling']})}>
        <option value="">Engine default</option>
        {o.draft_sampling&&(!sample||o.draft_sampling==='probabilistic'&&!probabilistic)&&
          <option value={o.draft_sampling} disabled>Unavailable: {o.draft_sampling}</option>}
        {sample&&<option value="greedy">Greedy</option>}
        {probabilistic&&<option value="probabilistic">Probabilistic</option>}
      </select></label>}
    </div>}
  </div>;
}
