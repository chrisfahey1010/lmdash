import {useEffect,useId,useRef,type ReactNode} from 'react';
import {AlertCircle, X} from 'lucide-react';
export function Modal({title,overline,children,onClose,drawer=false}:{title:string;overline?:string;children:ReactNode;onClose:()=>void;drawer?:boolean}){
  const ref=useRef<HTMLDialogElement>(null),id=useId();
  useEffect(()=>{const dlg=ref.current!,previous=document.activeElement as HTMLElement|null;dlg.showModal();return()=>{dlg.close();if(previous?.isConnected)previous.focus();};},[]);
  return <dialog ref={ref} className={drawer?'dialog drawer':'dialog'} aria-labelledby={id} onCancel={e=>{e.preventDefault();onClose();}}><div className="dialog-head"><div>{overline&&<p className="kicker">{overline}</p>}<h2 id={id}>{title}</h2></div><button className="icon-button" aria-label="Close dialog" onClick={onClose}><X/></button></div>{children}</dialog>;
}
export function Alert({children}:{children:ReactNode}){return <div className="alert" role="alert"><AlertCircle size={16}/><span>{children}</span></div>;}
export function Badge({label,tone='plain'}:{label:string;tone?:string}){return <span className={`badge ${tone}`}><i/>{label}</span>;}
export const titleCase=(s:string)=>s.charAt(0).toUpperCase()+s.slice(1);
