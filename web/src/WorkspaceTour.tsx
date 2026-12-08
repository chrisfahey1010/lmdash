import {createContext,useContext} from 'react';

export const stops=[
  {pane:'library',selector:'.library',title:'Model library',detail:'Find models you already have or add a GGUF file without moving it.'},
  {pane:'configure',selector:'.editor',title:'Launch preview',detail:'Select a model and review its preset and exact launch command here. Visiting this panel does not launch a model.'},
  {pane:'monitor',selector:'.services',title:'Runtime & integrations',detail:'See the active model above, and find optional connections and the runtime journal here.'},
] as const;
export type WorkspacePane=typeof stops[number]['pane'];
const previewCopy={
  library:stops[0],
  configure:{title:'Preset configuration',detail:'Select a GGUF and save its alias, context length, and port. This preview does not launch models.'},
  monitor:{title:'Preview monitor',detail:'Runtime monitoring is not available in this Windows preview.'},
};
const windowsCopy={
  library:stops[0],
  configure:{title:'Launch preview',detail:'Choose CPU or Vulkan, verify the matching engine, and review the exact argument list before launching.'},
  monitor:{title:'Runtime & logs',detail:'See the managed run above and read its output here. Stop from the active runtime panel.'},
};
type TourMode='linux'|'windows-preview'|'windows-workspace';
export const TourContext=createContext<{index:number;mode:TourMode;go:(index:number)=>void;close:()=>void}|null>(null);
function tourCopy(index:number,mode:TourMode){return mode==='windows-preview'?previewCopy[stops[index].pane]:mode==='windows-workspace'?windowsCopy[stops[index].pane]:stops[index];}
export function tourProgress(index:number,mode:TourMode){return `Step ${index+1} of ${stops.length}: ${tourCopy(index,mode).title}`;}

export function TourStop({pane}:{pane:WorkspacePane}){
  const tour=useContext(TourContext);
  if(!tour||stops[tour.index].pane!==pane)return null;
  const {index,mode,go,close}=tour,last=index===stops.length-1;
  return <section className="tour-stop" aria-label="Workspace tour">
    <p><strong>{tourProgress(index,mode)}</strong></p>
    <p>{tourCopy(index,mode).detail}</p>
    <div className="setup-actions">
      {index>0&&<button onClick={()=>go(index-1)}>Back</button>}
      <button onClick={last?close:()=>go(index+1)}>{last?'Finish tour':'Next'}</button>
      <button onClick={close}>Dismiss tour</button>
    </div>
  </section>;
}
