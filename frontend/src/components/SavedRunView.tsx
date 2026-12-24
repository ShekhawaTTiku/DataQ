import {useState} from "react";
import {digestPrefix} from "../offline";
import type {RunSummary,QualityReportResponse} from "../types";
import {downloadCleaned,runPath} from "../api";
import {useSaved} from "./useSaved";
import ReportEvidence from "./ReportEvidence";
import {Button,BusyLine} from "./ui/Button";
import {RequestError} from "./ui/Controls";

export function SavedRunView({item,busy,onBusy}:{item:RunSummary;busy:boolean;onBusy:(b:boolean)=>void}){
  const {data,error,retry}=useSaved<QualityReportResponse>(runPath(item));
  const source=useSaved<QualityReportResponse>(item.source_run_id?runPath({...item,run_id:item.source_run_id}):"");
  const [problem,fail]=useState("");
  if(error)return <><RequestError message={error}/><Button onClick={retry}>Retry saved run</Button></>;
  if(!data)return <BusyLine>Opening saved report…</BusyLine>;
  const copy=data.approved_config?.cleaning;
  const dataset={dataset_id:item.dataset_id,filename:item.filename??"Unknown file",sheet_name:item.sheet,
    row_count:item.row_count??0,col_count:item.col_count??data.column_diagnostics.length,
    columns:[],preview_rows:[],overall_null_percentage:0};
  return <>
    <p className="data">{item.created_at} · {item.kind} · {item.provider_used}</p>
    {data.provider_used==="ollama"&&data.approved_config?.evidence?.offline_provenance&&<p className="detail saved-provenance">
      Offline AI: <span className="data">{data.model_used}</span> ({digestPrefix(data.approved_config.evidence.offline_provenance.model_digest)})
    </p>}
    <ReportEvidence saved dataset={dataset} original={source.data??data} cleaned={copy?data:null}
      busy={busy} onBusy={onBusy} onCleaned={()=>{}} onBackToBlueprint={()=>{}} onAnalyzeNew={()=>{}}/>
    {copy&&<section className="flow"><h2>What changed</h2>
      {source.error&&<RequestError message={source.error}>Original comparison unavailable.</RequestError>}
      {copy.changes.map(c=><p key={c.id}>{c.label} · {c.rows_removed} rows removed {c.column_removed}</p>)}
      {copy.skipped_checks.map((s,i)=><p key={i}>Skipped · {s}</p>)}
      <Button variant="secondary" disabled={busy} onClick={async()=>{
        fail("");onBusy(true);
        try{await downloadCleaned(data,copy.filename)}catch(e){fail((e as Error).message)}finally{onBusy(false)}
      }}>Download cleaned dataset</Button>
      {problem&&<RequestError message={problem}>Check the saved source and retry.</RequestError>}
    </section>}
  </>;
}
