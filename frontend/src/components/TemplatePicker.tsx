import {useEffect,useState} from "react";
import {query,post,datasetPath} from "../api";
import type {DatasetUploadResponse,TemplatePage,TemplateSummary,TemplateMatch} from "../types";
import {Button} from "./ui/Button";
import {RequestError} from "./ui/Controls";

export type Choice={match:TemplateMatch;ack:boolean};
export function TemplateList({select,refresh=0}:{select:(t?:TemplateSummary)=>void;refresh?:number}){
  const [items,set]=useState<TemplateSummary[]>([]),[error,fail]=useState(""),[attempt,retry]=useState(0);
  useEffect(()=>{
    const c=new AbortController();
    async function load(){
      const rows:TemplateSummary[]=[];
      let path="/api/templates?limit=100";
      while(path){
        const page:TemplatePage=await query(path,c.signal);
        rows.push(...page.items);
        path=page.next_cursor?"/api/templates?limit=100&cursor="+encodeURIComponent(page.next_cursor):"";
      }
      if(!c.signal.aborted)set(rows);
    }
    fail("");load().catch(e=>{if(!c.signal.aborted)fail(e.message)});
    return ()=>c.abort();
  },[refresh,attempt]);
  return <>{error&&<><RequestError message={error}/><Button onClick={()=>retry(attempt+1)}>Retry templates</Button></>}
    <label>Saved template<select key={refresh} defaultValue="" onChange={e=>select(items.find(i=>i.template_id===e.target.value))}>
      <option value="">{items.length?"Choose a template":"No saved templates"}</option>
      {items.map(t=><option key={t.template_id} value={t.template_id}>{t.name} · v{t.version}</option>)}
    </select></label></>;
}

export function TemplatePicker({dataset,choice,pick}:{dataset:DatasetUploadResponse;choice?:Choice;pick:(c?:Choice)=>void}) {
  const [item,set]=useState<TemplateSummary|undefined>(choice?.match.template);
  const [version,choose]=useState(item?.version),[error,fail]=useState(""),[attempt,retry]=useState(0);
  const m=choice?.match;
  useEffect(()=>{
    if(!item||!version||m)return;
    const c=new AbortController();
    fail("");
    post<TemplateMatch>(datasetPath(dataset.dataset_id)+"/template-match",
      {profile_id:dataset.profile_id,template_id:item.template_id,version},c.signal)
      .then(match=>{if(!c.signal.aborted)pick({match,ack:false})})
      .catch(e=>{if(!c.signal.aborted)fail(e.message)});
    return ()=>c.abort();
  },[item,version,attempt,dataset.profile_id,m]);
  return <div className="local-form flow">
    <TemplateList select={t=>{pick();set(t);choose(t?.version)}}/>
    {item&&<label>Version<select value={version} onChange={e=>{pick();choose(+e.target.value)}}>
      {Array.from({length:item.version},(_,i)=><option key={i}>{item.version-i}</option>)}
    </select></label>}
    {error&&<><RequestError message={error}/><Button onClick={()=>retry(attempt+1)}>Retry match</Button></>}
    {m&&<><p>{m.template.name} v{m.template.version} · {m.can_apply?"Review defaults below.":"Incompatible. Choose another template or plan locally."}</p>
      <p>Missing · {m.missing_columns.join(", ")||"None"}. Required missing · {m.required_missing.join(", ")||"None"}. Extra · {m.extra_columns.join(", ")||"None"}.</p>
      <p>Affected · {[...m.affected_context_fields,...m.affected_rule_ids].join(", ")||"None"}</p>
      {!!m.type_changes.length&&<label className="check-label"><input type="checkbox" checked={choice.ack} onChange={e=>pick({match:m,ack:e.target.checked})}/>
        Accept type changes {m.type_changes.map(c=>c.name+" "+c.expected+" → "+c.actual).join(", ")}</label>}</>}
  </div>;
}
