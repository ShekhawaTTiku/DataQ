import {useState,useEffect} from "react";
import {query} from "../api";

export function useSaved<T>(url:string) {
  const [result,set]=useState<{url:string;data?:T;error?:string}>();
  const [attempt,again]=useState(0);
  useEffect(()=>{
    if(!url)return;
    const c=new AbortController();
    set(undefined);
    query<T>(url,c.signal).then(data=>{if(!c.signal.aborted)set({url,data})})
      .catch(e=>{if(!c.signal.aborted)set({url,error:e.message})});
    return ()=>c.abort();
  },[url,attempt]);
  return {...(result?.url===url?result:{}),retry:()=>again(a=>a+1)};
}
