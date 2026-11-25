import {useState,useRef,useCallback,useEffect} from 'react';
import {api,errorText} from './api';
// A newer targeted refresh wins over an older poll; polling never edits form state.
export function useFeed<T>(path:string,interval=0){
  const [data,setData]=useState<T|null>(null),[error,setError]=useState('');const seq=useRef(0);
  const load=useCallback(async(endpoint:string,body?:unknown)=>{
    const id=++seq.current;
    try{
      const result=await api<T>(endpoint,body);
      if(id===seq.current){setData(result);setError('');}
      return result;
    }catch(e){if(id===seq.current&&body===undefined)setError(errorText(e));throw e;}
  },[]);
  const refresh=useCallback(()=>load(path),[load,path]);
  useEffect(()=>{let alive=true;let timer:ReturnType<typeof setTimeout>;const poll=async()=>{try{await refresh();}catch{/* user sees feed error */}if(alive&&interval)timer=setTimeout(poll,interval);};void poll();return()=>{alive=false;seq.current++;clearTimeout(timer);};},[refresh,interval]);
  return {data,error,refresh,load};
}
