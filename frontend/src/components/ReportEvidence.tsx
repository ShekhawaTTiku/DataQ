import {formatOfflineStatus} from "../offline";
import {ReportExport} from "./ReportExport";
import {SaveTemplate} from "./SaveTemplate";
import {ruleLabel} from "./BlueprintStep";
import { AnalyticsPanel } from "./AnalyticsPanel";
import { runPath } from "../api";
import { Fragment, useEffect, useRef, useState } from "react";
import { Check, ChevronRight } from "lucide-react";
import CleaningPanel from "./CleaningPanel";
import ColumnFilter, { useColumnFilter } from "./ColumnFilter";
import { useListExpansion } from "./useListExpansion";
import { findingText } from "../display";
import { Button } from "./ui/Button";
import { Alert, Disclosure, Flag, Ledger } from "./ui/Controls";
import { FileContext } from "./ui/FileContext";
import { PointStrip, dimensionNames, isAssessed } from "./ui/PointStrip";
import { useEvidence } from "./ui/useEvidence";
import { useVerdict } from "./ui/motion";
import type { DatasetUploadResponse, DimensionResult, QualityReportResponse } from "../types";

interface DashboardStepProps {
  saved?:boolean;
  dataset: DatasetUploadResponse;
  original: QualityReportResponse;
  cleaned: QualityReportResponse | null;
  onCleaned: (report: QualityReportResponse | null) => void | Promise<void>;
  busy: boolean;
  onBusy: (busy: boolean) => void;
  onBackToBlueprint: () => void;
  onAnalyzeNew: () => void;
}


export default function ReportEvidence({
  saved=false,
  dataset, original, cleaned, onCleaned, busy, onBusy, onBackToBlueprint, onAnalyzeNew,
}: DashboardStepProps) {
  const prefix=saved?"saved-":"";
  const summary = useRef<HTMLHeadingElement>(null);
  const previousRun = useRef(cleaned?.run_id);
  const dashboard = useRef<HTMLDivElement>(null);
  const report = cleaned ?? original;
  const config = report.approved_config;
  const copy = config?.cleaning;
  const issues = report.dimensions.filter(d => d.issues.length > 0);
  const count = issues.reduce((sum,d) => sum + d.issues.length, 0);
  const canClean = !saved && !copy && !!config && issues.some(d => d.issues.some(issue => issue.fix));
  const warnings = config?.warnings ?? dataset.warnings ?? [];
  const positive = report.health_status === "Excellent" || report.health_status === "Good";
  const clear = !count && !report.dimensions.some(d => d.failed_count > 0) && positive;
  const evidence = useEvidence();
  useVerdict(dashboard, report.run_id, !!copy);

  function showCleaning() {
    const target = dashboard.current?.querySelector<HTMLElement>("#cleaning");
    target?.focus({ preventScroll: true });
    target?.scrollIntoView?.({ block: "start" });
  }

  useEffect(() => {
    if (previousRun.current !== cleaned?.run_id) {
      if (cleaned) summary.current?.focus({ preventScroll: true });
      else showCleaning();
      previousRun.current = cleaned?.run_id;
    }
  }, [cleaned]);

  return (
    <div className="dashboard" ref={dashboard} {...evidence}>
      <div className="split results-top">
        {saved&&report.run_summary?.row_count==null?<p>{dataset.filename} · Row count unavailable</p>:<FileContext name={copy?.filename ?? dataset.filename} rows={copy?.remaining_rows ?? dataset.row_count}
          columns={copy?.remaining_columns ?? dataset.col_count} sheet={dataset.selected_sheet ?? dataset.sheet_name} />}
        {!saved&&<div className="actions dashboard-actions">
          {!copy && <Button variant="secondary" onClick={onBackToBlueprint} disabled={busy}
            aria-label="Adjust blueprint and re-score">Adjust blueprint</Button>}
          <Button onClick={onAnalyzeNew} disabled={busy} aria-label="Analyze new dataset">New dataset</Button>
        </div>}
      </div>
      {!saved&&<h1 tabIndex={-1} ref={summary}>Quality dashboard</h1>}
      {warnings.length > 0 && <Alert kind="caution">
        <strong>Provisional grade.</strong> Check for shifted column labels before using these results.
      </Alert>}

      <section className={"assessment" + (clear ? " is-clear" : "")} aria-label="Quality assessment"
        data-motion={copy ? "m7" : "m5"}>
        <div className="verdict">
          <div>
            <h2 className="score-label">{copy ? "Cleaned quality score" : "Overall quality score"}</h2>
            <div className={"score-value" + (copy ? " final-score" : "")}>
              <b className="numeral">{report.overall_score.toFixed(2)}</b>
              <span className="title"><span className="sr-only">out of </span><span aria-hidden="true">/</span>100</span>
            </div>
          </div>
          <div className="score-story">
            {copy && <p className="original-score">
              <span className="strike done">Original score <span className="data">{copy.original_score.toFixed(2)}</span></span>
            </p>}
            <strong className="rating title" data-rating={report.health_status}>
              {positive && <Check aria-hidden="true" size={22} />}
              {report.health_status}{!positive && <Flag/>}
            </strong>
            <div className="finding-count">
              <p>{count ? <><span className="data">{count}</span> {count === 1 ? "finding" : "findings"} across{" "}
                <span className="data">{issues.length}</span> {issues.length === 1 ? "dimension" : "dimensions"}.</> :
                <>No findings across <span className="data">{report.dimensions.filter(isAssessed).length}</span> assessed dimensions.</>}</p>
              {canClean && <Button disabled={busy} onClick={showCleaning} aria-controls="cleaning">Review fixes</Button>}
            </div>
            {copy && <div className="finding-count">
              <p>Kept <span className="data">{copy.remaining_rows.toLocaleString()} of {copy.original_rows.toLocaleString()}</span> rows.</p>
              {!saved&&<Button disabled={busy} onClick={showCleaning} aria-controls="cleaning">Review changes</Button>}
            </div>}
          </div>
        </div>
        <PointStrip link={!saved} report={report} previous={copy ? original : undefined}/>
        <Dimensions prefix={prefix} key={report.run_id} report={report} original={original}/>
      </section>

      {!saved&&<div className="section clean-section">
        <CleaningPanel original={original} cleaned={cleaned} rowCount={dataset.row_count} columnCount={dataset.col_count}
          busy={busy} onBusy={onBusy} onCleaned={onCleaned} onAdjust={onBackToBlueprint}/>
      </div>}
      <ReportExport key={"export-"+report.run_id} report={report} busy={busy} onBusy={onBusy}/>
      {config && (
        <Disclosure title="Saved run settings" className="section settings" key={"settings-" + report.run_id}>
            <dl>
              <div><dt>Planning</dt>
                <dd className="data">{report.provider_used === "default_fallback" ? "Local baseline" : report.provider_used === "ollama" ? `Offline AI · ${report.model_used}` : report.model_used}</dd></div>
              {config.evidence?.offline_provenance && <>
                <div><dt>Model digest</dt><dd className="data">{config.evidence.offline_provenance.model_digest}</dd></div>
                <div><dt>Review fingerprint</dt><dd className="data">{config.evidence.offline_provenance.review_fingerprint}</dd></div>
                <div><dt>Offline versions</dt><dd className="data">
                  {config.evidence.offline_provenance.prompt_version}
                  {config.evidence.offline_provenance.correction_prompt_version ? ` / ${config.evidence.offline_provenance.correction_prompt_version}` : ""}
                  {` / ${config.evidence.offline_provenance.catalogue_version} / ${config.evidence.offline_provenance.evidence_version}`}
                </dd></div>
                <div><dt>Offline verification</dt><dd>
                  {formatOfflineStatus(config.evidence.offline_provenance.final_status)} · retries {config.evidence.offline_provenance.retry_count} · corrections {config.evidence.offline_provenance.correction_count} · excluded {config.evidence.offline_provenance.excluded_count} · unresolved {config.evidence.offline_provenance.unresolved_issue_count}
                </dd></div>
              </>}
              <div><dt>Source</dt><dd className="data">{config.filename} {config.selected_sheet}</dd></div>
              <div><dt>Scoring reference</dt>
                <dd className="data">{new Date(config.reference_utc).toUTCString()} (v{config.scoring_version})</dd></div>
              <div><dt>Primary key</dt>
                <dd className="data">{config.questionnaire.primary_key_column ?? "Full rows"}</dd></div>
              <div><dt>Freshness</dt>
                <dd className="data">{config.questionnaire.date_column ?? "No date selected"} ({config.questionnaire.freshness.replace("_", " ")})</dd></div>
              <div><dt>Dataset ID</dt><dd className="data">{report.dataset_id}</dd></div>
              <div><dt>Run ID</dt><dd className="data">{report.run_id}</dd></div>
              {copy && <div><dt>Original run ID</dt><dd className="data">{copy.source_run_id}</dd></div>}
              <div><dt>Source file SHA-256</dt>
                <dd className="data">{config.file_sha256}</dd></div>
            </dl>
            {config.evidence?.template&&<p>Template · {config.evidence.template.name} v{config.evidence.template.version}</p>}
            {!saved&&<SaveTemplate report={original} busy={busy} onBusy={onBusy}/>}
            <h3>Rule decisions</h3>
            {!config.rules.validity_checks.some(rule => rule.enabled) && (
              <p>Automatic type checks apply to numeric and date columns.</p>
            )}
            <ul>
              {[...config.rules.validity_checks, ...config.rules.consistency_rules, ...config.rules.accuracy_rules]
                .map(rule => (
                  <li key={rule.id}>
                    <strong className={rule.enabled ? "enabled" : "disabled"}>
                      {rule.enabled ? "Enabled" : "Disabled"}
                    </strong>{" "}{rule.description} · {ruleLabel(rule)}
                  </li>
                ))}
            </ul>
        </Disclosure>
      )}
      <ColumnDiagnostics prefix={prefix} key={report.run_id} report={report} />
      {report.run_summary?.analytics_available && <AnalyticsPanel key={"analytics-"+report.run_id} path={runPath(report)}/>}
    </div>
  );
}

function Dimensions({ prefix,report, original }: {prefix:string;report: QualityReportResponse; original: QualityReportResponse}) {
  const [expanded, setExpanded] = useState<Record<string,boolean>>({});
  const assessed = report.dimensions.filter(isAssessed);
  const skipped = report.dimensions.filter(d => !isAssessed(d));
  return <>
    <Ledger label="Dimension scores" className="dimension-ledger">
      <thead><tr><th scope="col">Dimension</th><th className="numeric" scope="col">Score</th>
        <th className="numeric" scope="col">Effective weight</th><th scope="col" className="numeric">Findings</th></tr></thead>
      <tbody>
        {assessed.map(d => {
          const key = d.dimension;
          const previous = original.dimensions.find(row => row.dimension === key);
          const before = previous?.score;
          const resolved = !!previous?.issues.length && !d.issues.length;
          const detail = prefix+"evidence-" + key;
          const open = !!expanded[key];
          return <Fragment key={key}>
            <tr className="interactive dimension-row" data-evidence={key}>
              <th scope="row">
                <Button className="dimension" id={prefix+"dimension-" + key} aria-expanded={open} aria-controls={open ? detail : undefined}
                  onClick={() => setExpanded({...expanded, [key]: !open})}>
                  <ChevronRight size={16} aria-hidden="true"/>{dimensionNames[key]}
                </Button>
              </th>
              <td data-label="Score" className="numeric"><strong className="number">{d.score.toFixed(2)}%</strong></td>
              <td data-label="Effective weight" className="numeric"><span className="number">{d.effective_weight.toFixed(2)}%</span></td>
              <td data-label="Findings" className="numeric"><span className="finding-number number" data-resolved={resolved || undefined}>{d.issues.length}{!!d.issues.length && <Flag/>}</span></td>
            </tr>
            {open && <tr className="dimension-detail" data-evidence={key}>
              <td colSpan={4} id={detail}><Evidence d={d} before={before} hasNA={!!skipped.length}/></td>
            </tr>}
          </Fragment>;
        })}
      </tbody>
    </Ledger>
    {!!skipped.length && <Disclosure className="unassessed"
      title={<><span>Not assessed: {skipped.map(d => dimensionNames[d.dimension]).join(", ")}.</span><span className="why">Why</span></>}>
      <dl>{skipped.map(d => <div key={d.dimension}>
        <dt>{dimensionNames[d.dimension]} <span className="data">N/A</span></dt>
        <dd><Evidence d={d} hasNA before={original.dimensions.find(row=>row.dimension===d.dimension)?.score}/></dd>
      </div>)}</dl>
    </Disclosure>}
    <p className="detail score-note">{skipped.length ? "Weights are redistributed across assessed dimensions." :
      "Expand a row to see the checks, weights and findings."}{" "}
      <span className="data">{assessed.length} of {report.dimensions.length}</span> dimensions assessed.
    </p>
  </>;
}

function Evidence({d, before, hasNA}: {d:DimensionResult; before?:number|null; hasNA:boolean}) {
  return <div className="evidence flow">
    <p>{findingText(d.summary)}</p>
    {before !== undefined && before !== d.score && <p>Original score <span className="number">{before == null ? "N/A" : before.toFixed(2) + "%"}</span></p>}
    <p>Configured weight <span className="number">{d.configured_weight.toFixed(2)}%</span>. Effective weight{" "}
      <span className="number">{d.effective_weight.toFixed(2)}%</span>.</p>
    {hasNA && isAssessed(d) && <p>Only assessed dimensions share the weight of checks that could not run.</p>}
    {isAssessed(d) && <p><span className="number">{d.checked_count.toLocaleString()}</span> checked,{" "}
      <span className="number">{d.failed_count.toLocaleString()}</span> failed.</p>}
    {d.dimension === "completeness" && <p>Includes optional fields and unfinished workflow steps.</p>}
    {d.dimension === "accuracy" && isAssessed(d) && <p>Checks approved ranges and categories. External records are not verified.</p>}
    {d.issues.length > 0 && <ul>{d.issues.map((issue,i) => <li key={issue.fix?.id ?? i}>
      {issue.column && <strong className="data">{issue.column} </strong>}{findingText(issue.message)}
    </li>)}</ul>}
  </div>;
}

function ColumnDiagnostics({ prefix,report }: { prefix:string;report: QualityReportResponse }) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const { controls, matches } = useColumnFilter();
  const columns = report.column_diagnostics.filter(col => matches(col.name, col.issue_count > 0));
  const view = useListExpansion(columns.length, "columns");
  return (
    <section className="section diagnostics" aria-labelledby={prefix+"diagnostics-title"}>
      <h2 id={prefix+"diagnostics-title"}>Column health &amp; diagnostics</h2>
      <p className="detail">Each issue is a finding. Open its details to see how many values it affects.</p>
      {report.column_diagnostics.length ? <ColumnFilter {...controls} flagLabel="Show only columns with issues"
        count={columns.length} total={report.column_diagnostics.length} /> :
        <Alert kind="note">This score has no column diagnostics. Score the file again to review each column.</Alert>}
      {view.toggle}
      {!!columns.length && <div role="region" aria-label="Column diagnostics" {...view.listProps}>
        <Ledger label="Findings by column">
          <thead><tr>
            <th scope="col">Column</th><th scope="col">Type</th><th scope="col" className="numeric">Missing</th>
            <th scope="col" className="numeric">Distinct</th><th scope="col" className="numeric">Issues</th><th scope="col">Details</th>
          </tr></thead>
          <tbody>
            {columns.map((col,i) => {
              const open = expanded[col.name] === true;
              return <Fragment key={col.name}>
                <tr className={col.issue_count ? "interactive" : undefined}>
                  <th className="data" scope="row">{col.name}</th>
                  <td data-label="Type">{col.inferred_type}</td>
                  <td data-label="Missing" className="numeric"><span className="number">{col.null_percentage.toFixed(2)}%</span></td>
                  <td data-label="Distinct" className="numeric"><span className="number">{col.unique_percentage.toFixed(2)}%</span></td>
                  <td data-label="Issues" className="numeric">
                    <span className="number">{col.issue_count}{!!col.issue_count && <Flag/>}</span>
                  </td>
                  <td>
                    {!col.issue_count ? <span className="detail">No issues found</span> : (
                      <Button aria-expanded={open} aria-controls={open ? prefix+"findings-" + i : undefined}
                        onClick={() => setExpanded({ ...expanded, [col.name]: !open })}>
                        <ChevronRight size={16} aria-hidden="true" />{open ? "Hide details" : "View details"}
                        <span className="sr-only">for {col.name}</span>
                      </Button>
                    )}
                  </td>
                </tr>
                {open && <tr className="dimension-detail"><td colSpan={6} id={prefix+"findings-" + i}>
                  <ul>{col.issues.map((message,j) => <li key={j}>{findingText(message)}</li>)}</ul>
                </td></tr>}
              </Fragment>;
            })}
          </tbody>
        </Ledger>
      </div>}
    </section>
  );
}
