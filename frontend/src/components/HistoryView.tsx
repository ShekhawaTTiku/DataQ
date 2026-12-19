import {useEffect,useRef,useState} from "react";
import type {RunPage,RunSummary} from "../types";
import {useSaved} from "./useSaved";
import {SavedRunView} from "./SavedRunView";
import {TrendsView} from "./TrendsView";
import {BusyLine,Button} from "./ui/Button";
import {RequestError,Ledger} from "./ui/Controls";
import {useListExpansion} from "./useListExpansion";
import "./history.css";

export function HistoryView({back}:{back:()=>void}){
  const [filters,set]=useState(""),[pages,page]=useState<string[]>([]);
  const [saved,open]=useState<RunSummary>(),[trend,compare]=useState<RunSummary>(),[busy,lock]=useState(false);
  const root=useRef<HTMLDivElement>(null);
  const {data,error,retry}=useSaved<RunPage>("/api/runs?"+filters+(pages.length?"&cursor="+encodeURIComponent(pages[pages.length-1]):""));
  const view=useListExpansion(data?.items.length??0,"runs");
  useEffect(()=>{
    document.title=(saved?"Saved report":trend?"Trends":"History")+" | DataQ";
    root.current?.querySelector<HTMLElement>("[data-active=true] h1")?.focus();
    window.scrollTo(0,0);
  },[saved,trend]);
  return <div className="history flow" ref={root}>
    <nav className="actions" aria-label="History">
      <Button disabled={busy} onClick={back}>Return to analysis</Button>
      {(saved||trend)&&<Button disabled={busy} onClick={()=>{open(undefined);compare(undefined)}}>Runs</Button>}
      {saved&&trend&&<Button disabled={busy} onClick={()=>open(undefined)}>Back to trends</Button>}
    </nav>
    {saved&&<div data-active="true"><h1 tabIndex={-1}>Saved run</h1>
      <SavedRunView item={saved} busy={busy} onBusy={lock}/></div>}
    {trend&&<div data-active={!saved} hidden={!!saved}><TrendsView item={trend} open={open}/></div>}
    <section data-active={!saved&&!trend} hidden={!!saved||!!trend}>
      <h1 tabIndex={-1}>Run history</h1>
      <form className="filters local-form" onSubmit={event=>{
        event.preventDefault();const p=new URLSearchParams();
        new FormData(event.currentTarget).forEach((v,k)=>{if(v)p.set(k,String(v)+(k.endsWith("_utc")?"T00:00:00Z":""))});
        page([]);set(p.toString());
      }}>
        <label>File name<input name="q" type="search" maxLength={255}/></label>
        <label>Worksheet<input name="sheet"/></label>
        <label>Run kind<select name="kind"><option value="">Any</option><option>original</option><option>cleaned</option><option>legacy</option></select></label>
        <label>Rating<select name="health_status"><option value="">Any</option>
          {["Excellent","Good","Needs Attention","Critical"].map(v=><option key={v}>{v}</option>)}</select></label>
        <label>From UTC<input name="from_utc" type="date"/></label>
        <label>Before UTC<input name="to_utc" type="date"/></label>
        <label>Dataset ID<input name="dataset_id"/></label>
        <label>Template ID<input name="template_id"/></label>
        <label>Version<input name="version" type="number" min={1}/></label>
        <Button type="submit" variant="secondary">Search runs</Button>
        <Button type="reset" onClick={()=>{set("");page([])}}>Clear filters</Button>
      </form>
      {error?<><RequestError message={error}/><Button onClick={retry}>Retry history</Button></>:!data?<BusyLine>Loading runs…</BusyLine>:
      !data.items.length?<p>No matching runs.</p>:<>
        {view.toggle}<div role="region" aria-label="Saved runs" {...view.listProps}>
          <Ledger label="Run history"><thead><tr><th>File and worksheet</th><th>Created UTC</th><th>Score</th><th>Review</th></tr></thead>
          <tbody>{data.items.map(r=><tr key={r.run_id} className="interactive">
            <th scope="row">{r.filename??"Unknown"} {r.sheet} · {r.kind}<p className="detail">{r.template?.name} {r.template&&"v"+r.template.version} · scorer {r.scoring_version??"unknown"}</p></th>
            <td data-label="Created UTC" className="data">{r.created_at}</td>
            <td data-label="Score">{r.overall_score.toFixed(2)} · {r.health_status} {r.provisional&&"Provisional"}</td>
            <td><Button onClick={()=>open(r)}>Open run</Button>
              {r.kind!=="legacy"&&(r.source_key||r.template||r.schema_hash)&&<Button onClick={()=>compare(r)}>Trends</Button>}</td>
          </tr>)}</tbody></Ledger>
        </div>
      </>}
      <div className="actions"><Button disabled={!pages.length} onClick={()=>page(pages.slice(0,-1))}>Previous page</Button>
        <Button disabled={!data?.next_cursor} onClick={()=>page([...pages,data!.next_cursor!])}>Next page</Button></div>
    </section>
  </div>;
}
