import type {
  BlueprintResponse,
  ContextQuestionnaire,
  DimensionKey,
  DimensionWeights,
  OfflineAttemptSummary,
  OfflineCoverageItem,
  OfflineProvenance,
  OfflineReview,
  OfflineRulePreview,
  QualityReportResponse,
  SuggestedRules,
} from "./types";

export const OFFLINE_MODEL_NAME = "qwen3.5:4b-q4_K_M";
export const OFFLINE_MODEL_DIGEST =
  "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04";
export const OFFLINE_ENDPOINT = "http://127.0.0.1:11434";
export const OFFLINE_REVIEW_HEADER = "X-DataQ-Offline-Review";
export const OFFLINE_REVIEW_VERSION = "offline-review-v1";
export const OFFLINE_PROMPT_VERSION = "offline-1c-v1";
export const OFFLINE_CORRECTION_PROMPT_VERSION = "offline-1d-correction-v1";
export const OFFLINE_CATALOGUE_VERSION = "rule-catalogue-v1";
export const OFFLINE_EVIDENCE_VERSION = "offline-evidence-v1";

const SHA256_RE = /^[0-9a-f]{64}$/;
const DIM_KEYS: DimensionKey[] = [
  "completeness",
  "uniqueness",
  "validity",
  "consistency",
  "accuracy",
  "timeliness",
];

const PINNED_SETTINGS: Record<string, unknown> = {
  num_ctx: 4096,
  num_predict: 1400,
  temperature: 0,
  seed: 42,
  keep_alive: "5m",
  stream: false,
  think: false,
};

export type PlanningMode = "local" | "cloud" | "offline" | "template";

export function isOfflineBlueprint(
  blueprint: BlueprintResponse | null | undefined
): boolean {
  return blueprint?.provider_used === "ollama";
}

export function weightsEqual(
  a: DimensionWeights | null | undefined,
  b: DimensionWeights | null | undefined
): boolean {
  if (!a || !b) return false;
  return DIM_KEYS.every((k) => Number(a[k]) === Number(b[k]));
}

export function rulesEqual(
  a: SuggestedRules | null | undefined,
  b: SuggestedRules | null | undefined
): boolean {
  if (!a || !b) return false;
  return JSON.stringify(a) === JSON.stringify(b);
}

export function questionnaireEqual(
  a: ContextQuestionnaire | null | undefined,
  b: ContextQuestionnaire | null | undefined
): boolean {
  if (!a || !b) return false;
  return (
    a.business_domain === b.business_domain &&
    (a.custom_business_domain ?? null) === (b.custom_business_domain ?? null) &&
    a.business_purpose === b.business_purpose &&
    (a.primary_key_column ?? null) === (b.primary_key_column ?? null) &&
    (a.date_column ?? null) === (b.date_column ?? null) &&
    a.freshness === b.freshness &&
    (a.critical_rules_notes ?? null) === (b.critical_rules_notes ?? null)
  );
}

function validatePinnedSettings(settings: unknown): boolean {
  if (!settings || typeof settings !== "object" || Array.isArray(settings)) return false;
  const rec = settings as Record<string, unknown>;
  const expectedKeys = Object.keys(PINNED_SETTINGS);
  const actualKeys = Object.keys(rec);
  if (actualKeys.length !== expectedKeys.length) return false;
  return expectedKeys.every((key) => rec[key] === PINNED_SETTINGS[key]);
}

export function validateOfflineProvenance(
  prov: OfflineProvenance | null | undefined,
  retryCount: 0 | 1,
  hasSecondAttempt: boolean,
  correctionCodesCount: number
): boolean {
  if (!prov) return false;
  if (
    prov.endpoint !== OFFLINE_ENDPOINT ||
    prov.model_name !== OFFLINE_MODEL_NAME ||
    prov.model_digest !== OFFLINE_MODEL_DIGEST ||
    prov.prompt_version !== OFFLINE_PROMPT_VERSION ||
    prov.catalogue_version !== OFFLINE_CATALOGUE_VERSION ||
    prov.evidence_version !== OFFLINE_EVIDENCE_VERSION ||
    !validatePinnedSettings(prov.settings)
  ) {
    return false;
  }
  if (retryCount === 0) {
    return (
      !hasSecondAttempt &&
      prov.correction_prompt_version === null &&
      correctionCodesCount === 0
    );
  }
  return (
    hasSecondAttempt &&
    prov.correction_prompt_version === OFFLINE_CORRECTION_PROMPT_VERSION &&
    correctionCodesCount > 0
  );
}

export function validateOfflineReview(
  review: OfflineReview | null | undefined,
  expected: {
    blueprint_id: string;
    profile_id: string;
    weights?: DimensionWeights;
    rules?: SuggestedRules;
  }
): boolean {
  if (!review) return false;
  if (
    review.review_version !== OFFLINE_REVIEW_VERSION ||
    !SHA256_RE.test(review.review_fingerprint) ||
    review.blueprint_id !== expected.blueprint_id ||
    review.profile_id !== expected.profile_id
  ) {
    return false;
  }
  const att = review.attempts;
  if (!att || (att.retry_count !== 0 && att.retry_count !== 1)) return false;
  if (
    !validateOfflineProvenance(
      review.provenance,
      att.retry_count,
      att.second_attempt !== null,
      att.correction_codes_sent.length
    )
  ) {
    return false;
  }
  if (!weightsEqual(review.weight_report?.raw_weights, review.current_weights)) {
    return false;
  }
  if (expected.weights && !weightsEqual(review.current_weights, expected.weights)) {
    return false;
  }
  if (expected.rules && !rulesEqual(review.current_rules, expected.rules)) {
    return false;
  }
  return true;
}

export function validateOfflineBlueprintResponse(
  bp: BlueprintResponse | null | undefined,
  expected: {
    dataset_id: string;
    profile_id: string;
    parent_blueprint_id?: string | null;
  }
): boolean {
  if (!bp) return false;
  if (
    bp.provider_used !== "ollama" ||
    bp.model_used !== OFFLINE_MODEL_NAME ||
    bp.fallback_triggered !== false ||
    bp.fallback_reason !== null ||
    bp.dataset_id !== expected.dataset_id ||
    bp.profile_id !== expected.profile_id
  ) {
    return false;
  }
  if (
    expected.parent_blueprint_id !== undefined &&
    (bp.parent_blueprint_id ?? null) !== expected.parent_blueprint_id
  ) {
    return false;
  }
  return validateOfflineReview(bp.offline_review, {
    blueprint_id: bp.blueprint_id,
    profile_id: expected.profile_id,
    weights: bp.weights,
    rules: bp.suggested_rules,
  });
}

export function validateOfflineScoreResponse(
  res: QualityReportResponse | null | undefined,
  expected: {
    dataset_id: string;
    blueprint_id: string;
    profile_id: string;
    review_fingerprint: string;
    weights: DimensionWeights;
    rules: SuggestedRules;
    questionnaire: ContextQuestionnaire;
  }
): boolean {
  if (!res) return false;
  const cfg = res.approved_config;
  const ev = cfg?.evidence;
  const op = ev?.offline_provenance;
  if (
    res.provider_used !== "ollama" ||
    res.model_used !== OFFLINE_MODEL_NAME ||
    res.dataset_id !== expected.dataset_id ||
    res.blueprint_id !== expected.blueprint_id ||
    !cfg ||
    cfg.blueprint_id !== expected.blueprint_id ||
    !weightsEqual(cfg.weights, expected.weights) ||
    !rulesEqual(cfg.rules, expected.rules) ||
    !questionnaireEqual(cfg.questionnaire, expected.questionnaire) ||
    !ev ||
    ev.profile_id !== expected.profile_id ||
    !SHA256_RE.test(ev.approval_hash) ||
    !op
  ) {
    return false;
  }
  if (
    op.review_version !== OFFLINE_REVIEW_VERSION ||
    op.mode !== "offline" ||
    op.endpoint !== OFFLINE_ENDPOINT ||
    op.model_name !== OFFLINE_MODEL_NAME ||
    op.model_digest !== OFFLINE_MODEL_DIGEST ||
    op.review_fingerprint !== expected.review_fingerprint ||
    op.prompt_version !== OFFLINE_PROMPT_VERSION ||
    op.catalogue_version !== OFFLINE_CATALOGUE_VERSION ||
    op.evidence_version !== OFFLINE_EVIDENCE_VERSION ||
    !validatePinnedSettings(op.settings)
  ) {
    return false;
  }
  if (op.retry_count === 0) {
    return (
      op.correction_prompt_version === null &&
      op.second_attempt_status === null &&
      op.used_attempt === 1 &&
      op.correction_codes_sent.length === 0
    );
  }
  return (
    op.correction_prompt_version === OFFLINE_CORRECTION_PROMPT_VERSION &&
    op.second_attempt_status !== null &&
    op.correction_codes_sent.length > 0
  );
}

export interface InventoryReviewEvaluation {
  ok: boolean;
  errors: string[];
  warningCodes: string[];
  correctionCodes: string[];
  excludedLabels: string[];
  omittedCount: number;
  builtinKeyItem: OfflineCoverageItem | null;
  exceptionItem: OfflineCoverageItem | null;
  explicitRuleIds: string[];
}

export function evaluateInventoryReview(
  bp: BlueprintResponse | null | undefined,
  expectedRowCount = 12
): InventoryReviewEvaluation {
  const errors: string[] = [];
  const warningCodes: string[] = [];
  const correctionCodes: string[] = [];
  const excludedLabels: string[] = [];
  let omittedCount = 0;
  let builtinKeyItem: OfflineCoverageItem | null = null;
  let exceptionItem: OfflineCoverageItem | null = null;
  const explicitRuleIds: string[] = [];

  if (!bp) {
    return {
      ok: false,
      errors: ["Missing blueprint response."],
      warningCodes,
      correctionCodes,
      excludedLabels,
      omittedCount,
      builtinKeyItem,
      exceptionItem,
      explicitRuleIds,
    };
  }
  if (!bp.profile_id || !validateOfflineBlueprintResponse(bp, { dataset_id: bp.dataset_id, profile_id: bp.profile_id })) {
    errors.push("Offline blueprint identity, pin, settings, or review validation failed.");
  }
  const rev = bp.offline_review;
  if (!rev) {
    errors.push("Missing offline_review payload.");
    return { ok: false, errors, warningCodes, correctionCodes, excludedLabels, omittedCount, builtinKeyItem, exceptionItem, explicitRuleIds };
  }

  for (const issue of rev.unresolved_issues) {
    warningCodes.push(issue.code);
    if (issue.severity === "error") {
      errors.push(`Blocking unresolved error issue: ${issue.code}`);
    }
  }
  for (const corr of rev.initial_corrections) {
    correctionCodes.push(corr.code);
  }
  for (const ex of rev.excluded_rules) {
    excludedLabels.push(ex.signature_label);
  }
  omittedCount = rev.omitted_rules.length;
  if (omittedCount > 0) {
    errors.push(`Unexpected omitted rules: ${omittedCount}`);
  }

  const rules = bp.suggested_rules;
  const stockVsReorder = rules.consistency_rules.filter(
    (r) =>
      new Set([r.left_col, r.right_col]).has("units_in_stock") &&
      new Set([r.left_col, r.right_col]).has("reorder_level")
  );
  if (stockVsReorder.length > 0) {
    errors.push("Forbidden consistency comparison between units_in_stock and reorder_level present.");
  }

  const hasNonNegative = (col: string) =>
    rules.validity_checks.some(
      (r) => r.enabled === true && r.column === col && r.expected_format === "non_negative"
    ) ||
    rules.accuracy_rules.some(
      (r) =>
        r.enabled === true &&
        r.column === col &&
        r.rule_type === "range" &&
        r.min_val === 0 &&
        r.max_val === null
    );
  const hasPositivePrice = rules.validity_checks.some(
    (r) => r.enabled === true && r.column === "price" && r.expected_format === "positive"
  );
  if (!hasNonNegative("units_in_stock")) {
    errors.push("Missing enabled non-negative constraint on units_in_stock.");
  }
  if (!hasNonNegative("reorder_level")) {
    errors.push("Missing enabled non-negative constraint on reorder_level.");
  }
  if (!hasPositivePrice) {
    errors.push("Missing enabled positive validity check on price.");
  }

  const enabledRules = [
    ...rules.validity_checks,
    ...rules.consistency_rules,
    ...rules.accuracy_rules,
  ].filter((r) => r.enabled === true);
  const enabledRuleIds = new Set(enabledRules.map((r) => r.id));

  if (rev.executable_covered_count !== 3 || rev.executable_total_count !== 3) {
    errors.push(
      `Expected 3/3 executable requirements covered, got ${rev.executable_covered_count}/${rev.executable_total_count}.`
    );
  }

  for (const item of rev.coverage) {
    if (item.kind === "unique_key" && item.status === "covered_builtin") {
      builtinKeyItem = item;
    } else if (item.kind === "forbidden_comparison" && item.status === "unresolved_exception") {
      exceptionItem = item;
    } else if (item.status === "covered_explicit") {
      if (!item.matched_rule_id || !enabledRuleIds.has(item.matched_rule_id)) {
        errors.push(`Explicit coverage item ${item.req_id} does not match an enabled rule.`);
      } else {
        explicitRuleIds.push(item.matched_rule_id);
      }
    } else {
      errors.push(`Unexpected coverage item or gap: ${item.req_id} (${item.kind}/${item.status}).`);
    }
  }
  if (!builtinKeyItem) {
    errors.push("Missing built-in unique_key coverage item for selected key sku.");
  }
  if (!exceptionItem) {
    errors.push("Missing intended forbidden_comparison unresolved_exception coverage item.");
  }
  if (explicitRuleIds.length !== 3) {
    errors.push(`Expected 3 explicit requirement matches, got ${explicitRuleIds.length}.`);
  }

  if (!rev.weight_report.is_usable) {
    errors.push("Weight report is not usable.");
  }
  const weightSum = Object.values(bp.weights).reduce((a, b) => a + b, 0);
  if (Math.abs(weightSum - 100) > 0.01) {
    errors.push(`Weights must sum to 100, got ${weightSum.toFixed(2)}.`);
  }
  if (!weightsEqual(rev.current_weights, bp.weights)) {
    errors.push("Review current_weights do not match blueprint weights.");
  }

  for (const rid of enabledRuleIds) {
    const prev = rev.previews.find((p) => p.rule_id === rid);
    if (!prev) {
      errors.push(`Missing preview for enabled rule ${rid}.`);
    } else if (
      prev.status !== "evaluated" ||
      prev.checked !== expectedRowCount ||
      prev.failed !== 0 ||
      prev.failure_percent !== 0
    ) {
      errors.push(`Unexpected preview for enabled rule ${rid}: ${prev.status} (${prev.checked}/${prev.failed}).`);
    }
  }

  return {
    ok: errors.length === 0,
    errors,
    warningCodes,
    correctionCodes,
    excludedLabels,
    omittedCount,
    builtinKeyItem,
    exceptionItem,
    explicitRuleIds,
  };
}

export function formatOfflineStatus(
  status: OfflineAttemptSummary["final_status"]
): string {
  switch (status) {
    case "accepted":
      return "Accepted on first attempt";
    case "accepted_with_corrections":
      return "Accepted with verification adjustments";
    case "accepted_with_gaps":
      return "Accepted with unresolved gaps";
    case "accepted_after_retry":
      return "Accepted after one correction retry";
    case "accepted_after_retry_with_gaps":
      return "Accepted after retry with unresolved gaps";
  }
}

export function formatCoverageStatus(
  status: OfflineCoverageItem["status"]
): string {
  switch (status) {
    case "covered_explicit":
      return "Covered (explicit rule)";
    case "covered_implicit_auto":
      return "Covered (automatic type check)";
    case "covered_builtin":
      return "Covered (built-in check)";
    case "uncovered":
      return "Uncovered";
    case "unresolved_exception":
      return "Explicit exception";
    case "unresolved_unsupported":
      return "Unsupported clause";
    case "unresolved_ambiguous":
      return "Ambiguous clause";
    case "unresolved_contradiction":
      return "Contradictory requirement";
  }
}

export function formatPreviewStatus(preview: OfflineRulePreview): string {
  if (preview.status === "unavailable") {
    return preview.unavailable_reason
      ? `Unavailable (${preview.unavailable_reason.replace(/_/g, " ")})`
      : "Unavailable";
  }
  if (preview.status === "zero_eligible") {
    return "Zero eligible values (0 checked)";
  }
  if (preview.failed === 0) {
    return `${preview.checked.toLocaleString()} checked, 0 failed (0.00%)`;
  }
  const pct = preview.failure_percent === null ? "N/A" : `${preview.failure_percent.toFixed(2)}%`;
  return `${preview.checked.toLocaleString()} checked, ${preview.failed.toLocaleString()} failed (${pct})`;
}

export function digestPrefix(digest: string): string {
  return digest.length > 16 ? `${digest.slice(0, 12)}…${digest.slice(-6)}` : digest;
}
