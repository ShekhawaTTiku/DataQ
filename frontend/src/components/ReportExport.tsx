import {useState} from "react";
import type {QualityReportResponse} from "../types";
import {downloadReport} from "../api";
import {Button} from "./ui/Button";
import {RequestError} from "./ui/Controls";

export function ReportExport({report,busy,onBusy}:{report:QualityReportResponse;busy:boolean;onBusy:(v:boolean)=>void}){
  const [format,set]=useState("pdf"),[error,fail]=useState(""),[pending,wait]=useState(false);
  async function download(){
    onBusy(true);wait(true);fail("");
    try{await downloadReport(report,format)}catch(e){fail((e as Error).message)}
    finally{onBusy(false);wait(false)}
  }
  return <fieldset disabled={busy} className="local-form actions">
    <label>Report format<select value={format} onChange={e=>set(e.target.value)}>
      {["pdf","html","xlsx"].map(f=><option key={f} value={f}>{f.toUpperCase()}</option>)}
    </select></label>
    <Button variant="secondary" onClick={download} busyLabel={pending?"Preparing report…":undefined}>Download report</Button>
    {error&&<RequestError message={error}>Retry the download or choose another format.</RequestError>}
  </fieldset>;
}
