import { useState } from "react";
import { OFFLINE_ENDPOINT, OFFLINE_MODEL_DIGEST, OFFLINE_MODEL_NAME, digestPrefix, type PlanningMode } from "../offline";
import type { ContextQuestionnaire, DatasetUploadResponse, FreshnessOption, HealthResponse } from "../types";
import { Button } from "./ui/Button";
import { Disclosure, Field, Ledger, RequestError } from "./ui/Controls";
import { providers } from "./Method";

import {TemplatePicker,type Choice} from "./TemplatePicker";
interface ContextStepProps {
  templateMode?:boolean;
  offlineMode?:boolean;
  offlineAvailable?:boolean;
  choice?:Choice;
  onTemplate?:()=>void;
  onModeChange?:(mode: PlanningMode)=>void;
  onRetryOffline?:()=>void;
  onCancelPlanning?:()=>void;
  onUseLocalBaseline?:()=>void;
  pick?:(c?:Choice)=>void;
  health?: HealthResponse | null;
  dataset: DatasetUploadResponse;
  questionnaire: ContextQuestionnaire;
  isPlanning: boolean;
  useCloud?: boolean;
  cloudAvailable?: boolean;
  onCloudChange?: (enabled: boolean) => void;
  contextChanged?: boolean;
  error: string | null;
  onChange: (next: ContextQuestionnaire) => void;
  onBack: () => void;
  onSubmit: () => void;
}

const BUSINESS_DOMAINS = [
  "Financial Reporting",
  "Supply Chain / Inventory",
  "Manufacturing / Operations",
  "HR / Payroll",
  "Sales / CRM",
  "ML / Analytics Training",
  "Other",
];

const FRESHNESS_OPTIONS: { value: FreshnessOption; label: string; hint: string }[] = [
  { value: "1_day", label: "Last 24 hours", hint: "Real-time / daily operational feed" },
  { value: "7_days", label: "Last 7 days", hint: "Weekly cadence" },
  { value: "30_days", label: "Last 30 days", hint: "Monthly reporting window" },
  { value: "90_days", label: "Last 90 days", hint: "Quarterly review cycle" },
  { value: "historical", label: "Historical / Not time-sensitive", hint: "Timeliness is excluded from the score" },
];


export default function ContextStep({
  templateMode,offlineMode=false,offlineAvailable=false,choice,onTemplate,onModeChange,onRetryOffline,onCancelPlanning,onUseLocalBaseline,pick,dataset, health, questionnaire, isPlanning, useCloud = false, cloudAvailable = false,
  onCloudChange, contextChanged = false, error, onChange, onBack, onSubmit,
}: ContextStepProps) {
  const [purposeError, setPurposeError] = useState<string | null>(null);
  const ready=!templateMode||(choice?.match.can_apply&&(!choice.match.type_changes.length||choice.ack));
  const isCompulsoryValid =
    questionnaire.business_domain.trim().length > 0 &&
    questionnaire.business_purpose.trim().length > 0;
  const selectMode = (mode: PlanningMode) => {
    if (onModeChange) {
      onModeChange(mode);
      return;
    }
    if (mode === "template") onTemplate?.();
    else onCloudChange?.(mode === "cloud");
  };

  // Sort columns so detected datetime columns appear first in the Date selector
  const dateSortedColumns = [...dataset.columns].sort((a, b) => {
    if (a.inferred_type === "datetime" && b.inferred_type !== "datetime") return -1;
    if (a.inferred_type !== "datetime" && b.inferred_type === "datetime") return 1;
    return a.name.localeCompare(b.name);
  });

  const handleDateColumnChange = (nextDateCol: string | null) => {
    if (!nextDateCol) {
      onChange({ ...questionnaire, date_column: null, freshness: "historical" });
    } else {
      onChange({
        ...questionnaire,
        date_column: nextDateCol,
        freshness: questionnaire.freshness === "historical" ? "30_days" : questionnaire.freshness,
      });
    }
  };


  const q = questionnaire;
  const optional = q.primary_key_column || q.date_column || q.critical_rules_notes;
  const [open, setOpen] = useState(Boolean(optional));

  return (
    <form className="context-form" onSubmit={event => {
      event.preventDefault();
      if (!isPlanning && ready && isCompulsoryValid) onSubmit();
    }}>
      <h1 tabIndex={-1}>Dataset context</h1>
      <fieldset disabled={isPlanning} data-testid="context-card">
        <legend className="sr-only">Scoring context</legend>
        <div className="grid-page context">
          <aside className="rail flow">
            <h2 className="title">Why we ask</h2>
            <p>{useCloud
              ? "The cloud planner uses your answers to suggest weights and checks. You can review them before scoring."
              : offlineMode
                ? "Offline AI runs on this computer via local Ollama with a pinned model and aggregate-only evidence. Review every proposed check before scoring."
                : "DataQ saves your purpose for reference. Local checks use standard weights, column types and names. Choose a key or date to check duplicates or freshness."}</p>
            <fieldset className="plan-mode">
              <legend className="title">Planning</legend>
              <label className="check-label">
                <input type="radio" name="planning" checked={!useCloud&&!templateMode&&!offlineMode} onChange={() => selectMode("local")}/>
                Plan on this computer
              </label>
              <label className="check-label">
                <input id="planning-mode" type="radio" name="planning" aria-describedby="mode-hint"
                  checked={useCloud&&!offlineMode&&!templateMode} disabled={!cloudAvailable} onChange={() => selectMode("cloud")}/>
                Plan with a cloud model
              </label>
              {offlineAvailable&&<label className="check-label">
                <input id="planning-mode-offline" type="radio" name="planning" aria-describedby="mode-hint"
                  checked={offlineMode&&!templateMode} onChange={() => selectMode("offline")}/>
                Plan offline with local Qwen3.5
              </label>}
              {dataset.profile_id&&onTemplate&&<label className="check-label">
                <input type="radio" name="planning" checked={!!templateMode} onChange={() => selectMode("template")}/>Use saved template
              </label>}
              {useCloud && <Ledger className="planner-data" label="Data shared with the planner">
                <tbody>
                  <tr><th scope="row">Sent</th><td><span className="data">{dataset.col_count.toLocaleString()}</span> column names,
                    their inferred types, null and unique counts and percentages, table size{" "}
                    (<span className="data">{dataset.row_count.toLocaleString()} rows, {dataset.col_count.toLocaleString()} columns</span>) and your answers.</td></tr>
                  <tr><th scope="row">Never sent</th><td>Cell values, previews, minimum and maximum values, file or worksheet names. Analytics, outliers, analyst rules, templates and history stay local.</td></tr>
                </tbody>
              </Ledger>}
              {offlineMode && <Ledger className="planner-data" label="Data sent to local Ollama">
                <tbody>
                  <tr><th scope="row">Pinned model</th><td><span className="data">{OFFLINE_MODEL_NAME}</span> (digest <span className="data offline-hash">{digestPrefix(OFFLINE_MODEL_DIGEST)}</span>; full pin shown at review).</td></tr>
                  <tr><th scope="row">Readiness</th><td>Configured on this server — model readiness is verified only when you request a draft.</td></tr>
                  <tr><th scope="row">Sent locally</th><td>Table size, column names, types, null/unique counts, bounded aggregate evidence (prefix sample up to 4,096 rows) and your answers to <span className="data">{OFFLINE_ENDPOINT}</span>.</td></tr>
                  <tr><th scope="row">Never sent</th><td>Raw rows, cell values, previews, min/max bounds, filenames, worksheet names, or cloud requests.</td></tr>
                  <tr><th scope="row">Limits</th><td>May take up to a few minutes. Structural warnings or oversized prompts stop before calling Ollama. Review and confirmation are required before scoring. No silent fallback.</td></tr>
                </tbody>
              </Ledger>}
              <p className="detail" id="mode-hint">
                {useCloud ? <>{providers(health) || "Gemini or Groq"} can plan these checks. Leave out private details. If DataQ detects sensitive patterns, it plans locally.</>
                  : offlineMode ? <>If local Ollama is unavailable, busy, unsafe, or returns no usable draft, DataQ stops with an error so you can retry or switch to the local baseline explicitly.</>
                  : <>Your answers stay on the computer running DataQ. {!cloudAvailable && "No cloud provider is configured. Planning runs locally."}</>}
              </p>
            </fieldset>
          </aside>
          <div className="work questions">
            {templateMode&&pick&&<TemplatePicker dataset={dataset} choice={choice} pick={pick}/>}
            <div className="split">
              <h2 className="title">Required</h2>
              <span role="status" className="detail">{isCompulsoryValid ? "Required fields complete" : "Two required fields"}</span>
            </div>
            <div className="question">
              <span aria-hidden="true" className="data">1</span>
              <div className="flow">
                <Field id="ctx-domain" label={<><span className="sr-only">1. </span>Business domain</>}>
                  <select id="ctx-domain" required value={q.business_domain} onChange={e => onChange({
                    ...q, business_domain:e.target.value, custom_business_domain:e.target.value === "Other" ? q.custom_business_domain : null,
                  })}>
                    <option value="">Select a domain</option>
                    {BUSINESS_DOMAINS.map(domain => <option key={domain}>{domain}</option>)}
                  </select>
                </Field>
                {q.business_domain === "Other" &&
                  <Field id="ctx-custom-domain" label="Specify business domain (optional)">
                    <input id="ctx-custom-domain" maxLength={200} value={q.custom_business_domain ?? ""}
                      onChange={e => onChange({...q, custom_business_domain:e.target.value || null})} placeholder="e.g. Utility operations"/>
                  </Field>}
                <Field id="ctx-purpose" label="Dataset purpose" helper="Describe the decision this table will support." error={purposeError ?? undefined}>
                  <input id="ctx-purpose" required maxLength={1000} value={q.business_purpose}
                    aria-invalid={!!purposeError} aria-describedby={purposeError ? "ctx-purpose-error" : "ctx-purpose-hint"}
                    onBlur={event => {
                      if (event.target.value && !event.target.value.trim()) setPurposeError("Describe how you use this dataset. Spaces alone won’t work.");
                    }}
                    onChange={e => { setPurposeError(null); onChange({...q, business_purpose:e.target.value}); }}
                    placeholder="e.g. Reconcile sales orders"/>
                </Field>
              </div>
            </div>
            <Disclosure className="optional" open={open && isCompulsoryValid}
              onToggle={event => setOpen(event.currentTarget.open)}
              disabled={!isCompulsoryValid || isPlanning}
              title={<span className="title">Optional questions</span>}>
              {open && isCompulsoryValid && <>
                <div className="question">
                  <span aria-hidden="true" className="data">2</span>
                  <Field id="ctx-pk" label="Primary key" helper="Choose the column that identifies a record, or compare entire rows for duplicates. Percentages show distinct values among populated entries.">
                    <select id="ctx-pk" aria-describedby="ctx-pk-hint" value={q.primary_key_column ?? ""}
                      onChange={event => onChange({...q, primary_key_column:event.target.value || null})}>
                      <option value="">Compare full rows</option>
                      {dataset.columns.map(col => <option key={col.name} value={col.name}>{col.name} ({col.unique_percentage.toFixed(0)}% distinct)</option>)}
                    </select>
                  </Field>
                </div>
                <div className="question">
                  <span aria-hidden="true" className="data">3</span>
                  <Field id="ctx-date" label="Date / timestamp column" helper="Choose a date to check how recent the records are. The default window is 30 days.">
                    <select id="ctx-date" aria-describedby="ctx-date-hint" value={q.date_column ?? ""}
                      onChange={event => handleDateColumnChange(event.target.value || null)}>
                      <option value="">Skip the timeliness check</option>
                      {dateSortedColumns.map(col => <option key={col.name} value={col.name}>{col.name} ({col.inferred_type})</option>)}
                    </select>
                  </Field>
                </div>
                <div className="question">
                  <span aria-hidden="true" className="data">4</span>
                  <Field id="ctx-freshness" label="Expected data freshness" helper={q.date_column
                    ? <>Check <strong className="data">{q.date_column}</strong> against the selected window. {FRESHNESS_OPTIONS.find(o => o.value === q.freshness)?.hint}.</>
                    : "To check freshness, select a date column in the previous question."}>
                    <select id="ctx-freshness" disabled={!q.date_column} value={q.freshness} aria-describedby="ctx-freshness-hint"
                      onChange={event=>onChange({...q,freshness:event.target.value as FreshnessOption})}>
                      {FRESHNESS_OPTIONS.map(opt=><option key={opt.value} value={opt.value}>{opt.label}</option>)}
                    </select>
                  </Field>
                </div>
                <div className="question">
                  <span aria-hidden="true" className="data">5</span>
                  <Field id="ctx-notes" label="Critical columns or business rules" helper={useCloud
                    ? "Describe expected formats or relationships. Leave out personal details."
                    : offlineMode
                      ? "Describe explicit formats, bounds, or allowed values for local Offline AI to verify. Leave out secrets."
                      : "Local mode saves these notes for reference. Only cloud planning can suggest checks from them."}>
                    <textarea id="ctx-notes" rows={3} maxLength={2000} value={q.critical_rules_notes ?? ""} aria-describedby="ctx-notes-hint"
                      onChange={event=>onChange({...q, critical_rules_notes:event.target.value || null})}
                      placeholder="For example, the ship date must be on or after the order date."/>
                  </Field>
                </div>
              </>}
            </Disclosure>
            {!open && <p className="detail optional-summary">{optional
              ? <>Record key <span className="data">{q.primary_key_column ?? "Full rows"}</span>. Date <span className="data">{q.date_column ?? "None"}</span>. {q.critical_rules_notes ? "Notes added." : ""}</>
              : "Add a record key, date or business rules."}</p>}
          </div>
        </div>
      </fieldset>
      {contextChanged && <p role="status" className="detail">Your answers or planning mode changed. Generate a new blueprint to continue.</p>}
      {error && <>
        <RequestError message={error}>Review your answers and try again.</RequestError>
        {offlineMode && <div className="offline-recovery">
          {onRetryOffline && <Button variant="secondary" disabled={isPlanning||!isCompulsoryValid} onClick={onRetryOffline}>Retry offline AI</Button>}
          {onUseLocalBaseline && <Button variant="secondary" disabled={isPlanning} onClick={onUseLocalBaseline}>Switch to local baseline</Button>}
        </div>}
      </>}
      <div className="split step-actions">
        <Button onClick={onBack} disabled={isPlanning}>Back to profile</Button>
        <div className="action-dock">
          {isPlanning && offlineMode && onCancelPlanning && (
            <Button variant="secondary" onClick={onCancelPlanning}>Cancel request</Button>
          )}
          {!isCompulsoryValid && <p id="context-reason" className="detail">Choose a domain and enter a purpose to continue.</p>}
          <Button variant="primary" type="submit" disabled={!isCompulsoryValid||!ready||isPlanning} aria-describedby={isCompulsoryValid ? undefined : "context-reason"}
            busyLabel={isPlanning ? (offlineMode ? "Planning locally…" : "Creating blueprint…") : undefined}>{templateMode?"Apply template":offlineMode?"Generate offline AI blueprint":useCloud ? "Generate AI scoring blueprint" : "Generate local blueprint"}</Button>
        </div>
      </div>
    </form>
  );
}
