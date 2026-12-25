import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import * as api from "../api";
import {
  OFFLINE_MODEL_DIGEST,
  OFFLINE_MODEL_NAME,
  evaluateInventoryReview,
  validateOfflineScoreResponse,
} from "../offline";
import type {
  BlueprintResponse,
  DatasetUploadResponse,
  OfflineReview,
  QualityReportResponse,
} from "../types";

vi.mock("../api", () => ({
  fetchHealth: vi.fn(),
  uploadDataset: vi.fn(),
  selectDatasetSheet: vi.fn(),
  generateBlueprint: vi.fn(),
  generateOfflineBlueprint: vi.fn(),
  previewOfflineBlueprint: vi.fn(),
  runQualityScore: vi.fn(),
  post: vi.fn(),
  query: vi.fn(),
  datasetPath: (id: string) => `/api/datasets/${encodeURIComponent(id)}`,
  runPath: (r: { dataset_id: string; run_id: string }) =>
    `/api/datasets/${encodeURIComponent(r.dataset_id)}/runs/${encodeURIComponent(r.run_id)}`,
}));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const PINNED_SETTINGS = {
  num_ctx: 4096,
  num_predict: 1400,
  temperature: 0,
  seed: 42,
  keep_alive: "5m",
  stream: false,
  think: false,
};

const UPLOAD: DatasetUploadResponse = {
  dataset_id: "ds-inv",
  filename: "inventory.csv",
  sheet_name: null,
  row_count: 12,
  col_count: 6,
  overall_null_percentage: 0,
  profile_id: "prof-1",
  columns: [
    { name: "sku", inferred_type: "text", null_count: 0, null_percentage: 0, unique_count: 12, unique_percentage: 100, min_value: null, max_value: null },
    { name: "price", inferred_type: "numeric", null_count: 0, null_percentage: 0, unique_count: 12, unique_percentage: 100, min_value: 1, max_value: 12 },
  ],
  preview_rows: [],
};

function makeReview(fingerprint: string, weights = { completeness: 25, uniqueness: 25, validity: 50, consistency: 0, accuracy: 0, timeliness: 0 }): OfflineReview {
  return {
    review_version: "offline-review-v1",
    review_fingerprint: fingerprint,
    blueprint_id: "bp-off-1",
    profile_id: "prof-1",
    provenance: {
      endpoint: "http://127.0.0.1:11434",
      model_name: OFFLINE_MODEL_NAME,
      model_digest: OFFLINE_MODEL_DIGEST,
      prompt_version: "offline-1c-v1",
      correction_prompt_version: null,
      catalogue_version: "rule-catalogue-v1",
      evidence_version: "offline-evidence-v1",
      settings: { ...PINNED_SETTINGS },
    },
    attempts: {
      first_attempt: {
        attempt_number: 1,
        status: "accepted",
        elapsed_s: 1.5,
        error_code: null,
        error_reason: null,
        prompt_eval_count: 700,
        eval_count: 200,
        done: true,
        done_reason: "stop",
        raw_weight_sum: 100,
        usable_after_verification: true,
        executable_covered_count: 1,
        executable_total_count: 1,
        repair_codes: [],
      },
      second_attempt: null,
      final_status: "accepted",
      retry_count: 0,
      used_attempt: 1,
      total_elapsed_s: 1.5,
      correction_codes_sent: [],
    },
    initial_draft: {
      suggested_rules: {
        validity_checks: [{ id: "val_1", enabled: true, column: "price", expected_format: "positive", description: "Positive price" }],
        consistency_rules: [],
        accuracy_rules: [],
      },
      weights,
      raw_weights: weights,
    },
    initial_corrections: [],
    initial_weight_report: {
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
      missing_freshness_priority: false,
      timeliness_all_blank: false,
      adjusted_dimensions: [],
    },
    current_weights: weights,
    current_rules: {
      validity_checks: [{ id: "val_1", enabled: true, column: "price", expected_format: "positive", description: "Positive price" }],
      consistency_rules: [],
      accuracy_rules: [],
    },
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
      missing_freshness_priority: false,
      timeliness_all_blank: false,
      adjusted_dimensions: [],
    },
    resolved_validity_checks: [{ id: "val_1", enabled: true, column: "price", expected_format: "positive", description: "Positive price" }],
    implicit_validity_active: false,
    displaced_implicit_checks: [{ column: "price", expected_format: "numeric" }],
    coverage: [{ req_id: "req_1", kind: "validity", status: "covered_explicit", matched_rule_id: "val_1", note: "price positive" }],
    previews: [{ rule_id: "val_1", rule_group: "validity_checks", status: "evaluated", checked: 12, failed: 0, failure_percent: 0, extreme_impact: false, all_failed: false, comparison_mode: null, unintended_text_ordering: false, is_implicit_auto: false, unavailable_reason: null }],
    excluded_rules: [],
    omitted_rules: [],
    unresolved_issues: [],
    repair_codes: [],
    executable_covered_count: 1,
    executable_total_count: 1,
  };
}

function makeBlueprint(fp: string, digest = OFFLINE_MODEL_DIGEST): BlueprintResponse {
  const rev = makeReview(fp);
  rev.provenance.model_digest = digest;
  return {
    blueprint_id: "bp-off-1",
    dataset_id: "ds-inv",
    provider_used: "ollama",
    model_used: OFFLINE_MODEL_NAME,
    fallback_triggered: false,
    fallback_reason: null,
    weights: rev.current_weights,
    overall_strategy: "Local verified inventory plan.",
    dimension_rationales: { completeness: "c", uniqueness: "u", validity: "v", consistency: "co", accuracy: "a", timeliness: "t" },
    suggested_rules: rev.current_rules,
    profile_id: "prof-1",
    origins: [{ id: "val_1", origin: "planner", editable: false, source_rule_id: null, original_origin: null }],
    offline_review: rev,
  };
}

function makeReport(fp = "a".repeat(64), digest = OFFLINE_MODEL_DIGEST): QualityReportResponse {
  return {
    run_id: "run-off-1",
    dataset_id: "ds-inv",
    blueprint_id: "bp-off-1",
    overall_score: 100,
    health_status: "Excellent",
    dimensions: [
      { dimension: "completeness", status: "evaluated", score: 100, configured_weight: 25, effective_weight: 25, summary: "All populated.", checked_count: 24, failed_count: 0, issues: [] },
    ],
    column_diagnostics: [],
    provider_used: "ollama",
    model_used: OFFLINE_MODEL_NAME,
    created_at: "2026-12-25T00:00:00+00:00",
    approved_config: {
      blueprint_id: "bp-off-1",
      weights: makeReview(fp).current_weights,
      rules: makeReview(fp).current_rules,
      questionnaire: {
        business_domain: "Supply Chain / Inventory",
        business_purpose: "Audit inventory records.",
        primary_key_column: "sku",
        date_column: null,
        freshness: "historical",
        critical_rules_notes: null,
      },
      selected_sheet: null,
      filename: "inventory.csv",
      file_sha256: "f".repeat(64),
      reference_utc: "2026-12-25T00:00:00+00:00",
      scoring_version: "1.0.1",
      warnings: [],
      evidence: {
        profile_id: "prof-1",
        schema_hash: "e".repeat(64),
        reader: { format: "csv", reader_version: "1", encoding: "utf-8", delimiter: ",", selected_sheet: null, cleaned_format: "csv" },
        template: null,
        parent_blueprint_id: null,
        origins: [],
        resolved_validity_checks: [],
        approval_hash: "d".repeat(64),
        offline_provenance: {
          review_version: "offline-review-v1",
          review_fingerprint: fp,
          mode: "offline",
          endpoint: "http://127.0.0.1:11434",
          model_name: OFFLINE_MODEL_NAME,
          model_digest: digest,
          prompt_version: "offline-1c-v1",
          correction_prompt_version: null,
          catalogue_version: "rule-catalogue-v1",
          evidence_version: "offline-evidence-v1",
          settings: { ...PINNED_SETTINGS },
          final_status: "accepted",
          retry_count: 0,
          used_attempt: 1,
          total_elapsed_s: 1.5,
          first_attempt_status: "accepted",
          first_attempt_error_code: null,
          first_attempt_error_reason: null,
          second_attempt_status: null,
          correction_codes_sent: [],
          correction_count: 0,
          excluded_count: 0,
          omitted_count: 0,
          unresolved_issue_count: 0,
          executable_covered_count: 1,
          executable_total_count: 1,
          raw_weights: makeReview(fp).current_weights,
          initial_normalized_weights: makeReview(fp).current_weights,
          implicit_validity_active: false,
          displaced_implicit_checks: [],
        },
      },
    },
  };
}

async function goToContext(user: ReturnType<typeof userEvent.setup>) {
  render(<App />);
  await waitFor(() => expect(api.fetchHealth).toHaveBeenCalled());
  const fileInput = document.querySelector("input[type=file]") as HTMLInputElement;
  await user.upload(fileInput, new File(["sku,price\nA,1\n"], "inventory.csv", { type: "text/csv" }));
  await user.click(await screen.findByRole("button", { name: /Continue to context/i }));
  await screen.findByRole("heading", { name: "Dataset context" });
}

describe("OfflinePlanning workflow", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.uploadDataset).mockResolvedValue(UPLOAD);
  });

  it("hides Offline AI when capability flag is false or absent and defaults to local", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: false,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: false,
    });
    await goToContext(user);
    expect(screen.getByRole("radio", { name: "Plan on this computer" })).toBeChecked();
    expect(screen.queryByRole("radio", { name: /local Qwen3\.5/i })).not.toBeInTheDocument();
  });

  it("rejects mismatched offline plans (baseline fallback or wrong digest) and mismatched score responses", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: false,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: true,
    });
    // 1. Offline request returning default_fallback baseline must be rejected.
    const fallbackBp = makeBlueprint("a".repeat(64));
    fallbackBp.provider_used = "default_fallback";
    fallbackBp.offline_review = null;
    vi.mocked(api.generateOfflineBlueprint).mockResolvedValueOnce(fallbackBp);
    await goToContext(user);
    await user.click(screen.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }));
    await user.selectOptions(screen.getByLabelText(/Business domain/i), "Supply Chain / Inventory");
    await user.type(screen.getByLabelText(/Dataset purpose/i), "Audit inventory records.");
    await user.click(screen.getByRole("button", { name: /Generate offline AI blueprint/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/unverified or mismatched draft/i);
    expect(screen.getByRole("heading", { name: "Dataset context" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Run quality checks" })).not.toBeInTheDocument();

    // 2. Offline request returning wrong model digest must be rejected without enabling confirm.
    vi.mocked(api.generateOfflineBlueprint).mockResolvedValueOnce(makeBlueprint("a".repeat(64), "0".repeat(64)));
    await user.click(screen.getByRole("button", { name: "Retry offline AI" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/unverified or mismatched draft/i);
    expect(screen.queryByLabelText(/I have reviewed/i)).not.toBeInTheDocument();

    // 3. Valid plan + four independent approved_config mismatches (outer IDs/pin/fingerprint unchanged) + matching success.
    const validPlan = makeBlueprint("a".repeat(64));
    const expectedQ = {
      business_domain: "Supply Chain / Inventory",
      business_purpose: "Audit inventory records.",
      primary_key_column: null,
      date_column: null,
      freshness: "historical" as const,
      critical_rules_notes: null,
    };
    const matchingReport = makeReport("a".repeat(64));
    matchingReport.approved_config!.questionnaire = { ...expectedQ };
    expect(
      validateOfflineScoreResponse(matchingReport, {
        dataset_id: "ds-inv",
        blueprint_id: "bp-off-1",
        profile_id: "prof-1",
        review_fingerprint: "a".repeat(64),
        weights: validPlan.weights,
        rules: validPlan.suggested_rules,
        questionnaire: expectedQ,
      })
    ).toBe(true);

    const mismatchedReports: [string, QualityReportResponse][] = [
      [
        "approved_config.blueprint_id",
        (() => {
          const r = makeReport("a".repeat(64));
          r.approved_config!.questionnaire = { ...expectedQ };
          r.approved_config!.blueprint_id = "bp-other";
          return r;
        })(),
      ],
      [
        "approved_config.weights",
        (() => {
          const r = makeReport("a".repeat(64));
          r.approved_config!.questionnaire = { ...expectedQ };
          r.approved_config!.weights = { ...r.approved_config!.weights, completeness: 26, uniqueness: 24 };
          return r;
        })(),
      ],
      [
        "approved_config.rules",
        (() => {
          const r = makeReport("a".repeat(64));
          r.approved_config!.questionnaire = { ...expectedQ };
          r.approved_config!.rules = {
            ...r.approved_config!.rules,
            validity_checks: r.approved_config!.rules.validity_checks.map((c) => ({ ...c, enabled: false })),
          };
          return r;
        })(),
      ],
      [
        "approved_config.questionnaire",
        (() => {
          const r = makeReport("a".repeat(64));
          r.approved_config!.questionnaire = { ...expectedQ, business_purpose: "Tampered purpose." };
          return r;
        })(),
      ],
    ];
    vi.mocked(api.generateOfflineBlueprint).mockResolvedValueOnce(validPlan);
    await user.click(screen.getByRole("button", { name: "Retry offline AI" }));
    await screen.findByRole("heading", { name: "Offline AI scoring blueprint review" });
    for (const [label, badReport] of mismatchedReports) {
      expect(
        validateOfflineScoreResponse(badReport, {
          dataset_id: "ds-inv",
          blueprint_id: "bp-off-1",
          profile_id: "prof-1",
          review_fingerprint: "a".repeat(64),
          weights: validPlan.weights,
          rules: validPlan.suggested_rules,
          questionnaire: expectedQ,
        }),
        `Expected rejection for ${label}`
      ).toBe(false);
    }
    vi.mocked(api.runQualityScore).mockResolvedValueOnce(mismatchedReports[0][1]);
    await user.click(screen.getByLabelText(/I have reviewed/i));
    await user.click(screen.getByRole("button", { name: "Run quality checks" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/did not match the verified approval identity/i);
    expect(screen.queryByRole("heading", { name: "Quality dashboard" })).not.toBeInTheDocument();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();

    // 4. Shared live inventory review evaluator handles valid, corrected, missing, and forbidden drafts.
    const makeInvBp = (): BlueprintResponse => {
      const w = { completeness: 33.33, uniqueness: 22.22, validity: 44.45, consistency: 0, accuracy: 0, timeliness: 0 };
      const rules = {
        validity_checks: [
          { id: "v_stock", enabled: true, column: "units_in_stock", expected_format: "non_negative" as const, description: "Stock >= 0" },
          { id: "v_reord", enabled: true, column: "reorder_level", expected_format: "non_negative" as const, description: "Reorder >= 0" },
          { id: "v_price", enabled: true, column: "price", expected_format: "positive" as const, description: "Price > 0" },
        ],
        consistency_rules: [],
        accuracy_rules: [],
      };
      const rev = makeReview("a".repeat(64), w);
      rev.initial_draft = { suggested_rules: rules, weights: w, raw_weights: w };
      rev.current_rules = rules;
      rev.current_weights = w;
      rev.weight_report = { ...rev.weight_report, raw_weights: w, normalized_weights: w };
      rev.resolved_validity_checks = rules.validity_checks;
      rev.executable_covered_count = 3;
      rev.executable_total_count = 3;
      rev.coverage = [
        { req_id: "r_key", kind: "unique_key", status: "covered_builtin", matched_rule_id: null, note: "Built-in uniqueness key." },
        { req_id: "r_stock", kind: "validity", status: "covered_explicit", matched_rule_id: "v_stock", note: "units_in_stock >= 0" },
        { req_id: "r_reord", kind: "validity", status: "covered_explicit", matched_rule_id: "v_reord", note: "reorder_level >= 0" },
        { req_id: "r_price", kind: "validity", status: "covered_explicit", matched_rule_id: "v_price", note: "price > 0" },
        { req_id: "r_exc", kind: "forbidden_comparison", status: "unresolved_exception", matched_rule_id: null, note: "Stock may be below or above reorder level." },
      ];
      rev.previews = rules.validity_checks.map((r) => ({
        rule_id: r.id,
        rule_group: "validity_checks" as const,
        status: "evaluated" as const,
        checked: 12,
        failed: 0,
        failure_percent: 0,
        extreme_impact: false,
        all_failed: false,
        comparison_mode: null,
        unintended_text_ordering: false,
        is_implicit_auto: false,
        unavailable_reason: null,
      }));
      rev.unresolved_issues = [{ code: "implicit_validity_displaced", severity: "warning", message: "Replaced auto checks.", req_id: null, column: null }];
      return {
        ...makeBlueprint("a".repeat(64)),
        weights: w,
        suggested_rules: rules,
        offline_review: rev,
      };
    };

    const okInv = evaluateInventoryReview(makeInvBp(), 12);
    expect(okInv.ok, okInv.errors.join("; ")).toBe(true);
    expect(okInv.builtinKeyItem?.kind).toBe("unique_key");
    expect(okInv.exceptionItem?.kind).toBe("forbidden_comparison");

    const correctedBp = makeInvBp();
    correctedBp.offline_review!.attempts.final_status = "accepted_with_corrections";
    correctedBp.offline_review!.initial_corrections = [
      { action: "normalized_weight", code: "weight_adjusted", message: "Adjusted weights.", rule_id: null, dimension: "completeness" },
    ];
    correctedBp.offline_review!.excluded_rules = [
      { rule_group: "consistency_rules", reason_code: "contradicts_explicit_exception", message: "Excluded stock<=reorder.", signature_label: "consistency:units_in_stock<=reorder_level" },
    ];
    const corrRes = evaluateInventoryReview(correctedBp, 12);
    expect(corrRes.ok, corrRes.errors.join("; ")).toBe(true);
    expect(corrRes.excludedLabels).toEqual(["consistency:units_in_stock<=reorder_level"]);

    const missingBp = makeInvBp();
    missingBp.suggested_rules.validity_checks = missingBp.suggested_rules.validity_checks.filter((r) => r.column !== "price");
    missingBp.offline_review!.executable_covered_count = 2;
    expect(evaluateInventoryReview(missingBp, 12).ok).toBe(false);

    const forbiddenBp = makeInvBp();
    forbiddenBp.suggested_rules.consistency_rules = [
      { id: "c_bad", enabled: true, left_col: "units_in_stock", operator: ">=", right_col: "reorder_level", description: "Bad comparison" },
    ];
    expect(evaluateInventoryReview(forbiddenBp, 12).ok).toBe(false);

    const gapBp = makeInvBp();
    gapBp.offline_review!.coverage.push({ req_id: "r_gap", kind: "validity", status: "uncovered", matched_rule_id: null, note: "Gap" });
    expect(evaluateInventoryReview(gapBp, 12).ok).toBe(false);
  });

  it("requires opt-in, review, preview on edit, confirmation, and invalidates dashboard permanently when context changes and reverts", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: true,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: true,
    });
    const fp1 = "a".repeat(64);
    const fp2 = "b".repeat(64);
    const updatedWeights = { completeness: 30, uniqueness: 20, validity: 50, consistency: 0, accuracy: 0, timeliness: 0 };
    const report2 = makeReport(fp2);
    report2.approved_config!.weights = { ...updatedWeights };
    report2.approved_config!.questionnaire = {
      business_domain: "Supply Chain / Inventory",
      business_purpose: "Audit inventory records.",
      primary_key_column: null,
      date_column: null,
      freshness: "historical",
      critical_rules_notes: null,
    };
    vi.mocked(api.generateOfflineBlueprint).mockResolvedValue(makeBlueprint(fp1));
    vi.mocked(api.previewOfflineBlueprint).mockResolvedValue(makeReview(fp2, updatedWeights));
    vi.mocked(api.runQualityScore).mockResolvedValue(report2);

    await goToContext(user);
    expect(screen.getByRole("radio", { name: "Plan on this computer" })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }));
    expect(screen.getByText(/readiness is verified only when you request a draft/i)).toBeVisible();
    await user.selectOptions(screen.getByLabelText(/Business domain/i), "Supply Chain / Inventory");
    await user.type(screen.getByLabelText(/Dataset purpose/i), "Audit inventory records.");
    await user.click(screen.getByRole("button", { name: /Generate offline AI blueprint/i }));

    await screen.findByRole("heading", { name: "Offline AI scoring blueprint review" });
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeDisabled();
    expect(screen.getByText(OFFLINE_MODEL_DIGEST)).toBeVisible();

    await user.click(screen.getByLabelText(/I have reviewed/i));
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeEnabled();
    const comp = screen.getByLabelText("Completeness weight");
    await user.clear(comp);
    await user.type(comp, "30");
    const uniq = screen.getByLabelText("Uniqueness weight");
    await user.clear(uniq);
    await user.type(uniq, "20");
    expect(screen.getByText(/Review invalidated/i)).toBeVisible();
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Preview current changes" }));
    await waitFor(() => expect(screen.getByText(fp2)).toBeVisible());
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeDisabled();
    await user.click(screen.getByLabelText(/I have reviewed/i));
    await user.click(screen.getByRole("button", { name: "Run quality checks" }));

    await screen.findByRole("heading", { name: "Quality dashboard" });
    expect(api.runQualityScore).toHaveBeenCalledWith(
      "ds-inv",
      expect.objectContaining({ blueprint_id: "bp-off-1" }),
      expect.objectContaining({ offlineReviewFingerprint: fp2 })
    );
    await user.click(screen.getByText("Saved run settings"));
    expect(screen.getByText(`Offline AI · ${OFFLINE_MODEL_NAME}`)).toBeVisible();
    expect(screen.getByText(OFFLINE_MODEL_DIGEST)).toBeVisible();

    // Return to context, edit purpose, then restore original text verbatim -> old offline dashboard MUST remain locked.
    await user.click(screen.getByRole("button", { name: "Adjust blueprint and re-score" }));
    await screen.findByRole("heading", { name: "Offline AI scoring blueprint review" });
    await user.click(screen.getByRole("button", { name: "Back to context" }));
    const purpose = await screen.findByLabelText(/Dataset purpose/i);
    await user.type(purpose, " X");
    await user.clear(purpose);
    await user.type(purpose, "Audit inventory records.");
    expect(screen.getByRole("button", { name: "Step 4, Quality Dashboard" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: "Step 3, Blueprint Review" })).toHaveAttribute("aria-disabled", "true");
  });

  it("offers explicit retry and switch to local baseline on failure without silent fallback", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: false,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: true,
    });
    vi.mocked(api.generateOfflineBlueprint).mockRejectedValue(new Error("Local Ollama service is unavailable."));
    await goToContext(user);
    await user.click(screen.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }));
    await user.selectOptions(screen.getByLabelText(/Business domain/i), "Supply Chain / Inventory");
    await user.type(screen.getByLabelText(/Dataset purpose/i), "Audit.");
    await user.click(screen.getByRole("button", { name: /Generate offline AI blueprint/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Local Ollama service is unavailable.");
    expect(api.generateBlueprint).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Retry offline AI" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Switch to local baseline" }));
    expect(screen.getByRole("radio", { name: "Plan on this computer" })).toBeChecked();
    expect(api.generateBlueprint).not.toHaveBeenCalled();
  });

  it("ignores obsolete preview success and error arriving while a newer preview request is still pending", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: false,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: true,
    });
    const staleSuccessDef = deferred<OfflineReview>();
    const activePreviewDef = deferred<OfflineReview>();
    const staleErrDef = deferred<OfflineReview>();
    const finalPreviewDef = deferred<OfflineReview>();
    const fpActive = "e".repeat(64);
    const fpFinal = "f".repeat(64);

    vi.mocked(api.generateOfflineBlueprint).mockResolvedValue(makeBlueprint("a".repeat(64)));
    vi.mocked(api.previewOfflineBlueprint)
      .mockReturnValueOnce(staleSuccessDef.promise)
      .mockReturnValueOnce(activePreviewDef.promise)
      .mockReturnValueOnce(staleErrDef.promise)
      .mockReturnValueOnce(finalPreviewDef.promise);

    await goToContext(user);
    await user.click(screen.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }));
    await user.selectOptions(screen.getByLabelText(/Business domain/i), "Supply Chain / Inventory");
    await user.type(screen.getByLabelText(/Dataset purpose/i), "Audit.");
    await user.click(screen.getByRole("button", { name: /Generate offline AI blueprint/i }));
    await screen.findByRole("heading", { name: "Offline AI scoring blueprint review" });

    // Start preview #1, invalidate by editing weight back to 25, then start preview #2 (pending).
    await user.click(screen.getByRole("button", { name: "Preview current changes" }));
    const comp = screen.getByLabelText("Completeness weight");
    await user.clear(comp);
    await user.type(comp, "30");
    await user.clear(comp);
    await user.type(comp, "25");
    await user.click(screen.getByRole("button", { name: "Preview current changes" }));
    expect(api.previewOfflineBlueprint).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/Re-verifying current weights/i)).toBeVisible();

    // Resolve stale preview #1 while preview #2 is still pending -> must NOT overwrite or stop loading.
    staleSuccessDef.resolve(makeReview("c".repeat(64)));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("c".repeat(64))).not.toBeInTheDocument();
    expect(screen.getByText(/Re-verifying current weights/i)).toBeVisible();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();

    // Now preview #2 resolves cleanly.
    activePreviewDef.resolve(makeReview(fpActive));
    await waitFor(() => expect(screen.getByText(fpActive)).toBeVisible());
    expect(screen.getByLabelText(/I have reviewed/i)).toBeEnabled();

    // Start preview #3, edit weight back to 25, start preview #4 (pending), then reject stale #3.
    await user.click(screen.getByRole("button", { name: "Preview current changes" }));
    await user.clear(comp);
    await user.type(comp, "30");
    await user.clear(comp);
    await user.type(comp, "25");
    await user.click(screen.getByRole("button", { name: "Preview current changes" }));
    expect(api.previewOfflineBlueprint).toHaveBeenCalledTimes(4);
    staleErrDef.reject(new Error("OBSOLETE_PREVIEW_ERROR"));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText(/OBSOLETE_PREVIEW_ERROR/)).not.toBeInTheDocument();
    expect(screen.getByText(/Re-verifying current weights/i)).toBeVisible();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();

    finalPreviewDef.resolve(makeReview(fpFinal));
    await waitFor(() => expect(screen.getByText(fpFinal)).toBeVisible());
    expect(screen.getByLabelText(/I have reviewed/i)).toBeEnabled();
  });

  it("ignores obsolete planning response after cancel and switching modes", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: false,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: true,
    });
    const slowPlan = deferred<BlueprintResponse>();
    vi.mocked(api.generateOfflineBlueprint).mockReturnValueOnce(slowPlan.promise);

    await goToContext(user);
    await user.click(screen.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }));
    await user.selectOptions(screen.getByLabelText(/Business domain/i), "Supply Chain / Inventory");
    await user.type(screen.getByLabelText(/Dataset purpose/i), "Audit.");
    await user.click(screen.getByRole("button", { name: /Generate offline AI blueprint/i }));
    await user.click(await screen.findByRole("button", { name: "Cancel request" }));
    await user.click(screen.getByRole("radio", { name: "Plan on this computer" }));
    slowPlan.resolve(makeBlueprint("d".repeat(64)));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByRole("heading", { name: "Dataset context" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: /blueprint review/i })).not.toBeInTheDocument();
  });

  it("disables controls while score is pending and invalidates dashboard when weight changes after scoring", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: false,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: true,
    });
    const slowScore = deferred<QualityReportResponse>();
    const reportScore = makeReport("a".repeat(64));
    reportScore.approved_config!.questionnaire = {
      business_domain: "Supply Chain / Inventory",
      business_purpose: "Audit.",
      primary_key_column: null,
      date_column: null,
      freshness: "historical",
      critical_rules_notes: null,
    };
    vi.mocked(api.generateOfflineBlueprint).mockResolvedValue(makeBlueprint("a".repeat(64)));
    vi.mocked(api.runQualityScore).mockReturnValueOnce(slowScore.promise);

    await goToContext(user);
    await user.click(screen.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }));
    await user.selectOptions(screen.getByLabelText(/Business domain/i), "Supply Chain / Inventory");
    await user.type(screen.getByLabelText(/Dataset purpose/i), "Audit.");
    await user.click(screen.getByRole("button", { name: /Generate offline AI blueprint/i }));
    await screen.findByRole("heading", { name: "Offline AI scoring blueprint review" });
    await user.click(screen.getByLabelText(/I have reviewed/i));
    await user.click(screen.getByRole("button", { name: "Run quality checks" }));

    expect(api.runQualityScore).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Completeness weight")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Back to context" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "History" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Scoring dataset/i })).toBeDisabled();

    slowScore.resolve(reportScore);
    await screen.findByRole("heading", { name: "Quality dashboard" });

    // Going back and changing weight invalidates the Results step and requires re-preview and re-confirmation.
    await user.click(screen.getByRole("button", { name: "Adjust blueprint and re-score" }));
    const comp = await screen.findByLabelText("Completeness weight");
    await user.clear(comp);
    await user.type(comp, "30");
    expect(screen.getByRole("button", { name: "Step 4, Quality Dashboard" })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();
  });

  it("drives a real mocked Rule Studio child revision while preserving original explanations and requiring re-confirmation", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: false,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: true,
    });
    const fp1 = "a".repeat(64);
    const fp2 = "b".repeat(64);
    const initRaw = { completeness: 30, uniqueness: 25, validity: 35, consistency: 10, accuracy: 0, timeliness: 0 };
    const initNorm = { completeness: 33.33, uniqueness: 27.78, validity: 38.89, consistency: 0, accuracy: 0, timeliness: 0 };
    const bp = makeBlueprint(fp1);
    bp.weights = initNorm;
    bp.overall_strategy = "Initial draft summary: grounded verified facts.";
    bp.dimension_rationales = {
      ...bp.dimension_rationales,
      consistency: "Initial draft — Unavailable (0 enabled cross-column comparison rules). Weight: 10.00 pt raw removed.",
    };
    bp.offline_review!.initial_draft = { suggested_rules: bp.suggested_rules, weights: initNorm, raw_weights: initRaw };
    bp.offline_review!.initial_weight_report = {
      ...bp.offline_review!.initial_weight_report!,
      raw_weights: initRaw,
      raw_total: 100,
      unavailable_dimensions: ["consistency", "accuracy", "timeliness"],
      na_raw_weight: 10,
      na_weight_share_pct: 10,
      usable_weight_sum: 90,
      normalized_weights: initNorm,
    };
    bp.offline_review!.current_weights = initNorm;
    bp.offline_review!.executable_covered_count = 0;
    bp.offline_review!.executable_total_count = 0;
    bp.offline_review!.initial_corrections = [
      {
        action: "derived_technical_check",
        code: "derived_technical_check",
        message: "Added DataQ-derived check.",
        rule_id: "val_1",
        dimension: "validity",
      },
    ];
    bp.offline_review!.weight_report = {
      ...bp.offline_review!.weight_report,
      raw_weights: initNorm,
      raw_total: 100,
      unavailable_dimensions: ["validity", "consistency", "accuracy", "timeliness"],
      na_raw_weight: 38.89,
      na_weight_share_pct: 38.89,
      usable_weight_sum: 61.11,
      normalized_weights: { completeness: 54.54, uniqueness: 45.46, validity: 0, consistency: 0, accuracy: 0, timeliness: 0 },
    };
    bp.offline_review!.previews = [
      {
        ...bp.offline_review!.previews[0],
        status: "zero_eligible",
        checked: 0,
        failed: 0,
        failure_percent: null,
      },
    ];
    bp.offline_review!.unresolved_issues = [
      {
        code: "technical_coverage_gap",
        severity: "warning",
        message: "Missing technical check on extra_col.",
        req_id: null,
        column: null,
      },
    ];

    const childRules = {
      ...bp.suggested_rules,
      consistency_rules: [
        {
          id: "con_custom_1",
          enabled: true,
          left_col: "sku",
          operator: "<=" as const,
          right_col: "price",
          description: "Custom consistency rule",
        },
      ],
    };
    const childBp: BlueprintResponse = {
      ...bp,
      blueprint_id: "bp-off-2",
      parent_blueprint_id: "bp-off-1",
      suggested_rules: childRules,
      origins: [
        ...bp.origins!,
        { id: "con_custom_1", origin: "custom", editable: true, source_rule_id: null, original_origin: null },
      ],
      offline_review: {
        ...bp.offline_review!,
        blueprint_id: "bp-off-2",
        review_fingerprint: fp2,
        current_rules: childRules,
        current_weights: initNorm,
        weight_report: {
          ...bp.offline_review!.weight_report,
          raw_weights: initNorm,
          unavailable_dimensions: ["validity", "accuracy", "timeliness"],
          na_raw_weight: 38.89,
          na_weight_share_pct: 38.89,
          usable_weight_sum: 61.11,
        },
        previews: [
          ...bp.offline_review!.previews,
          {
            rule_id: "con_custom_1",
            rule_group: "consistency_rules",
            status: "evaluated",
            checked: 12,
            failed: 0,
            failure_percent: 0,
            extreme_impact: false,
            all_failed: false,
            comparison_mode: "text",
            unintended_text_ordering: true,
            is_implicit_auto: false,
            unavailable_reason: null,
          },
        ],
        unresolved_issues: [],
      },
    };
    vi.mocked(api.generateOfflineBlueprint).mockResolvedValue(bp);
    vi.mocked(api.post).mockResolvedValueOnce(childBp);

    await goToContext(user);
    await user.click(screen.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }));
    await user.selectOptions(screen.getByLabelText(/Business domain/i), "Supply Chain / Inventory");
    await user.type(screen.getByLabelText(/Dataset purpose/i), "Audit.");
    await user.click(screen.getByRole("button", { name: /Generate offline AI blueprint/i }));

    await screen.findByRole("heading", { name: "Offline AI scoring blueprint review" });
    expect(screen.getByText(/Initial draft strategy and rationales describe the original verified proposal/i)).toBeVisible();
    expect(screen.getByText(/0\/0 stated executable requirements/i)).toBeVisible();
    expect(screen.getByText("1 enabled · 0 eligible (N/A)")).toBeVisible();
    expect(screen.getAllByText("0 · N/A (add in Rule Studio)").length).toBe(2);
    // Validity segment in weight-bar must be hatched when zero eligible!
    expect(document.querySelectorAll(".weight-fill")[2]).toHaveClass("hatch");
    expect(document.querySelectorAll(".weight-fill")[4]).toHaveClass("hatch");

    await user.click(screen.getByText(/Suggested rules/i));
    expect(await screen.findByText("DataQ-derived technical check")).toBeVisible();

    // Confirm initial draft, then open Rule Studio and create a real child revision adding consistency
    await user.click(screen.getByLabelText(/I have reviewed/i));
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeEnabled();

    await user.click(screen.getByText("Rule studio"));
    await user.click(screen.getByRole("button", { name: "Add consistency rule" }));
    // Pending Rule Studio edits disable confirm & hide stale current preview while keeping initial evidence
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();
    expect(screen.getByText("Initial unavailable share (original draft)").parentElement).toHaveTextContent("10.00 pt removed (10.00% of raw total)");
    await user.click(screen.getByRole("button", { name: "Apply rule changes" }));

    await waitFor(() => expect(api.post).toHaveBeenCalledWith(
      "/api/datasets/ds-inv/blueprints/bp-off-1/revisions",
      expect.objectContaining({
        profile_id: "prof-1",
        custom: expect.arrayContaining([expect.objectContaining({ kind: "consistency", left_col: "sku", right_col: "price" })]),
      }),
      expect.any(AbortSignal)
    ));
    await waitFor(() => expect(screen.getByText(fp2)).toBeVisible());

    // Original initial explanations and initial unavailable share remain immutable
    expect(screen.getByText("Initial draft summary: grounded verified facts.")).toBeVisible();
    expect(screen.getByText(/Initial draft — Unavailable \(0 enabled cross-column comparison rules\)/)).toBeVisible();
    expect(screen.getByText("Initial unavailable share (original draft)").parentElement).toHaveTextContent("10.00 pt removed (10.00% of raw total)");
    // Current applicability updated: consistency is now 1 enabled · 1 evaluable and NOT hatched
    expect(screen.getByText("1 enabled · 1 evaluable")).toBeVisible();
    expect(document.querySelectorAll(".weight-fill")[4]).not.toHaveClass("hatch");
    expect(screen.getByText("Custom / revised · Unintended text ordering · mode: text")).toBeVisible();
    // Fresh child review requires explicit re-confirmation before running checks
    expect(screen.getByLabelText(/I have reviewed/i)).not.toBeChecked();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeEnabled();
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeDisabled();
  });

  it("shows honest unusable-weight caption in BlueprintStep and recovers after valid edit and preview refresh", async () => {
    const user = userEvent.setup();
    vi.mocked(api.fetchHealth).mockResolvedValue({
      status: "ok",
      gemini_configured: false,
      gemini_model: "gemini-4-hydrogen",
      groq_configured: false,
      groq_model: "openai/gpt-oss-120b",
      offline_ai_enabled: true,
    });
    const fpInit = "1".repeat(64);
    const fpUnusable = "2".repeat(64);
    const fpRecovered = "3".repeat(64);
    const initWeights = { completeness: 50, uniqueness: 50, validity: 0, consistency: 0, accuracy: 0, timeliness: 0 };
    const unusableWeights = { completeness: 0, uniqueness: 0, validity: 0, consistency: 0, accuracy: 100, timeliness: 0 };
    const recoveredWeights = { completeness: 60, uniqueness: 40, validity: 0, consistency: 0, accuracy: 0, timeliness: 0 };

    const bp = makeBlueprint(fpInit);
    bp.weights = initWeights;
    bp.offline_review!.initial_draft = { suggested_rules: bp.suggested_rules, weights: initWeights, raw_weights: initWeights };
    bp.offline_review!.initial_weight_report = {
      ...bp.offline_review!.initial_weight_report!,
      raw_weights: initWeights,
      normalized_weights: initWeights,
    };
    bp.offline_review!.current_weights = initWeights;
    bp.offline_review!.weight_report = {
      ...bp.offline_review!.weight_report,
      raw_weights: initWeights,
      normalized_weights: initWeights,
    };

    const unusableReview = makeReview(fpUnusable, unusableWeights);
    unusableReview.weight_report = {
      raw_weights: unusableWeights,
      raw_total: 100,
      raw_total_valid: true,
      zero_total: false,
      unavailable_dimensions: ["timeliness", "consistency", "accuracy"],
      na_raw_weight: 100,
      na_weight_share_pct: 100,
      normalized_weights: null,
      usable_weight_sum: 0,
      is_usable: false,
      missing_freshness_priority: false,
      timeliness_all_blank: false,
      adjusted_dimensions: ["accuracy"],
    };
    unusableReview.unresolved_issues = [
      {
        code: "weighted_unavailable_dimension",
        severity: "warning",
        message: "Dimension 'accuracy' carries 100.00 raw weight point(s) but is unavailable. No usable weight remains across applicable dimensions; weights cannot be redistributed until positive weight is assigned to an applicable dimension.",
        req_id: null,
        column: null,
      },
    ];

    const recoveredReview = makeReview(fpRecovered, recoveredWeights);
    recoveredReview.weight_report = {
      ...recoveredReview.weight_report,
      raw_weights: recoveredWeights,
      raw_total: 100,
      raw_total_valid: true,
      zero_total: false,
      unavailable_dimensions: ["timeliness", "consistency", "accuracy"],
      na_raw_weight: 0,
      na_weight_share_pct: 0,
      normalized_weights: recoveredWeights,
      usable_weight_sum: 100,
      is_usable: true,
    };

    vi.mocked(api.generateOfflineBlueprint).mockResolvedValue(bp);
    vi.mocked(api.previewOfflineBlueprint)
      .mockResolvedValueOnce(unusableReview)
      .mockResolvedValueOnce(recoveredReview);

    await goToContext(user);
    await user.click(screen.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }));
    await user.selectOptions(screen.getByLabelText(/Business domain/i), "Supply Chain / Inventory");
    await user.type(screen.getByLabelText(/Dataset purpose/i), "Unusable weight check.");
    await user.click(screen.getByRole("button", { name: /Generate offline AI blueprint/i }));
    await screen.findByRole("heading", { name: "Offline AI scoring blueprint review" });

    // Edit weights to 100% on unavailable accuracy and refresh preview
    const comp = screen.getByLabelText("Completeness weight");
    const uniq = screen.getByLabelText("Uniqueness weight");
    const acc = screen.getByLabelText("Accuracy weight");
    await user.clear(comp);
    await user.type(comp, "0");
    await user.clear(uniq);
    await user.type(uniq, "0");
    await user.clear(acc);
    await user.type(acc, "100");
    await user.click(screen.getByRole("button", { name: "Preview current changes" }));
    await waitFor(() => expect(screen.getByText(fpUnusable)).toBeVisible());

    // Honest unusable caption, zero conflicting "is redistributed" claim anywhere in step, confirm & score disabled
    const weightNote = document.querySelector(".weight-note");
    expect(weightNote).not.toBeNull();
    expect(weightNote!.textContent).toMatch(/no usable weight remains/i);
    expect(weightNote!.textContent).toMatch(/positive weight/i);
    expect(document.body.textContent).not.toMatch(/is redistributed/i);
    expect(screen.getByText(/No usable weight remains\./i)).toBeVisible();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeDisabled();
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeDisabled();

    // Recover by shifting positive weight to applicable dimensions and refreshing preview
    await user.clear(comp);
    await user.type(comp, "60");
    await user.clear(uniq);
    await user.type(uniq, "40");
    await user.clear(acc);
    await user.type(acc, "0");
    await user.click(screen.getByRole("button", { name: "Preview current changes" }));
    await waitFor(() => expect(screen.getByText(fpRecovered)).toBeVisible());

    expect(document.querySelector(".weight-note")!.textContent).toMatch(/is redistributed across assessed dimensions/i);
    expect(screen.queryByText(/No usable weight remains\./i)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/I have reviewed/i)).toBeEnabled();
    expect(screen.getByLabelText(/I have reviewed/i)).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeDisabled();
    await user.click(screen.getByLabelText(/I have reviewed/i));
    expect(screen.getByRole("button", { name: "Run quality checks" })).toBeEnabled();
  });
});
