import { useLayoutEffect, useRef, useState } from "react";
import { Check } from "lucide-react";
import type { HealthResponse } from "../types";
import { Disclosure, Ledger } from "./ui/Controls";
import { dimensionNames, EmptyStrip } from "./ui/PointStrip";
import { FileContext } from "./ui/FileContext";

// Mirrors build_prompt_payload in backend/llm_service.py. The contract test reads the
// Python function directly, so a change to its allowlist requires a copy review.
export const sharedFields = {
  dataset_summary: ["row_count", "col_count"],
  columns: ["name", "inferred_type", "null_count", "null_percentage", "unique_count", "unique_percentage"],
  questionnaire: ["business_domain", "custom_business_domain", "business_purpose", "primary_key_column",
    "date_column", "freshness", "critical_rules_notes"],
} as const;

const dataRows = [
  ["Cell values and rows", false],
  ["Previews, minimum and maximum values", false],
  ["Row and column counts", true],
  ["Column names and inferred types", true],
  ["Null and unique counts and percentages", true],
  ["Your context answers", true],
  ["Scores, findings and the cleaned copy", false, "Computed here"],
  ["Analytics, outliers, analyst rules, templates and history", false, "Stays here"],
] as const;

// Keep these descriptions aligned with the checks and N/A paths in backend/scoring.py.
const dimensions = [
  ["completeness", "Which cells have a value?", "The table has cells to check."],
  ["uniqueness", "Are keys or entire rows repeated?", "The table has rows. With a key, only populated keys count."],
  ["validity", "Do values match the expected format?", "An approved format or an automatic numeric or date check has values to test."],
  ["timeliness", "Are records recent enough?", "You choose a date and a freshness window, and the column has usable dates."],
  ["consistency", "Do related columns agree?", "An enabled comparison has populated pairs to check."],
  ["accuracy", "Do values meet the approved constraints?", "An enabled range or allowed-values rule has populated values to check."],
] as const;

export function providers(health?: HealthResponse | null) {
  return [health?.gemini_configured && "Gemini", health?.groq_configured && "Groq"].filter(Boolean).join(" or ");
}

export function PrivacyLedger({ health }: { health?: HealthResponse | null }) {
  const configured = providers(health);
  return <>
    <Ledger label="What leaves this computer" className="privacy-ledger">
      <thead><tr><th scope="col">Data</th><th scope="col">Stays on this computer</th>
        <th scope="col">Sent to a cloud planner (only if you turn it on)</th></tr></thead>
      <tbody>{dataRows.map(([label, sent, location]) => <tr key={label}>
        <th scope="row">{label}</th>
        <td data-label="On this computer"><span className="privacy-value"><Check size={16} aria-hidden="true"/>{location ?? "Stays here"}</span></td>
        <td data-label="Cloud planning on"><span className="privacy-value">
          {sent ? <><Check size={16} aria-hidden="true"/>Sent</> : <><span aria-hidden="true">–</span> Never sent</>}
        </span></td>
      </tr>)}</tbody>
    </Ledger>
    <p className="detail">{configured ? configured + " can propose your blueprint. " : health ? "No cloud provider is configured. " : ""}
      If sensitive patterns are detected, or no provider answers, DataQ plans on this computer.</p>
    {health?.offline_ai_enabled && <p className="detail">
      Optional Offline AI is enabled on this server using pinned local model <span className="data">qwen3.5:4b-q4_K_M</span> at <span className="data">http://127.0.0.1:11434</span>. It sends only metadata and bounded aggregate counts locally, never raw rows or cloud requests.
    </p>}
  </>;
}

export function DimensionDefinitions() {
  return <Ledger label="Six quality dimensions" className="definitions">
    <thead><tr><th scope="col">Dimension</th><th scope="col">What it asks</th><th scope="col">Assessed when</th></tr></thead>
    <tbody>{dimensions.map(([key, question, condition]) => <tr key={key}>
      <th scope="row">{dimensionNames[key]}</th><td data-label="What it asks">{question}</td>
      <td data-label="Assessed when">{condition}</td>
    </tr>)}</tbody>
  </Ledger>;
}

export function HelpContent({health, unavailable}: { health:HealthResponse|null; unavailable:boolean }) {
  return <>
    <ol className="help-steps">
      <li><strong>Upload a dataset.</strong> Choose CSV, Excel (XLSX or XLS), delimited TXT, flat JSON or XML, or Parquet up to 50 MiB. Check the sheet and column labels.</li>
      <li><strong>Add context.</strong> Choose a domain and describe your goal. Add a key or date to check duplicates or freshness.</li>
      <li><strong>Review the blueprint.</strong> Choose which rules to run and set weights that add up to 100%.</li>
      <li><strong>Read the dashboard.</strong> Open a dimension to see findings. Select fixes, compare the scores and download a cleaned copy.</li>
    </ol>
    <section className="flow"><h3>Cleaned file formats</h3>
      <p>XLS downloads use XLSX. TXT, JSON, XML and Parquet downloads use CSV. The download contains the retained flat table. CSV exports flatten JSON and XML, express Parquet values as text and write nulls as empty fields. Workbook downloads contain values from one worksheet.</p>
      <p>Import CSV columns as text to keep leading zeros and avoid running formulas.</p>
    </section>
    <section className="flow">
      <h3>Data and privacy</h3>
      <p>Files and results are stored on this computer and stay there after you start over. Scoring and cleaning always run locally.</p>
      <PrivacyLedger health={health}/>
      {(unavailable || !health || providers(health)) && <p className="detail">
        {unavailable ? "Start the DataQ server and refresh the page." : !health ? "Checking connection…" :
          "Configured models include " + [health.gemini_configured && health.gemini_model, health.groq_configured && health.groq_model].filter(Boolean).join(", ") + "."}
      </p>}
    </section>
    <section className="flow"><h3>Six quality dimensions</h3><DimensionDefinitions/></section>
  </>;
}

const steps = [
  ["Upload", "Your file is read on this computer. DataQ records a SHA-256 fingerprint to check for changes."],
  ["Context", "Answer a few questions about what the data is for. Choose a key to check for duplicates."],
  ["Blueprint", "Review the weights and rules before anything runs. Choose the checks to include."],
  ["Dashboard", "Python and Pandas run every check on every row. The model never produces a score."],
];

function MethodExample({ step }: { step: number }) {
  return <figure className="method-example" aria-hidden="true">
    <figcaption className="detail">Example</figcaption>
    {step === 0 && <>
      <FileContext name="sales_orders.csv"/>
      <span className="data">SHA-256 fd7d30fe1826…ae75a78c</span>
    </>}
    {step === 1 && <div className="question-example">
      <span>Business domain</span><span>Dataset purpose</span><span>Primary key</span>
    </div>}
    {step === 2 && <div className="weight-bar">
      {[3, 2, 3, 1, 1, 1].map((size, i) =>
        <span key={i} style={{flexGrow:size}} className={i > 2 ? "weight-fill hatch" : "weight-fill"}/>)}
    </div>}
    {step === 3 && <EmptyStrip/>}
  </figure>;
}

export function MethodBands({health}: {health?:HealthResponse|null}) {
  const root = useRef<HTMLDivElement>(null);
  const [narrow, setNarrow] = useState(false);
  useLayoutEffect(() => {
    const element = root.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    // Read the app's container-query result, including after text resizing.
    const adapt = () => setNarrow(getComputedStyle(element).getPropertyValue("--fold-method").trim() === "1");
    const observer = new ResizeObserver(adapt);
    observer.observe(element);
    adapt();
    return () => observer.disconnect();
  }, []);
  const bands = <>
    <section className="chapter">
      <h2>How a grade is built</h2>
      <ol className="method-steps">
        {steps.map(([name, text], i) => <li key={name}>
          <div>
            <h3><span className="data">{i+1}</span>{name}</h3>
            <p>{text}</p>
          </div>
          {!narrow && <MethodExample step={i}/>}
        </li>)}
      </ol>
    </section>
    <section className="chapter flow"><h2>What leaves this computer</h2><PrivacyLedger health={health}/></section>
    <section className="chapter flow"><h2>Six quality dimensions</h2><DimensionDefinitions/></section>
  </>;
  return <div ref={root} className="method">
    {narrow ? <Disclosure title="How it works">{bands}</Disclosure> : bands}
  </div>;
}
