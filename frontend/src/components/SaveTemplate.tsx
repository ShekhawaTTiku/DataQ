import {useState} from "react";
import type {QualityReportResponse,TemplateSummary} from "../types";
import {post} from "../api";
import {TemplateList} from "./TemplatePicker";
import {Button} from "./ui/Button";
import {Disclosure,RequestError} from "./ui/Controls";

export function SaveTemplate({report,busy,onBusy}:{report:QualityReportResponse;busy:boolean;onBusy:(v:boolean)=>void}){
  const [open,show]=useState(false),[name,set]=useState(""),[target,select]=useState<TemplateSummary>();
  const [error,fail]=useState(""),[notice,tell]=useState(""),[refresh,reset]=useState(0);
  async function save(){
    fail("");tell("");onBusy(true);
    try{
      const data={dataset_id:report.dataset_id,run_id:report.run_id};
      const result=await post<TemplateSummary>(target?"/api/templates/"+encodeURIComponent(target.template_id)+"/versions":"/api/templates",
        target?{...data,expected_version:target.version}:{...data,name:name.trim()});
      tell("Saved "+result.name+" v"+result.version);select(undefined);reset(refresh+1);set("");
    }catch(e){fail((e as Error).message)}finally{onBusy(false)}
  }
  return <Disclosure title="Save as template" onToggle={e=>show(e.currentTarget.open)}>
    {open&&<fieldset disabled={busy} className="local-form flow">
      <p>Defaults include notes and survive source deletion. Choose an existing template to append a version.</p>
      <TemplateList refresh={refresh} select={select}/>
      {!target&&<label>New template name<input value={name} maxLength={100} onChange={e=>set(e.target.value)}/></label>}
      <Button variant="secondary" disabled={!target&&!name.trim()} onClick={save}>{target?"Save new version":"Save template"}</Button>
      {error&&<><RequestError message={error}/><Button onClick={()=>{select(undefined);reset(refresh+1)}}>Refresh templates</Button></>}
      {notice&&<p role="status">{notice}</p>}
    </fieldset>}
  </Disclosure>;
}
