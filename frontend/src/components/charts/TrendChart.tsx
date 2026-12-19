import type {RunSummary,DimensionKey} from "../../types";
import {Selector,selectMark} from "./Selector";

export function TrendChart({items,dimension,index,choose}:{items:RunSummary[];dimension:DimensionKey;index:number;choose:(v:number)=>void}){
  const times=items.map(r=>Date.parse(r.created_at));
  const span=times[times.length-1]-times[0];
  const x=(i:number)=>span?8+304*(times[i]-times[0])/span:160;
  const score=(r:RunSummary)=>r.dimensions.find(d=>d.dimension===dimension&&d.status==="evaluated")?.score;
  return <figure className="trend-plot">
    <figcaption>{items.length===1?"One run. ":""}Overall (circles) and {dimension} (squares) · 0 to 100, UTC. Gaps indicate missing scores or a configuration break.</figcaption>
    <Selector label="Run" items={items.map(r=>r.created_at+" · "+r.overall_score.toFixed(2)+" / "+(score(r)?.toFixed(2)??"N/A"))} index={index} choose={choose}/>
    {times.every(Number.isFinite)&&<svg viewBox="0 0 320 236" role="img" aria-label="Overall and selected dimension scores over time">
      {[false,true].map(second=>{
        const y=(n:number)=>(second?226:108)-n;
        const value=(r:RunSummary)=>second?score(r):r.overall_score;
        return <g key={String(second)} stroke="var(--ink)">
          <path d={"M8 "+y(100)+"v100h304"} fill="none"/>
          {items.map((r,i)=>{
            const n=value(r),prev=i?value(items[i-1]):null;
            if(n==null)return null;
            return <g key={r.run_id} {...selectMark(choose,i)}>
              {prev!=null&&r.comparison_hash&&items[i-1].comparison_hash===r.comparison_hash&&
                <line x1={x(i-1)} x2={x(i)} y1={y(prev)} y2={y(n)}/>}
              {i===index&&<circle cx={x(i)} cy={y(n)} r="7" fill="var(--mark-wash)"/>}
              {second?<rect x={x(i)-3} y={y(n)-3} width="6" height="6"/>:<circle cx={x(i)} cy={y(n)} r="3"/>}
            </g>;
          })}
        </g>;
      })}
    </svg>}
  </figure>;
}
