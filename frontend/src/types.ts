export type InferredType = "numeric" | "datetime" | "boolean" | "categorical" | "text";

export type FreshnessOption = "1_day" | "7_days" | "30_days" | "90_days" | "historical";

export type ValidityFormat =
  | "numeric"
  | "datetime"
  | "boolean"
  | "email"
  | "non_negative"
  | "positive"
  | "non_empty_string";

export type ComparisonOperator = "<=" | "<" | ">=" | ">" | "==" | "!=";

export type AccuracyRuleType = "range" | "allowed_values";

export type DimensionKey =
  | "completeness"
  | "uniqueness"
  | "validity"
  | "timeliness"
  | "consistency"
  | "accuracy";

export interface HealthResponse {
  status: string;
  gemini_configured: boolean;
  gemini_model: string;
  groq_configured: boolean;
  groq_model: string;
  offline_ai_enabled?: boolean;
}

export interface ColumnProfile {
  name: string;
  inferred_type: InferredType;
  null_count: number;
  null_percentage: number;
  unique_count: number;
  unique_percentage: number;
  min_value: number | string | null;
  max_value: number | string | null;
}

export interface SheetInfo {
  name: string;
  row_count: number;
  col_count: number;
  is_empty: boolean;
}

export type FileFormat = "csv" | "xlsx" | "xls" | "txt" | "json" | "xml" | "parquet";
export interface ReaderSpec {
  format: FileFormat;
  reader_version: "1";
  encoding: string | null;
  delimiter: string | null;
  selected_sheet: string | null;
  cleaned_format: "csv" | "xlsx";
}
export interface ColumnIdentity {
  name: string;
  inferred_type: InferredType;
}
export interface TemplateRef {
  template_id: string;
  version: number;
  name: string;
  content_hash: string;
}
export interface RuleOrigin {
  id: string;
  origin: "planner" | "local" | "custom" | "template";
  editable: boolean;
  source_rule_id: string | null;
  original_origin: "planner" | "local" | "custom" | null;
}
export interface OfflineProvenance {
  endpoint: string;
  model_name: string;
  model_digest: string;
  prompt_version: string;
  correction_prompt_version: string | null;
  catalogue_version: string;
  evidence_version: string;
  settings: Record<string, unknown>;
}

export interface OfflineAttemptRecord {
  attempt_number: 1 | 2;
  status: "accepted" | "accepted_with_gaps" | "draft_rejected" | "error";
  elapsed_s: number;
  error_code: string | null;
  error_reason: string | null;
  prompt_eval_count: number | null;
  eval_count: number | null;
  done: boolean | null;
  done_reason: string | null;
  raw_weight_sum: number | null;
  usable_after_verification: boolean;
  executable_covered_count: number | null;
  executable_total_count: number | null;
  repair_codes: string[];
}

export interface OfflineAttemptSummary {
  first_attempt: OfflineAttemptRecord;
  second_attempt: OfflineAttemptRecord | null;
  final_status:
    | "accepted"
    | "accepted_with_corrections"
    | "accepted_with_gaps"
    | "accepted_after_retry"
    | "accepted_after_retry_with_gaps";
  retry_count: 0 | 1;
  used_attempt: 1 | 2;
  total_elapsed_s: number;
  correction_codes_sent: string[];
}

export interface OfflineWeightReport {
  raw_weights: DimensionWeights;
  raw_total: number;
  raw_total_valid: boolean;
  zero_total: boolean;
  unavailable_dimensions: DimensionKey[];
  na_raw_weight: number;
  na_weight_share_pct: number | null;
  normalized_weights: DimensionWeights | null;
  usable_weight_sum: number;
  is_usable: boolean;
  missing_freshness_priority: boolean;
  timeliness_all_blank: boolean;
  adjusted_dimensions: DimensionKey[];
}

export interface OfflineCoverageItem {
  req_id: string;
  kind: string;
  status:
    | "covered_explicit"
    | "covered_implicit_auto"
    | "covered_builtin"
    | "uncovered"
    | "unresolved_exception"
    | "unresolved_unsupported"
    | "unresolved_ambiguous"
    | "unresolved_contradiction";
  matched_rule_id: string | null;
  note: string;
}

export interface OfflineRulePreview {
  rule_id: string;
  rule_group: "validity_checks" | "consistency_rules" | "accuracy_rules";
  status: "evaluated" | "zero_eligible" | "unavailable";
  checked: number;
  failed: number;
  failure_percent: number | null;
  extreme_impact: boolean;
  all_failed: boolean;
  comparison_mode: "datetime" | "numeric" | "text" | null;
  unintended_text_ordering: boolean;
  is_implicit_auto: boolean;
  unavailable_reason: string | null;
}

export interface OfflineCorrectionRecord {
  action: string;
  code: string;
  message: string;
  rule_id: string | null;
  dimension: string | null;
}

export interface OfflineExcludedRule {
  rule_group: "validity_checks" | "consistency_rules" | "accuracy_rules";
  reason_code: string;
  message: string;
  signature_label: string;
}

export interface OfflineUnresolvedIssue {
  code: string;
  severity: "warning" | "error";
  message: string;
  req_id: string | null;
  column: string | null;
}

export interface OfflineDisplacedCheck {
  column: string;
  expected_format: string;
}

export interface OfflineInitialDraft {
  suggested_rules: SuggestedRules;
  weights: DimensionWeights;
  raw_weights: DimensionWeights;
}

export interface OfflineReview {
  review_version: "offline-review-v1";
  review_fingerprint: string;
  blueprint_id: string;
  profile_id: string;
  provenance: OfflineProvenance;
  attempts: OfflineAttemptSummary;
  initial_draft: OfflineInitialDraft;
  initial_corrections: OfflineCorrectionRecord[];
  initial_weight_report: OfflineWeightReport | null;
  current_weights: DimensionWeights;
  current_rules: SuggestedRules;
  current_corrections: OfflineCorrectionRecord[];
  weight_report: OfflineWeightReport;
  resolved_validity_checks: ValidityRule[];
  implicit_validity_active: boolean;
  displaced_implicit_checks: OfflineDisplacedCheck[];
  coverage: OfflineCoverageItem[];
  previews: OfflineRulePreview[];
  excluded_rules: OfflineExcludedRule[];
  omitted_rules: OfflineExcludedRule[];
  unresolved_issues: OfflineUnresolvedIssue[];
  repair_codes: string[];
  executable_covered_count: number;
  executable_total_count: number;
}

export interface OfflineApprovalProvenance {
  review_version: "offline-review-v1";
  review_fingerprint: string;
  mode: "offline";
  endpoint: string;
  model_name: string;
  model_digest: string;
  prompt_version: string;
  correction_prompt_version: string | null;
  catalogue_version: string;
  evidence_version: string;
  settings: Record<string, unknown>;
  final_status: OfflineAttemptSummary["final_status"];
  retry_count: 0 | 1;
  used_attempt: 1 | 2;
  total_elapsed_s: number;
  first_attempt_status: OfflineAttemptRecord["status"];
  first_attempt_error_code: string | null;
  first_attempt_error_reason: string | null;
  second_attempt_status: OfflineAttemptRecord["status"] | null;
  correction_codes_sent: string[];
  correction_count: number;
  excluded_count: number;
  omitted_count: number;
  unresolved_issue_count: number;
  executable_covered_count: number;
  executable_total_count: number;
  raw_weights: DimensionWeights;
  initial_normalized_weights: DimensionWeights;
  implicit_validity_active: boolean;
  displaced_implicit_checks: OfflineDisplacedCheck[];
}

export interface ApprovalEvidence {
  profile_id: string;
  schema_hash: string;
  reader: ReaderSpec;
  template: TemplateRef | null;
  parent_blueprint_id: string | null;
  origins: RuleOrigin[];
  resolved_validity_checks: ValidityRule[];
  approval_hash: string;
  offline_provenance?: OfflineApprovalProvenance | null;
}

export interface DatasetUploadResponse {
  dataset_id: string;
  filename: string;
  sheet_name: string | null;
  selected_sheet?: string | null;
  available_sheets?: SheetInfo[];
  warnings?: string[];
  row_count: number;
  col_count: number;
  overall_null_percentage: number;
  columns: ColumnProfile[];
  preview_rows: Record<string, unknown>[];
  profile_id?: string | null;
  schema_hash?: string | null;
  reader?: ReaderSpec | null;
  analytics_available?: boolean;
}

export interface ContextQuestionnaire {
  business_domain: string;
  custom_business_domain?: string | null;
  business_purpose: string;
  primary_key_column: string | null;
  date_column: string | null;
  freshness: FreshnessOption;
  critical_rules_notes: string | null;
}

export interface DimensionWeights {
  completeness: number;
  uniqueness: number;
  validity: number;
  consistency: number;
  accuracy: number;
  timeliness: number;
}

export interface DimensionRationales {
  completeness: string;
  uniqueness: string;
  validity: string;
  consistency: string;
  accuracy: string;
  timeliness: string;
}

export interface ValidityRule {
  id: string;
  enabled: boolean;
  column: string;
  expected_format: ValidityFormat;
  description: string;
}

export interface ConsistencyRule {
  id: string;
  enabled: boolean;
  left_col: string;
  operator: ComparisonOperator;
  right_col: string;
  description: string;
}

export interface AccuracyRule {
  id: string;
  enabled: boolean;
  column: string;
  rule_type: AccuracyRuleType;
  min_val: number | null;
  max_val: number | null;
  allowed_values: string[] | null;
  description: string;
}

export interface SuggestedRules {
  validity_checks: ValidityRule[];
  consistency_rules: ConsistencyRule[];
  accuracy_rules: AccuracyRule[];
}

export interface BlueprintResponse {
  blueprint_id: string;
  dataset_id: string;
  provider_used: "gemini" | "groq" | "default_fallback" | "template" | "ollama";
  model_used: string;
  fallback_triggered: boolean;
  fallback_reason: string | null;
  weights: DimensionWeights;
  overall_strategy: string;
  dimension_rationales: DimensionRationales;
  suggested_rules: SuggestedRules;
  profile_id?: string | null;
  template?: TemplateRef | null;
  parent_blueprint_id?: string | null;
  origins?: RuleOrigin[];
  offline_review?: OfflineReview | null;
}

export interface ScoreRequest {
  blueprint_id: string;
  weights: DimensionWeights;
  rules: SuggestedRules;
  questionnaire: ContextQuestionnaire;
}

export interface DimensionIssue {
  column: string | null;
  message: string;
  fix?: CleaningSuggestion | null;
}

export interface CleaningSuggestion {
  id: string;
  label: string;
  columns: string[];
  affected_rows: number;
  can_remove_column: boolean;
}

export interface CleaningAction {
  id: string;
  action: "remove_rows" | "remove_column";
}

export interface CleaningSummary {
  source_run_id: string;
  original_score: number;
  original_rows: number;
  original_columns: number;
  remaining_rows: number;
  remaining_columns: number;
  retained_rows_sha256: string;
  filename: string;
  changes: (CleaningAction & { label: string; rows_removed: number; column_removed: string | null })[];
  skipped_checks: string[];
}

export interface DimensionResult {
  dimension: DimensionKey;
  status: "evaluated" | "not_applicable";
  score: number | null;
  configured_weight: number;
  effective_weight: number;
  summary: string;
  checked_count: number;
  failed_count: number;
  issues: DimensionIssue[];
}

export interface ColumnDiagnostic {
  name: string;
  inferred_type: string;
  null_percentage: number;
  unique_percentage: number;
  issue_count: number;
  issues: string[];
}

export interface QualityReportResponse {
  run_id: string;
  dataset_id: string;
  blueprint_id: string;
  overall_score: number;
  health_status: "Excellent" | "Good" | "Needs Attention" | "Critical";
  dimensions: DimensionResult[];
  column_diagnostics: ColumnDiagnostic[];
  provider_used: string;
  model_used: string;
  created_at: string;
  approved_config?: (ScoreRequest & {
    selected_sheet: string | null;
    filename: string;
    file_sha256: string;
    reference_utc: string;
    scoring_version: string;
    warnings: string[];
    cleaning?: CleaningSummary | null;
    evidence?: ApprovalEvidence | null;
  }) | null;
  run_summary?: RunSummary | null;
}

export interface DimensionSummary {
  dimension: DimensionKey;
  status: "evaluated" | "not_applicable" | "unknown";
  score: number | null;
  effective_weight: number | null;
}
export interface RunSummary {
  run_id: string;
  dataset_id: string;
  blueprint_id: string;
  created_at: string;
  kind: "original" | "cleaned" | "legacy";
  filename: string | null;
  sheet: string | null;
  row_count: number | null;
  col_count: number | null;
  source_key: string | null;
  schema_hash: string | null;
  comparison_hash: string | null;
  template: TemplateRef | null;
  source_run_id: string | null;
  provisional: boolean | null;
  overall_score: number;
  health_status: QualityReportResponse["health_status"];
  provider_used: string;
  scoring_version: string | null;
  analytics_available: boolean;
  dimensions: DimensionSummary[];
}
export interface HistogramBin { low: number; high: number; count: number; right_closed: boolean }
export interface OutlierPoint { value: number; count: number }
export interface MethodResult {
  status: "evaluated" | "insufficient" | "constant" | "overflow";
  multiplier: number;
  lower: number | null;
  upper: number | null;
  below: number | null;
  above: number | null;
  count: number | null;
  percentage: number | null;
}
export interface NumericSummary {
  name: string;
  n: number;
  missing_count: number;
  invalid_count: number;
  min: number | null;
  max: number | null;
  mean: number | null;
  median: number | null;
  variance: number | null;
  std_dev: number | null;
  range: number | null;
  skewness: number | null;
  excess_kurtosis: number | null;
  p05: number | null;
  p25: number | null;
  p50: number | null;
  p75: number | null;
  p90: number | null;
  p95: number | null;
  iqr: number | null;
  modes: number[];
  mode_count: number;
  mode_frequency: number;
  modes_truncated: boolean;
  bins: HistogramBin[];
  z_score: MethodResult;
  iqr_method: MethodResult;
  zero_iqr: boolean;
  whisker_low: number | null;
  whisker_high: number | null;
  outliers: OutlierPoint[];
  outliers_truncated: boolean;
  union_count: number | null;
  union_percentage: number | null;
  intersection_count: number | null;
  unavailable: Record<string, "empty" | "insufficient" | "constant" | "no_repeat" | "overflow">;
}
export interface AnalyticsSnapshot {
  analytics_version: "1";
  row_count: number;
  columns: ColumnIdentity[];
  numeric: NumericSummary[];
  bands: { first_row: number; last_row: number }[];
  missing_counts: number[][];
}
export interface AnalyticsPage extends AnalyticsSnapshot {
  total_columns: number;
  offset: number;
  next_offset: number | null;
}
export interface RunPage { items: RunSummary[]; next_cursor: string | null }
export interface TrendPage extends RunPage {
  group_by: "source" | "schema" | "template";
  group_key: string;
  kind: "original" | "cleaned";
  mixed_configuration: boolean;
  unknown_configuration: boolean;
}
export interface TemplateSummary extends TemplateRef {
  created_at: string;
  schema_hash: string;
  scoring_version: string;
}
export interface TemplateDetail extends TemplateSummary {
  columns: ColumnIdentity[];
  questionnaire: ContextQuestionnaire;
  weights: DimensionWeights;
  rules: SuggestedRules;
  origins: RuleOrigin[];
}
export interface TemplatePage { items: TemplateSummary[]; next_cursor: string | null }
export interface TemplateMatch {
  template: TemplateDetail;
  profile_id: string;
  missing_columns: string[];
  required_missing: string[];
  extra_columns: string[];
  type_changes: { name: string; expected: string; actual: string }[];
  affected_rule_ids: string[];
  affected_context_fields: string[];
  can_apply: boolean;
}
