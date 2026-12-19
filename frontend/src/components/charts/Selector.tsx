import {useListExpansion} from "../useListExpansion";
import {Disclosure,Ledger} from "../ui/Controls";
import {Button} from "../ui/Button";

export function Selector({label,items,index,choose}:{label:string;items:string[];index:number;choose:(n:number)=>void}) {
  const view=useListExpansion(items.length,label.toLowerCase()+" entries");
  return <div className="flow">
    <label>{label}<select value={index} onChange={e=>choose(+e.target.value)}>
      {items.map((text,i)=><option key={i} value={i}>{text}</option>)}
    </select></label>
    <div className="actions">
      <Button disabled={!index} onClick={()=>choose(index-1)}>Previous {label.toLowerCase()}</Button>
      <Button disabled={index+1>=items.length} onClick={()=>choose(index+1)}>Next {label.toLowerCase()}</Button>
    </div>
    <output className="data">{items[index]}</output>
    {label!=="Run"&&<Disclosure title={label+" values"}>
      {view.toggle}
      <div {...view.listProps} role="region" aria-label={label+" values"}>
        <Ledger label={label+" ledger"}><tbody>{items.map((text,i)=>
          <tr key={i} className={"interactive"+(index===i?" selected":"")}>
            <th scope="row"><Button aria-pressed={index===i} onFocus={()=>choose(i)} onClick={()=>choose(i)}>
              <span className="data">{i+1} · {text}</span>
            </Button></th>
          </tr>)}</tbody></Ledger>
      </div>
    </Disclosure>}
  </div>;
}
export const selectMark=(set:(i:number)=>void,i:number)=>({
  onPointerEnter:()=>set(i),onClick:()=>set(i)
});
