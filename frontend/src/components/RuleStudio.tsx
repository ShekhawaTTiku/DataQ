import {useState} from "react";
import type {BlueprintResponse,SuggestedRules} from "../types";
import {Button} from "./ui/Button";
import {Disclosure} from "./ui/Controls";
import {useListExpansion} from "./useListExpansion";

type Rule=SuggestedRules[keyof SuggestedRules][number];
function draft(r:Rule,source?:string|null) {
  const {description,id,...fields}=r;
  return {...fields,kind:"left_col" in r?"consistency":"expected_format" in r?"validity":"accuracy",source_rule_id:source};
}
type Row=ReturnType<typeof draft>;
export type Changes={custom:Row[];switches:{id:string;enabled:boolean}[]};

export function RuleStudio({plan,rules,columns,change,apply,valid,dirty}:{
  plan:BlueprintResponse;rules:SuggestedRules;columns:string[];change:(dirty:boolean)=>void;
  apply:(payload:Changes)=>void;valid:boolean;dirty:boolean
}) {
  const all=[...rules.validity_checks,...rules.consistency_rules,...rules.accuracy_rules];
  const origins=new Map(plan.origins?.map(o=>[o.id,o]));
  const fixed=all.filter(r=>!origins.get(r.id)?.editable);
  const [rows,set]=useState<Row[]>();
  const [off,disable]=useState<string[]>([]);
  const custom=rows??all.filter(r=>origins.get(r.id)?.editable).map(r=>draft(r,origins.get(r.id)?.source_rule_id));
  const view=useListExpansion(fixed.length,"proposed checks");
  const authored=useListExpansion(custom.length,"custom rules");
  function update(next:Row[]) {set(next);change(true)}
  function put(i:number,r:Row){update(custom.map((v,j)=>i===j?r:v))}
  function blank(kind:string):Row {
    const common={enabled:true,kind,source_rule_id:null};
    if(kind==="consistency")return {...common,left_col:columns[0],right_col:columns[1]??columns[0],operator:"<="};
    if(kind==="accuracy")return {...common,column:columns[0],rule_type:"range",min_val:null,max_val:null,allowed_values:null};
    return {...common,column:columns[0],expected_format:"numeric"};
  }
  function problem(r:Row){
    if("left_col" in r && r.left_col===r.right_col)return "Select two distinct columns.";
    if("rule_type" in r){
      if(r.rule_type==="range"){
        if(r.min_val==null&&r.max_val==null)return "Enter at least one inclusive bound.";
        if(r.min_val!=null&&r.max_val!=null&&r.min_val>r.max_val)return "Minimum exceeds maximum.";
      }else{
        const values=(r.allowed_values??[]).map(v=>v.trim().toLowerCase());
        if(!values.length||values.length>200||values.some(v=>!v||v.length>200)||new Set(values).size!==values.length)
          return "Enter 1–200 distinct nonblank values, each up to 200 characters.";
      }
    }
  }
  return <Disclosure title="Rule studio" className="studio">
    <p>Checks skip missing values, including non-empty string checks. With all validity checks off, numeric and date checks run automatically.</p>
    {view.toggle}
    <div {...view.listProps} role="region" aria-label="Proposed checks">
      {fixed.map(r=><div className="split" key={r.id}>
        <span>{origins.get(r.id)?.origin} · {r.description} · {off.includes(r.id)||!r.enabled?"off":"on"}</span>
        <Button disabled={custom.length>=100||off.includes(r.id)} onClick={()=>{
          disable([...off,r.id]);update([...custom,{...draft(r,r.id),enabled:true}]);
        }}>Edit as custom</Button>
      </div>)}
    </div>
    {authored.toggle}<div {...authored.listProps} role="region" aria-label="Custom rules">
    {custom.map((r,i)=>{
      const select=(label:string,key:string,value:string,options:string[])=><label>{label}
        <select value={value} onChange={e=>put(i,{...r,[key]:e.target.value})}>
          {options.map(v=><option key={v}>{v}</option>)}
        </select></label>;
      return <fieldset key={i} className="flow"><legend>Custom {r.kind} {i+1}</legend>
        <label className="check-label"><input type="checkbox" checked={r.enabled} onChange={()=>put(i,{...r,enabled:!r.enabled})}/>Enabled</label>
        {"left_col" in r?<>{select("Left column","left_col",r.left_col,columns)}
          {select("Operator","operator",r.operator,["<=","<",">=",">","==","!="])}
          {select("Right column","right_col",r.right_col,columns)}</>:select("Rule column","column",r.column,columns)}
        {"expected_format" in r&&select("Expected format","expected_format",r.expected_format,["numeric","datetime","boolean","email","non_negative","positive","non_empty_string"])}
        {"rule_type" in r&&<><label>Constraint<select value={r.rule_type} onChange={e=>put(i,{...r,rule_type:e.target.value as "range"|"allowed_values",min_val:null,max_val:null,allowed_values:null})}>
          <option value="range">Inclusive range</option><option value="allowed_values">Allowed values</option></select></label>
          {r.rule_type==="range"? (["min_val","max_val"] as const).map(k=><label key={k}>{k==="min_val"?"Minimum":"Maximum"}
            <input type="number" step="any" value={r[k]??""} onChange={e=>put(i,{...r,[k]:e.target.value===""?null:Number(e.target.value)})}/></label>):
            <label>One allowed value per line<textarea value={r.allowed_values?.join("\n")??""}
              onChange={e=>put(i,{...r,allowed_values:e.target.value.split("\n")})}/></label>}</>}
        {problem(r)&&<p className="field-error">{problem(r)}</p>}
        <Button onClick={()=>{disable(off.filter(id=>id!==r.source_rule_id));update(custom.filter((_,j)=>i!==j))}}>Remove rule</Button>
      </fieldset>;
    })}
    </div>
    <div className="actions">{["validity","consistency","accuracy"].map(kind=>
      <Button key={kind} disabled={custom.length>=100} onClick={()=>update([...custom,blank(kind)])}>Add {kind} rule</Button>)}</div>
    {dirty&&<div className="actions">
      <span className="detail" role="status">Pending edits — not applied yet.</span>
      <Button variant="secondary" disabled={!valid||custom.some(problem)} onClick={()=>apply({
        custom:custom.map(row=>Object.fromEntries(Object.entries(row).filter(([,v])=>v!=null)) as Row),
        switches:fixed.map(r=>({id:r.id,enabled:r.enabled&&!off.includes(r.id)}))
      })}>Apply rule changes</Button>
      <Button onClick={()=>{set(undefined);disable([]);change(false)}}>Cancel changes</Button>
    </div>}
  </Disclosure>;
}
