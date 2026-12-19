import {Histogram} from "../components/charts/Histogram";
import "../components/analytics.css";
import { useRef, useState } from "react";
import { Button } from "../components/ui/Button";
import { Alert, Dialog, Disclosure, Field, Flag, Ledger } from "../components/ui/Controls";
import { PointStrip, dimensionNames, type StripReport } from "../components/ui/PointStrip";
import { StepBar } from "../components/ui/StepBar";
import { FileContext } from "../components/ui/FileContext";
import { useEvidence } from "../components/ui/useEvidence";
import "../components/ui/ui.css";
import "./system.css";

const palette = ["ink", "ink-2", "muted", "paper", "sheet", "wash", "rule", "edge", "red", "red-wash", "green", "mark", "mark-wash"];
const sizes = ["xs", "sm", "gap", "md", "lg", "xl", "section", "chapter"];
const read = (token: string) => getComputedStyle(document.documentElement).getPropertyValue("--" + token).trim();

const sample: StripReport = {
  overall_score: 96.89,
  dimensions: (["completeness","uniqueness","validity"] as const).map((dimension, i) => ({
    dimension, score: [97.86,95,97.44][i], effective_weight: [35.72,28.57,35.71][i],
    configured_weight: [25,20,25][i], status:"evaluated", summary:"Example",
    checked_count:20, failed_count:1, issues:[{column:null,message:"Example"}],
  })),
};

export default function System() {
  const [width, setWidth] = useState(122);
  const [weight, setWeight] = useState(600);
  const [step, setStep] = useState(2);
  const [checked, setChecked] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const evidence = useEvidence();
  return (
    <main className="container-page workspace system">
      <h1>Redline system</h1>
      <StepBar step={step} onStep={setStep} available={[true,true,true,false]} busy={false} />
      <section className="section flow">
        <h2>Score tuning</h2>
        <div className="actions">
          <label>Width <select value={width} onChange={event => setWidth(Number(event.target.value))}>
            {[105,122].map(n => <option key={n}>{n}</option>)}
          </select></label>
          <label>Weight <select value={weight} onChange={event => setWeight(Number(event.target.value))}>
            {[500,600,700].map(n => <option key={n}>{n}</option>)}
          </select></label>
        </div>
        <div className="flow specimens" style={{ fontStretch: width + "%", fontWeight: weight }}>
          <p className="numeral">96.89</p><p className="numeral">100.00</p>
        </div>
      </section>
      <section className="section flow">
        <h2>Distribution evidence</h2>
        <div className="analytics"><Histogram bins={[
          {low:1,high:2,count:3,right_closed:false},{low:2,high:3,count:7,right_closed:true}
        ]}/></div>
        <h2>Actions and controls</h2>
        <FileContext name="sales_orders.csv" rows={20} columns={7} />
        <div className="actions">
          <Button variant="primary" onClick={()=>dialog.current?.showModal()}>Open dialog</Button>
          <Button variant="secondary" onClick={()=>setChecked(!checked)}>Toggle selection</Button>
          <Button onClick={()=>setChecked(false)}>Clear selection</Button>
        </div>
        <div className="actions">
          <Button variant="primary" disabled>Unavailable</Button>
          <Button variant="secondary" busyLabel="Reading rows" />
          <Button disabled>Locked</Button>
        </div>
        <Dialog title="Dialog example" ref={dialog}><p>Use Escape or Close help.</p></Dialog>
        <Field id="sample" label="Business purpose" helper="Describe the use of this table." error="Enter a purpose.">
          <input id="sample" aria-invalid="true" aria-describedby="sample-hint sample-error"/>
        </Field>
        <label className="check-label" data-motion="m6">
          <input type="checkbox" checked={checked} onChange={event=>setChecked(event.target.checked)}/>
          <span className={checked?"chosen":""}><span className="strike">Missing email</span><Flag label="Finding" /></span>
        </label>
        <label className="check-label"><input type="radio" name="mode" defaultChecked/> Plan on this computer</label>
        <label>Weight<input type="range" /></label>
        <label>Weight in percent<input type="number" defaultValue={25}/></label>
        <label>Rules<textarea rows={2} /></label>
        <Alert kind="note">File saved on this computer.</Alert>
        <Alert kind="caution">Provisional. Confirm the column names.</Alert>
        <Alert kind="error" action={<Button onClick={()=>setStep(1)}>Choose a file</Button>}>The file could not be read.</Alert>
        <Disclosure title="Why"><p>There is no date column.</p></Disclosure>
      </section>
      <section className="section flow" {...evidence}>
        <h2>Point Strip</h2>
        <PointStrip report={sample} />
        <Ledger label="Example grades">
          <thead><tr><th>Dimension</th><th className="numeric">Score</th></tr></thead>
          <tbody>{sample.dimensions.map(d => <tr key={d.dimension} data-evidence={d.dimension}
            tabIndex={-1} id={"dimension-" + d.dimension}>
            <th>{dimensionNames[d.dimension]}</th><td className="number" data-label="Score">{d.score?.toFixed(2)}%</td>
          </tr>)}</tbody>
          <tfoot className="double-rule"><tr><th>Total</th><td className="number">96.89</td></tr></tfoot>
        </Ledger>
        <p className="hatch">Not assessed</p>
        <h3>Unreconciled example</h3>
        <PointStrip report={{...sample, overall_score:74}} />
      </section>
      <section className="section flow">
        <h2>Typography</h2>
        <p className="display">Grade your data before you trust it.</p>
        <p className="heading">Quality dashboard</p>
        <p className="title">Completeness</p>
        <p>Choose what to remove. Your original file and score stay unchanged.</p>
        <p className="detail">Weights are redistributed across assessed dimensions.</p>
        <p className="data">sales_orders.csv</p><p className="data-sm">0 50 100</p>
      </section>
      <section className="section flow">
        <h2>Colors</h2>
        <ul className="swatches">{palette.map(name => <li key={name}>
          <span style={{backgroundColor:"var(--" + name + ")"}}/>{name}<code>{read(name)}</code>
        </li>)}</ul>
      </section>
      <section className="section flow">
        <h2>Spacing and shape</h2>
        {sizes.map(size => <div key={size} className="actions">
          <span className="measure" style={{width:"var(--"+size+")"}}/>{size}<code>{read(size)}</code>
        </div>)}
        <p>{["none","control","dialog"].map(key => key + " " + read("radius-" + key)).join(", ")}</p>
      </section>
      <section className="section flow">
        <h2>Timing</h2>
        {["control","state","shift","fill","ease-out","ease-in-out"].map(key => <p key={key}>{key} <code>{read(key)}</code></p>)}
      </section>
    </main>
  );
}
