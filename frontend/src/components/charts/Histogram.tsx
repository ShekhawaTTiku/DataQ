import {useState} from "react";
import type {NumericSummary} from "../../types";
import {Selector,selectMark} from "./Selector";

export function Histogram({bins}:{bins:NumericSummary["bins"]}) {
  const [index,set]=useState(0);
  const max=Math.max(1,...bins.map(b=>b.count));
  const width=320/bins.length;
  return <figure><figcaption>Histogram · finite observations per interval</figcaption>
    <Selector label="Bin" index={index} choose={set}
      items={bins.map(b=>"["+b.low+", "+b.high+(b.right_closed?"]":")")+" · "+b.count)}/>
    <svg viewBox="0 0 320 100" role="img" aria-label="Frequency by interval">
      {bins.map((bin,i)=><g key={i} {...selectMark(set,i)}>
        <rect x={i*width} width={width} height="100" fill={i===index?"var(--mark-wash)":"var(--sheet)"}/>
        <rect x={i*width+1} y={100-100*bin.count/max} width={width-2} height={100*bin.count/max}/>
      </g>)}
    </svg></figure>;
}
