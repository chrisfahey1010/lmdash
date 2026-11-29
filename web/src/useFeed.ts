import {useState,useRef,useCallback,useEffect} from 'react';
import {api,errorText} from './api';
// A newer targeted refresh wins over an older poll; polling never edits form state.
export function useFeed<T>(path:string,interval=0,merge?:(previous:T|null,result:T)=>T){
  const [data,setData]=useState<T|null>(null),[error,setError]=useState('');const seq=useRef(0);
  const load=useCallback(async(endpoint:string,body?:unknown,requireCurrent=false)=>{
    const id=++seq.current;
    try{
      const result=await api<T>(endpoint,body);
      if(id===seq.current){setData(previous=>merge?merge(previous,result):result);setError('');}
      else if(requireCurrent)throw new Error('A newer status check superseded this one. Review the current status and try again.');
      // Control preflights require a current, unmerged response, never cached rows.
      return result;
    }catch(e){if(id===seq.current&&body===undefined)setError(errorText(e));throw e;}
  },[merge]);
  const refresh=useCallback(()=>load(path),[load,path]);
  const refreshCurrent=useCallback(()=>load(path,undefined,true),[load,path]);
  useEffect(()=>{let alive=true;let timer:ReturnType<typeof setTimeout>;const poll=async()=>{try{await refresh();}catch{/* user sees feed error */}if(alive&&interval)timer=setTimeout(poll,interval);};void poll();return()=>{alive=false;seq.current++;clearTimeout(timer);};},[refresh,interval]);
  return {data,error,refresh,refreshCurrent,load};
}
