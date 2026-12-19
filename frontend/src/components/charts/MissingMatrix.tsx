import {useId,useState} from "react";
import type {AnalyticsPage} from "../../types";
import {Selector} from "./Selector";

export function MissingMatrix({page:p,column,choose}:{page:AnalyticsPage;column:number;choose:(i:number)=>void}) {
  const id=useId().replace(/:/g,"");
  const [band,set]=useState(0);
  const width=320/p.columns.length;
  const height=256/p.bands.length;
  return <figure><figcaption>Missing values · blank means complete. Hatching increases above 0%, 25% and 75%.</figcaption>
    <Selector label="Row band" index={band} choose={set} items={p.bands.map((b,i)=>
      "Rows "+b.first_row+"–"+b.last_row+" · "+p.missing_counts[column][i]+" missing of "+(b.last_row-b.first_row+1))}/>
    <svg viewBox="0 0 320 256" role="img" aria-label="Missing fraction by column and row band">
      <defs>{[8,4,2].map(step=><pattern key={step} id={id+step} width={step} height={step} patternUnits="userSpaceOnUse">
        <path d={"M0 "+step+"L"+step+" 0"} stroke="currentColor"/>
      </pattern>)}</defs>
      {p.missing_counts.map((counts,i)=>counts.map((count,j)=>{
        const ratio=count/(p.bands[j].last_row-p.bands[j].first_row+1);
        const pick=()=>{choose(i);set(j)};
        const selected=i===column&&j===band;
        return <rect key={i+"-"+j} x={i*width} y={j*height} width={width} height={height}
          onPointerEnter={pick} onClick={pick} stroke={selected?"currentColor":"var(--rule)"} strokeWidth={selected?2:0.5}
          fill={ratio?"url(#"+id+(ratio>.75?2:ratio>.25?4:8)+")":selected?"var(--mark-wash)":"var(--sheet)"}/>;
      }))}
    </svg></figure>;
}
