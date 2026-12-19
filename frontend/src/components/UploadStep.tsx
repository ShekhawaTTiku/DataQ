import { AnalyticsPanel } from "./AnalyticsPanel";
import { datasetPath } from "../api";
import { useEffect, useRef, useState } from "react";
import { Upload } from "lucide-react";
import type { ColumnProfile, DatasetUploadResponse, HealthResponse } from "../types";
import { count, tableSize } from "../display";
import ColumnFilter, { useColumnFilter } from "./ColumnFilter";
import { useListExpansion } from "./useListExpansion";
import { ExampleSheet } from "./ExampleSheet";
import { Button, BusyLine } from "./ui/Button";
import { Alert, Disclosure, Flag, Ledger, RequestError } from "./ui/Controls";
import { FileContext } from "./ui/FileContext";
import { MethodBands } from "./Method";
import orders from "../sales_orders.csv?raw";
import inventory from "../inventory.csv?raw";

interface UploadStepProps {
  health?: HealthResponse | null;
  dataset: DatasetUploadResponse | null;
  isUploading: boolean;
  isSwitchingSheet?: boolean;
  error: string | null;
  onUpload: (file: File) => void;
  onSelectSheet?: (sheetName: string) => void;
  onContinue: () => void;
}

const MAX_MIB = 50;

const EXAMPLES = [
  {
    name: "Sales orders", filename: "sales_orders.csv", csv: orders, flagged: true,
    hint: "Missing values and a duplicate order ID",
  },
  {
    name: "Product inventory", filename: "inventory.csv", csv: inventory, flagged: false,
    hint: "Complete records for a clean comparison",
  },
].map(sample => {
  const [headers, ...rows] = sample.csv.trim().split(/\r?\n/);
  return { ...sample, fields: headers.split(","), rows: rows.length };
});

function isMissingDisplay(val: unknown): boolean {
  if (val === null || val === undefined) return true;
  if (typeof val === "string") {
    const trimmed = val.replace(/[\u00a0\u200b\ufeff\u3000]/g, " ").trim().toLowerCase();
    return trimmed === "" || ["n/a", "na", "null", "none", "nan", "-"].includes(trimmed);
  }
  return false;
}

function displayBound(value: string | number) {
  return typeof value === "string" ? value.replace(/T00:00:00$/, "").replace(/(\d{4}-\d{2}-\d{2})T/, "$1 ") : value;
}


export default function UploadStep({
  dataset, health,
  isUploading,
  isSwitchingSheet = false,
  error,
  onUpload,
  onSelectSheet,
  onContinue,
}: UploadStepProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [showPreview, setShowPreview] = useState(false);

  const activeSheetName = dataset?.selected_sheet ?? dataset?.sheet_name ?? null;
  const availableSheets = dataset?.available_sheets ?? [];
  const warnings = dataset?.warnings ?? [];

  useEffect(() => {
    setShowPreview(false);
    setLocalError(null);
  }, [dataset?.dataset_id, dataset?.profile_id, activeSheetName]);

  const busy = isUploading || isSwitchingSheet;
  const validateAndUpload = (file: File) => {
    if (busy) return;
    setLocalError(null);
    const lower = file.name.toLowerCase();
    if (!/\.(csv|xlsx|xls|txt|json|xml|parquet)$/.test(lower)) {
      setLocalError("Unsupported file format. Choose CSV, XLSX, XLS, TXT, JSON, XML or Parquet.");
      return;
    }
    if (file.size > MAX_MIB * 1024 * 1024) {
      setLocalError(`This file exceeds ${MAX_MIB} MiB. Choose a smaller file or split the dataset.`);
      return;
    }
    setFile(file);
    onUpload(file);
  };

  const displayError = localError || error;

  const filePicker = (
    <input
      ref={inputRef}
      type="file"
      hidden
      accept=".csv,.xlsx,.xls,.txt,.json,.xml,.parquet"
      aria-label="Choose a dataset file"
      disabled={busy}
      onChange={(event) => {
        const file = event.currentTarget.files?.[0];
        if (file) validateAndUpload(file);
        event.currentTarget.value = "";
      }}
    />
  );
  const browse = () => inputRef.current?.click();
  const errorNotice = displayError && <div id="upload-error">
    <RequestError message={displayError}>{!localError && "Try again or choose a different file."}</RequestError>
  </div>;

  if (!dataset) {
    return (
      <div className="upload-page">
        {filePicker}
        <section className={"dropzone grid-page" + (isDragging ? " dragging" : "")} data-motion="m2"
          aria-busy={busy} aria-labelledby="upload-title"
          onClick={event => {
            if (!busy && !(event.target as Element).closest("button")) browse();
          }}
          onDragEnter={event => { event.preventDefault(); if (!busy) setIsDragging(true); }}
          onDragOver={event => { event.preventDefault(); if (!busy) setIsDragging(true); }}
          onDragLeave={event => {
            if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) setIsDragging(false);
          }}
          onDrop={event => {
            event.preventDefault();
            setIsDragging(false);
            if (busy) return;
            const files = event.dataTransfer.files;
            if (files.length > 1) setLocalError("Choose one file at a time.");
            else if (files[0]) validateAndUpload(files[0]);
          }}>
          <div className="upload-copy">
            <h1 id="upload-title" tabIndex={-1} className="display">Grade your data before you trust it.</h1>
            <p>Find missing values and duplicates, review your score and download a cleaned copy.</p>
            <div className="browse-line">
              <Button variant="primary" disabled={busy} aria-busy={busy || undefined}
                aria-describedby={displayError ? "file-formats upload-error" : "file-formats"} onClick={browse}>
                <Upload aria-hidden="true" />
                {busy ? "Reading file…" : isDragging ? "Release here" : <><span className="fine-browse">Browse files</span><span className="touch-browse">Choose a file</span></>}
              </Button>
              {!busy && !isDragging && <span className="drop-hint detail">or drop a file anywhere on this sheet</span>}
            </div>
            <p className="detail" id="file-formats">CSV, Excel (XLSX, XLS), TXT, JSON, XML or Parquet, up to {MAX_MIB} MiB. Rows never leave this computer.</p>
          </div>
          {busy && file ? <div className="incoming flow">
            <FileContext name={file.name} size={file.size}/>
            <p role="status"><BusyLine>Reading rows. Computing SHA-256.</BusyLine></p>
          </div> : <ExampleSheet />}
        </section>
        {errorNotice}
        <section className="examples section" aria-labelledby="example-title">
          <h2 id="example-title">Try a sample</h2>
          <Ledger label="Sample datasets" className="samples">
            <thead><tr><th scope="col">Dataset</th><th scope="col">First five columns</th>
              <th scope="col" className="numeric">Size</th><th scope="col"><span className="sr-only">Action</span></th>
            </tr></thead>
            <tbody>
              {EXAMPLES.map(({name,filename,csv,hint,rows,fields,flagged}) => <tr key={filename} className="interactive">
                <th scope="row"><span className="title">{name}{flagged && <Flag label="Has findings" />}</span>
                  <span className="detail">{hint}</span></th>
                <td className="sample-fields"><div>{fields.slice(0,5).map(field => <span key={field} className="data">{field}</span>)}</div></td>
                <td className="sample-size numeric"><span className="number">{count(rows,"row")}</span>{" "}
                  <span className="number">{count(fields.length,"column")}</span></td>
                <td className="sample-open">
                  <Button disabled={busy} onClick={() => validateAndUpload(new File([csv],filename,{type:"text/csv"}))}
                    aria-label={"Open sample, " + name}><span>Open sample</span></Button>
                </td>
              </tr>)}
            </tbody>
          </Ledger>
          <p className="detail storage-note">Files and results are stored on this computer and stay there after you start over.</p>
        </section>
        <MethodBands health={health}/>
      </div>
    );
  }

  return (
    <div className="profile-page">
      {filePicker}
      <div className="split">
        <FileContext name={dataset.filename} sheet={activeSheetName} rows={dataset.row_count} columns={dataset.col_count} />
        <Button variant="secondary" disabled={busy} busyLabel={isUploading ? "Reading file…" : undefined} onClick={browse}>Replace file</Button>
      </div>
      <div className="profile-heading split">
        <h1 tabIndex={-1}>Dataset profile</h1>
        <p className="detail">Missing cells <strong className="data">{dataset.overall_null_percentage.toFixed(2)}%</strong></p>
      </div>
      {errorNotice}
      {availableSheets.length > 1 && (
        <fieldset data-testid="sheet-selector" className="sheet-list" disabled={busy}>
          <legend className="title">Workbook sheets</legend>
          <div className="sheet-options">
            {availableSheets.map(sheet =>
              <label key={sheet.name} className={"check-label" + (sheet.is_empty ? " hatch" : "")}>
                <input type="radio" name="worksheet" disabled={sheet.is_empty || busy} value={sheet.name}
                  checked={sheet.name === activeSheetName}
                  onChange={() => sheet.name !== activeSheetName && onSelectSheet?.(sheet.name)} />
                <span><strong className="data">{sheet.name}</strong>
                  <span className="detail">{sheet.is_empty ? "Empty" : <span className="data">{tableSize(sheet.row_count, sheet.col_count)}</span>}</span></span>
              </label>)}
          </div>
          {isSwitchingSheet && <p role="status"><BusyLine>Reading sheet…</BusyLine></p>}
        </fieldset>
      )}
      {warnings.length > 0 && <div data-testid="dataset-warnings">
        <Alert kind="caution"><strong>Check the column labels.</strong> {warnings.map(warning => <p key={warning}>{warning}</p>)}</Alert>
      </div>}
      <section aria-busy={busy} aria-label="File summary">
        <p className="detail">Spaces and blank cells count as missing. Missing percentages use all rows. Distinct percentages use only populated values.</p>
        <ColumnLedger key={dataset.profile_id ?? dataset.dataset_id + activeSheetName} columns={dataset.columns} />
        {dataset.analytics_available && <AnalyticsPanel key={"analytics-"+dataset.profile_id} path={datasetPath(dataset.dataset_id)} profile={dataset.profile_id}/>}
      </section>
      <Disclosure className="preview-disclosure" key={"preview-" + (dataset.profile_id ?? dataset.dataset_id + activeSheetName)}
        title={`${showPreview ? "Hide" : "Show"} data preview (${count(dataset.preview_rows.length, "row")})`}
        onToggle={event => setShowPreview(event.currentTarget.open)}>
        {showPreview && <DataPreview dataset={dataset}/>}
      </Disclosure>
      <div className="split profile-actions action-dock">
        <p className="detail">Changing the file or worksheet resets this analysis. The computer running DataQ keeps saved results.</p>
        <Button variant="primary" aria-label="Continue to context questions" disabled={busy} onClick={onContinue}>Continue to context</Button>
      </div>
    </div>
  );
}

function ColumnLedger({ columns }: { columns: ColumnProfile[] }) {
  const { controls, matches } = useColumnFilter();
  const visible = columns.filter(col => matches(col.name, col.null_count > 0));
  const view = useListExpansion(visible.length, "columns");
  return (
    <div data-testid="column-profile-chart">
      {!!columns.length && <ColumnFilter {...controls} flagLabel="Missing values only" count={visible.length} total={columns.length}/>}
      {view.toggle}
      <div className="profile-list" {...view.listProps} aria-label="Column profiles" role="region">
        {!!visible.length && <Ledger label="Column profile">
          <thead><tr><th scope="col">Column</th><th scope="col">Type</th><th className="numeric" scope="col">Missing</th><th className="numeric" scope="col">Distinct</th></tr></thead>
          <tbody>{visible.map(col => <tr key={col.name}>
            <th scope="row"><strong className="data">{col.name}</strong>
              {col.min_value != null && col.max_value != null && <span className="bounds data">{displayBound(col.min_value)} to {displayBound(col.max_value)}</span>}</th>
            <td data-label="Type">{col.inferred_type}</td>
            <td data-label="Missing" className="numeric"><Measure count={col.null_count} percent={col.null_percentage} flagged={col.null_count > 0}/></td>
            <td data-label="Distinct" className="numeric"><Measure count={col.unique_count} percent={col.unique_percentage}/></td>
          </tr>)}</tbody>
        </Ledger>}
        {!columns.length && <Alert kind="note">No columns found. Choose another file or sheet.</Alert>}
      </div>
    </div>
  );
}

function Measure({count, percent, flagged}: {count:number; percent:number; flagged?:boolean}) {
  return <span className="number">{count.toLocaleString()} (<span>{percent.toFixed(1)}%</span>){flagged && <Flag />}</span>;
}

function DataPreview({ dataset }: { dataset: DatasetUploadResponse }) {
  return (
    <div className="preview" tabIndex={0} role="region" aria-label="Preview rows">
      <table>
        <caption className="sr-only">First {count(dataset.preview_rows.length, "row")} of {dataset.filename}</caption>
        <thead>
          <tr>
            <th scope="col">Row</th>
            {dataset.columns.map(col => <th key={col.name} scope="col">{col.name}</th>)}
          </tr>
        </thead>
        <tbody>
          {dataset.preview_rows.map((row, idx) => (
            <tr key={idx}>
              <th scope="row">{idx + 1}</th>
              {dataset.columns.map((col) => {
                const value = row[col.name];
                const missing = isMissingDisplay(value);
                return (
                  <td key={col.name} className={missing ? "missing-value hatch" : undefined}>
                    {missing ? (
                      <span>{value != null && String(value).trim() ? String(value) : "null"}</span>
                    ) : String(value)}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
