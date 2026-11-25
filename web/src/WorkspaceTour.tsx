import {createContext,useContext} from 'react';

export const stops=[
  {pane:'library',selector:'.library',title:'Model library',detail:'Find models you already have or add a GGUF file without moving it.'},
  {pane:'configure',selector:'.editor',title:'Launch preview',detail:'Select a model and review its preset and exact launch command here. Visiting this panel does not launch a model.'},
  {pane:'monitor',selector:'.services',title:'Runtime & integrations',detail:'See the active model above, and find optional connections and the runtime journal here.'},
] as const;
export type WorkspacePane=typeof stops[number]['pane'];
export const TourContext=createContext<{index:number;go:(index:number)=>void;close:()=>void}|null>(null);
export function tourProgress(index:number){return `Step ${index+1} of ${stops.length}: ${stops[index].title}`;}

export function TourStop({pane}:{pane:WorkspacePane}){
  const tour=useContext(TourContext);
  if(!tour||stops[tour.index].pane!==pane)return null;
  const {index,go,close}=tour,last=index===stops.length-1;
  return <section className="tour-stop" aria-label="Workspace tour">
    <p><strong>{tourProgress(index)}</strong></p>
    <p>{stops[index].detail}</p>
    <div className="setup-actions">
      {index>0&&<button onClick={()=>go(index-1)}>Back</button>}
      <button onClick={last?close:()=>go(index+1)}>{last?'Finish tour':'Next'}</button>
      <button onClick={close}>Dismiss tour</button>
    </div>
  </section>;
}
