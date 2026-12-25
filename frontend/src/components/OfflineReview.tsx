import { formatCoverageStatus, formatOfflineStatus, formatPreviewStatus } from "../offline";
import type {
  DimensionKey,
  DimensionWeights,
  OfflineReview as OfflineReviewData,
  OfflineWeightReport,
  SuggestedRules,
} from "../types";
import { ruleLabel } from "./BlueprintStep";
import { Button } from "./ui/Button";
import { Alert, Disclosure, Ledger, RequestError } from "./ui/Controls";

const DIM_ORDER: DimensionKey[] = [
  "completeness",
  "uniqueness",
  "validity",
  "timeliness",
  "consistency",
  "accuracy",
];

function formatWeights(weights: DimensionWeights | null | undefined): string {
  if (!weights) return "Unavailable (no usable weight)";
  return DIM_ORDER.map((k) => `${k} ${weights[k].toFixed(2)}%`).join(" · ");
}

function formatRawWeights(weights: DimensionWeights | null | undefined): string {
  if (!weights) return "Unavailable";
  return DIM_ORDER.map((k) => `${k} ${weights[k].toFixed(2)} pt`).join(" · ");
}

function formatUnavailableShare(report: OfflineWeightReport): string {
  const share =
    report.na_weight_share_pct === null
      ? "N/A — 0 raw total"
      : `${report.na_weight_share_pct.toFixed(2)}% of raw total`;
  const unusableNote =
    report.usable_weight_sum <= 0 && report.raw_total > 0
      ? " · No usable weight remains; cannot redistribute"
      : "";
  if (!report.unavailable_dimensions.length) {
    return `None · 0.00 pt removed (${share}) · raw total ${report.raw_total.toFixed(2)} pt · usable ${report.usable_weight_sum.toFixed(2)} pt${unusableNote}`;
  }
  const removedByDim = report.unavailable_dimensions
    .map((dim) => `${dim} ${report.raw_weights[dim].toFixed(2)} pt`)
    .join(", ");
  return `${removedByDim} · ${report.na_raw_weight.toFixed(2)} pt removed (${share}) · raw total ${report.raw_total.toFixed(2)} pt · usable ${report.usable_weight_sum.toFixed(2)} pt${unusableNote}`;
}

function formatFreshnessStatus(report: OfflineWeightReport): string {
  if (report.missing_freshness_priority) {
    return "Active freshness SLA has 0% normalized timeliness weight.";
  }
  if (report.timeliness_all_blank) {
    return "Active date column is all blank; timeliness remains applicable and scores 0.";
  }
  return "No freshness priority warning.";
}

function findRuleLabel(rules: SuggestedRules, ruleId: string): string {
  const all = [
    ...rules.validity_checks,
    ...rules.consistency_rules,
    ...rules.accuracy_rules,
  ];
  const hit = all.find((r) => r.id === ruleId);
  return hit ? ruleLabel(hit) : ruleId;
}

function allRuleIds(rules: SuggestedRules): Set<string> {
  return new Set([
    ...rules.validity_checks.map((r) => r.id),
    ...rules.consistency_rules.map((r) => r.id),
    ...rules.accuracy_rules.map((r) => r.id),
  ]);
}

export function OfflineReviewPanel({
  initialReview,
  activeReview,
  currentWeights,
  currentRules,
  isPreviewing,
  isSumValid,
  studioDirty,
  previewError,
  confirmed,
  busy,
  onConfirmChange,
  onPreview,
  onSwitchBaseline,
}: {
  initialReview: OfflineReviewData;
  activeReview: OfflineReviewData | null;
  currentWeights: DimensionWeights;
  currentRules: SuggestedRules;
  isPreviewing: boolean;
  isSumValid: boolean;
  studioDirty: boolean;
  previewError: string | null;
  confirmed: boolean;
  busy: boolean;
  onConfirmChange: (next: boolean) => void;
  onPreview: () => void;
  onSwitchBaseline: () => void;
}) {
  const prov = initialReview.provenance;
  const att = initialReview.attempts;
  const stale = activeReview === null || studioDirty || isPreviewing || Boolean(previewError);
  const current = stale ? null : activeReview;
  const usable = Boolean(current?.weight_report.is_usable);
  const canConfirm = Boolean(current && !busy && isSumValid && usable);
  const settingsEntries = Object.entries(prov.settings).map(([k, v]) => `${k}=${String(v)}`).join(", ");
  const initialReport = initialReview.initial_weight_report;
  const derivedRuleIds = new Set(
    initialReview.initial_corrections
      .filter((c) => c.action === "derived_technical_check" && c.rule_id !== null)
      .map((c) => c.rule_id as string)
  );
  const initialRuleIds = allRuleIds(initialReview.initial_draft.suggested_rules);
  const enabledExplicitRules = [
    ...currentRules.validity_checks,
    ...currentRules.consistency_rules,
    ...currentRules.accuracy_rules,
  ].filter((r) => r.enabled);
  const enabledExplicitIds = new Set(enabledExplicitRules.map((r) => r.id));
  const evaluableExplicitCount = current
    ? current.previews.filter(
        (p) => !p.is_implicit_auto && enabledExplicitIds.has(p.rule_id) && p.status === "evaluated" && p.checked > 0
      ).length
    : 0;
  const implicitAutoEvaluatedCount = current
    ? current.previews.filter((p) => p.is_implicit_auto && p.status === "evaluated" && p.checked > 0).length
    : 0;
  const implicitAutoTotalCount = current
    ? current.previews.filter((p) => p.is_implicit_auto).length
    : 0;
  const hasTechnicalGap = Boolean(
    current?.unresolved_issues.some((i) => i.code === "technical_coverage_gap")
  );
  const hasDirectionWarning = Boolean(
    current?.unresolved_issues.some((i) => i.code === "suspect_comparison_direction")
  );

  return (
    <section className="offline-review" aria-labelledby="offline-review-heading">
      <div className="split offline-review-head">
        <div>
          <h2 id="offline-review-heading" className="title">Offline AI verification review</h2>
          <p className="detail">
            Review verified provenance, adjustments, impact previews, and coverage before running checks.
            No grade or saved run is created during planning or preview.
          </p>
        </div>
        <div className="offline-review-actions">
          <Button
            variant="secondary"
            disabled={busy || isPreviewing || studioDirty || !isSumValid}
            busyLabel={isPreviewing ? "Previewing…" : undefined}
            onClick={onPreview}
          >
            Preview current changes
          </Button>
          <Button variant="secondary" disabled={busy || isPreviewing} onClick={onSwitchBaseline}>
            Switch to local baseline
          </Button>
        </div>
      </div>

      {studioDirty && (
        <Alert kind="caution">
          <strong>Pending Rule Studio edits.</strong> Apply or cancel your Rule Studio changes before previewing and confirming this review.
        </Alert>
      )}
      {!studioDirty && isPreviewing && (
        <p role="status" className="detail">Re-verifying current weights and rule switches against the dataset…</p>
      )}
      {!studioDirty && !isPreviewing && activeReview === null && !previewError && (
        <Alert kind="caution">
          <strong>Review invalidated.</strong> Weights or rule switches changed. Select Preview current changes to re-verify before approving.
        </Alert>
      )}
      {previewError && (
        <RequestError message={previewError}>
          Re-preview your current selection or switch to the local baseline.
        </RequestError>
      )}
      {current && !current.weight_report.is_usable && (
        <Alert kind="error">
          <strong>No usable weight remains.</strong> All configured weight is on unavailable dimensions. Assign positive weight to an applicable dimension and preview again.
        </Alert>
      )}

      <dl className="offline-kv">
        <div>
          <dt>Pinned local model</dt>
          <dd className="data offline-hash">{prov.model_name}</dd>
        </div>
        <div>
          <dt>Full SHA-256 digest pin</dt>
          <dd className="data offline-hash">{prov.model_digest}</dd>
        </div>
        <div>
          <dt>Loopback endpoint</dt>
          <dd className="data">{prov.endpoint}</dd>
        </div>
        <div>
          <dt>Versions</dt>
          <dd className="data">
            {prov.prompt_version}
            {prov.correction_prompt_version ? ` / ${prov.correction_prompt_version}` : ""}
            {` / ${prov.catalogue_version} / ${prov.evidence_version} / ${(current ?? initialReview).review_version}`}
          </dd>
        </div>
        <div>
          <dt>Runtime settings</dt>
          <dd className="data">{settingsEntries}</dd>
        </div>
        <div>
          <dt>Planning outcome</dt>
          <dd>
            {formatOfflineStatus(att.final_status)} (attempt {att.used_attempt}, retries {att.retry_count}, {att.total_elapsed_s.toFixed(2)}s)
          </dd>
        </div>
        <div>
          <dt>Attempt 1 status</dt>
          <dd className="data">
            {att.first_attempt.status}
            {att.first_attempt.error_code ? ` · ${att.first_attempt.error_code}` : ""}
            {att.first_attempt.error_reason ? ` (${att.first_attempt.error_reason})` : ""}
            {att.first_attempt.prompt_eval_count !== null ? ` · prompt ${att.first_attempt.prompt_eval_count}` : ""}
            {att.first_attempt.eval_count !== null ? ` · output ${att.first_attempt.eval_count}` : ""}
          </dd>
        </div>
        {att.second_attempt && (
          <div>
            <dt>Attempt 2 status</dt>
            <dd className="data">
              {att.second_attempt.status}
              {att.second_attempt.error_code ? ` · ${att.second_attempt.error_code}` : ""}
              {att.second_attempt.done_reason ? ` (${att.second_attempt.done_reason})` : ""}
              {att.correction_codes_sent.length ? ` · sent: ${att.correction_codes_sent.join(", ")}` : ""}
            </dd>
          </div>
        )}
        <div>
          <dt>Review fingerprint</dt>
          <dd className="data offline-hash">{current ? current.review_fingerprint : "Pending preview refresh"}</dd>
        </div>
        <div>
          <dt>Requirement coverage</dt>
          <dd className="data">
            {current
              ? `${current.executable_covered_count} / ${current.executable_total_count} executable requirements covered`
              : "Pending preview refresh"}
          </dd>
          {current && current.executable_total_count === 0 && (
            <dd className="detail">
              No stated executable business requirements; 0/0 does not mean complete dataset or technical coverage.
            </dd>
          )}
          {current && hasTechnicalGap && (
            <dd className="detail">
              Technical format gaps remain (see unresolved issues below). Stated requirement coverage is separate from technical format checks.
            </dd>
          )}
        </div>
        <div>
          <dt>Enabled vs. evaluable checks</dt>
          <dd className={current ? "data" : "detail"}>
            {current
              ? `${enabledExplicitRules.length} enabled explicit (${evaluableExplicitCount} evaluable)${
                  current.implicit_validity_active
                    ? ` · ${implicitAutoTotalCount} implicit automatic (${implicitAutoEvaluatedCount} evaluable)`
                    : ""
                }${derivedRuleIds.size ? ` · ${derivedRuleIds.size} DataQ-derived in initial draft` : ""}`
              : "Hidden until Preview current changes succeeds."}
          </dd>
        </div>
      </dl>

      <div className="offline-section">
        <h3 className="detail"><strong>Weights: initial proposal vs. current selection</strong></h3>
        <p className="detail">
          Initial draft snapshots preserve the model’s raw weights in points (pt) even when the raw total differs from 100.
          Normalized weights are percentages (%) of usable weight. Analyst slider choices are never overwritten.
        </p>
        <dl className="offline-kv">
          <div>
            <dt>Initial raw proposed weights (sum {initialReport ? `${initialReport.raw_total.toFixed(2)} pt` : "N/A"})</dt>
            <dd className="data">{formatRawWeights(initialReview.initial_draft.raw_weights)}</dd>
          </div>
          <div>
            <dt>Initial normalized weights</dt>
            <dd className="data">{formatWeights(initialReport ? initialReport.normalized_weights : initialReview.initial_draft.weights)}</dd>
          </div>
          <div>
            <dt>Initial unavailable share (original draft)</dt>
            <dd className={initialReport ? "data" : "detail"}>
              {initialReport
                ? formatUnavailableShare(initialReport)
                : "Unavailable (initial weight report not recorded for this historical draft)."}
            </dd>
          </div>
          <div>
            <dt>Initial freshness status</dt>
            <dd className="detail">
              {initialReport
                ? formatFreshnessStatus(initialReport)
                : "Unavailable (initial weight report not recorded for this historical draft)."}
            </dd>
          </div>
          <div>
            <dt>Current configured weights (analyst choice)</dt>
            <dd className="data">{formatWeights(currentWeights)}</dd>
          </div>
          <div>
            <dt>Previewed effective redistribution</dt>
            <dd className={current ? "data" : "detail"}>
              {current
                ? formatWeights(current.weight_report.normalized_weights)
                : "Hidden until Preview current changes succeeds."}
            </dd>
          </div>
          <div>
            <dt>Current unavailable share (fresh preview)</dt>
            <dd className={current ? "data" : "detail"}>
              {current
                ? formatUnavailableShare(current.weight_report)
                : "Hidden until Preview current changes succeeds."}
            </dd>
          </div>
          <div>
            <dt>Current freshness status</dt>
            <dd className="detail">
              {current
                ? formatFreshnessStatus(current.weight_report)
                : "Hidden until Preview current changes succeeds."}
            </dd>
          </div>
        </dl>
      </div>

      <div className="offline-section">
        <h3 className="detail"><strong>Per-rule impact preview (read-only)</strong></h3>
        {!current ? (
          <p className="detail">Outdated impact previews are hidden until Preview current changes succeeds.</p>
        ) : current.previews.length ? (
          <div className="offline-scroll" role="region" aria-label="Rule impact previews" tabIndex={0}>
            <Ledger label="Rule impact previews" className="offline-table">
              <thead>
                <tr>
                  <th scope="col">Rule</th>
                  <th scope="col">Outcome</th>
                  <th scope="col">Flags</th>
                </tr>
              </thead>
              <tbody>
                {current.previews.map((p) => (
                  <tr key={`${p.rule_group}:${p.rule_id}`}>
                    <th scope="row" className="data">
                      {p.is_implicit_auto
                        ? `Auto: ${findRuleLabel({ validity_checks: current.resolved_validity_checks, consistency_rules: [], accuracy_rules: [] }, p.rule_id)}`
                        : findRuleLabel(currentRules, p.rule_id)}
                    </th>
                    <td data-label="Outcome" className="data">{formatPreviewStatus(p)}</td>
                    <td data-label="Flags">
                      {[
                        p.is_implicit_auto
                          ? "Implicit auto"
                          : derivedRuleIds.has(p.rule_id)
                            ? "DataQ-derived"
                            : initialRuleIds.has(p.rule_id)
                              ? "Model-proposed"
                              : "Custom / revised",
                        !p.is_implicit_auto && !enabledExplicitIds.has(p.rule_id) && "Disabled",
                        p.extreme_impact && "Extreme impact (>=50%)",
                        p.all_failed && "All failed",
                        p.unintended_text_ordering && "Unintended text ordering",
                        p.comparison_mode && `mode: ${p.comparison_mode}`,
                      ]
                        .filter(Boolean)
                        .join(" · ") || "None"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </Ledger>
          </div>
        ) : (
          <p className="detail">No rule previews available.</p>
        )}
      </div>

      <div className="offline-section">
        <h3 className="detail">
          <strong>Implicit automatic validity checks:</strong>{" "}
          {current
            ? current.implicit_validity_active
              ? "Active (no explicit validity rule enabled)"
              : "Replaced by explicit validity rules"
            : "Pending preview refresh"}
        </h3>
        {current && current.displaced_implicit_checks.length > 0 && (
          <ul className="offline-list">
            {current.displaced_implicit_checks.map((item) => (
              <li key={`${item.column}:${item.expected_format}`}>
                Replaced automatic check: <span className="data">{item.column} ({item.expected_format})</span>
              </li>
            ))}
          </ul>
        )}
        {!current && (
          <p className="detail">Outdated automatic-check status is hidden until Preview current changes succeeds.</p>
        )}
      </div>

      <div className="offline-section">
        <h3 className="detail"><strong>Unresolved issues, exclusions &amp; conflicts</strong></h3>
        {(!current || current.unresolved_issues.length === 0) &&
        initialReview.excluded_rules.length === 0 &&
        initialReview.omitted_rules.length === 0 ? (
          <p className="detail">
            {current
              ? "No unresolved issues, excluded checks, or omitted checks."
              : "No initial excluded or omitted checks. Current unresolved issues are hidden until Preview current changes succeeds."}
          </p>
        ) : (
          <div className="offline-disclosure-grid">
            {!current && (
              <p className="detail">Current unresolved issues are hidden until Preview current changes succeeds.</p>
            )}
            {current && hasDirectionWarning && (
              <Alert kind="caution">
                <strong>Comparison direction warning.</strong> One or more enabled comparisons fail at least 50% of eligible pairs while the opposite direction passes more pairs. A better fit does not authorize reversing a rule; review business intent below.
              </Alert>
            )}
            {current && current.unresolved_issues.length > 0 && (
              <ul className="offline-list">
                {current.unresolved_issues.map((issue, idx) => (
                  <li key={`${issue.code}-${idx}`}>
                    <span className={issue.severity === "error" || issue.code === "suspect_comparison_direction" ? "offline-tag-warn" : "offline-tag"}>
                      {issue.severity.toUpperCase()} ({issue.code}):
                    </span>{" "}
                    {issue.message}
                  </li>
                ))}
              </ul>
            )}
            {initialReview.excluded_rules.length > 0 && (
              <div>
                <p className="detail"><strong>Initial excluded proposed checks ({initialReview.excluded_rules.length}) — initial draft evidence</strong></p>
                <ul className="offline-list">
                  {initialReview.excluded_rules.map((ex, idx) => (
                    <li key={`${ex.signature_label}-${idx}`}>
                      <span className="data">{ex.signature_label}</span>{" "}
                      {ex.message.includes("Direction warning:") && (
                        <span className="offline-tag-warn">[Direction warning] </span>
                      )}
                      — {ex.message}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {initialReview.omitted_rules.length > 0 && (
              <div>
                <p className="detail"><strong>Initial omitted checks (12-rule cap, {initialReview.omitted_rules.length}) — initial draft evidence</strong></p>
                <ul className="offline-list">
                  {initialReview.omitted_rules.map((om, idx) => (
                    <li key={`${om.signature_label}-${idx}`}>
                      <span className="data">{om.signature_label}</span> — {om.message}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
      </div>

      <Disclosure
        title={
          current
            ? `Requirement coverage (${current.coverage.length}) & corrections (${initialReview.initial_corrections.length} initial, ${current.current_corrections.length} current)`
            : `Initial verification corrections (${initialReview.initial_corrections.length}) · current coverage pending refresh`
        }
      >
        <div className="offline-disclosure-grid">
          {!current ? (
            <p className="detail">Outdated requirement coverage and current preview adjustments are hidden until Preview current changes succeeds.</p>
          ) : current.coverage.length > 0 ? (
            <div className="offline-scroll" role="region" aria-label="Requirement coverage" tabIndex={0}>
              <Ledger label="Requirement coverage" className="offline-table">
                <thead>
                  <tr>
                    <th scope="col">ID</th>
                    <th scope="col">Status</th>
                    <th scope="col">Note</th>
                  </tr>
                </thead>
                <tbody>
                  {current.coverage.map((item) => (
                    <tr key={item.req_id}>
                      <th scope="row" className="data">{item.req_id}</th>
                      <td data-label="Status">{formatCoverageStatus(item.status)}</td>
                      <td data-label="Note">{item.note}</td>
                    </tr>
                  ))}
                </tbody>
              </Ledger>
            </div>
          ) : null}
          <div>
            <p className="detail"><strong>Initial verification corrections ({initialReview.initial_corrections.length})</strong></p>
            {initialReview.initial_corrections.length ? (
              <ul className="offline-list">
                {initialReview.initial_corrections.map((c, idx) => (
                  <li key={`init-${c.code}-${idx}`}>
                    <span className="data">{c.code}</span>: {c.message}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="detail">None recorded on the initial draft.</p>
            )}
          </div>
          {current && (
            <div>
              <p className="detail"><strong>Current preview adjustments ({current.current_corrections.length})</strong></p>
              {current.current_corrections.length ? (
                <ul className="offline-list">
                  {current.current_corrections.map((c, idx) => (
                    <li key={`cur-${c.code}-${idx}`}>
                      <span className="data">{c.code}</span>: {c.message}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="detail">None for the current selection.</p>
              )}
            </div>
          )}
        </div>
      </Disclosure>

      <label className={"offline-confirm" + (stale ? " offline-confirm-stale" : "")}>
        <input
          type="checkbox"
          id="offline-review-confirm"
          checked={confirmed && canConfirm}
          disabled={!canConfirm}
          onChange={(e) => onConfirmChange(e.target.checked)}
        />
        <span>
          <strong>I have reviewed the current rules, previews, gaps, and weights for this dataset.</strong>{" "}
          <span className="detail">
            {canConfirm
              ? "Confirm to enable Run quality checks using the deterministic Python scorer."
              : "Preview current changes and resolve pending edits or weight issues before confirming."}
          </span>
        </span>
      </label>
    </section>
  );
}
