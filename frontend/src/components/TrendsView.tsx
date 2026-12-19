import {useState} from "react";
import type {DimensionKey,RunSummary,TrendPage} from "../types";
import {dimensionNames} from "./ui/PointStrip";
import {TrendChart} from "./charts/TrendChart";
import {useListExpansion} from "./useListExpansion";
import {useSaved} from "./useSaved";
import {Alert,RequestError} from "./ui/Controls";
import {Button,BusyLine} from "./ui/Button";

export function TrendsView({item,open}:{item:RunSummary;open:(r:RunSummary)=>void}){
  const groups={source:item.source_key,schema:item.schema_hash,template:item.template?.template_id};
  const [group,set]=useState<keyof typeof groups>(item.source_key?"source":item.schema_hash?"schema":"template");
  const [kind,choose]=useState(item.kind),[all,include]=useState(false);
  const [dimension,select]=useState<DimensionKey>("completeness"),[index,focus]=useState(0);
  const [pages,page]=useState<string[]>([]);
  const [range,dates]=useState<Record<string,string>>({});
  const params=new URLSearchParams({group_by:group,group_key:groups[group]!,kind});
  if(group==="template"&&!all)params.set("version",String(item.template?.version));
  if(pages.length)params.set("cursor",pages[pages.length-1]);
  for(const [k,v] of Object.entries(range))if(v)params.set(k,v+"T00:00:00Z");
  const {data,error,retry}=useSaved<TrendPage>("/api/trends?"+params);
  const rows=data?.items??[],r=rows[index];
  const view=useListExpansion(rows.length,"points");
  function reset(){page([]);focus(0)}
  return <section className="local-form flow">
    <h1 tabIndex={-1}>Trends</h1>
    <p>{item.filename} · {item.sheet} · {item.template?.name} {item.template&&"v"+item.template.version}. Identical filenames can refer to different uploads.</p>
    <div className="filters">
      <label>Group by<select value={group} onChange={e=>{reset();set(e.target.value as typeof group)}}>
        {Object.entries(groups).map(([k,v])=>v&&<option key={k}>{k}</option>)}</select></label>
      {group==="template"&&<label><input type="checkbox" checked={all} onChange={()=>{reset();include(!all)}}/>All versions</label>}
      <label>Run kind<select value={kind} onChange={e=>{reset();choose(e.target.value as typeof kind)}}><option>original</option><option>cleaned</option></select></label>
      <label>Dimension<select value={dimension} onChange={e=>select(e.target.value as DimensionKey)}>
        {Object.entries(dimensionNames).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      {["from_utc","to_utc"].map(k=><label key={k}>{k==="from_utc"?"From UTC":"Before UTC"}<input type="date" onChange={e=>{reset();dates({...range,[k]:e.target.value})}}/></label>)}
    </div>
    {error?<><RequestError message={error}/><Button onClick={retry}>Retry trends</Button></>:!data?<BusyLine>Loading trends…</BusyLine>:!r?<p>No matching runs.</p>:<>
      {(data.mixed_configuration||data.unknown_configuration)&&<Alert kind="caution">Configuration differs or is unknown. Compare coverage before interpreting changes.</Alert>}
      <TrendChart items={rows} dimension={dimension} index={index} choose={focus}/>
      <p>{r.filename} · {r.row_count??"Unknown"} rows · scorer {r.scoring_version??"unknown"} · {r.template?.name} {r.template?.version} {r.provisional&&"Provisional"}</p>
      <p>{r.dimensions.map(d=>d.dimension+" "+(d.score?.toFixed(2)??"N/A")+" ("+(d.effective_weight??"N/A")+"%)").join(" · ")}</p>
      <Button onClick={()=>open(r)}>Open selected run</Button>
      {view.toggle}<div {...view.listProps} role="region" aria-label="Trend points"><ol>{rows.map((row,i)=><li className={i===index?"selected":""} key={row.run_id}>
        <Button onClick={()=>focus(i)}>{row.created_at} · {row.overall_score.toFixed(2)} · {row.dimensions.find(d=>d.dimension===dimension)?.score?.toFixed(2)??"N/A"} · {row.run_id}</Button>
      </li>)}</ol></div>
    </>}
    <Button disabled={!pages.length} onClick={()=>{focus(0);page(pages.slice(0,-1))}}>Previous page</Button>
    <Button disabled={!data?.next_cursor} onClick={()=>{focus(0);page([...pages,data!.next_cursor!])}}>Next page</Button>
  </section>;
}
