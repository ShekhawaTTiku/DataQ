"""Deterministic verification, conflict resolution, coverage, preview, and weight checks for Wave 1D.

Evaluates a strict ``BlueprintLLMOutput`` (or a manually toggled
``SuggestedRules`` draft) against independently derived requirements,
profile types, and full-sheet read-only previews. Never guesses missing
columns or bounds, never invents weights when zero usable weight remains,
and never rescues invalid output with an empty plan.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Any, Literal

import pandas as pd

from backend.ollama_preview import (
    DimensionAvailability,
    PreviewSummary,
    RulePreview,
    preview_rule,
    preview_suggested_rules,
)
from backend.ollama_requirements import (
    ExtractedRequirement,
    RequirementReport,
    detect_unit_conflict,
    extract_requirements,
)
from backend.schemas import (
    AccuracyRule,
    AccuracyRuleLLM,
    AccuracyRuleTypeEnum,
    BlueprintLLMOutput,
    ComparisonOperatorEnum,
    ConsistencyRule,
    ConsistencyRuleLLM,
    ContextQuestionnaire,
    DimensionWeights,
    FreshnessOptionEnum,
    SuggestedRules,
    ValidityFormatEnum,
    ValidityRule,
    ValidityRuleLLM,
)
from backend.scoring import resolve_validity_checks

MAX_SUGGESTED_RULES = 12
WEIGHT_SUM_TOLERANCE = 1e-6
DIMENSION_KEYS = (
    "completeness",
    "uniqueness",
    "validity",
    "timeliness",
    "consistency",
    "accuracy",
)

_INVERSE_OP: dict[ComparisonOperatorEnum, ComparisonOperatorEnum] = {
    ComparisonOperatorEnum.lt: ComparisonOperatorEnum.gt,
    ComparisonOperatorEnum.gt: ComparisonOperatorEnum.lt,
    ComparisonOperatorEnum.le: ComparisonOperatorEnum.ge,
    ComparisonOperatorEnum.ge: ComparisonOperatorEnum.le,
    ComparisonOperatorEnum.eq: ComparisonOperatorEnum.eq,
    ComparisonOperatorEnum.ne: ComparisonOperatorEnum.ne,
}

_CONTRADICTORY_OP_PAIRS = frozenset(
    {
        (ComparisonOperatorEnum.lt, ComparisonOperatorEnum.gt),
        (ComparisonOperatorEnum.lt, ComparisonOperatorEnum.ge),
        (ComparisonOperatorEnum.lt, ComparisonOperatorEnum.eq),
        (ComparisonOperatorEnum.gt, ComparisonOperatorEnum.le),
        (ComparisonOperatorEnum.gt, ComparisonOperatorEnum.eq),
        (ComparisonOperatorEnum.eq, ComparisonOperatorEnum.ne),
    }
)

CoverageStatus = Literal[
    "covered_explicit",
    "covered_implicit_auto",
    "covered_builtin",
    "uncovered",
    "unresolved_exception",
    "unresolved_unsupported",
    "unresolved_ambiguous",
    "unresolved_contradiction",
]

__all__ = [
    "CorrectionRecord",
    "CoverageItem",
    "ExcludedRule",
    "MAX_SUGGESTED_RULES",
    "UnresolvedIssue",
    "VerificationResult",
    "WEIGHT_SUM_TOLERANCE",
    "WeightReport",
    "reverify_draft",
    "verify_blueprint",
]


@dataclass(frozen=True, slots=True)
class CorrectionRecord:
    """Visible, deterministic audit record for an automatic verification action."""

    action: str
    code: str
    message: str
    rule_id: str | None = None
    dimension: str | None = None


@dataclass(frozen=True, slots=True)
class ExcludedRule:
    """A model-proposed rule kept out of executable suggestions with a visible reason."""

    rule_group: Literal["validity_checks", "consistency_rules", "accuracy_rules"]
    reason_code: str
    message: str
    signature_label: str


@dataclass(frozen=True, slots=True)
class CoverageItem:
    """Coverage status for a single independently derived requirement."""

    req_id: str
    kind: str
    status: CoverageStatus
    matched_rule_id: str | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class UnresolvedIssue:
    """A gap, ambiguity, conflict, or unsupported clause surfaced to the reviewer."""

    code: str
    severity: Literal["warning", "error"]
    message: str
    req_id: str | None = None
    column: str | None = None


@dataclass(frozen=True, slots=True)
class WeightReport:
    """Separate raw and normalized weights with availability and adjustment tracking."""

    raw_weights: DimensionWeights
    raw_total: float
    raw_total_valid: bool
    zero_total: bool
    unavailable_dimensions: tuple[str, ...]
    na_raw_weight: float
    na_weight_share_pct: float | None
    normalized_weights: DimensionWeights | None
    usable_weight_sum: float
    is_usable: bool
    missing_freshness_priority: bool
    adjusted_dimensions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Complete verified state for a draft blueprint or user-revised rule set."""

    suggested_rules: SuggestedRules
    resolved_validity_checks: tuple[ValidityRule, ...]
    implicit_validity_active: bool
    displaced_implicit_checks: tuple[tuple[str, str], ...]
    coverage: tuple[CoverageItem, ...]
    previews: tuple[RulePreview, ...]
    availability: DimensionAvailability
    weight_report: WeightReport
    corrections: tuple[CorrectionRecord, ...]
    excluded_rules: tuple[ExcludedRule, ...]
    omitted_rules: tuple[ExcludedRule, ...]
    unresolved_issues: tuple[UnresolvedIssue, ...]
    repair_codes: tuple[str, ...]
    executable_covered_count: int
    executable_total_count: int
    retryable_repair_codes: tuple[str, ...] = ()


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def _canonical_consistency(left: str, op: ComparisonOperatorEnum, right: str) -> tuple[str, str, str]:
    if left < right:
        return (left, op.value, right)
    return (right, _INVERSE_OP[op].value, left)


def _canonical_sig(
    group: str,
    rule: ValidityRuleLLM | ConsistencyRuleLLM | AccuracyRuleLLM | ValidityRule | ConsistencyRule | AccuracyRule,
) -> tuple[Any, ...]:
    if group == "validity_checks":
        assert isinstance(rule, ValidityRuleLLM)
        return (group, rule.column, rule.expected_format.value)
    if group == "consistency_rules":
        assert isinstance(rule, ConsistencyRuleLLM)
        return (group, *_canonical_consistency(rule.left_col, rule.operator, rule.right_col))
    assert isinstance(rule, AccuracyRuleLLM)
    if rule.rule_type == AccuracyRuleTypeEnum.range:
        lo = float(rule.min_val) if rule.min_val is not None else None
        hi = float(rule.max_val) if rule.max_val is not None else None
        return (group, rule.column, "range", lo, hi, ())
    norm_list = tuple(sorted(v.strip().lower() for v in (rule.allowed_values or [])))
    return (group, rule.column, "allowed_values", None, None, norm_list)


def _stable_rule_id(group: str, sig: tuple[Any, ...]) -> str:
    prefix = {"validity_checks": "val", "consistency_rules": "con", "accuracy_rules": "acc"}[group]
    digest = hashlib.sha256(repr(sig).encode("utf-8", errors="strict")).hexdigest()[:8]
    return f"{prefix}_{digest}"


def _rule_label(group: str, rule: Any) -> str:
    if group == "validity_checks":
        return f"validity:{rule.column}:{rule.expected_format.value}"
    if group == "consistency_rules":
        return f"consistency:{rule.left_col}{rule.operator.value}{rule.right_col}"
    if rule.rule_type == AccuracyRuleTypeEnum.range:
        return f"range:{rule.column}:[{rule.min_val},{rule.max_val}]"
    return f"allowed_values:{rule.column}({len(rule.allowed_values or [])})"


def _matches_requirement_validity(req: ExtractedRequirement, rule: ValidityRule) -> bool:
    if req.kind != "validity" or rule.column != req.column or req.expected_format is None:
        return False
    # Strict positive NEVER satisfied by non_negative or vice versa
    return rule.expected_format == req.expected_format


def _matches_requirement_nonneg_range(req: ExtractedRequirement, rule: AccuracyRule) -> bool:
    if req.kind != "validity" or req.expected_format != ValidityFormatEnum.non_negative:
        return False
    return (
        rule.column == req.column
        and rule.rule_type == AccuracyRuleTypeEnum.range
        and rule.min_val is not None
        and rule.max_val is None
        and float(rule.min_val) == 0.0
    )


def _matches_requirement_consistency(req: ExtractedRequirement, rule: ConsistencyRule | ConsistencyRuleLLM) -> bool:
    if req.kind != "consistency" or not req.left_col or not req.right_col or req.operator is None:
        return False
    return _canonical_consistency(req.left_col, req.operator, req.right_col) == _canonical_consistency(
        rule.left_col, rule.operator, rule.right_col
    )


def _matches_requirement_range(req: ExtractedRequirement, rule: AccuracyRule | AccuracyRuleLLM) -> bool:
    if req.kind != "accuracy_range" or rule.column != req.column or rule.rule_type != AccuracyRuleTypeEnum.range:
        return False
    lo_match = (req.min_val is None and rule.min_val is None) or (
        req.min_val is not None and rule.min_val is not None and float(req.min_val) == float(rule.min_val)
    )
    hi_match = (req.max_val is None and rule.max_val is None) or (
        req.max_val is not None and rule.max_val is not None and float(req.max_val) == float(rule.max_val)
    )
    return lo_match and hi_match


def _matches_requirement_list(req: ExtractedRequirement, rule: AccuracyRule | AccuracyRuleLLM) -> bool:
    if (
        req.kind != "accuracy_list"
        or rule.column != req.column
        or rule.rule_type != AccuracyRuleTypeEnum.allowed_values
        or not req.allowed_values
    ):
        return False
    req_set = {v.strip().lower() for v in req.allowed_values}
    rule_set = {v.strip().lower() for v in (rule.allowed_values or []) if v and v.strip()}
    return req_set == rule_set


def _has_type_conflict_for_validity(inferred_type: str, fmt: ValidityFormatEnum) -> bool:
    if fmt in (ValidityFormatEnum.numeric, ValidityFormatEnum.positive, ValidityFormatEnum.non_negative):
        return inferred_type in ("datetime", "boolean")
    if fmt == ValidityFormatEnum.datetime:
        return inferred_type in ("numeric", "boolean")
    if fmt == ValidityFormatEnum.boolean:
        return inferred_type in ("datetime",)
    if fmt == ValidityFormatEnum.email:
        return inferred_type in ("numeric", "datetime", "boolean")
    return False


def _are_types_incompatible_for_consistency(left_type: str, right_type: str) -> bool:
    pair = frozenset((left_type, right_type))
    if pair in (
        frozenset(("numeric", "datetime")),
        frozenset(("numeric", "boolean")),
        frozenset(("datetime", "boolean")),
    ):
        return True
    return False


def _ranges_disjoint(
    r1_min: float | None,
    r1_max: float | None,
    r2_min: float | None,
    r2_max: float | None,
) -> bool:
    if r1_max is not None and r2_min is not None and r1_max < r2_min:
        return True
    if r2_max is not None and r1_min is not None and r2_max < r1_min:
        return True
    return False


def _evaluate_weights(
    raw_weights: DimensionWeights,
    availability: DimensionAvailability,
    questionnaire: ContextQuestionnaire,
    col_names: set[str],
) -> tuple[WeightReport, list[CorrectionRecord], list[UnresolvedIssue], list[str]]:
    raw_map = {k: float(getattr(raw_weights, k)) for k in DIMENSION_KEYS}
    raw_total = sum(raw_map.values())
    zero_total = raw_total == 0.0
    raw_total_valid = all(math.isfinite(v) and 0.0 <= v <= 100.0 for v in raw_map.values()) and (
        abs(raw_total - 100.0) <= WEIGHT_SUM_TOLERANCE
    )

    avail_map = availability.as_dict()
    unavailable = tuple(k for k in DIMENSION_KEYS if not avail_map[k])
    na_raw_weight = sum(max(0.0, raw_map[k]) for k in unavailable)
    na_share_pct = ((na_raw_weight / raw_total) * 100.0) if raw_total > 0.0 else None

    corrections: list[CorrectionRecord] = []
    issues: list[UnresolvedIssue] = []
    repair_codes: list[str] = []

    if zero_total:
        corrections.append(
            CorrectionRecord(
                action="flagged_weight",
                code="weights_zero_total",
                message="Raw proposed weights sum to 0; cannot normalize without inventing priorities.",
            )
        )
        issues.append(
            UnresolvedIssue(
                code="weights_zero_total",
                severity="error",
                message="Proposed weights sum to 0. Provide usable weights or choose the local baseline.",
            )
        )
        repair_codes.append("weights_zero_total")
    elif not raw_total_valid:
        corrections.append(
            CorrectionRecord(
                action="flagged_weight",
                code="weights_not_100",
                message=f"Raw proposed weights totaled {round(raw_total, 4)} instead of 100.",
            )
        )

    if unavailable and na_raw_weight > 0.0:
        for dim in unavailable:
            if raw_map[dim] > 0.0:
                corrections.append(
                    CorrectionRecord(
                        action="removed_unavailable_weight",
                        code="weights_on_unavailable",
                        dimension=dim,
                        message=f"Removed {raw_map[dim]}% raw weight from unavailable dimension '{dim}'.",
                    )
                )

    usable_map = {k: (0.0 if not avail_map[k] else max(0.0, raw_map[k])) for k in DIMENSION_KEYS}
    usable_sum = sum(usable_map.values())

    normalized_weights: DimensionWeights | None = None
    adjusted_dims: list[str] = []
    is_usable = usable_sum > 0.0

    if is_usable:
        norm = {k: (0.0 if not avail_map[k] else round((usable_map[k] / usable_sum) * 100.0, 2)) for k in DIMENSION_KEYS}
        diff = round(100.0 - sum(norm.values()), 2)
        if diff != 0.0:
            usable_keys = [k for k in DIMENSION_KEYS if avail_map[k] and usable_map[k] > 0.0]
            largest = max(usable_keys, key=lambda k: norm[k])
            norm[largest] = round(max(0.0, norm[largest] + diff), 2)
        normalized_weights = DimensionWeights(**norm)
        for k in DIMENSION_KEYS:
            if abs(norm[k] - raw_map[k]) > WEIGHT_SUM_TOLERANCE:
                adjusted_dims.append(k)
                corrections.append(
                    CorrectionRecord(
                        action="normalized_weight",
                        code="weight_adjusted",
                        dimension=k,
                        message=f"Weight for '{k}' adjusted from {raw_map[k]}% to {norm[k]}%.",
                    )
                )
    else:
        if not zero_total:
            issues.append(
                UnresolvedIssue(
                    code="no_usable_weight",
                    severity="error",
                    message="All proposed weight was placed on unavailable dimensions; no usable weight remains.",
                )
            )
            repair_codes.append("weights_on_unavailable")

    active_freshness = bool(
        questionnaire.date_column
        and questionnaire.date_column in col_names
        and questionnaire.freshness != FreshnessOptionEnum.historical
    )
    raw_timeliness_missing = raw_map["timeliness"] <= 0.0
    final_timeliness_missing = normalized_weights is not None and normalized_weights.timeliness <= 0.0
    missing_freshness_priority = active_freshness and (raw_timeliness_missing or final_timeliness_missing)
    if missing_freshness_priority:
        if raw_timeliness_missing:
            fresh_msg = (
                f"Active freshness SLA '{questionnaire.freshness.value}' is set on "
                f"'{questionnaire.date_column}', but timeliness weight is 0."
            )
        else:
            fresh_msg = (
                f"Active freshness SLA '{questionnaire.freshness.value}' on "
                f"'{questionnaire.date_column}' lost its priority: raw timeliness weight "
                f"{raw_map['timeliness']} rounded to 0.0 during normalization."
            )
        issues.append(
            UnresolvedIssue(
                code="missing_freshness_priority",
                severity="warning",
                column=questionnaire.date_column,
                message=fresh_msg,
            )
        )
        repair_codes.append("missing_freshness_priority")

    if availability.timeliness_all_blank and questionnaire.date_column:
        issues.append(
            UnresolvedIssue(
                code="timeliness_all_blank",
                severity="warning",
                column=questionnaire.date_column,
                message=(
                    f"All values in active date column '{questionnaire.date_column}' are missing; "
                    "timeliness remains applicable and will score 0."
                ),
            )
        )

    report = WeightReport(
        raw_weights=raw_weights,
        raw_total=raw_total,
        raw_total_valid=raw_total_valid,
        zero_total=zero_total,
        unavailable_dimensions=unavailable,
        na_raw_weight=na_raw_weight,
        na_weight_share_pct=na_share_pct,
        normalized_weights=normalized_weights,
        usable_weight_sum=usable_sum,
        is_usable=is_usable,
        missing_freshness_priority=missing_freshness_priority,
        adjusted_dimensions=tuple(adjusted_dims),
    )
    return report, corrections, issues, repair_codes


def _compute_coverage_and_displacement(
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    req_report: RequirementReport,
    rules: SuggestedRules,
) -> tuple[tuple[CoverageItem, ...], tuple[ValidityRule, ...], bool, tuple[tuple[str, str], ...], list[UnresolvedIssue], list[str], int, int]:
    col_names = {c["name"] for c in profile.get("columns", [])}
    enabled_val = [r for r in rules.validity_checks if r.enabled]
    enabled_con = [r for r in rules.consistency_rules if r.enabled]
    enabled_acc = [r for r in rules.accuracy_rules if r.enabled]

    resolved_val = tuple(resolve_validity_checks(profile, rules))
    implicit_active = len(enabled_val) == 0

    implicit_if_empty = resolve_validity_checks(profile, SuggestedRules())
    resolved_pairs = {(r.column, r.expected_format.value) for r in resolved_val}
    displaced: list[tuple[str, str]] = []
    if not implicit_active:
        for auto_rule in implicit_if_empty:
            pair = (auto_rule.column, auto_rule.expected_format.value)
            if pair not in resolved_pairs:
                displaced.append(pair)

    issues: list[UnresolvedIssue] = []
    repair_codes: list[str] = []
    if displaced:
        desc = ", ".join(f"{c} ({f})" for c, f in displaced[:6])
        if len(displaced) > 6:
            desc += f" (+{len(displaced) - 6} more)"
        issues.append(
            UnresolvedIssue(
                code="implicit_validity_displaced",
                severity="warning",
                message=f"Explicit validity rules replace automatic checks not included: {desc}.",
            )
        )

    # Warn if implicit automatic validity still checks a column or format explicitly opted out of validation
    if implicit_active and (
        req_report.no_validate_columns
        or req_report.no_validate_formats
        or req_report.no_validate_column_validity
        or req_report.no_validate_column_formats
    ):
        for auto_r in resolved_val:
            if (
                auto_r.column in req_report.no_validate_columns
                or auto_r.column in req_report.no_validate_column_validity
                or auto_r.expected_format in req_report.no_validate_formats
                or (auto_r.column, auto_r.expected_format) in req_report.no_validate_column_formats
            ):
                issues.append(
                    UnresolvedIssue(
                        code="no_validate_implicit_active",
                        severity="warning",
                        column=auto_r.column,
                        message=(
                            f"Automatic {auto_r.expected_format.value} check remains active for '{auto_r.column}' "
                            "because no explicit validity rule set is enabled."
                        ),
                    )
                )

    coverage: list[CoverageItem] = []
    exec_total = 0
    exec_covered = 0

    for req in req_report.requirements:
        if req.kind == "unique_key":
            if req.column and req.column == questionnaire.primary_key_column and req.column in col_names:
                coverage.append(CoverageItem(req.req_id, req.kind, "covered_builtin", None, "Built-in uniqueness key."))
            else:
                coverage.append(CoverageItem(req.req_id, req.kind, "uncovered", None, "Key not selected in questionnaire."))
                issues.append(
                    UnresolvedIssue(
                        code="key_not_selected",
                        severity="warning",
                        req_id=req.req_id,
                        column=req.column,
                        message=f"Uniqueness requested for '{req.column}' but a different/no primary key is selected.",
                    )
                )
            continue

        if req.kind == "timeliness_freshness":
            if req.column and req.column == questionnaire.date_column and questionnaire.freshness != FreshnessOptionEnum.historical:
                coverage.append(CoverageItem(req.req_id, req.kind, "covered_builtin", None, "Built-in timeliness window."))
            else:
                coverage.append(CoverageItem(req.req_id, req.kind, "uncovered", None, "Timeliness not active."))
            continue

        if req.kind in (
            "forbidden_comparison",
            "allow_negative",
            "no_upper_bound",
            "no_lower_bound",
            "no_allowed_list",
            "optional_blank",
            "unit_annotation",
        ):
            coverage.append(CoverageItem(req.req_id, req.kind, "unresolved_exception", None, req.summary))
            continue

        if req.kind in ("conditional", "negation", "unsupported", "uncovered_clause"):
            coverage.append(CoverageItem(req.req_id, req.kind, "unresolved_unsupported", None, req.summary))
            issues.append(
                UnresolvedIssue(
                    code=req.detail_code or req.kind,
                    severity="warning",
                    req_id=req.req_id,
                    column=req.column,
                    message=req.summary,
                )
            )
            continue

        if req.kind == "ambiguous":
            coverage.append(CoverageItem(req.req_id, req.kind, "unresolved_ambiguous", None, req.summary))
            issues.append(
                UnresolvedIssue(
                    code=req.detail_code or "ambiguous_requirement",
                    severity="warning",
                    req_id=req.req_id,
                    column=req.column,
                    message=req.summary,
                )
            )
            continue

        if req.kind == "contradiction" or req.req_id in req_report.conflicting_req_ids:
            coverage.append(CoverageItem(req.req_id, req.kind, "unresolved_contradiction", None, req.summary))
            issues.append(
                UnresolvedIssue(
                    code=req.detail_code or "contradictory_requirement",
                    severity="error",
                    req_id=req.req_id,
                    column=req.column,
                    message=f"Conflicting requirement excluded pending business decision: {req.summary}",
                )
            )
            continue

        if req.kind == "consistency" and req.left_col and req.right_col:
            unit_conflict = detect_unit_conflict(req.left_col, req.right_col, req_report)
            if unit_conflict is not None:
                u_left, u_right = unit_conflict
                coverage.append(
                    CoverageItem(
                        req.req_id,
                        req.kind,
                        "unresolved_unsupported",
                        None,
                        f"Incompatible units for '{req.left_col}' ({u_left}) vs '{req.right_col}' ({u_right}).",
                    )
                )
                issues.append(
                    UnresolvedIssue(
                        code="incompatible_units",
                        severity="error",
                        req_id=req.req_id,
                        column=req.left_col,
                        message=(
                            f"Cannot compare '{req.left_col}' ({u_left}) and '{req.right_col}' ({u_right}) "
                            "without a verified common basis; no conversion assumed."
                        ),
                    )
                )
                continue

        # Executable requirements
        exec_total += 1
        matched_id: str | None = None
        matched_status: CoverageStatus = "uncovered"

        if req.kind == "validity":
            for r in enabled_val:
                if _matches_requirement_validity(req, r):
                    matched_id = r.id
                    matched_status = "covered_explicit"
                    break
            if matched_id is None and req.expected_format == ValidityFormatEnum.non_negative:
                for r in enabled_acc:
                    if _matches_requirement_nonneg_range(req, r):
                        matched_id = r.id
                        matched_status = "covered_explicit"
                        break
            if matched_id is None and implicit_active:
                for auto_r in resolved_val:
                    if _matches_requirement_validity(req, auto_r):
                        matched_id = auto_r.id
                        matched_status = "covered_implicit_auto"
                        break
            if matched_id is None:
                if req.expected_format == ValidityFormatEnum.positive:
                    repair_codes.append("missing_positive_strictness")
                else:
                    repair_codes.append("missing_validity_rule")
                issues.append(
                    UnresolvedIssue(
                        code="uncovered_requirement",
                        severity="warning",
                        req_id=req.req_id,
                        column=req.column,
                        message=f"Uncovered requirement: {req.summary}",
                    )
                )
        elif req.kind == "consistency":
            for r in enabled_con:
                if _matches_requirement_consistency(req, r):
                    matched_id = r.id
                    matched_status = "covered_explicit"
                    break
            if matched_id is None:
                repair_codes.append("missing_consistency_rule")
                issues.append(
                    UnresolvedIssue(
                        code="uncovered_requirement",
                        severity="warning",
                        req_id=req.req_id,
                        column=req.left_col,
                        message=f"Uncovered requirement: {req.summary}",
                    )
                )
        elif req.kind == "accuracy_range":
            for r in enabled_acc:
                if _matches_requirement_range(req, r):
                    matched_id = r.id
                    matched_status = "covered_explicit"
                    break
            if matched_id is None:
                repair_codes.append("missing_accuracy_range")
                issues.append(
                    UnresolvedIssue(
                        code="uncovered_requirement",
                        severity="warning",
                        req_id=req.req_id,
                        column=req.column,
                        message=f"Uncovered requirement: {req.summary}",
                    )
                )
        elif req.kind == "accuracy_list":
            for r in enabled_acc:
                if _matches_requirement_list(req, r):
                    matched_id = r.id
                    matched_status = "covered_explicit"
                    break
            if matched_id is None:
                repair_codes.append("missing_accuracy_list")
                issues.append(
                    UnresolvedIssue(
                        code="uncovered_requirement",
                        severity="warning",
                        req_id=req.req_id,
                        column=req.column,
                        message=f"Uncovered requirement: {req.summary}",
                    )
                )

        if matched_id is not None:
            exec_covered += 1
        coverage.append(CoverageItem(req.req_id, req.kind, matched_status, matched_id, req.summary))

    return (
        tuple(coverage),
        resolved_val,
        implicit_active,
        tuple(displaced),
        issues,
        repair_codes,
        exec_covered,
        exec_total,
    )


def verify_blueprint(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    blueprint: BlueprintLLMOutput,
    requirements: RequirementReport | None = None,
) -> VerificationResult:
    """Verify, filter, deduplicate, cap, preview, and check weights for a strict blueprint."""
    req_report = requirements if requirements is not None else extract_requirements(profile, questionnaire)
    col_types = {c["name"]: c["inferred_type"] for c in profile.get("columns", [])}
    col_names = set(col_types.keys())

    corrections: list[CorrectionRecord] = []
    excluded: list[ExcludedRule] = []
    omitted: list[ExcludedRule] = []
    issues: list[UnresolvedIssue] = []
    repair_codes: list[str] = []

    for c_code in req_report.contradictions:
        issues.append(
            UnresolvedIssue(
                code="questionnaire_contradiction",
                severity="error",
                message=f"Contradictory instruction detected ({c_code}).",
            )
        )

    exec_reqs = [
        r for r in req_report.requirements if r.executable and r.req_id not in req_report.conflicting_req_ids
    ]
    conflicted_reqs = [
        r for r in req_report.requirements if r.executable and r.req_id in req_report.conflicting_req_ids
    ]

    # Pre-index non-conflicted explicit requirements
    val_reqs_by_col: dict[str, list[ExtractedRequirement]] = {}
    con_reqs_by_pair: dict[tuple[str, str], list[ExtractedRequirement]] = {}
    range_reqs_by_col: dict[str, list[ExtractedRequirement]] = {}
    list_reqs_by_col: dict[str, list[ExtractedRequirement]] = {}
    for req in exec_reqs:
        if req.kind == "validity" and req.column:
            val_reqs_by_col.setdefault(req.column, []).append(req)
        elif req.kind == "consistency" and req.left_col and req.right_col:
            con_reqs_by_pair.setdefault(_pair_key(req.left_col, req.right_col), []).append(req)
        elif req.kind == "accuracy_range" and req.column:
            range_reqs_by_col.setdefault(req.column, []).append(req)
        elif req.kind == "accuracy_list" and req.column:
            list_reqs_by_col.setdefault(req.column, []).append(req)

    # Pre-index questionnaire conflict sets BEFORE matching model candidates
    conflicted_val_by_col: dict[str, list[ExtractedRequirement]] = {}
    conflicted_con_pairs: set[tuple[str, str]] = set()
    conflicted_range_cols: set[str] = set()
    conflicted_list_cols: set[str] = set()
    conflicted_nonneg_cols: set[str] = set()
    for req in conflicted_reqs:
        if req.kind == "validity" and req.column:
            conflicted_val_by_col.setdefault(req.column, []).append(req)
            if req.expected_format == ValidityFormatEnum.non_negative:
                conflicted_nonneg_cols.add(req.column)
        elif req.kind == "consistency" and req.left_col and req.right_col:
            conflicted_con_pairs.add(_pair_key(req.left_col, req.right_col))
        elif req.kind == "accuracy_range" and req.column:
            conflicted_range_cols.add(req.column)
        elif req.kind == "accuracy_list" and req.column:
            conflicted_list_cols.add(req.column)

    # Track model-proposed rules rejected specifically because they hit a questionnaire conflict set
    # so pairwise model contradictions still surface `contradictory_rules` without retrying business conflicts.
    req_conflicted_rules: list[tuple[Literal["validity_checks", "consistency_rules", "accuracy_rules"], ValidityRule | ConsistencyRule | AccuracyRule]] = []
    seen_conflict_sigs: set[tuple[Any, ...]] = set()
    has_model_only_contradiction = False

    # Track candidates: (priority_tier, group, sig, rule_model_with_id)
    # priority_tier: 0 = explicitly requested business/validity rule, 1 = type-evidence validity rule
    seen_sigs: set[tuple[Any, ...]] = set()
    candidates: list[tuple[int, str, tuple[Any, ...], ValidityRule | ConsistencyRule | AccuracyRule]] = []

    # 1. Validity rules
    for item in blueprint.suggested_rules.validity_checks:
        label = _rule_label("validity_checks", item)
        if item.column not in col_names:
            excluded.append(ExcludedRule("validity_checks", "unknown_column", f"Column '{item.column}' not in profile.", label))
            continue
        sig = _canonical_sig("validity_checks", item)
        if sig in seen_sigs or sig in seen_conflict_sigs:
            corrections.append(CorrectionRecord("deduplicated", "duplicate_rules", f"Collapsed duplicate rule {label}."))
            continue
        # Check explicit opt-out ("Do not validate ...") BEFORE any heuristic or rule authorization
        if (
            item.column in req_report.no_validate_columns
            or item.column in req_report.no_validate_column_validity
            or item.expected_format in req_report.no_validate_formats
            or (item.column, item.expected_format) in req_report.no_validate_column_formats
        ):
            excluded.append(
                ExcludedRule(
                    "validity_checks",
                    "contradicts_no_validate",
                    f"Excluded {label}: validation explicitly opted out by questionnaire.",
                    label,
                )
            )
            corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to explicit validation opt-out."))
            continue
        # Check explicit exceptions
        if item.expected_format == ValidityFormatEnum.positive and item.column in req_report.forbid_positive_columns:
            excluded.append(
                ExcludedRule(
                    "validity_checks",
                    "contradicts_sign_exception",
                    f"Excluded {label}: positivity is explicitly forbidden by questionnaire.",
                    label,
                )
            )
            corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to negated positivity constraint."))
            continue
        if item.expected_format in (ValidityFormatEnum.positive, ValidityFormatEnum.non_negative):
            if req_report.allow_negative_global or item.column in req_report.allow_negative_columns:
                excluded.append(
                    ExcludedRule(
                        "validity_checks",
                        "contradicts_allow_negative",
                        f"Excluded {label}: negative/signed values are explicitly permitted.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to signed-value exception."))
                continue
            if req_report.no_lower_bound_global or item.column in req_report.no_lower_bound_columns:
                excluded.append(
                    ExcludedRule(
                        "validity_checks",
                        "contradicts_no_lower_bound",
                        f"Excluded {label}: no lower bound is approved.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to no-lower-bound exception."))
                continue
        if item.expected_format == ValidityFormatEnum.non_empty_string and item.column in req_report.optional_blank_columns:
            excluded.append(
                ExcludedRule(
                    "validity_checks",
                    "contradicts_optional_blank",
                    f"Excluded {label}: column may be blank per explicit note.",
                    label,
                )
            )
            corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to optional-blank exception."))
            continue
        # Type conflict check
        if _has_type_conflict_for_validity(col_types[item.column], item.expected_format):
            excluded.append(
                ExcludedRule(
                    "validity_checks",
                    "incompatible_type",
                    f"Excluded {label}: incompatible with inferred type '{col_types[item.column]}'.",
                    label,
                )
            )
            continue

        # Check questionnaire conflict set BEFORE matching surviving requirements
        if any(r.expected_format == item.expected_format for r in conflicted_val_by_col.get(item.column, [])):
            seen_conflict_sigs.add(sig)
            excluded.append(
                ExcludedRule(
                    "validity_checks",
                    "contradictory_constraint",
                    f"Excluded {label}: belongs to a conflicting requirement set.",
                    label,
                )
            )
            req_conflicted_rules.append(
                (
                    "validity_checks",
                    ValidityRule(
                        id=_stable_rule_id("validity_checks", sig),
                        enabled=True,
                        column=item.column,
                        expected_format=item.expected_format,
                        description=item.description,
                    ),
                )
            )
            continue

        col_reqs = val_reqs_by_col.get(item.column, [])
        explicitly_matched = any(r.expected_format == item.expected_format for r in col_reqs)
        if explicitly_matched:
            tier = 0
        elif item.expected_format in (ValidityFormatEnum.positive, ValidityFormatEnum.non_negative):
            # Sign constraints require explicit business instruction — never speculate!
            excluded.append(
                ExcludedRule(
                    "validity_checks",
                    "unrequested_sign_constraint",
                    f"Excluded {label}: positive/non-negative requires explicit business requirement.",
                    label,
                )
            )
            continue
        elif item.expected_format in (ValidityFormatEnum.numeric, ValidityFormatEnum.datetime, ValidityFormatEnum.boolean):
            # Applicable type evidence authorizes format validity checks
            if col_types[item.column] == item.expected_format.value or (
                item.expected_format == ValidityFormatEnum.datetime and item.column == questionnaire.date_column
            ):
                tier = 1
            else:
                excluded.append(
                    ExcludedRule(
                        "validity_checks",
                        "unsupported_type_evidence",
                        f"Excluded {label}: no matching type evidence or explicit requirement.",
                        label,
                    )
                )
                continue
        elif item.expected_format == ValidityFormatEnum.email:
            if "email" in item.column.lower():
                tier = 1
            else:
                excluded.append(
                    ExcludedRule(
                        "validity_checks",
                        "unrequested_email_format",
                        f"Excluded {label}: email format not requested and column name has no email evidence.",
                        label,
                    )
                )
                continue
        else:
            # non_empty_string without explicit instruction
            excluded.append(
                ExcludedRule(
                    "validity_checks",
                    "unrequested_non_empty",
                    f"Excluded {label}: non-empty rule requires explicit requirement.",
                    label,
                )
            )
            continue

        seen_sigs.add(sig)
        rule_id = _stable_rule_id("validity_checks", sig)
        candidates.append(
            (
                tier,
                "validity_checks",
                sig,
                ValidityRule(
                    id=rule_id,
                    enabled=True,
                    column=item.column,
                    expected_format=item.expected_format,
                    description=item.description,
                ),
            )
        )

    # 2. Consistency rules
    for item in blueprint.suggested_rules.consistency_rules:
        label = _rule_label("consistency_rules", item)
        if item.left_col not in col_names or item.right_col not in col_names:
            excluded.append(ExcludedRule("consistency_rules", "unknown_column", f"Unknown column in {label}.", label))
            continue
        if item.left_col == item.right_col:
            excluded.append(ExcludedRule("consistency_rules", "self_comparison", f"Self-comparison {label} rejected.", label))
            continue
        sig = _canonical_sig("consistency_rules", item)
        if sig in seen_sigs or sig in seen_conflict_sigs:
            corrections.append(CorrectionRecord("deduplicated", "duplicate_rules", f"Collapsed equivalent consistency rule {label}."))
            continue

        if (
            item.left_col in req_report.no_validate_columns
            or item.right_col in req_report.no_validate_columns
            or item.left_col in req_report.no_validate_comparison_columns
            or item.right_col in req_report.no_validate_comparison_columns
        ):
            excluded.append(
                ExcludedRule(
                    "consistency_rules",
                    "contradicts_no_validate",
                    f"Excluded {label}: validation explicitly opted out by questionnaire.",
                    label,
                )
            )
            corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to explicit validation opt-out."))
            continue

        pair = _pair_key(item.left_col, item.right_col)
        if pair in req_report.forbidden_pairs:
            excluded.append(
                ExcludedRule(
                    "consistency_rules",
                    "contradicts_explicit_exception",
                    f"Excluded {label}: comparison explicitly forbidden by questionnaire notes.",
                    label,
                )
            )
            corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded forbidden comparison {label}."))
            continue

        if _are_types_incompatible_for_consistency(col_types[item.left_col], col_types[item.right_col]):
            excluded.append(
                ExcludedRule(
                    "consistency_rules",
                    "incompatible_types",
                    f"Excluded {label}: incompatible types '{col_types[item.left_col]}' vs '{col_types[item.right_col]}'.",
                    label,
                )
            )
            continue

        unit_conflict = detect_unit_conflict(item.left_col, item.right_col, req_report)
        if unit_conflict is not None:
            u_left, u_right = unit_conflict
            excluded.append(
                ExcludedRule(
                    "consistency_rules",
                    "incompatible_units",
                    f"Excluded {label}: conflicting units '{u_left}' vs '{u_right}' without a verified common basis.",
                    label,
                )
            )
            issues.append(
                UnresolvedIssue(
                    code="incompatible_units",
                    severity="error",
                    column=item.left_col,
                    message=(
                        f"Cannot compare '{item.left_col}' ({u_left}) and '{item.right_col}' ({u_right}) "
                        "without a verified common basis; no conversion assumed."
                    ),
                )
            )
            continue

        # Exclude every alternative on a conflicted consistency pair
        if pair in conflicted_con_pairs:
            seen_conflict_sigs.add(sig)
            excluded.append(
                ExcludedRule(
                    "consistency_rules",
                    "contradictory_constraint",
                    f"Excluded {label}: belongs to a conflicting comparison requirement set.",
                    label,
                )
            )
            req_conflicted_rules.append(
                (
                    "consistency_rules",
                    ConsistencyRule(
                        id=_stable_rule_id("consistency_rules", sig),
                        enabled=True,
                        left_col=item.left_col,
                        operator=item.operator,
                        right_col=item.right_col,
                        description=item.description,
                    ),
                )
            )
            continue

        # Check unintended lexicographic text ordering via real preview helper
        probe_rule = ConsistencyRule(
            id="_probe",
            enabled=True,
            left_col=item.left_col,
            operator=item.operator,
            right_col=item.right_col,
            description=item.description,
        )
        probe_prev = preview_rule(df, probe_rule, profile)
        if probe_prev.unintended_text_ordering:
            excluded.append(
                ExcludedRule(
                    "consistency_rules",
                    "unintended_text_ordering",
                    f"Excluded {label}: fails 80% date/numeric parse threshold and would compare as text.",
                    label,
                )
            )
            corrections.append(CorrectionRecord("excluded", "unintended_text_ordering", f"Flagged text ordering on {label}."))
            continue

        pair_reqs = con_reqs_by_pair.get(pair, [])
        if not pair_reqs:
            excluded.append(
                ExcludedRule(
                    "consistency_rules",
                    "unrequested_consistency",
                    f"Excluded {label}: speculative cross-column comparison not authorized by requirements.",
                    label,
                )
            )
            corrections.append(CorrectionRecord("excluded", "unrequested_rule_removed", f"Removed speculative comparison {label}."))
            continue

        if any(_matches_requirement_consistency(r, item) for r in pair_reqs):
            seen_sigs.add(sig)
            rule_id = _stable_rule_id("consistency_rules", sig)
            candidates.append(
                (
                    0,
                    "consistency_rules",
                    sig,
                    ConsistencyRule(
                        id=rule_id,
                        enabled=True,
                        left_col=item.left_col,
                        operator=item.operator,
                        right_col=item.right_col,
                        description=item.description,
                    ),
                )
            )
        else:
            excluded.append(
                ExcludedRule(
                    "consistency_rules",
                    "wrong_comparison_direction",
                    f"Excluded {label}: operator/direction contradicts stated requirement.",
                    label,
                )
            )
            repair_codes.append("wrong_comparison_direction")

    # 3. Accuracy rules
    for item in blueprint.suggested_rules.accuracy_rules:
        label = _rule_label("accuracy_rules", item)
        if item.column not in col_names:
            excluded.append(ExcludedRule("accuracy_rules", "unknown_column", f"Unknown column in {label}.", label))
            continue
        sig = _canonical_sig("accuracy_rules", item)
        if sig in seen_sigs or sig in seen_conflict_sigs:
            corrections.append(CorrectionRecord("deduplicated", "duplicate_rules", f"Collapsed equivalent accuracy rule {label}."))
            continue

        if item.rule_type == AccuracyRuleTypeEnum.range:
            if (
                item.column in req_report.no_validate_columns
                or item.column in req_report.no_validate_range_columns
                or (
                    item.min_val is not None
                    and item.max_val is None
                    and float(item.min_val) == 0.0
                    and (
                        (item.column, ValidityFormatEnum.non_negative) in req_report.no_validate_column_formats
                        or ValidityFormatEnum.non_negative in req_report.no_validate_formats
                    )
                )
            ):
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "contradicts_no_validate",
                        f"Excluded {label}: validation explicitly opted out by questionnaire.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to explicit validation opt-out."))
                continue
            if item.min_val is not None and item.min_val > 0 and item.column in req_report.forbid_positive_columns:
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "contradicts_sign_exception",
                        f"Excluded {label}: positivity is explicitly forbidden by questionnaire.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to negated positivity constraint."))
                continue
            if item.min_val is not None and item.min_val >= 0 and (
                req_report.allow_negative_global or item.column in req_report.allow_negative_columns
            ):
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "contradicts_allow_negative",
                        f"Excluded {label}: negative/signed values are explicitly permitted.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to signed-value exception."))
                continue
            if item.max_val is not None and (req_report.no_upper_bound_global or item.column in req_report.no_upper_bound_columns):
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "contradicts_no_upper_bound",
                        f"Excluded {label}: no upper bound is approved.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to no-upper-bound exception."))
                continue
            if item.min_val is not None and (req_report.no_lower_bound_global or item.column in req_report.no_lower_bound_columns):
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "contradicts_no_lower_bound",
                        f"Excluded {label}: no lower bound is approved.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to no-lower-bound exception."))
                continue

            # Exclude every alternative on a column with conflicting numeric range/sign requirements
            is_conflicted_nonneg_range = (
                item.column in conflicted_nonneg_cols
                and item.min_val is not None
                and item.max_val is None
                and float(item.min_val) == 0.0
            )
            if item.column in conflicted_range_cols or is_conflicted_nonneg_range:
                seen_conflict_sigs.add(sig)
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "contradictory_constraint",
                        f"Excluded {label}: belongs to a conflicting numeric constraint set.",
                        label,
                    )
                )
                req_conflicted_rules.append(
                    (
                        "accuracy_rules",
                        AccuracyRule(
                            id=_stable_rule_id("accuracy_rules", sig),
                            enabled=True,
                            column=item.column,
                            rule_type=item.rule_type,
                            min_val=item.min_val,
                            max_val=item.max_val,
                            allowed_values=None,
                            description=item.description,
                        ),
                    )
                )
                continue

            # Authorize exact matching range requirement OR min_val==0,max_val==None for non_negative
            col_ranges = range_reqs_by_col.get(item.column, [])
            col_nonneg = any(
                r.expected_format == ValidityFormatEnum.non_negative for r in val_reqs_by_col.get(item.column, [])
            )
            matches_exact_range = any(_matches_requirement_range(r, item) for r in col_ranges)
            matches_nonneg = (
                col_nonneg
                and item.min_val is not None
                and item.max_val is None
                and float(item.min_val) == 0.0
            )
            if not (matches_exact_range or matches_nonneg):
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "unrequested_range_bound",
                        f"Excluded {label}: numeric bound does not match an explicit requirement.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "unrequested_rule_removed", f"Removed unapproved bound {label}."))
                continue

            seen_sigs.add(sig)
            rule_id = _stable_rule_id("accuracy_rules", sig)
            candidates.append(
                (
                    0,
                    "accuracy_rules",
                    sig,
                    AccuracyRule(
                        id=rule_id,
                        enabled=True,
                        column=item.column,
                        rule_type=item.rule_type,
                        min_val=item.min_val,
                        max_val=item.max_val,
                        allowed_values=None,
                        description=item.description,
                    ),
                )
            )
        else:
            if item.column in req_report.no_validate_columns or item.column in req_report.no_validate_list_columns:
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "contradicts_no_validate",
                        f"Excluded {label}: validation explicitly opted out by questionnaire.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "exception_conflict_removed", f"Excluded {label} due to explicit validation opt-out."))
                continue
            if item.column in conflicted_list_cols:
                seen_conflict_sigs.add(sig)
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "contradictory_constraint",
                        f"Excluded {label}: belongs to a conflicting allowed-values requirement set.",
                        label,
                    )
                )
                req_conflicted_rules.append(
                    (
                        "accuracy_rules",
                        AccuracyRule(
                            id=_stable_rule_id("accuracy_rules", sig),
                            enabled=True,
                            column=item.column,
                            rule_type=item.rule_type,
                            min_val=None,
                            max_val=None,
                            allowed_values=[v.strip() for v in (item.allowed_values or [])],
                            description=item.description,
                        ),
                    )
                )
                continue
            col_lists = list_reqs_by_col.get(item.column, [])
            if not col_lists:
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "unrequested_allowed_values",
                        f"Excluded {label}: allowed list not authorized by an explicit requirement.",
                        label,
                    )
                )
                corrections.append(CorrectionRecord("excluded", "unrequested_rule_removed", f"Removed unapproved list {label}."))
                continue
            if any(_matches_requirement_list(r, item) for r in col_lists):
                seen_sigs.add(sig)
                rule_id = _stable_rule_id("accuracy_rules", sig)
                candidates.append(
                    (
                        0,
                        "accuracy_rules",
                        sig,
                        AccuracyRule(
                            id=rule_id,
                            enabled=True,
                            column=item.column,
                            rule_type=item.rule_type,
                            min_val=None,
                            max_val=None,
                            allowed_values=[v.strip() for v in (item.allowed_values or [])],
                            description=item.description,
                        ),
                    )
                )
            else:
                excluded.append(
                    ExcludedRule(
                        "accuracy_rules",
                        "incomplete_allowed_values",
                        f"Excluded {label}: list does not match the exact explicit allowed values.",
                        label,
                    )
                )
                repair_codes.append("incomplete_allowed_values")

    # 4. Detect contradictions / disjoint constraints among surviving candidates
    # and also record model-emitted contradictions from questionnaire conflict sets
    # (preserving `contradictory_rules` evidence without triggering retries for business conflicts).
    def _find_pairwise_conflicts(
        items: list[tuple[str, ValidityRule | ConsistencyRule | AccuracyRule]],
    ) -> tuple[set[int], list[UnresolvedIssue]]:
        hits: set[int] = set()
        found_issues: list[UnresolvedIssue] = []
        for i, (grp1, r1) in enumerate(items):
            for j in range(i + 1, len(items)):
                grp2, r2 = items[j]
                if grp1 == "accuracy_rules" and grp2 == "accuracy_rules":
                    assert isinstance(r1, AccuracyRule) and isinstance(r2, AccuracyRule)
                    if r1.column == r2.column:
                        if r1.rule_type == AccuracyRuleTypeEnum.range and r2.rule_type == AccuracyRuleTypeEnum.range:
                            if _ranges_disjoint(r1.min_val, r1.max_val, r2.min_val, r2.max_val):
                                hits.add(i)
                                hits.add(j)
                                found_issues.append(UnresolvedIssue("disjoint_range", "error", f"Disjoint ranges on '{r1.column}'.", column=r1.column))
                        elif r1.rule_type == AccuracyRuleTypeEnum.allowed_values and r2.rule_type == AccuracyRuleTypeEnum.allowed_values:
                            s1 = {v.strip().lower() for v in (r1.allowed_values or [])}
                            s2 = {v.strip().lower() for v in (r2.allowed_values or [])}
                            if s1 != s2:
                                hits.add(i)
                                hits.add(j)
                                found_issues.append(UnresolvedIssue("disjoint_allowed_values", "error", f"Conflicting allowed lists on '{r1.column}'.", column=r1.column))
                if grp1 == "consistency_rules" and grp2 == "consistency_rules":
                    assert isinstance(r1, ConsistencyRule) and isinstance(r2, ConsistencyRule)
                    c1 = _canonical_consistency(r1.left_col, r1.operator, r1.right_col)
                    c2 = _canonical_consistency(r2.left_col, r2.operator, r2.right_col)
                    if c1[0] == c2[0] and c1[2] == c2[2]:
                        op1 = ComparisonOperatorEnum(c1[1])
                        op2 = ComparisonOperatorEnum(c2[1])
                        if (op1, op2) in _CONTRADICTORY_OP_PAIRS or (op2, op1) in _CONTRADICTORY_OP_PAIRS:
                            hits.add(i)
                            hits.add(j)
                            found_issues.append(UnresolvedIssue("contradictory_comparison", "error", f"Contradictory comparisons on '{c1[0]}' and '{c1[2]}'.", column=c1[0]))
                if {grp1, grp2} == {"validity_checks", "accuracy_rules"}:
                    vr = r1 if grp1 == "validity_checks" else r2
                    ar = r2 if grp1 == "validity_checks" else r1
                    assert isinstance(vr, ValidityRule) and isinstance(ar, AccuracyRule)
                    if vr.column == ar.column and ar.rule_type == AccuracyRuleTypeEnum.range and ar.max_val is not None:
                        if vr.expected_format == ValidityFormatEnum.positive and ar.max_val <= 0:
                            hits.add(i)
                            hits.add(j)
                            found_issues.append(UnresolvedIssue("contradictory_sign_range", "error", f"Positive check conflicts with range max {ar.max_val} on '{vr.column}'.", column=vr.column))
                        elif vr.expected_format == ValidityFormatEnum.non_negative and ar.max_val < 0:
                            hits.add(i)
                            hits.add(j)
                            found_issues.append(UnresolvedIssue("contradictory_sign_range", "error", f"Non-negative check conflicts with range max {ar.max_val} on '{vr.column}'.", column=vr.column))
        return hits, found_issues

    drop_indices, surv_issues = _find_pairwise_conflicts([(grp, r) for _, grp, _, r in candidates])
    if drop_indices:
        has_model_only_contradiction = True
        issues.extend(surv_issues)
        repair_codes.append("contradictory_rules")

    req_conf_hits, req_conf_issues = _find_pairwise_conflicts(list(req_conflicted_rules))
    if req_conf_hits:
        issues.extend(req_conf_issues)
        repair_codes.append("contradictory_rules")

    surviving = [
        cand for idx, cand in enumerate(candidates) if idx not in drop_indices
    ]
    for idx in sorted(drop_indices):
        _, grp, _, rule_obj = candidates[idx]
        lbl = _rule_label(grp, rule_obj)
        excluded.append(ExcludedRule(grp, "contradictory_constraint", f"Excluded contradictory rule {lbl}.", lbl))

    # 5. Prioritize supported requested rules (tier 0) before type-evidence (tier 1), cap at 12
    # Within tier 0 preserve business rule priority: consistency -> accuracy -> validity
    group_order = {"consistency_rules": 0, "accuracy_rules": 1, "validity_checks": 2}
    surviving.sort(key=lambda item: (item[0], group_order[item[1]]))

    kept = surviving[:MAX_SUGGESTED_RULES]
    overflow = surviving[MAX_SUGGESTED_RULES:]
    if overflow:
        for _, grp, _, rule_obj in overflow:
            lbl = _rule_label(grp, rule_obj)
            omitted.append(
                ExcludedRule(
                    grp,
                    "capped_limit_12",
                    f"Omitted {lbl} because the verified draft reached the {MAX_SUGGESTED_RULES}-rule cap.",
                    lbl,
                )
            )
        corrections.append(
            CorrectionRecord(
                action="capped_rules",
                code="rule_cap_exceeded",
                message=f"Omitted {len(overflow)} lower-priority rule(s) beyond the {MAX_SUGGESTED_RULES}-rule limit.",
            )
        )

    final_val = [r for _, grp, _, r in kept if grp == "validity_checks" and isinstance(r, ValidityRule)]
    final_con = [r for _, grp, _, r in kept if grp == "consistency_rules" and isinstance(r, ConsistencyRule)]
    final_acc = [r for _, grp, _, r in kept if grp == "accuracy_rules" and isinstance(r, AccuracyRule)]

    # Deduplicate safety check: ensure unique IDs even on theoretical collision
    used_ids: set[str] = set()
    for group_list in (final_val, final_con, final_acc):
        for idx, r in enumerate(group_list):
            if r.id in used_ids:
                suffix = 2
                while f"{r.id}_{suffix}" in used_ids:
                    suffix += 1
                group_list[idx] = r.model_copy(update={"id": f"{r.id}_{suffix}"})
            used_ids.add(group_list[idx].id)

    suggested = SuggestedRules(
        validity_checks=final_val,
        consistency_rules=final_con,
        accuracy_rules=final_acc,
    )

    reverified = reverify_draft(
        df,
        profile,
        questionnaire,
        suggested,
        blueprint.weights,
        requirements=req_report,
    )

    all_corrections = tuple([*corrections, *reverified.corrections])
    # Deduplicate identical (code, column, message) issues while preserving order
    seen_issue_keys: set[tuple[str, str | None, str]] = set()
    deduped_issues: list[UnresolvedIssue] = []
    for iss in (*issues, *reverified.unresolved_issues):
        key = (iss.code, iss.column, iss.message)
        if key not in seen_issue_keys:
            seen_issue_keys.add(key)
            deduped_issues.append(iss)
    all_issues = tuple(deduped_issues)
    all_repair_codes = tuple(dict.fromkeys([*repair_codes, *reverified.repair_codes]))
    retryable_codes = tuple(
        c
        for c in all_repair_codes
        if not (c == "contradictory_rules" and not has_model_only_contradiction)
    )

    return VerificationResult(
        suggested_rules=reverified.suggested_rules,
        resolved_validity_checks=reverified.resolved_validity_checks,
        implicit_validity_active=reverified.implicit_validity_active,
        displaced_implicit_checks=reverified.displaced_implicit_checks,
        coverage=reverified.coverage,
        previews=reverified.previews,
        availability=reverified.availability,
        weight_report=reverified.weight_report,
        corrections=all_corrections,
        excluded_rules=tuple(excluded),
        omitted_rules=tuple(omitted),
        unresolved_issues=all_issues,
        repair_codes=all_repair_codes,
        executable_covered_count=reverified.executable_covered_count,
        executable_total_count=reverified.executable_total_count,
        retryable_repair_codes=retryable_codes,
    )


def reverify_draft(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    suggested_rules: SuggestedRules,
    raw_weights: DimensionWeights,
    *,
    requirements: RequirementReport | None = None,
) -> VerificationResult:
    """Recompute preview, availability, weights, implicit displacement, and coverage for changed rule toggles."""
    req_report = requirements if requirements is not None else extract_requirements(profile, questionnaire)
    col_names = {c["name"] for c in profile.get("columns", [])}

    preview_summary: PreviewSummary = preview_suggested_rules(df, profile, questionnaire, suggested_rules)

    (
        coverage,
        resolved_val,
        implicit_active,
        displaced,
        cov_issues,
        cov_repair_codes,
        exec_covered,
        exec_total,
    ) = _compute_coverage_and_displacement(profile, questionnaire, req_report, suggested_rules)

    weight_report, wt_corrections, wt_issues, wt_repair_codes = _evaluate_weights(
        raw_weights,
        preview_summary.availability,
        questionnaire,
        col_names,
    )

    preview_issues: list[UnresolvedIssue] = []
    for p in preview_summary.rule_previews:
        if p.extreme_impact:
            preview_issues.append(
                UnresolvedIssue(
                    code="extreme_impact",
                    severity="warning",
                    message=f"Rule '{p.rule_id}' fails {p.failure_percent}% ({p.failed}/{p.checked}); review without discarding genuine findings.",
                )
            )
        if p.unintended_text_ordering:
            preview_issues.append(
                UnresolvedIssue(
                    code="unintended_text_ordering",
                    severity="warning",
                    message=f"Rule '{p.rule_id}' falls back to lexicographic text comparison (<80% parse rate).",
                )
            )

    all_issues = tuple([*cov_issues, *wt_issues, *preview_issues])
    all_repair_codes = tuple(dict.fromkeys([*wt_repair_codes, *cov_repair_codes]))

    return VerificationResult(
        suggested_rules=suggested_rules,
        resolved_validity_checks=resolved_val,
        implicit_validity_active=implicit_active,
        displaced_implicit_checks=displaced,
        coverage=coverage,
        previews=preview_summary.rule_previews,
        availability=preview_summary.availability,
        weight_report=weight_report,
        corrections=tuple(wt_corrections),
        excluded_rules=(),
        omitted_rules=(),
        unresolved_issues=all_issues,
        repair_codes=all_repair_codes,
        executable_covered_count=exec_covered,
        executable_total_count=exec_total,
        retryable_repair_codes=all_repair_codes,
    )
