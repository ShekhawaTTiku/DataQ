"""Read-only full-sheet impact preview for proposed offline rules.

Reuses existing DataQ scorer predicates, missing-value semantics, and the 80%
pair parsing threshold without calling ``run_deterministic_scoring``, creating
a grade/run, persisting anything, or mutating caller DataFrames.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import pandas as pd

from backend.profiler import (
    is_missing_series,
    parse_datetime_series,
    parse_numeric_series,
    strip_unicode_ws_series,
)
from backend.schemas import (
    AccuracyRule,
    AccuracyRuleTypeEnum,
    ConsistencyRule,
    ContextQuestionnaire,
    FreshnessOptionEnum,
    SuggestedRules,
    ValidityRule,
)
from backend.scoring import OPS_MAP, _evaluate_validity_format, resolve_validity_checks

EXTREME_IMPACT_THRESHOLD_PCT = 50.0
PAIR_PARSE_THRESHOLD = 0.8

PreviewStatus = Literal["evaluated", "zero_eligible", "unavailable"]
ComparisonMode = Literal["datetime", "numeric", "text"]

__all__ = [
    "ConsistencyPairEvidence",
    "EXTREME_IMPACT_THRESHOLD_PCT",
    "PAIR_PARSE_THRESHOLD",
    "DimensionAvailability",
    "PreviewSummary",
    "RulePreview",
    "compute_dimension_availability",
    "count_consistency_pair_evidence",
    "preview_rule",
    "preview_suggested_rules",
]


@dataclass(frozen=True, slots=True)
class ConsistencyPairEvidence:
    """Exact tie and parse-failure breakdown on eligible non-missing pairs."""

    mode: ComparisonMode
    eligible_pairs: int
    tie_count: int
    parse_failure_count: int


@dataclass(frozen=True, slots=True)
class RulePreview:
    """Read-only impact metrics for a single proposed or auto-resolved rule."""

    rule_id: str
    rule_group: Literal["validity_checks", "consistency_rules", "accuracy_rules"]
    status: PreviewStatus
    checked: int
    failed: int
    failure_percent: float | None
    extreme_impact: bool
    all_failed: bool
    comparison_mode: ComparisonMode | None = None
    unintended_text_ordering: bool = False
    is_implicit_auto: bool = False
    unavailable_reason: str | None = None


@dataclass(frozen=True, slots=True)
class DimensionAvailability:
    """Actual full-sheet applicability for all six DataQ quality dimensions."""

    completeness: bool
    uniqueness: bool
    validity: bool
    timeliness: bool
    consistency: bool
    accuracy: bool
    timeliness_all_blank: bool = False

    def as_dict(self) -> dict[str, bool]:
        return {
            "completeness": self.completeness,
            "uniqueness": self.uniqueness,
            "validity": self.validity,
            "timeliness": self.timeliness,
            "consistency": self.consistency,
            "accuracy": self.accuracy,
        }


@dataclass(frozen=True, slots=True)
class PreviewSummary:
    """Aggregate read-only preview for a draft rule set and its resolved validity rules."""

    rule_previews: tuple[RulePreview, ...]
    resolved_validity_checks: tuple[ValidityRule, ...]
    availability: DimensionAvailability
    extreme_impact_rule_ids: tuple[str, ...]


def _build_preview(
    rule_id: str,
    rule_group: Literal["validity_checks", "consistency_rules", "accuracy_rules"],
    checked: int,
    failed: int,
    *,
    comparison_mode: ComparisonMode | None = None,
    unintended_text_ordering: bool = False,
    is_implicit_auto: bool = False,
) -> RulePreview:
    if checked <= 0:
        return RulePreview(
            rule_id=rule_id,
            rule_group=rule_group,
            status="zero_eligible",
            checked=0,
            failed=0,
            failure_percent=None,
            extreme_impact=False,
            all_failed=False,
            comparison_mode=comparison_mode,
            unintended_text_ordering=unintended_text_ordering,
            is_implicit_auto=is_implicit_auto,
        )
    pct = round((failed / checked) * 100.0, 2)
    return RulePreview(
        rule_id=rule_id,
        rule_group=rule_group,
        status="evaluated",
        checked=checked,
        failed=failed,
        failure_percent=pct,
        extreme_impact=pct >= EXTREME_IMPACT_THRESHOLD_PCT,
        all_failed=(failed == checked),
        comparison_mode=comparison_mode,
        unintended_text_ordering=unintended_text_ordering,
        is_implicit_auto=is_implicit_auto,
    )


def _preview_validity(
    df: pd.DataFrame,
    rule: ValidityRule,
    *,
    is_implicit_auto: bool = False,
) -> RulePreview:
    if rule.column not in df.columns:
        return RulePreview(
            rule_id=rule.id,
            rule_group="validity_checks",
            status="unavailable",
            checked=0,
            failed=0,
            failure_percent=None,
            extreme_impact=False,
            all_failed=False,
            is_implicit_auto=is_implicit_auto,
            unavailable_reason="missing_column",
        )
    series = df[rule.column]
    non_missing = series[~is_missing_series(series)]
    if non_missing.empty:
        return _build_preview(rule.id, "validity_checks", 0, 0, is_implicit_auto=is_implicit_auto)
    valid_mask = _evaluate_validity_format(non_missing, rule.expected_format)
    checked = int(len(non_missing))
    passed = int(valid_mask.sum())
    return _build_preview(rule.id, "validity_checks", checked, checked - passed, is_implicit_auto=is_implicit_auto)


def _prepare_consistency_pairs(
    df: pd.DataFrame,
    left_col: str,
    right_col: str,
) -> tuple[ComparisonMode, pd.Series, pd.Series, pd.Series, int, int, int] | None:
    """Parse eligible non-missing column pairs using exact scorer precedence and 80% threshold."""
    if left_col not in df.columns or right_col not in df.columns or left_col == right_col:
        return None
    left_raw = df[left_col]
    right_raw = df[right_col]
    pair_mask = (~is_missing_series(left_raw)) & (~is_missing_series(right_raw))
    if not pair_mask.any():
        return None

    left_pair = left_raw[pair_mask]
    right_pair = right_raw[pair_mask]
    n_pairs = int(len(left_pair))

    left_dt = parse_datetime_series(left_pair)
    right_dt = parse_datetime_series(right_pair)
    if (left_dt.notna().sum() / n_pairs) >= PAIR_PARSE_THRESHOLD and (
        right_dt.notna().sum() / n_pairs
    ) >= PAIR_PARSE_THRESHOLD:
        valid_pair = left_dt.notna() & right_dt.notna()
        parse_fail = int((~valid_pair).sum())
        ties = int((left_dt[valid_pair] == right_dt[valid_pair]).sum()) if valid_pair.any() else 0
        return ("datetime", left_dt, right_dt, valid_pair, n_pairs, ties, parse_fail)

    left_num = parse_numeric_series(left_pair)
    right_num = parse_numeric_series(right_pair)
    if (left_num.notna().sum() / n_pairs) >= PAIR_PARSE_THRESHOLD and (
        right_num.notna().sum() / n_pairs
    ) >= PAIR_PARSE_THRESHOLD:
        valid_pair = left_num.notna() & right_num.notna()
        parse_fail = int((~valid_pair).sum())
        ties = int((left_num[valid_pair] == right_num[valid_pair]).sum()) if valid_pair.any() else 0
        return ("numeric", left_num, right_num, valid_pair, n_pairs, ties, parse_fail)

    left_txt = strip_unicode_ws_series(left_pair)
    right_txt = strip_unicode_ws_series(right_pair)
    valid_pair = pd.Series(True, index=left_pair.index)
    ties = int((left_txt == right_txt).sum())
    return ("text", left_txt, right_txt, valid_pair, n_pairs, ties, 0)


def count_consistency_pair_evidence(
    df: pd.DataFrame,
    left_col: str,
    right_col: str,
) -> ConsistencyPairEvidence | None:
    """Return exact mode, eligible pair count, tie count, and parse-failure count."""
    prepared = _prepare_consistency_pairs(df, left_col, right_col)
    if prepared is None:
        return None
    mode, _left, _right, _valid, n_pairs, ties, parse_fail = prepared
    return ConsistencyPairEvidence(
        mode=mode,
        eligible_pairs=n_pairs,
        tie_count=ties,
        parse_failure_count=parse_fail,
    )


def _preview_consistency(
    df: pd.DataFrame,
    rule: ConsistencyRule,
    col_types: dict[str, str],
) -> RulePreview:
    if rule.left_col not in df.columns or rule.right_col not in df.columns:
        return RulePreview(
            rule_id=rule.id,
            rule_group="consistency_rules",
            status="unavailable",
            checked=0,
            failed=0,
            failure_percent=None,
            extreme_impact=False,
            all_failed=False,
            unavailable_reason="missing_column",
        )
    if rule.left_col == rule.right_col:
        return RulePreview(
            rule_id=rule.id,
            rule_group="consistency_rules",
            status="unavailable",
            checked=0,
            failed=0,
            failure_percent=None,
            extreme_impact=False,
            all_failed=False,
            unavailable_reason="self_comparison",
        )
    prepared = _prepare_consistency_pairs(df, rule.left_col, rule.right_col)
    if prepared is None:
        return _build_preview(rule.id, "consistency_rules", 0, 0)

    mode, left_vals, right_vals, valid_pair, n_pairs, _ties, _parse_fail = prepared
    op_fn = OPS_MAP[rule.operator]
    if mode == "text":
        passed_mask = op_fn(left_vals, right_vals)
    else:
        passed_mask = pd.Series(False, index=left_vals.index)
        if valid_pair.any():
            passed_mask.loc[valid_pair] = op_fn(left_vals[valid_pair], right_vals[valid_pair])

    is_ordering = rule.operator.value in ("<", "<=", ">", ">=")
    left_type = col_types.get(rule.left_col, "text")
    right_type = col_types.get(rule.right_col, "text")
    unintended_text = mode == "text" and (
        is_ordering or left_type in ("numeric", "datetime") or right_type in ("numeric", "datetime")
    )

    passed = int(passed_mask.sum())
    return _build_preview(
        rule.id,
        "consistency_rules",
        n_pairs,
        n_pairs - passed,
        comparison_mode=mode,
        unintended_text_ordering=unintended_text,
    )


def _preview_accuracy(df: pd.DataFrame, rule: AccuracyRule) -> RulePreview:
    if rule.column not in df.columns:
        return RulePreview(
            rule_id=rule.id,
            rule_group="accuracy_rules",
            status="unavailable",
            checked=0,
            failed=0,
            failure_percent=None,
            extreme_impact=False,
            all_failed=False,
            unavailable_reason="missing_column",
        )
    series = df[rule.column]
    non_missing = series[~is_missing_series(series)]
    if non_missing.empty:
        return _build_preview(rule.id, "accuracy_rules", 0, 0)

    checked = int(len(non_missing))
    if rule.rule_type == AccuracyRuleTypeEnum.range:
        nums = parse_numeric_series(non_missing)
        pass_mask = nums.notna()
        if rule.min_val is not None:
            pass_mask = pass_mask & (nums >= rule.min_val)
        if rule.max_val is not None:
            pass_mask = pass_mask & (nums <= rule.max_val)
    else:
        allowed_set = {v.strip().lower() for v in (rule.allowed_values or []) if v and v.strip()}
        pass_mask = strip_unicode_ws_series(non_missing).str.lower().isin(allowed_set)

    passed = int(pass_mask.sum())
    return _build_preview(rule.id, "accuracy_rules", checked, checked - passed)


def preview_rule(
    df: pd.DataFrame,
    rule: ValidityRule | ConsistencyRule | AccuracyRule,
    profile: dict[str, Any] | None = None,
    *,
    is_implicit_auto: bool = False,
) -> RulePreview:
    """Preview a single rule against the full DataFrame without mutating it."""
    col_types = {c["name"]: c["inferred_type"] for c in (profile or {}).get("columns", [])}
    if isinstance(rule, ValidityRule):
        return _preview_validity(df, rule, is_implicit_auto=is_implicit_auto)
    if isinstance(rule, ConsistencyRule):
        return _preview_consistency(df, rule, col_types)
    return _preview_accuracy(df, rule)


def compute_dimension_availability(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    rules: SuggestedRules,
    previews: tuple[RulePreview, ...],
) -> DimensionAvailability:
    """Compute actual applicability matching scoring.py semantics without scoring."""
    row_count, col_count = df.shape
    completeness_ok = row_count > 0 and col_count > 0
    uniqueness_ok = row_count > 0

    enabled_ids = {
        r.id
        for grp in (rules.validity_checks, rules.consistency_rules, rules.accuracy_rules)
        for r in grp
        if r.enabled
    }
    resolved_val = resolve_validity_checks(profile, rules)
    resolved_val_ids = {r.id for r in resolved_val}

    validity_ok = any(
        p.rule_group == "validity_checks"
        and p.status == "evaluated"
        and p.checked > 0
        and p.rule_id in resolved_val_ids
        for p in previews
    )
    consistency_ok = any(
        p.rule_group == "consistency_rules"
        and p.status == "evaluated"
        and p.checked > 0
        and p.rule_id in enabled_ids
        for p in previews
    )
    accuracy_ok = any(
        p.rule_group == "accuracy_rules"
        and p.status == "evaluated"
        and p.checked > 0
        and p.rule_id in enabled_ids
        for p in previews
    )

    date_col = questionnaire.date_column
    timeliness_ok = bool(
        date_col
        and date_col in df.columns
        and questionnaire.freshness != FreshnessOptionEnum.historical
    )
    timeliness_all_blank = False
    if timeliness_ok and date_col is not None:
        non_missing = df.loc[~is_missing_series(df[date_col]), date_col]
        timeliness_all_blank = len(non_missing) == 0

    return DimensionAvailability(
        completeness=completeness_ok,
        uniqueness=uniqueness_ok,
        validity=validity_ok,
        timeliness=timeliness_ok,
        consistency=consistency_ok,
        accuracy=accuracy_ok,
        timeliness_all_blank=timeliness_all_blank,
    )


def preview_suggested_rules(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    rules: SuggestedRules,
) -> PreviewSummary:
    """Preview every proposed rule plus active implicit validity checks."""
    col_types = {c["name"]: c["inferred_type"] for c in profile.get("columns", [])}
    previews: list[RulePreview] = []

    has_enabled_validity = any(r.enabled for r in rules.validity_checks)
    resolved_val = tuple(resolve_validity_checks(profile, rules))

    for rule in rules.validity_checks:
        previews.append(_preview_validity(df, rule, is_implicit_auto=False))
    if not has_enabled_validity:
        for auto_rule in resolved_val:
            previews.append(_preview_validity(df, auto_rule, is_implicit_auto=True))

    for rule in rules.consistency_rules:
        previews.append(_preview_consistency(df, rule, col_types))
    for rule in rules.accuracy_rules:
        previews.append(_preview_accuracy(df, rule))

    preview_tuple = tuple(previews)
    availability = compute_dimension_availability(df, profile, questionnaire, rules, preview_tuple)
    extreme_ids = tuple(p.rule_id for p in preview_tuple if p.extreme_impact)

    return PreviewSummary(
        rule_previews=preview_tuple,
        resolved_validity_checks=resolved_val,
        availability=availability,
        extreme_impact_rule_ids=extreme_ids,
    )
