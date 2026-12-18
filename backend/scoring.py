from __future__ import annotations

import operator as op_lib
import re
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from backend.profiler import (
    BOOLEAN_TOKENS,
    is_missing_series,
    load_dataframe,
    parse_datetime_series,
    parse_numeric_series,
    strip_unicode_ws_series,
)
from backend.schemas import (
    AccuracyRuleTypeEnum,
    CleaningSuggestion,
    ColumnDiagnostic,
    ComparisonOperatorEnum,
    ContextQuestionnaire,
    DimensionIssue,
    DimensionResult,
    DimensionWeights,
    FreshnessOptionEnum,
    SuggestedRules,
    ValidityFormatEnum,
    ValidityRule,
    ReaderSpec,
)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SCORING_VERSION = "1.0.1"
FailureHandler = Callable[[CleaningSuggestion, pd.Series], None]


class _Findings:
    """Share the actual failing masks with local cleaning, storing only counts in reports."""

    def __init__(self, df: pd.DataFrame, context: ContextQuestionnaire, on_failure: FailureHandler | None):
        self.columns: dict[str, list[str]] = {str(col): [] for col in df.columns}
        self.protected = {context.primary_key_column, context.date_column}
        self.on_failure = on_failure

    def issue(
        self, column: str | None, message: str, fix_id: str, label: str, mask: pd.Series,
        *, missing: bool = False, other_column: str | None = None,
    ) -> DimensionIssue:
        fix = CleaningSuggestion(
            id=fix_id, label=label, affected_rows=int(mask.sum()),
            columns=[name for name in (column, other_column) if name is not None],
            can_remove_column=missing and column not in self.protected,
        )
        if self.on_failure:
            self.on_failure(fix, mask)
        return DimensionIssue(column=column, message=message, fix=fix)


def duplicate_rows(df: pd.DataFrame, key: str | None, missing: pd.Series | None = None) -> pd.Series:
    """Keep the first occurrence. Missing keys are handled separately by completeness."""
    if key and key in df.columns:
        if missing is None:
            missing = is_missing_series(df[key])
        return ~missing & df[key].duplicated()
    normalized = df.copy()
    for col in df.columns:
        mask = is_missing_series(df[col])
        if mask.any():
            normalized[col] = df[col].astype("object").mask(mask, None)
    return normalized.duplicated()


def resolve_validity_checks(profile: dict[str, Any], rules: SuggestedRules) -> list[ValidityRule]:
    """Resolve automatic checks against the source profile before any cleaning."""
    active = [rule for rule in rules.validity_checks if rule.enabled]
    if active:
        return active
    for col in profile.get("columns", []):
        kind = col["inferred_type"]
        if kind in ("numeric", "datetime"):
            active.append(ValidityRule(
                id=f"auto_val_{len(active) + 1}", column=col["name"], expected_format=kind,
                description=f"Auto-derived {kind} check for '{col['name']}'",
            ))
    return active


FRESHNESS_DAYS_MAP: dict[FreshnessOptionEnum, int] = {
    FreshnessOptionEnum.one_day: 1,
    FreshnessOptionEnum.seven_days: 7,
    FreshnessOptionEnum.thirty_days: 30,
    FreshnessOptionEnum.ninety_days: 90,
}

OPS_MAP = {
    ComparisonOperatorEnum.le: op_lib.le,
    ComparisonOperatorEnum.lt: op_lib.lt,
    ComparisonOperatorEnum.ge: op_lib.ge,
    ComparisonOperatorEnum.gt: op_lib.gt,
    ComparisonOperatorEnum.eq: op_lib.eq,
    ComparisonOperatorEnum.ne: op_lib.ne,
}


def _evaluate_validity_format(series: pd.Series, expected_format: ValidityFormatEnum) -> pd.Series:
    """Return boolean Series indicating which non-missing cells satisfy expected_format."""
    if expected_format == ValidityFormatEnum.numeric:
        return parse_numeric_series(series).notna()
    if expected_format == ValidityFormatEnum.datetime:
        return parse_datetime_series(series).notna()
    if expected_format == ValidityFormatEnum.boolean:
        if pd.api.types.is_bool_dtype(series):
            return pd.Series(True, index=series.index)
        return strip_unicode_ws_series(series).str.lower().isin(BOOLEAN_TOKENS)
    if expected_format == ValidityFormatEnum.email:
        return strip_unicode_ws_series(series).str.match(EMAIL_REGEX, na=False)
    if expected_format == ValidityFormatEnum.non_negative:
        nums = parse_numeric_series(series)
        return nums.notna() & (nums >= 0)
    if expected_format == ValidityFormatEnum.positive:
        nums = parse_numeric_series(series)
        return nums.notna() & (nums > 0)
    if expected_format == ValidityFormatEnum.non_empty_string:
        return strip_unicode_ws_series(series).str.len() > 0
    return pd.Series(False, index=series.index)


def _evaluate_completeness(
    df: pd.DataFrame,
    configured_weight: float,
    findings: _Findings,
) -> DimensionResult:
    row_count, col_count = df.shape
    total_cells = row_count * col_count
    if total_cells == 0:
        return DimensionResult(
            dimension="completeness",
            status="evaluated",
            score=0.0,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary="Dataset contains 0 cells.",
            checked_count=0,
            failed_count=0,
            issues=[],
        )

    total_missing = 0
    issues: list[DimensionIssue] = []
    for index, col in enumerate(df.columns):
        missing_mask = is_missing_series(df[col])
        missing_count = int(missing_mask.sum())
        if missing_count > 0:
            total_missing += missing_count
            pct = round((missing_count / row_count) * 100, 2)
            msg = f"{missing_count} missing value(s) ({pct}%)"
            issues.append(findings.issue(
                col, msg, f"missing:{index}", f"Missing values in {col}", missing_mask, missing=True,
            ))
            findings.columns[col].append(f"Completeness: {msg}")

    non_null = total_cells - total_missing
    score = round((non_null / total_cells) * 100, 2)
    return DimensionResult(
        dimension="completeness",
        status="evaluated",
        score=score,
        configured_weight=configured_weight,
        effective_weight=0.0,
        summary=f"{non_null} of {total_cells} cells populated across {col_count} columns.",
        checked_count=total_cells,
        failed_count=total_missing,
        issues=issues,
    )


def _evaluate_uniqueness(
    df: pd.DataFrame,
    questionnaire: ContextQuestionnaire,
    configured_weight: float,
    findings: _Findings,
) -> DimensionResult:
    row_count = len(df)
    if row_count == 0:
        return DimensionResult(
            dimension="uniqueness",
            status="evaluated",
            score=0.0,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary="Dataset contains 0 rows.",
            checked_count=0,
            failed_count=0,
            issues=[],
        )

    pk = questionnaire.primary_key_column
    issues: list[DimensionIssue] = []

    if pk and pk in df.columns:
        missing_mask = is_missing_series(df[pk])
        missing_pk = int(missing_mask.sum())
        duplicate_mask = duplicate_rows(df, pk, missing_mask)
        dup_pk = int(duplicate_mask.sum())
        unique_keys = row_count - missing_pk - dup_pk
        score = round((unique_keys / row_count) * 100, 2)
        failed = row_count - unique_keys

        if missing_pk > 0:
            msg = f"{missing_pk} missing primary key value(s) in '{pk}'"
            issues.append(DimensionIssue(column=pk, message=msg))
            findings.columns[pk].append(f"Uniqueness: {msg}")
        if dup_pk > 0:
            msg = f"{dup_pk} duplicate primary key occurrence(s) in '{pk}'"
            issues.append(findings.issue(pk, msg, "duplicates", f"Duplicate keys in {pk}", duplicate_mask))
            findings.columns[pk].append(f"Uniqueness: {msg}")

        return DimensionResult(
            dimension="uniqueness",
            status="evaluated",
            score=score,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary=f"{unique_keys} unique non-null primary keys across {row_count} rows ('{pk}').",
            checked_count=row_count,
            failed_count=failed,
            issues=issues,
        )

    duplicate_mask = duplicate_rows(df, None)
    dup_rows = int(duplicate_mask.sum())
    distinct_rows = row_count - dup_rows
    score = round((distinct_rows / row_count) * 100, 2)
    if dup_rows > 0:
        issues.append(findings.issue(
            None, f"{dup_rows} exact duplicate row(s) detected.", "duplicates", "Duplicate rows", duplicate_mask,
        ))

    return DimensionResult(
        dimension="uniqueness",
        status="evaluated",
        score=score,
        configured_weight=configured_weight,
        effective_weight=0.0,
        summary=f"{distinct_rows} distinct rows out of {row_count} total rows.",
        checked_count=row_count,
        failed_count=dup_rows,
        issues=issues,
    )


def _evaluate_validity(
    df: pd.DataFrame,
    profile: dict[str, Any],
    rules: SuggestedRules,
    configured_weight: float,
    findings: _Findings,
) -> DimensionResult:
    active_checks = [r for r in resolve_validity_checks(profile, rules) if r.column in df.columns]

    total_checked = 0
    total_valid = 0
    issues: list[DimensionIssue] = []

    for rule in active_checks:
        series = df[rule.column]
        non_missing = series[~is_missing_series(series)]
        if non_missing.empty:
            continue
        valid_mask = _evaluate_validity_format(non_missing, rule.expected_format)
        checked = int(len(non_missing))
        passed = int(valid_mask.sum())
        failed = checked - passed
        total_checked += checked
        total_valid += passed
        if failed > 0:
            msg = f"{failed} of {checked} non-null cell(s) failed '{rule.expected_format.value}' check"
            issues.append(findings.issue(
                rule.column, msg, f"validity:{rule.id}",
                f"{rule.column} fails the {rule.expected_format.value.replace('_', ' ')} check", ~valid_mask,
            ))
            findings.columns[rule.column].append(f"Validity ({rule.expected_format.value}): {msg}")

    if total_checked == 0:
        return DimensionResult(
            dimension="validity",
            status="not_applicable",
            score=None,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary="No applicable validity checks or non-null cells evaluated.",
            checked_count=0,
            failed_count=0,
            issues=[],
        )

    score = round((total_valid / total_checked) * 100, 2)
    return DimensionResult(
        dimension="validity",
        status="evaluated",
        score=score,
        configured_weight=configured_weight,
        effective_weight=0.0,
        summary=f"{total_valid} of {total_checked} evaluated cells passed {len(active_checks)} validity rule(s).",
        checked_count=total_checked,
        failed_count=total_checked - total_valid,
        issues=issues,
    )


def _evaluate_timeliness(
    df: pd.DataFrame,
    questionnaire: ContextQuestionnaire,
    configured_weight: float,
    findings: _Findings,
    reference_now: datetime | None = None,
) -> DimensionResult:
    date_col = questionnaire.date_column
    if (
        not date_col
        or date_col not in df.columns
        or questionnaire.freshness == FreshnessOptionEnum.historical
    ):
        return DimensionResult(
            dimension="timeliness",
            status="not_applicable",
            score=None,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary="Not applicable (no date column selected or dataset marked historical).",
            checked_count=0,
            failed_count=0,
            issues=[],
        )

    threshold_days = FRESHNESS_DAYS_MAP[questionnaire.freshness]
    non_missing = df.loc[~is_missing_series(df[date_col]), date_col]
    total_non_null = int(len(non_missing))

    if total_non_null == 0:
        msg = f"All values in date column '{date_col}' are missing."
        findings.columns[date_col].append(f"Timeliness: {msg}")
        return DimensionResult(
            dimension="timeliness",
            status="evaluated",
            score=0.0,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary=msg,
            checked_count=0,
            failed_count=0,
            issues=[DimensionIssue(column=date_col, message=msg)],
        )

    parsed = parse_datetime_series(non_missing)

    valid_dates = parsed.dropna()
    unparseable_count = int(parsed.isna().sum())
    issues: list[DimensionIssue] = []

    if valid_dates.empty:
        msg = f"0 of {total_non_null} values in '{date_col}' parsed as valid dates (threshold: {threshold_days} days)."
        issues.append(findings.issue(date_col, msg, "invalid_date", f"Invalid dates in {date_col}", parsed.isna()))
        findings.columns[date_col].append(f"Timeliness: {msg}")
        return DimensionResult(
            dimension="timeliness",
            status="evaluated",
            score=0.0,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary=msg,
            checked_count=total_non_null,
            failed_count=total_non_null,
            issues=issues,
        )

    now_ts = pd.Timestamp(reference_now or datetime.now(timezone.utc))
    if now_ts.tzinfo is not None:
        now_ts = now_ts.tz_convert("UTC").tz_localize(None)
    max_valid_date = valid_dates.max()
    # Python timedeltas can represent intervals longer than Pandas' ns range.
    latest_record_age_days = max(
        0, (now_ts.to_pydatetime(warn=False) - max_valid_date.to_pydatetime(warn=False)).days
    )
    # Compare timestamps directly. Truncating to integer days let a 47-hour-old
    # record pass an explicit 24-hour freshness check.
    earliest = now_ts - pd.Timedelta(days=threshold_days)
    fresh_mask = valid_dates.between(earliest, now_ts)
    fresh_count = int(fresh_mask.sum())
    stale_count = int((valid_dates < earliest).sum())
    future_count = int((valid_dates > now_ts).sum())

    if unparseable_count > 0:
        msg = f"{unparseable_count} unparseable date cell(s) in '{date_col}'"
        issues.append(findings.issue(date_col, msg, "invalid_date", f"Invalid dates in {date_col}", parsed.isna()))
        findings.columns[date_col].append(f"Timeliness: {msg}")
    if stale_count > 0:
        msg = f"{stale_count} record(s) older than {threshold_days}-day SLA (latest record age: {latest_record_age_days} days)"
        issues.append(findings.issue(
            date_col, msg, "stale", f"Dates older than {threshold_days} days in {date_col}", valid_dates < earliest,
        ))
        findings.columns[date_col].append(f"Timeliness: {msg}")
    if future_count > 0:
        msg = f"{future_count} future-dated record(s) beyond current UTC timestamp"
        issues.append(findings.issue(date_col, msg, "future", f"Future dates in {date_col}", valid_dates > now_ts))
        findings.columns[date_col].append(f"Timeliness: {msg}")

    score = round((fresh_count / total_non_null) * 100, 2)
    return DimensionResult(
        dimension="timeliness",
        status="evaluated",
        score=score,
        configured_weight=configured_weight,
        effective_weight=0.0,
        summary=(
            f"{fresh_count} of {total_non_null} records within {threshold_days}-day threshold "
            f"(latest record age: {latest_record_age_days} day(s))."
        ),
        checked_count=total_non_null,
        failed_count=total_non_null - fresh_count,
        issues=issues,
    )


def _evaluate_consistency(
    df: pd.DataFrame,
    rules: SuggestedRules,
    configured_weight: float,
    findings: _Findings,
) -> DimensionResult:
    active_rules = [
        r
        for r in rules.consistency_rules
        if r.enabled and r.left_col in df.columns and r.right_col in df.columns and r.left_col != r.right_col
    ]
    if not active_rules:
        return DimensionResult(
            dimension="consistency",
            status="not_applicable",
            score=None,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary="Not applicable (no active cross-column consistency rules).",
            checked_count=0,
            failed_count=0,
            issues=[],
        )

    total_evals = 0
    total_passing = 0
    issues: list[DimensionIssue] = []

    for rule in active_rules:
        left_raw = df[rule.left_col]
        right_raw = df[rule.right_col]
        pair_mask = (~is_missing_series(left_raw)) & (~is_missing_series(right_raw))
        if not pair_mask.any():
            continue

        left_pair = left_raw[pair_mask]
        right_pair = right_raw[pair_mask]
        n_pairs = int(len(left_pair))
        op_fn = OPS_MAP[rule.operator]

        left_dt = parse_datetime_series(left_pair)
        right_dt = parse_datetime_series(right_pair)
        if (left_dt.notna().sum() / n_pairs) >= 0.8 and (right_dt.notna().sum() / n_pairs) >= 0.8:
            valid_pair = left_dt.notna() & right_dt.notna()
            passed_mask = pd.Series(False, index=left_pair.index)
            if valid_pair.any():
                passed_mask.loc[valid_pair] = op_fn(left_dt[valid_pair], right_dt[valid_pair])
        else:
            left_num = parse_numeric_series(left_pair)
            right_num = parse_numeric_series(right_pair)
            if (left_num.notna().sum() / n_pairs) >= 0.8 and (right_num.notna().sum() / n_pairs) >= 0.8:
                valid_pair = left_num.notna() & right_num.notna()
                passed_mask = pd.Series(False, index=left_pair.index)
                if valid_pair.any():
                    passed_mask.loc[valid_pair] = op_fn(left_num[valid_pair], right_num[valid_pair])
            else:
                passed_mask = op_fn(
                    strip_unicode_ws_series(left_pair),
                    strip_unicode_ws_series(right_pair),
                )

        passed_count = int(passed_mask.sum())
        failed_count = n_pairs - passed_count
        total_evals += n_pairs
        total_passing += passed_count

        if failed_count > 0:
            msg = f"{failed_count} of {n_pairs} pair(s) violated '{rule.left_col} {rule.operator.value} {rule.right_col}'"
            issues.append(findings.issue(
                rule.left_col, msg, f"consistency:{rule.id}",
                f"Failed comparison ({rule.left_col} {rule.operator.value} {rule.right_col})", ~passed_mask,
                other_column=rule.right_col,
            ))
            findings.columns[rule.left_col].append(f"Consistency: {msg}")
            findings.columns[rule.right_col].append(f"Consistency: {msg}")

    if total_evals == 0:
        return DimensionResult(
            dimension="consistency",
            status="not_applicable",
            score=None,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary="No non-null column pairs available for configured consistency rules.",
            checked_count=0,
            failed_count=0,
            issues=[],
        )

    score = round((total_passing / total_evals) * 100, 2)
    return DimensionResult(
        dimension="consistency",
        status="evaluated",
        score=score,
        configured_weight=configured_weight,
        effective_weight=0.0,
        summary=f"{total_passing} of {total_evals} pair evaluations passed across {len(active_rules)} consistency rule(s).",
        checked_count=total_evals,
        failed_count=total_evals - total_passing,
        issues=issues,
    )


def _evaluate_accuracy(
    df: pd.DataFrame,
    rules: SuggestedRules,
    configured_weight: float,
    findings: _Findings,
) -> DimensionResult:
    active_rules = [r for r in rules.accuracy_rules if r.enabled and r.column in df.columns]
    if not active_rules:
        return DimensionResult(
            dimension="accuracy",
            status="not_applicable",
            score=None,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary="Not applicable (no active accuracy rules).",
            checked_count=0,
            failed_count=0,
            issues=[],
        )

    total_checked = 0
    total_passing = 0
    issues: list[DimensionIssue] = []

    for rule in active_rules:
        series = df[rule.column]
        non_missing = series[~is_missing_series(series)]
        if non_missing.empty:
            continue

        checked = int(len(non_missing))
        if rule.rule_type == AccuracyRuleTypeEnum.range:
            nums = parse_numeric_series(non_missing)
            pass_mask = nums.notna()
            if rule.min_val is not None:
                pass_mask = pass_mask & (nums >= rule.min_val)
            if rule.max_val is not None:
                pass_mask = pass_mask & (nums <= rule.max_val)
            bounds = f"[{rule.min_val if rule.min_val is not None else '-inf'}, {rule.max_val if rule.max_val is not None else '+inf'}]"
            rule_label = f"range {bounds}"
        else:
            allowed_set = {v.strip().lower() for v in (rule.allowed_values or []) if v and v.strip()}
            pass_mask = strip_unicode_ws_series(non_missing).str.lower().isin(allowed_set)
            rule_label = f"allowed_values ({len(allowed_set)} options)"

        passed = int(pass_mask.sum())
        failed = checked - passed
        total_checked += checked
        total_passing += passed

        if failed > 0:
            msg = f"{failed} of {checked} cell(s) failed accuracy rule {rule_label}"
            issues.append(findings.issue(
                rule.column, msg, f"accuracy:{rule.id}",
                f"{rule.column} falls outside the approved {rule_label.replace('allowed_values', 'list')}", ~pass_mask,
            ))
            findings.columns[rule.column].append(f"Accuracy: {msg}")

    if total_checked == 0:
        return DimensionResult(
            dimension="accuracy",
            status="not_applicable",
            score=None,
            configured_weight=configured_weight,
            effective_weight=0.0,
            summary="No non-null cells available for configured accuracy rules.",
            checked_count=0,
            failed_count=0,
            issues=[],
        )

    score = round((total_passing / total_checked) * 100, 2)
    return DimensionResult(
        dimension="accuracy",
        status="evaluated",
        score=score,
        configured_weight=configured_weight,
        effective_weight=0.0,
        summary=f"{total_passing} of {total_checked} cells passed {len(active_rules)} accuracy rule(s).",
        checked_count=total_checked,
        failed_count=total_checked - total_passing,
        issues=issues,
    )


def _apply_effective_weights(dimensions: list[DimensionResult]) -> float:
    """Re-normalize weights across evaluated dimensions and compute overall score."""
    evaluated = [d for d in dimensions if d.status == "evaluated" and d.score is not None]
    if not evaluated:
        return 0.0

    active_weight_sum = sum(max(0.0, d.configured_weight) for d in evaluated)
    if active_weight_sum > 0.0:
        for d in evaluated:
            d.effective_weight = round((max(0.0, d.configured_weight) / active_weight_sum) * 100.0, 2)
    else:
        equal = round(100.0 / len(evaluated), 2)
        for d in evaluated:
            d.effective_weight = equal

    diff = round(100.0 - sum(d.effective_weight for d in evaluated), 2)
    if diff != 0.0:
        largest = max(evaluated, key=lambda d: d.effective_weight)
        largest.effective_weight = round(max(0.0, largest.effective_weight + diff), 2)

    for d in dimensions:
        if d.status != "evaluated":
            d.effective_weight = 0.0

    overall_score = round(sum((d.score or 0.0) * (d.effective_weight / 100.0) for d in evaluated), 2)
    return overall_score


def classify_health_status(score: float) -> str:
    """Map numeric overall score to executive health badge."""
    if score >= 85.0:
        return "Excellent"
    if score >= 70.0:
        return "Good"
    if score >= 50.0:
        return "Needs Attention"
    return "Critical"


def load_dataset_for_scoring(
    file_path: Path,
    selected_sheet: str | None = None,
    max_upload_mb: int = 50,
    *, reader: ReaderSpec | None = None, legacy_index: bool = False,
) -> pd.DataFrame:
    """Load the exact stored dataset sheet (or CSV) for deterministic scoring."""
    df, _ = load_dataframe(file_path, max_upload_mb=max_upload_mb, sheet_name=selected_sheet, reader=reader, legacy_index=legacy_index)
    return df


def run_deterministic_scoring(
    df: pd.DataFrame,
    profile: dict[str, Any],
    weights: DimensionWeights,
    rules: SuggestedRules,
    questionnaire: ContextQuestionnaire,
    reference_now: datetime | None = None,
    *,
    on_failure: FailureHandler | None = None,
    validity_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute all 6 deterministic quality checks and return overall score + diagnostics."""
    findings = _Findings(df, questionnaire, on_failure)

    dimensions: list[DimensionResult] = [
        _evaluate_completeness(df, weights.completeness, findings),
        _evaluate_uniqueness(df, questionnaire, weights.uniqueness, findings),
        _evaluate_validity(df, validity_profile or profile, rules, weights.validity, findings),
        _evaluate_timeliness(df, questionnaire, weights.timeliness, findings, reference_now=reference_now),
        _evaluate_consistency(df, rules, weights.consistency, findings),
        _evaluate_accuracy(df, rules, weights.accuracy, findings),
    ]

    overall_score = _apply_effective_weights(dimensions)
    health_status = classify_health_status(overall_score)

    profile_by_col = {col["name"]: col for col in profile.get("columns", [])}
    column_diagnostics: list[ColumnDiagnostic] = []
    for col in df.columns:
        col_name = str(col)
        col_prof = profile_by_col.get(col_name, {})
        issues_list = findings.columns.get(col_name, [])
        column_diagnostics.append(
            ColumnDiagnostic(
                name=col_name,
                inferred_type=col_prof.get("inferred_type", "text"),
                null_percentage=float(col_prof.get("null_percentage", 0.0)),
                unique_percentage=float(col_prof.get("unique_percentage", 0.0)),
                issue_count=len(issues_list),
                issues=issues_list,
            )
        )

    return {
        "overall_score": overall_score,
        "health_status": health_status,
        "dimensions": dimensions,
        "column_diagnostics": column_diagnostics,
    }
