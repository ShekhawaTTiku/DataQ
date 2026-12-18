import { useState } from "react";
import { Check, Download } from "lucide-react";
import { Button } from "./ui/Button";
import { Alert, Flag, Ledger, RequestError } from "./ui/Controls";
import { dimensionNames } from "./ui/PointStrip";
import { cleanDataset, downloadCleaned } from "../api";
import { count } from "../display";
import { useListExpansion } from "./useListExpansion";
import type { CleaningAction, QualityReportResponse } from "../types";

interface CleaningPanelProps {
  original: QualityReportResponse;
  cleaned: QualityReportResponse | null;
  rowCount: number;
  columnCount: number;
  busy: boolean;
  onBusy: (busy: boolean) => void;
  onAdjust?: () => void;
  onCleaned: (report: QualityReportResponse | null) => void | Promise<void>;
}

export default function CleaningPanel({
  original, cleaned, rowCount, columnCount, busy, onBusy, onCleaned, onAdjust,
}: CleaningPanelProps) {
  const copy = cleaned?.approved_config?.cleaning;
  const [selected, setSelected] = useState(() => new Set(copy?.changes.map(c => c.id)));
  const [choices, setChoices] = useState<Record<string, CleaningAction["action"]>>(
    () => Object.fromEntries(copy?.changes.map(c => [c.id, c.action]) ?? [])
  );
  const [error, setError] = useState<string | null>(null);
  const options = original.dimensions.flatMap(dim => dim.issues.flatMap(({ fix }) => {
    if (!fix) return [];
    const canDrop = fix.can_remove_column && columnCount > 1;
    const allRows = fix.affected_rows === rowCount;
    const action = choices[fix.id] ?? (canDrop && fix.affected_rows > rowCount / 2 ? "remove_column" : "remove_rows");
    return [{ ...fix, dimension: dim.dimension, canDrop, allRows, action, blocked: allRows && !canDrop }];
  }));
  // Never discard otherwise usable rows because they failed a check on a removed column.
  const removedColumns = new Set(options
    .filter(f => selected.has(f.id) && f.action === "remove_column")
    .flatMap(f => f.columns));
  const fixes = options.map(f => ({
    ...f, covered: f.action === "remove_rows" && f.columns.some(c => removedColumns.has(c)),
  }));
  const available = fixes.filter(f => !f.blocked && !f.covered);
  const actions = available.filter(f => selected.has(f.id)).map(({ id, action }) => ({ id, action }));
  const dropped = actions.filter(a => a.action === "remove_column").length;
  const allSelected = actions.length === available.length;
  const suggestions = useListExpansion(fixes.length, "fixes");
  const changes = useListExpansion(copy?.changes.length ?? 0, "changes");

  async function submit() {
    setError(null);
    onBusy(true);
    try {
      if (cleaned && copy) {
        await downloadCleaned(cleaned, copy.filename);
      } else {
        const result = await cleanDataset(original, actions);
        window.scrollTo(0, 0);
        await onCleaned(result);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "DataGrade could not process this copy.");
    } finally {
      onBusy(false);
    }
  }

  const alert = error && <RequestError message={error}>
    {copy ? "Your score is saved. Try the download again." : "Review the selected fixes and try again."}
  </RequestError>;

  if (cleaned && copy) {
    const remaining = cleaned.dimensions.reduce((n, d) => n + d.issues.length, 0);
    const removedRows = count(copy.original_rows - copy.remaining_rows, "row");
    const removedColumns = count(copy.original_columns - copy.remaining_columns, "column");
    const source = new Map(options.map(f => [f.id, f]));
    // Keep the server's per-action counts. Overlapping removals already count once.
    const applied = copy.changes.map(change => ({ ...change, source: source.get(change.id) }));
    const groups = [...new Set(applied.map(c => c.source?.dimension))];
    return (
      <section className="grid-page results" aria-label="Cleaning results">
        <div className="rail flow">
          <h2 id="cleaning" tabIndex={-1}>What changed</h2>
          <p role="status" className="retention">
            <span className="sr-only">Original score {copy.original_score.toFixed(2)}. Cleaned score {cleaned.overall_score.toFixed(2)}. </span>
            Removed <span className="data">{removedRows}</span> and <span className="data">{removedColumns}</span>.
            {" "}Kept <span className="data">{copy.remaining_rows.toLocaleString()} of {count(copy.original_rows, "row")}</span>.
          </p>
          <p className="detail">{remaining ? `Review ${count(remaining, "remaining finding")} in the dimension breakdown.` : "No failures remain under the applicable checks."}</p>
          {copy.skipped_checks.length > 0 && <Alert kind="caution">
            Removing columns excluded {copy.skipped_checks.join(", ")} from the new score.
          </Alert>}
          <div className="download-actions">
            <Button variant="primary" onClick={submit} busyLabel={busy ? "Preparing download…" : undefined}>
              <Download aria-hidden="true" />Download cleaned dataset
            </Button>
            <span className="data detail">{copy.filename}</span>
            {conversionNotice(cleaned)}
            {alert}
            <Button variant="secondary" disabled={busy} onClick={() => { setError(null); onCleaned(null); }}>Change fixes</Button>
            {onAdjust && <Button onClick={onAdjust} disabled={busy} aria-label="Adjust blueprint for the original dataset">Adjust blueprint</Button>}
          </div>
        </div>
        <div className="work">
          {changes.toggle}
          <div {...changes.listProps} role="region" aria-label="Applied fixes">
            <Ledger label="Changes by dimension" className="change-list">
              <thead><tr><th scope="col">Finding</th><th className="numeric" scope="col">Change</th></tr></thead>
              {groups.map(group => <tbody key={group ?? "other"} data-evidence={group}>
                <tr className="group-heading"><th scope="rowgroup" colSpan={2}>{group ? dimensionNames[group] : "Other changes"}</th></tr>
                {applied.filter(c => c.source?.dimension === group).map(c =>
                  <tr key={c.id}>
                    <th scope="row"><Finding label={c.label} columns={c.source?.columns ?? []}/></th>
                    <td className="numeric" data-label="Change">
                      {c.column_removed ? <>Column removed <span className="data">{c.column_removed}</span></> :
                        c.rows_removed ? <><span className="data">{count(c.rows_removed,"row")}</span> removed</> : "Already covered by other fixes"}
                    </td>
                  </tr>)}
              </tbody>)}
              <tfoot className="double-rule"><tr><th scope="row">Total removed</th>
                <td className="data numeric">{removedRows}, {removedColumns}</td></tr></tfoot>
            </Ledger>
          </div>
          <Alert kind="note">{cleaned.approved_config?.selected_sheet
            ? "The Excel download contains values from this sheet only."
            : "Import CSV columns as text to keep leading zeros and avoid running formulas."}</Alert>
        </div>
      </section>
    );
  }

  if (!original.approved_config) {
    return <Alert kind="note">This score has no saved settings. Score the original file again to enable cleaning.</Alert>;
  }
  if (!fixes.length) {
    if (original.dimensions.some(d => d.issues.length > 0 || d.failed_count > 0)) {
      return <Alert kind="caution">No automatic fixes are available for this run. Review the findings in the dimension breakdown. For an older run, restart DataGrade and score the file again.</Alert>;
    }
    return <p className="no-cleaning" role="status"><Check aria-hidden="true" size={20}/>No cleaning needed for the checks that ran.</p>;
  }

  const countLine = available.length ? `${actions.length} of ${count(available.length, "fix")} selected` : "Review the source data to resolve these issues.";
  const blockedReason = !actions.length ? "Select at least one fix." : dropped === columnCount ? "Keep at least one column." : "";
  const groups = [...new Set(fixes.map(f => f.dimension))];
  return (
    <section aria-labelledby="cleaning" className="grid-page fixes">
      <div className="fix-heading">
        <div className="fix-intro flow">
          <h2 id="cleaning" tabIndex={-1}>Clean a copy</h2>
          <p>Choose what to remove. Your original file and score stay unchanged.</p>
        </div>
        <div className="fix-controls">
          {!available.length && <p className="detail">{countLine}</p>}
          {!!available.length && <Button disabled={busy} onClick={() => {
            setSelected(new Set(allSelected ? [] : available.map(f => f.id)));
            setError(null);
          }}>{allSelected ? "Clear selection" : "Select all fixes"}</Button>}
        </div>
      </div>
      <div className="work">
        {suggestions.toggle}
        <fieldset disabled={busy} className="fix-list" {...suggestions.listProps}>
          <legend className="sr-only">Suggested fixes</legend>
          <Ledger label="Findings by dimension">
            <thead><tr><th scope="col">Finding</th><th scope="col" className="numeric">Affected</th><th scope="col">Action</th></tr></thead>
            {groups.map(group => <tbody key={group} data-evidence={group}>
              <tr className="group-heading"><th scope="rowgroup" colSpan={3}>{dimensionNames[group]}<Flag label="Findings"/></th></tr>
              {fixes.filter(f=>f.dimension === group).map(f => {
                const checked = !f.covered && !f.blocked && selected.has(f.id);
                return <tr key={f.id} className={"interactive fix-row" + (checked ? " chosen" : "")}>
                  <th scope="row">
                    <label className="check-label" data-motion="m6">
                      <input type="checkbox" disabled={f.blocked || f.covered} checked={checked}
                        aria-describedby={"affected-" + f.id} onChange={() => {
                          const next = new Set(selected);
                          if (checked) next.delete(f.id); else next.add(f.id);
                          setSelected(next);
                          setError(null);
                        }} />
                      <span><span className="strike"><Finding label={f.label} columns={f.columns}/></span></span>
                    </label>
                  </th>
                  <td data-label="Affected" className="numeric"><span className="number" id={"affected-" + f.id}>{count(f.affected_rows,"row")}</span></td>
                  <td data-label="Action">
                    {f.canDrop && !f.allRows ? (
                      <select value={f.action} aria-label={`Action for ${f.label}`}
                        onChange={event => {
                          const action = event.target.value as CleaningAction["action"];
                          setChoices({ ...choices, [f.id]: action });
                          setSelected(new Set(selected).add(f.id));
                          setError(null);
                        }}>
                        <option value="remove_rows">Remove rows</option>
                        <option value="remove_column">Remove column</option>
                      </select>
                    ) : (
                      <span className="detail">
                        {f.covered ? "Covered by column removal" : f.blocked ? "Every row is affected. Review manually." : f.allRows ? "Remove empty column" :
                          f.id === "duplicates" ? "Keep first remaining row" : "Remove rows"}
                      </span>
                    )}
                  </td>
                </tr>;
              })}
            </tbody>)}
          </Ledger>
        </fieldset>
      </div>
      <div className="rail">
        <div className="fix-controls">
          {!!available.length && <div className="action-dock">
            <span className="data selected-count" aria-live="polite" aria-atomic="true">{countLine}</span>
            <Button variant="primary" disabled={!!blockedReason} onClick={submit}
              aria-describedby={blockedReason ? "fix-reason" : undefined}
              busyLabel={busy ? "Cleaning and scoring…" : undefined}>Clean and re-score</Button>
            {blockedReason && <span className="detail" id="fix-reason">{blockedReason}</span>}
          </div>}
        </div>
        <div className="fix-notes flow">
          {alert}
          {dropped > 0 && <Alert kind="caution"><strong>{count(dropped, "column")} to remove.</strong>{" "}
            {dropped === columnCount ? "Keep at least one column." :
              "Removing a column also removes its populated values and excludes its checks from the new score."}
          </Alert>}
          <p className="detail">
            DataGrade removes each row once, even if it fails several checks.
            {fixes.some(f => f.canDrop && f.affected_rows > rowCount / 2) && " Column removal is suggested when more than half the values are missing."}
            {original.approved_config.selected_sheet && " Excel exports include only this sheet’s values."}
          </p>
          {conversionNotice(original)}
        </div>
      </div>
    </section>
  );
}

function conversionNotice(report: QualityReportResponse) {
  const reader = report.approved_config?.evidence?.reader;
  if (!reader || reader.format === reader.cleaned_format) return null;
  return <p className="detail">{reader.format.toUpperCase()} downloads as {reader.cleaned_format.toUpperCase()}. The download contains the retained table’s values{reader.cleaned_format === "csv" ? ", with nulls as empty fields" : " from this sheet only"}.</p>;
}

// Render the server's phrase verbatim, setting only known column names in Plex.
function Finding({ label, columns }: { label:string; columns:string[] }) {
  const names = columns.filter(Boolean).sort((a,b) => b.length-a.length);
  const name = names.find(col => label.includes(col));
  if (!name) return <>{label}</>;
  const start = label.indexOf(name);
  return <>{label.slice(0, start)}<span className="data">{name}</span>
    <Finding label={label.slice(start + name.length)} columns={names.filter(n => n !== name)} /></>;
}
