import {useState} from "react";
import type {NumericSummary} from "../../types";
import {Selector,selectMark} from "./Selector";

export function BoxPlot({data:d}:{data:NumericSummary}) {
  const [index,set]=useState(2);
  const min=d.min!,max=d.max!,scale=Math.max(Math.abs(min),Math.abs(max))||1;
  const x=(v:number)=>min===max?160:8+304*(v/scale-min/scale)/(max/scale-min/scale);
  const points=[d.whisker_low??min,d.p25!,d.median!,d.p75!,d.whisker_high??max,...d.outliers.map(p=>p.value)];
  const labels=["Lower whisker","Q1","Median","Q3","Upper whisker",...d.outliers.map(p=>"Candidate × "+p.count)];
  const [a,b,,c,e]=points.map(x);
  return <figure><figcaption>Box plot · observed whiskers and {d.outliers_truncated?"32 extreme":"all"} IQR candidates</figcaption>
    <Selector label="Statistic" items={points.map((v,i)=>labels[i]+" · "+v)} index={index} choose={set}/>
    {points.every(v=>Number.isFinite(x(v))) && <svg viewBox="0 0 320 60" role="img" aria-label="Interquartile range and median" stroke="currentColor">
      <path d={"M"+a+" 30H"+e}/><rect x={b} y="14" width={c-b} height="32" fill="var(--sheet)"/>
      {points.map((v,i)=><g key={i} {...selectMark(set,i)} strokeWidth={i===index?3:1}>
        {i<5?<line x1={x(v)} x2={x(v)} y1="12" y2="48"/>:<circle cx={x(v)} cy="30" r="4" fill="var(--sheet)"/>}
      </g>)}
    </svg>}</figure>;
}
