import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { OFFLINE_MODEL_DIGEST, OFFLINE_MODEL_NAME } from "../../offline";
import type { OfflineReview } from "../../types";
import { OfflineReviewPanel } from "../OfflineReview";

function fixtureReview(overrides: Partial<OfflineReview> = {}): OfflineReview {
  const weights = { completeness: 33.33, uniqueness: 22.22, validity: 44.45, consistency: 0, accuracy: 0, timeliness: 0 };
  const rawWeights = { completeness: 30, uniqueness: 20, validity: 40, consistency: 10, accuracy: 0, timeliness: 0 };
  const rules = {
    validity_checks: [
      { id: "val_1", enabled: true, column: "price", expected_format: "positive" as const, description: "<script>alert(1)</script>" },
      { id: "val_2", enabled: true, column: "empty_col", expected_format: "numeric" as const, description: "Blank col" },
    ],
    consistency_rules: [
      { id: "con_1", enabled: true, left_col: "a", operator: "<=" as const, right_col: "b", description: "Compare a <= b" },
    ],
    accuracy_rules: [
      { id: "acc_1", enabled: true, column: "stock", rule_type: "range" as const, min_val: 0, max_val: null, allowed_values: null, description: "Non-negative stock" },
    ],
  };
  return {
    review_version: "offline-review-v1",
    review_fingerprint: "a".repeat(64),
    blueprint_id: "bp-1",
    profile_id: "prof-1",
    provenance: {
      endpoint: "http://127.0.0.1:11434",
      model_name: OFFLINE_MODEL_NAME,
      model_digest: OFFLINE_MODEL_DIGEST,
      prompt_version: "offline-1c-v1",
      correction_prompt_version: "offline-1d-correction-v1",
      catalogue_version: "rule-catalogue-v1",
      evidence_version: "offline-evidence-v1",
      settings: { num_ctx: 4096, num_predict: 1400, temperature: 0, seed: 42, keep_alive: "5m", stream: false, think: false },
    },
    attempts: {
      first_attempt: {
        attempt_number: 1,
        status: "draft_rejected",
        elapsed_s: 2.1,
        error_code: "invalid_response",
        error_reason: "draft_rejected",
        prompt_eval_count: 810,
        eval_count: 420,
        done: true,
        done_reason: "length",
        raw_weight_sum: null,
        usable_after_verification: false,
        executable_covered_count: null,
        executable_total_count: null,
        repair_codes: ["draft_rejected"],
      },
      second_attempt: {
        attempt_number: 2,
        status: "accepted_with_gaps",
        elapsed_s: 3.4,
        error_code: null,
        error_reason: null,
        prompt_eval_count: 900,
        eval_count: 350,
        done: true,
        done_reason: "stop",
        raw_weight_sum: 100,
        usable_after_verification: true,
        executable_covered_count: 2,
        executable_total_count: 3,
        repair_codes: ["missing_positive_strictness"],
      },
      final_status: "accepted_after_retry_with_gaps",
      retry_count: 1,
      used_attempt: 2,
      total_elapsed_s: 5.5,
      correction_codes_sent: ["draft_rejected"],
    },
    initial_draft: { suggested_rules: rules, weights, raw_weights: rawWeights },
    initial_corrections: [{ action: "normalized_weight", code: "weight_adjusted", message: "Adjusted completeness and dropped consistency", rule_id: null, dimension: "completeness" }],
    initial_weight_report: {
      raw_weights: rawWeights,
      raw_total: 100,
      raw_total_valid: true,
      zero_total: false,
      unavailable_dimensions: ["consistency", "accuracy", "timeliness"],
      na_raw_weight: 10,
      na_weight_share_pct: 10,
      normalized_weights: weights,
      usable_weight_sum: 90,
      is_usable: true,
      missing_freshness_priority: false,
      timeliness_all_blank: false,
      adjusted_dimensions: ["completeness", "uniqueness", "validity", "consistency"],
    },
    current_weights: weights,
    current_rules: rules,
    current_corrections: [],
    weight_report: {
      raw_weights: weights,
      raw_total: 100,
      raw_total_valid: true,
      zero_total: false,
      unavailable_dimensions: ["consistency", "accuracy", "timeliness"],
      na_raw_weight: 0,
      na_weight_share_pct: 0,
      normalized_weights: weights,
      usable_weight_sum: 100,
      is_usable: true,
      missing_freshness_priority: true,
      timeliness_all_blank: false,
      adjusted_dimensions: [],
    },
    resolved_validity_checks: rules.validity_checks,
    implicit_validity_active: false,
    displaced_implicit_checks: [{ column: "price", expected_format: "numeric" }],
    coverage: [{ req_id: "req_1", kind: "validity", status: "covered_explicit", matched_rule_id: "val_1", note: "<img src=x onerror=alert(1)>" }],
    previews: [
      { rule_id: "val_1", rule_group: "validity_checks", status: "evaluated", checked: 10, failed: 0, failure_percent: 0, extreme_impact: false, all_failed: false, comparison_mode: null, unintended_text_ordering: false, is_implicit_auto: false, unavailable_reason: null },
      { rule_id: "val_2", rule_group: "validity_checks", status: "zero_eligible", checked: 0, failed: 0, failure_percent: null, extreme_impact: false, all_failed: false, comparison_mode: null, unintended_text_ordering: false, is_implicit_auto: false, unavailable_reason: null },
      { rule_id: "con_1", rule_group: "consistency_rules", status: "unavailable", checked: 0, failed: 0, failure_percent: null, extreme_impact: false, all_failed: false, comparison_mode: null, unintended_text_ordering: false, is_implicit_auto: false, unavailable_reason: "missing_column" },
      { rule_id: "acc_1", rule_group: "accuracy_rules", status: "evaluated", checked: 10, failed: 8, failure_percent: 80, extreme_impact: true, all_failed: false, comparison_mode: null, unintended_text_ordering: true, is_implicit_auto: false, unavailable_reason: null },
    ],
    excluded_rules: [{ rule_group: "consistency_rules", reason_code: "contradicts_explicit_exception", message: "Excluded stock vs reorder", signature_label: "consistency:stock<=reorder" }],
    omitted_rules: [{ rule_group: "validity_checks", reason_code: "capped_limit_12", message: "Omitted at 12-rule cap", signature_label: "validity:extra:numeric" }],
    unresolved_issues: [{ code: "missing_freshness_priority", severity: "warning", message: "Timeliness weight is 0", req_id: null, column: null }],
    repair_codes: ["missing_positive_strictness"],
    executable_covered_count: 2,
    executable_total_count: 3,
    ...overrides,
  };
}

describe("OfflineReviewPanel", () => {
  it("renders full provenance, distinct preview statuses, separated raw vs configured weights, and inert untrusted text", async () => {
    const user = userEvent.setup();
    const review = fixtureReview();
    const { container } = render(
      <OfflineReviewPanel
        initialReview={review}
        activeReview={review}
        currentWeights={review.current_weights}
        currentRules={review.current_rules}
        isPreviewing={false}
        isSumValid
        studioDirty={false}
        previewError={null}
        confirmed={false}
        busy={false}
        onConfirmChange={vi.fn()}
        onPreview={vi.fn()}
        onSwitchBaseline={vi.fn()}
      />
    );
    expect(screen.getByText(OFFLINE_MODEL_DIGEST)).toBeVisible();
    expect(screen.getAllByText(/draft_rejected/).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/offline-1d-correction-v1/)).toBeVisible();
    // Initial raw proposed weights stay separate (in pt) from analyst configured weights (in %).
    const rawTerm = screen.getByText(/Initial raw proposed weights/);
    expect(rawTerm.parentElement).toHaveTextContent("completeness 30.00 pt");
    expect(rawTerm.parentElement).toHaveTextContent("consistency 10.00 pt");
    expect(rawTerm.parentElement).not.toHaveTextContent("30.00%");
    const curTerm = screen.getByText("Current configured weights (analyst choice)");
    expect(curTerm.parentElement).toHaveTextContent("completeness 33.33%");
    expect(curTerm.parentElement).toHaveTextContent("consistency 0.00%");
    expect(curTerm.parentElement).not.toHaveTextContent("consistency 10.00%");

    expect(screen.getByText("10 checked, 0 failed (0.00%)")).toBeVisible();
    expect(screen.getByText("Zero eligible values (0 checked)")).toBeVisible();
    expect(screen.getByText("Unavailable (missing column)")).toBeVisible();
    expect(screen.getByText(/Extreme impact/)).toBeVisible();
    expect(screen.getByText(/Unintended text ordering/)).toBeVisible();
    expect(screen.getByText(/consistency:stock<=reorder/)).toBeVisible();
    expect(screen.getByText(/validity:extra:numeric/)).toBeVisible();

    // Distinct initial vs current unavailable shares (points vs % of raw total)
    const initUnavail = screen.getByText("Initial unavailable share (original draft)");
    expect(initUnavail.parentElement).toHaveTextContent("consistency 10.00 pt");
    expect(initUnavail.parentElement).toHaveTextContent("10.00 pt removed (10.00% of raw total)");
    const curUnavail = screen.getByText("Current unavailable share (fresh preview)");
    expect(curUnavail.parentElement).toHaveTextContent("0.00 pt removed (0.00% of raw total)");

    await user.click(screen.getByText(/Requirement coverage \(1\)/));
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeVisible();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
  });

  it("hides outdated impact, coverage, and redistribution after disabling a check, changing weights, or failed preview, then restores on refresh", async () => {
    const user = userEvent.setup();
    const review = fixtureReview();
    const editedWeights = { completeness: 50, uniqueness: 20, validity: 30, consistency: 0, accuracy: 0, timeliness: 0 };
    const disabledRules = {
      ...review.current_rules,
      validity_checks: review.current_rules.validity_checks.map((r, i) => (i === 0 ? { ...r, enabled: false } : r)),
    };

    // 1. Disabled check & changed weights with invalidated activeReview=null
    const { rerender } = render(
      <OfflineReviewPanel
        initialReview={review}
        activeReview={null}
        currentWeights={editedWeights}
        currentRules={disabledRules}
        isPreviewing={false}
        isSumValid
        studioDirty={false}
        previewError={null}
        confirmed={false}
        busy={false}
        onConfirmChange={vi.fn()}
        onPreview={vi.fn()}
        onSwitchBaseline={vi.fn()}
      />
    );
    const curTerm = screen.getByText("Current configured weights (analyst choice)");
    expect(curTerm.parentElement).toHaveTextContent("completeness 50.00%");
    expect(curTerm.parentElement).toHaveTextContent("validity 30.00%");
    expect(screen.queryByText("10 checked, 0 failed (0.00%)")).not.toBeInTheDocument();
    expect(screen.queryByText(/Replaced automatic check/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Timeliness weight is 0/)).not.toBeInTheDocument();
    expect(screen.getByText(/Outdated impact previews are hidden/)).toBeVisible();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();

    // 2. Failed preview keeps outdated results hidden even if an old activeReview object is passed
    rerender(
      <OfflineReviewPanel
        initialReview={review}
        activeReview={review}
        currentWeights={editedWeights}
        currentRules={disabledRules}
        isPreviewing={false}
        isSumValid
        studioDirty={false}
        previewError="Preview service unavailable."
        confirmed={false}
        busy={false}
        onConfirmChange={vi.fn()}
        onPreview={vi.fn()}
        onSwitchBaseline={vi.fn()}
      />
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Preview service unavailable.");
    expect(screen.queryByText("10 checked, 0 failed (0.00%)")).not.toBeInTheDocument();
    expect(screen.queryByText(review.review_fingerprint)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();

    // Initial verification corrections stay separate and visible inside disclosure while current coverage is hidden
    await user.click(screen.getByText(/Initial verification corrections \(1\) · current coverage pending refresh/));
    expect(screen.getByText(/Adjusted completeness and dropped consistency/)).toBeVisible();
    expect(screen.getByText(/Outdated requirement coverage and current preview adjustments are hidden/)).toBeVisible();

    // 3. Refreshed review restores current impact, fingerprint, and enables confirmation
    const refreshed = fixtureReview({
      review_fingerprint: "b".repeat(64),
      current_weights: editedWeights,
      current_rules: disabledRules,
      weight_report: { ...review.weight_report, raw_weights: editedWeights, normalized_weights: editedWeights },
      previews: [
        { rule_id: "val_2", rule_group: "validity_checks", status: "evaluated", checked: 10, failed: 1, failure_percent: 10, extreme_impact: false, all_failed: false, comparison_mode: null, unintended_text_ordering: false, is_implicit_auto: false, unavailable_reason: null },
      ],
    });
    rerender(
      <OfflineReviewPanel
        initialReview={review}
        activeReview={refreshed}
        currentWeights={editedWeights}
        currentRules={disabledRules}
        isPreviewing={false}
        isSumValid
        studioDirty={false}
        previewError={null}
        confirmed={false}
        busy={false}
        onConfirmChange={vi.fn()}
        onPreview={vi.fn()}
        onSwitchBaseline={vi.fn()}
      />
    );
    expect(screen.getByText("b".repeat(64))).toBeVisible();
    expect(screen.getByText("10 checked, 1 failed (10.00%)")).toBeVisible();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeEnabled();
  });

  it("blocks confirmation and hides outdated impact while Rule Studio has pending edits or weight is unusable", () => {
    const review = fixtureReview();
    const { rerender } = render(
      <OfflineReviewPanel
        initialReview={review}
        activeReview={review}
        currentWeights={review.current_weights}
        currentRules={review.current_rules}
        isPreviewing={false}
        isSumValid
        studioDirty
        previewError={null}
        confirmed={false}
        busy={false}
        onConfirmChange={vi.fn()}
        onPreview={vi.fn()}
        onSwitchBaseline={vi.fn()}
      />
    );
    expect(screen.getByText(/Pending Rule Studio edits/i)).toBeVisible();
    expect(screen.queryByText("10 checked, 0 failed (0.00%)")).not.toBeInTheDocument();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();

    const unusable = fixtureReview({
      weight_report: {
        ...review.weight_report,
        raw_total: 100,
        na_raw_weight: 100,
        na_weight_share_pct: 100,
        usable_weight_sum: 0,
        is_usable: false,
        normalized_weights: null,
      },
    });
    rerender(
      <OfflineReviewPanel
        initialReview={unusable}
        activeReview={unusable}
        currentWeights={unusable.current_weights}
        currentRules={unusable.current_rules}
        isPreviewing={false}
        isSumValid
        studioDirty={false}
        previewError={null}
        confirmed={false}
        busy={false}
        onConfirmChange={vi.fn()}
        onPreview={vi.fn()}
        onSwitchBaseline={vi.fn()}
      />
    );
    expect(screen.getByText(/No usable weight remains\./i)).toBeVisible();
    expect(screen.getByText("Current unavailable share (fresh preview)").parentElement).toHaveTextContent(/cannot redistribute/i);
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();
  });

  it("distinguishes missing historical initial weight report from zero, explains 0/0, and labels DataQ-derived checks and direction warnings", () => {
    const base = fixtureReview();
    const review = fixtureReview({
      initial_weight_report: null,
      initial_corrections: [
        {
          action: "derived_technical_check",
          code: "derived_technical_check",
          message: "Added DataQ-derived numeric check.",
          rule_id: "val_2",
          dimension: "validity",
        },
      ],
      excluded_rules: [
        {
          rule_group: "consistency_rules",
          reason_code: "unrequested_consistency",
          message: "Excluded consistency:b<=a. Direction warning: Checked 'b <= a': 0/6 pass, 6/6 fail; opposite 'b >= a': 6/6 pass, 0/6 fail.",
          signature_label: "consistency:b<=a",
        },
      ],
      unresolved_issues: [
        {
          code: "suspect_comparison_direction",
          severity: "warning",
          message: "Direction warning: Checked 'a <= b': 0/6 pass, 6/6 fail; opposite 'a >= b': 6/6 pass, 0/6 fail.",
          req_id: null,
          column: "a",
        },
        {
          code: "technical_coverage_gap",
          severity: "warning",
          message: "Missing effective technical format checks for 1 eligible column(s): flag (boolean, missing).",
          req_id: null,
          column: null,
        },
      ],
      executable_covered_count: 0,
      executable_total_count: 0,
      weight_report: {
        ...base.weight_report,
        raw_total: 0,
        na_raw_weight: 0,
        na_weight_share_pct: null,
        usable_weight_sum: 0,
        is_usable: false,
        normalized_weights: null,
      },
    });
    render(
      <OfflineReviewPanel
        initialReview={review}
        activeReview={review}
        currentWeights={review.current_weights}
        currentRules={review.current_rules}
        isPreviewing={false}
        isSumValid
        studioDirty={false}
        previewError={null}
        confirmed={false}
        busy={false}
        onConfirmChange={vi.fn()}
        onPreview={vi.fn()}
        onSwitchBaseline={vi.fn()}
      />
    );
    const initUnavail = screen.getByText("Initial unavailable share (original draft)");
    expect(initUnavail.parentElement).toHaveTextContent(/not recorded for this historical draft/i);
    expect(initUnavail.parentElement).not.toHaveTextContent("0.00 pt removed");
    const curUnavail = screen.getByText("Current unavailable share (fresh preview)");
    expect(curUnavail.parentElement).toHaveTextContent("N/A — 0 raw total");
    expect(screen.getByText(/0\/0 does not mean complete dataset or technical coverage/i)).toBeVisible();
    expect(screen.getByText("DataQ-derived", { exact: true })).toBeVisible();
    expect(screen.getAllByText(/Model-proposed/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/Comparison direction warning/i)).toBeVisible();
    expect(screen.getByText("[Direction warning]")).toBeVisible();
  });
});
