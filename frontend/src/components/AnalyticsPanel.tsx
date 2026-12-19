import {useEffect,useState} from "react";
import {useListExpansion} from "./useListExpansion";
import {query} from "../api";
import type {AnalyticsPage,NumericSummary} from "../types";
import {Disclosure,Ledger,RequestError} from "./ui/Controls";
import {BusyLine,Button} from "./ui/Button";
import {MissingMatrix} from "./charts/MissingMatrix";
import {BoxPlot} from "./charts/BoxPlot";
import {Histogram} from "./charts/Histogram";
import {Selector} from "./charts/Selector";
import "./analytics.css";

function Statistics({data:d}:{data:NumericSummary}) {
  const metrics=Object.entries(d).filter(([k,v])=>k!=="name"&&(typeof v==="number"||v===null));
  const view=useListExpansion(metrics.length,"statistics");
  return <div className="flow">
    <h3>{d.name}</h3>
    <p>{d.n} finite · {d.missing_count} missing · {d.invalid_count} invalid. Float64 may round long identifiers. Candidates do not affect scores or cleaning.</p>
    {d.n>0 && <><Histogram bins={d.bins}/><BoxPlot data={d}/></>}
    {view.toggle}<div role="region" aria-label="Numeric statistics" {...view.listProps}><Ledger label="Numeric statistics"><tbody>
      {metrics.map(([k,v])=>
        <tr key={k}><th scope="row">{k.replace(/_/g," ")}</th><td className="data" title={String(v)}>
          {v==null?"N/A · "+d.unavailable[k]:k.includes("percentage")?v.toFixed(2)+"%":Number(v.toPrecision(6))}
          {v!=null&&<span className="sr-only"> Exact {v}</span>}</td></tr>)}
    </tbody></Ledger></div>
    <p>Modes · {d.modes.join(", ")||"No repeated mode"} {d.modes_truncated&&"(first ten)"} · {d.mode_count} tied at frequency {d.mode_frequency}</p>
    {[d.z_score,d.iqr_method].map((m,i)=><p key={i}>{i?"IQR × 1.5":"Z-score ±3"} {i===1&&d.zero_iqr&&"(collapsed interval)"} · {m.status}
      {m.count!=null&&<> · {m.below} below {m.lower??"overflow"}, {m.above} above {m.upper??"overflow"} · {m.count} ({m.percentage?.toFixed(2)}%)</>}</p>)}
  </div>;
}

export function AnalyticsPanel({path,profile}:{path:string;profile?:string|null}) {
  const [open,start]=useState(false),[offset,move]=useState(0),[column,choose]=useState(0);
  const [page,save]=useState<AnalyticsPage>(),[error,fail]=useState(""),[attempt,retry]=useState(0);
  const size=()=>window.innerWidth>=1024?16:window.innerWidth>=704?8:window.innerWidth>=368?4:2;
  const [limit,resize]=useState(size);
  useEffect(()=>{
    const update=()=>resize(size());
    window.addEventListener("resize",update);
    return ()=>window.removeEventListener("resize",update);
  },[]);
  useEffect(()=>{
    if(!open)return;
    const controller=new AbortController();
    const params=new URLSearchParams({offset:String(offset),limit:String(limit)});
    if(profile)params.set("profile_id",profile);
    save(undefined);fail("");choose(0);
    query<AnalyticsPage>(path+"/analytics?"+params,controller.signal)
      .then(p=>{if(!controller.signal.aborted)save(p)})
      .catch(e=>{if(!controller.signal.aborted)fail(e.message)});
    return ()=>controller.abort();
  },[open,path,profile,offset,limit,attempt]);
  const item=page?.numeric.find(n=>n.name===page.columns[column]?.name);
  return <Disclosure title="Statistics and outliers" className="analytics" onToggle={e=>{if(e.currentTarget.open)start(true)}}>
    {error?<><RequestError message={error}>Retry statistics.</RequestError><Button onClick={()=>retry(attempt+1)}>Retry statistics</Button></>:
    page?<div className="flow">
      <div className="actions">
        <Button disabled={!offset} onClick={()=>move(Math.max(0,offset-limit))}>Previous columns</Button>
        Columns {offset+1}–{offset+page.columns.length} of {page.total_columns}
        <Button disabled={page.next_offset==null} onClick={()=>move(page.next_offset!)}>Next columns</Button>
      </div>
      <Selector label="Column" index={column} choose={choose} items={page.columns.map(c=>c.name+" · "+c.inferred_type)}/>
      <MissingMatrix key={offset} page={page} column={column} choose={choose}/>
      {item?<Statistics key={item.name} data={item}/>:<p>{page.numeric.length?"Select a numeric column for distribution statistics.":"No numeric columns on this page."}</p>}
    </div>:open&&<BusyLine>Loading statistics…</BusyLine>}
  </Disclosure>;
}
