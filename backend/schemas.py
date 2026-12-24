from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator


class ValidityFormatEnum(str, Enum):
    numeric = "numeric"
    datetime = "datetime"
    boolean = "boolean"
    email = "email"
    non_negative = "non_negative"
    positive = "positive"
    non_empty_string = "non_empty_string"


class ComparisonOperatorEnum(str, Enum):
    le = "<="
    lt = "<"
    ge = ">="
    gt = ">"
    eq = "=="
    ne = "!="


class AccuracyRuleTypeEnum(str, Enum):
    range = "range"
    allowed_values = "allowed_values"


class FreshnessOptionEnum(str, Enum):
    one_day = "1_day"
    seven_days = "7_days"
    thirty_days = "30_days"
    ninety_days = "90_days"
    historical = "historical"


# === Strict LLM Output Contracts ===


class DimensionWeights(BaseModel):
    completeness: float = Field(ge=0.0, le=100.0)
    uniqueness: float = Field(ge=0.0, le=100.0)
    validity: float = Field(ge=0.0, le=100.0)
    consistency: float = Field(ge=0.0, le=100.0)
    accuracy: float = Field(ge=0.0, le=100.0)
    timeliness: float = Field(ge=0.0, le=100.0)


class DimensionRationales(BaseModel):
    completeness: str
    uniqueness: str
    validity: str
    consistency: str
    accuracy: str
    timeliness: str


class ValidityRuleLLM(BaseModel):
    column: str
    expected_format: ValidityFormatEnum
    description: str


class ConsistencyRuleLLM(BaseModel):
    left_col: str
    operator: ComparisonOperatorEnum
    right_col: str
    description: str


class AccuracyRuleLLM(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    column: str
    rule_type: AccuracyRuleTypeEnum
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    allowed_values: Optional[list[str]] = None
    description: str


class SuggestedRulesLLM(BaseModel):
    validity_checks: list[ValidityRuleLLM] = Field(default_factory=list)
    consistency_rules: list[ConsistencyRuleLLM] = Field(default_factory=list)
    accuracy_rules: list[AccuracyRuleLLM] = Field(default_factory=list)


class BlueprintLLMOutput(BaseModel):
    """Strict schema enforced on Gemini and Groq responses."""

    weights: DimensionWeights
    overall_strategy: str
    dimension_rationales: DimensionRationales
    suggested_rules: SuggestedRulesLLM


# === Post-Processed UI/API Rule Models ===


class ValidityRule(ValidityRuleLLM):
    id: str
    enabled: bool = True


class ConsistencyRule(ConsistencyRuleLLM):
    id: str
    enabled: bool = True


class AccuracyRule(AccuracyRuleLLM):
    id: str
    enabled: bool = True


class SuggestedRules(BaseModel):
    validity_checks: list[ValidityRule] = Field(default_factory=list)
    consistency_rules: list[ConsistencyRule] = Field(default_factory=list)
    accuracy_rules: list[AccuracyRule] = Field(default_factory=list)


# === REST API Request & Response Contracts ===


class HealthResponse(BaseModel):
    status: str = "ok"
    gemini_configured: bool
    gemini_model: str
    groq_configured: bool
    groq_model: str
    offline_ai_enabled: bool = False


class ColumnProfile(BaseModel):
    name: str
    inferred_type: Literal["numeric", "datetime", "boolean", "categorical", "text"]
    null_count: int
    null_percentage: float
    unique_count: int
    unique_percentage: float
    min_value: Optional[int | float | str] = None
    max_value: Optional[int | float | str] = None


class SheetInfo(BaseModel):
    name: str
    row_count: int
    col_count: int
    is_empty: bool


class SelectSheetRequest(BaseModel):
    sheet_name: str = Field(min_length=1, max_length=255)


class ReaderSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    format: Literal["csv", "xlsx", "xls", "txt", "json", "xml", "parquet"]
    reader_version: Literal["1"]
    encoding: str | None = None
    delimiter: str | None = None
    selected_sheet: str | None = None
    cleaned_format: Literal["csv", "xlsx"]


class ColumnIdentity(BaseModel):
    name: str
    inferred_type: Literal["numeric", "datetime", "boolean", "categorical", "text"]


class TemplateRef(BaseModel):
    template_id: str
    version: int = Field(ge=1)
    name: str
    content_hash: str


class RuleOrigin(BaseModel):
    id: str
    origin: Literal["planner", "local", "custom", "template"]
    editable: bool
    source_rule_id: str | None = None
    original_origin: Literal["planner", "local", "custom"] | None = None


class OfflineApprovalProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_version: Literal["offline-review-v1"] = "offline-review-v1"
    review_fingerprint: str
    mode: Literal["offline"] = "offline"
    endpoint: str
    model_name: str
    model_digest: str
    prompt_version: str
    correction_prompt_version: str | None = None
    catalogue_version: str
    evidence_version: str
    settings: dict[str, Any]
    final_status: Literal[
        "accepted",
        "accepted_with_corrections",
        "accepted_with_gaps",
        "accepted_after_retry",
        "accepted_after_retry_with_gaps",
    ]
    retry_count: int = Field(ge=0, le=1)
    used_attempt: int = Field(ge=1, le=2)
    total_elapsed_s: float = Field(ge=0.0)
    first_attempt_status: Literal["accepted", "accepted_with_gaps", "draft_rejected", "error"]
    first_attempt_error_code: str | None = None
    first_attempt_error_reason: str | None = None
    second_attempt_status: Literal["accepted", "accepted_with_gaps", "draft_rejected", "error"] | None = None
    correction_codes_sent: list[str] = Field(default_factory=list)
    correction_count: int = Field(ge=0)
    excluded_count: int = Field(ge=0)
    omitted_count: int = Field(ge=0)
    unresolved_issue_count: int = Field(ge=0)
    executable_covered_count: int = Field(ge=0)
    executable_total_count: int = Field(ge=0)
    raw_weights: DimensionWeights
    initial_normalized_weights: DimensionWeights
    implicit_validity_active: bool
    displaced_implicit_checks: list[OfflineDisplacedCheck] = Field(default_factory=list)


class ApprovalEvidence(BaseModel):
    profile_id: str
    schema_hash: str
    reader: ReaderSpec
    template: TemplateRef | None = None
    parent_blueprint_id: str | None = None
    origins: list[RuleOrigin]
    resolved_validity_checks: list[ValidityRule]
    approval_hash: str
    offline_provenance: OfflineApprovalProvenance | None = None


class DatasetUploadResponse(BaseModel):
    dataset_id: str
    filename: str
    sheet_name: Optional[str] = None
    selected_sheet: Optional[str] = None
    available_sheets: list[SheetInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    row_count: int
    col_count: int
    overall_null_percentage: float
    columns: list[ColumnProfile]
    preview_rows: list[dict[str, Any]]
    profile_id: str | None = None
    schema_hash: str | None = None
    reader: ReaderSpec | None = None
    analytics_available: bool = False


class ContextQuestionnaire(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    business_domain: str = Field(min_length=1, max_length=120)
    custom_business_domain: Optional[str] = Field(default=None, max_length=200)
    business_purpose: str = Field(min_length=1, max_length=1000)
    primary_key_column: Optional[str] = None
    date_column: Optional[str] = None
    freshness: FreshnessOptionEnum = FreshnessOptionEnum.historical
    critical_rules_notes: Optional[str] = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def normalize_context(self) -> "ContextQuestionnaire":
        if self.business_domain != "Other" or not self.custom_business_domain:
            self.custom_business_domain = None
        self.critical_rules_notes = self.critical_rules_notes or None
        self.primary_key_column = self.primary_key_column or None
        self.date_column = self.date_column or None
        if not self.date_column:
            self.freshness = FreshnessOptionEnum.historical
        return self


class OfflineProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str
    model_name: str
    model_digest: str
    prompt_version: str
    correction_prompt_version: str | None = None
    catalogue_version: str
    evidence_version: str
    settings: dict[str, Any]


class OfflineAttemptRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt_number: int = Field(ge=1, le=2)
    status: Literal["accepted", "accepted_with_gaps", "draft_rejected", "error"]
    elapsed_s: float = Field(ge=0.0)
    error_code: str | None = None
    error_reason: str | None = None
    prompt_eval_count: int | None = None
    eval_count: int | None = None
    done: bool | None = None
    done_reason: str | None = None
    raw_weight_sum: float | None = None
    usable_after_verification: bool
    executable_covered_count: int | None = None
    executable_total_count: int | None = None
    repair_codes: list[str] = Field(default_factory=list)


class OfflineAttemptSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_attempt: OfflineAttemptRecord
    second_attempt: OfflineAttemptRecord | None = None
    final_status: Literal[
        "accepted",
        "accepted_with_corrections",
        "accepted_with_gaps",
        "accepted_after_retry",
        "accepted_after_retry_with_gaps",
    ]
    retry_count: int = Field(ge=0, le=1)
    used_attempt: int = Field(ge=1, le=2)
    total_elapsed_s: float = Field(ge=0.0)
    correction_codes_sent: list[str] = Field(default_factory=list)


class OfflineWeightReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    raw_weights: DimensionWeights
    raw_total: float
    raw_total_valid: bool
    zero_total: bool
    unavailable_dimensions: list[
        Literal["completeness", "uniqueness", "validity", "timeliness", "consistency", "accuracy"]
    ] = Field(default_factory=list)
    na_raw_weight: float
    na_weight_share_pct: float | None = None
    normalized_weights: DimensionWeights | None = None
    usable_weight_sum: float
    is_usable: bool
    missing_freshness_priority: bool
    timeliness_all_blank: bool = False
    adjusted_dimensions: list[
        Literal["completeness", "uniqueness", "validity", "timeliness", "consistency", "accuracy"]
    ] = Field(default_factory=list)


class OfflineCoverageItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    req_id: str
    kind: str
    status: Literal[
        "covered_explicit",
        "covered_implicit_auto",
        "covered_builtin",
        "uncovered",
        "unresolved_exception",
        "unresolved_unsupported",
        "unresolved_ambiguous",
        "unresolved_contradiction",
    ]
    matched_rule_id: str | None = None
    note: str


class OfflineRulePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_id: str
    rule_group: Literal["validity_checks", "consistency_rules", "accuracy_rules"]
    status: Literal["evaluated", "zero_eligible", "unavailable"]
    checked: int = Field(ge=0)
    failed: int = Field(ge=0)
    failure_percent: float | None = None
    extreme_impact: bool
    all_failed: bool
    comparison_mode: Literal["datetime", "numeric", "text"] | None = None
    unintended_text_ordering: bool = False
    is_implicit_auto: bool = False
    unavailable_reason: str | None = None


class OfflineCorrectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    code: str
    message: str
    rule_id: str | None = None
    dimension: str | None = None


class OfflineExcludedRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_group: Literal["validity_checks", "consistency_rules", "accuracy_rules"]
    reason_code: str
    message: str
    signature_label: str


class OfflineUnresolvedIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    severity: Literal["warning", "error"]
    message: str
    req_id: str | None = None
    column: str | None = None


class OfflineDisplacedCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    expected_format: str


class OfflineInitialDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suggested_rules: SuggestedRules
    weights: DimensionWeights
    raw_weights: DimensionWeights


class OfflineReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_version: Literal["offline-review-v1"] = "offline-review-v1"
    review_fingerprint: str
    blueprint_id: str
    profile_id: str
    provenance: OfflineProvenance
    attempts: OfflineAttemptSummary
    initial_draft: OfflineInitialDraft
    initial_corrections: list[OfflineCorrectionRecord] = Field(default_factory=list)
    initial_weight_report: OfflineWeightReport | None = None
    current_weights: DimensionWeights
    current_rules: SuggestedRules
    current_corrections: list[OfflineCorrectionRecord] = Field(default_factory=list)
    weight_report: OfflineWeightReport
    resolved_validity_checks: list[ValidityRule] = Field(default_factory=list)
    implicit_validity_active: bool
    displaced_implicit_checks: list[OfflineDisplacedCheck] = Field(default_factory=list)
    coverage: list[OfflineCoverageItem] = Field(default_factory=list)
    previews: list[OfflineRulePreview] = Field(default_factory=list)
    excluded_rules: list[OfflineExcludedRule] = Field(default_factory=list)
    omitted_rules: list[OfflineExcludedRule] = Field(default_factory=list)
    unresolved_issues: list[OfflineUnresolvedIssue] = Field(default_factory=list)
    repair_codes: list[str] = Field(default_factory=list)
    executable_covered_count: int = Field(ge=0)
    executable_total_count: int = Field(ge=0)


class BlueprintResponse(BaseModel):
    blueprint_id: str
    dataset_id: str
    provider_used: Literal["gemini", "groq", "default_fallback", "template", "ollama"]
    model_used: str
    fallback_triggered: bool
    fallback_reason: Optional[str] = None
    weights: DimensionWeights
    overall_strategy: str
    dimension_rationales: DimensionRationales
    suggested_rules: SuggestedRules
    profile_id: str | None = None
    template: TemplateRef | None = None
    parent_blueprint_id: str | None = None
    origins: list[RuleOrigin] = Field(default_factory=list)
    offline_review: OfflineReview | None = None


class ScoreRequest(BaseModel):
    blueprint_id: str
    weights: DimensionWeights
    rules: SuggestedRules
    questionnaire: ContextQuestionnaire

    @model_validator(mode="after")
    def valid_total(self) -> "ScoreRequest":
        if abs(sum(self.weights.model_dump().values()) - 100.0) > 1e-6:
            raise ValueError("Weights must total 100%. Normalize the weights before scoring.")
        return self


class ScoreInput(ScoreRequest):
    """Strict HTTP wrapper while persisted v1 approvals keep their original models."""
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def strict_nested_fields(cls, value):
        if not isinstance(value, dict):
            return value
        weights = value.get("weights")
        if isinstance(weights, dict):
            if set(weights) - set(DimensionWeights.model_fields) or any(type(v) not in (int, float) for v in weights.values()):
                raise ValueError("Weights must contain only the six numeric dimension values.")
        rules = value.get("rules")
        if isinstance(rules, dict):
            models = {"validity_checks": ValidityRule, "consistency_rules": ConsistencyRule, "accuracy_rules": AccuracyRule}
            if set(rules) - models.keys():
                raise ValueError("The rule groups are invalid.")
            for field, model in models.items():
                entries = rules.get(field)
                if not isinstance(entries, list):
                    continue
                for rule in entries:
                    if not isinstance(rule, dict):
                        continue
                    if set(rule) - set(model.model_fields) or ("enabled" in rule and type(rule["enabled"]) is not bool):
                        raise ValueError("Rules must contain only the approved fields and Boolean switches.")
                    for bound in ("min_val", "max_val"):
                        if rule.get(bound) is not None and type(rule[bound]) not in (int, float):
                            raise ValueError("Accuracy bounds must be finite numbers.")
        return value


class CleaningAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    action: Literal["remove_rows", "remove_column"]


class CleaningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actions: list[CleaningAction] = Field(min_length=1)

    @model_validator(mode="after")
    def distinct_actions(self) -> "CleaningRequest":
        if len({item.id for item in self.actions}) != len(self.actions):
            raise ValueError("Choose only one action per finding.")
        return self


class CleaningChange(CleaningAction):
    label: str
    rows_removed: int
    column_removed: str | None = None


class CleaningSummary(BaseModel):
    source_run_id: str
    original_score: float
    original_rows: int
    original_columns: int
    remaining_rows: int
    remaining_columns: int
    retained_rows_sha256: str
    filename: str
    changes: list[CleaningChange]
    skipped_checks: list[str]


class ApprovedConfiguration(ScoreRequest):
    selected_sheet: Optional[str]
    filename: str
    file_sha256: str
    reference_utc: str
    scoring_version: str
    warnings: list[str]
    cleaning: CleaningSummary | None = None
    evidence: ApprovalEvidence | None = None


class CleaningSuggestion(BaseModel):
    id: str
    label: str
    columns: list[str]
    affected_rows: int
    can_remove_column: bool = False


class DimensionIssue(BaseModel):
    column: Optional[str] = None
    message: str
    fix: CleaningSuggestion | None = None


class DimensionResult(BaseModel):
    dimension: Literal[
        "completeness",
        "uniqueness",
        "validity",
        "timeliness",
        "consistency",
        "accuracy",
    ]
    status: Literal["evaluated", "not_applicable"]
    score: Optional[float] = None
    configured_weight: float
    effective_weight: float
    summary: str
    checked_count: int
    failed_count: int
    issues: list[DimensionIssue] = Field(default_factory=list)


class ColumnDiagnostic(BaseModel):
    name: str
    inferred_type: str
    null_percentage: float
    unique_percentage: float
    issue_count: int
    issues: list[str] = Field(default_factory=list)


Count = Annotated[int, Field(ge=0, strict=True)]
Percentage = Annotated[FiniteFloat, Field(ge=0, le=100)]
DimensionKey = Literal["completeness", "uniqueness", "validity", "timeliness", "consistency", "accuracy"]


class DimensionSummary(BaseModel):
    dimension: DimensionKey
    status: Literal["evaluated", "not_applicable", "unknown"]
    score: Percentage | None = None
    effective_weight: Percentage | None = None


class RunSummary(BaseModel):
    run_id: str
    dataset_id: str
    blueprint_id: str
    created_at: str
    kind: Literal["original", "cleaned", "legacy"]
    filename: str | None = None
    sheet: str | None = None
    row_count: Count | None = None
    col_count: Count | None = None
    source_key: str | None = None
    schema_hash: str | None = None
    comparison_hash: str | None = None
    template: TemplateRef | None = None
    source_run_id: str | None = None
    provisional: bool | None = None
    overall_score: Percentage
    health_status: Literal["Excellent", "Good", "Needs Attention", "Critical"]
    provider_used: str
    scoring_version: str | None = None
    analytics_available: bool = False
    dimensions: list[DimensionSummary]


class HistogramBin(BaseModel):
    low: FiniteFloat
    high: FiniteFloat
    count: Count
    right_closed: bool


class OutlierPoint(BaseModel):
    value: FiniteFloat
    count: Count


class MethodResult(BaseModel):
    status: Literal["evaluated", "insufficient", "constant", "overflow"]
    multiplier: FiniteFloat
    lower: FiniteFloat | None = None
    upper: FiniteFloat | None = None
    below: Count | None = None
    above: Count | None = None
    count: Count | None = None
    percentage: Percentage | None = None


class NumericSummary(BaseModel):
    name: str
    n: Count
    missing_count: Count
    invalid_count: Count
    min: FiniteFloat | None = None
    max: FiniteFloat | None = None
    mean: FiniteFloat | None = None
    median: FiniteFloat | None = None
    variance: FiniteFloat | None = None
    std_dev: FiniteFloat | None = None
    range: FiniteFloat | None = None
    skewness: FiniteFloat | None = None
    excess_kurtosis: FiniteFloat | None = None
    p05: FiniteFloat | None = None
    p25: FiniteFloat | None = None
    p50: FiniteFloat | None = None
    p75: FiniteFloat | None = None
    p90: FiniteFloat | None = None
    p95: FiniteFloat | None = None
    iqr: FiniteFloat | None = None
    modes: list[FiniteFloat]
    mode_count: Count
    mode_frequency: Count
    modes_truncated: bool
    bins: list[HistogramBin]
    z_score: MethodResult
    iqr_method: MethodResult
    zero_iqr: bool
    whisker_low: FiniteFloat | None = None
    whisker_high: FiniteFloat | None = None
    outliers: list[OutlierPoint]
    outliers_truncated: bool
    union_count: Count | None = None
    union_percentage: Percentage | None = None
    intersection_count: Count | None = None
    unavailable: dict[str, Literal["empty", "insufficient", "constant", "no_repeat", "overflow"]]


class RowBand(BaseModel):
    first_row: int = Field(ge=1)
    last_row: int = Field(ge=1)


class AnalyticsSnapshot(BaseModel):
    analytics_version: Literal["1"]
    row_count: Count
    columns: list[ColumnIdentity]
    numeric: list[NumericSummary]
    bands: list[RowBand]
    missing_counts: list[list[Count]]

    @model_validator(mode="after")
    def matrix_dimensions(self):
        if len(self.missing_counts) != len(self.columns) or any(len(row) != len(self.bands) for row in self.missing_counts):
            raise ValueError("Missing matrix dimensions must match columns and bands.")
        return self


class AnalyticsPage(AnalyticsSnapshot):
    total_columns: Count
    offset: Count
    next_offset: Count | None = None


class RunPage(BaseModel):
    items: list[RunSummary]
    next_cursor: str | None = None


class TrendPage(RunPage):
    group_by: Literal["source", "schema", "template"]
    group_key: str
    kind: Literal["original", "cleaned"]
    mixed_configuration: bool
    unknown_configuration: bool


class TemplateSummary(TemplateRef):
    created_at: str
    schema_hash: str
    scoring_version: str


class TemplateDetail(TemplateSummary):
    columns: list[ColumnIdentity]
    questionnaire: ContextQuestionnaire
    weights: DimensionWeights
    rules: SuggestedRules
    origins: list[RuleOrigin]


class TemplatePage(BaseModel):
    items: list[TemplateSummary]
    next_cursor: str | None = None


class TypeChange(BaseModel):
    name: str
    expected: str
    actual: str


class TemplateMatch(BaseModel):
    template: TemplateDetail
    profile_id: str
    missing_columns: list[str]
    required_missing: list[str]
    extra_columns: list[str]
    type_changes: list[TypeChange]
    affected_rule_ids: list[str]
    affected_context_fields: list[str]
    can_apply: bool


class QualityReportResponse(BaseModel):
    run_id: str
    dataset_id: str
    blueprint_id: str
    overall_score: float
    health_status: Literal["Excellent", "Good", "Needs Attention", "Critical"]
    dimensions: list[DimensionResult]
    column_diagnostics: list[ColumnDiagnostic]
    provider_used: str
    model_used: str
    created_at: str
    approved_config: Optional[ApprovedConfiguration] = None
    run_summary: RunSummary | None = None
