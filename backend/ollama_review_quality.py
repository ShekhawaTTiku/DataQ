"""Pure Wave 1 reliability helpers for Offline AI planning review and completion.

Provides deterministic technical validity format detection (including the
conservative email suggestion threshold: >=5 populated values and >=80% exact
scorer-regex matches, independent of header name or language), shared rule
signature/compatibility helpers, evidence-based comparison direction diagnostics,
coverage/unavailable/zero-eligible review warnings, post-acceptance technical
completion preserving scorer resolution semantics and the 12-rule cap, and
grounded prose/rule descriptions derived strictly from verified dataset facts.

Never imports ``ollama_verification``, ``ollama_planner``, or ``ollama_demo``,
never performs network or storage I/O, never alters scorer semantics, never
infers business rules from data alone, and never emits raw row or sample values.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import pandas as pd

from backend.ollama_preview import (
    DimensionAvailability,
    RulePreview,
    count_consistency_pair_evidence,
    preview_rule,
)
from backend.ollama_requirements import (
    RequirementReport,
    _CONDITIONAL_RE,
    _LEADING_CONDITIONAL_RE,
    _split_clauses,
    _split_compound_clause,
    detect_unit_conflict,
    extract_requirements,
    match_column_reference,
)
from backend.profiler import is_missing_series, parse_datetime_series
from backend.schemas import (
    AccuracyRule,
    AccuracyRuleLLM,
    AccuracyRuleTypeEnum,
    ComparisonOperatorEnum,
    ConsistencyRule,
    ConsistencyRuleLLM,
    ContextQuestionnaire,
    DimensionRationales,
    DimensionWeights,
    FreshnessOptionEnum,
    SuggestedRules,
    ValidityFormatEnum,
    ValidityRule,
    ValidityRuleLLM,
)
from backend.scoring import _evaluate_validity_format, duplicate_rows, resolve_validity_checks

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

# Conservative suggestion thresholds for inferred email checks (language/header independent).
EMAIL_MIN_POPULATED_SAMPLES = 5
EMAIL_MATCH_NUMERATOR = 4
EMAIL_MATCH_DENOMINATOR = 5  # 4 / 5 == 0.80 exact (80%)
EMAIL_MATCH_RATIO_THRESHOLD = EMAIL_MATCH_NUMERATOR / EMAIL_MATCH_DENOMINATOR

TINY_PAIR_SAMPLE_THRESHOLD = 5
MAX_GAP_EXAMPLES = 6
MAX_RATIONALE_EXAMPLES = 5
DIRECTION_WARNING_MARKER = "Direction warning:"

_WEIGHT_CORRECTION_ACTIONS = frozenset(
    {"flagged_weight", "removed_unavailable_weight", "normalized_weight"}
)
_WEIGHT_CORRECTION_CODES = frozenset(
    {"weights_zero_total", "weights_not_100", "weights_on_unavailable", "weight_adjusted"}
)
_RECOMPUTED_ISSUE_CODES = frozenset(
    {
        "implicit_validity_displaced",
        "no_validate_implicit_active",
        "conditional_implicit_active",
        "key_not_selected",
        "uncovered_requirement",
        "missing_freshness_priority",
        "timeliness_all_blank",
        "extreme_impact",
        "unintended_text_ordering",
        "technical_coverage_gap",
        "zero_eligible_check",
        "weighted_unavailable_dimension",
    }
)

_TRAILING_COND_SPLIT_RE = re.compile(
    r"\b(?:only\s+)?(?:if|when|whenever|unless|provided\s+that|assuming(?:\s+that)?|given\s+that|"
    r"in\s+case|as\s+long\s+as|except\s+(?:if|when|for)|"
    r"where\s+[A-Za-z0-9_]+\s+(?:is|are|=|==|!=|<|<=|>|>=|equals?))\b",
    re.I,
)
_LEADING_NO_COMMA_STRIP_RE = re.compile(
    r"^\s*(?:only\s+)?(?:if|when|whenever|unless|provided\s+that|assuming(?:\s+that)?|given\s+that|in\s+case|once|as\s+long\s+as)\s+"
    r"\S+\s+(?:is|are|=|==|!=|<|<=|>|>=|equals?)\s+\S+\s+(?:then\s+)?",
    re.I,
)
_COND_FORMAT_PATTERNS: tuple[tuple[re.Pattern[str], frozenset[ValidityFormatEnum]], ...] = (
    (re.compile(r"\be-?mail\b", re.I), frozenset({ValidityFormatEnum.email})),
    (re.compile(r"\b(?:datetime|timestamp|date)\b", re.I), frozenset({ValidityFormatEnum.datetime})),
    (re.compile(r"\bbool(?:ean)?\b", re.I), frozenset({ValidityFormatEnum.boolean})),
    (re.compile(r"\b(?:strictly\s+)?positive\b|>\s*0(?:\.0+)?", re.I), frozenset({ValidityFormatEnum.positive, ValidityFormatEnum.non_negative, ValidityFormatEnum.numeric})),
    (re.compile(r"\bnon[- ]?negative\b|>=\s*0(?:\.0+)?", re.I), frozenset({ValidityFormatEnum.non_negative, ValidityFormatEnum.numeric})),
    (re.compile(r"\b(?:numeric|number)\b", re.I), frozenset({ValidityFormatEnum.numeric})),
    (re.compile(r"\bnon[- ]?empty\b", re.I), frozenset({ValidityFormatEnum.non_empty_string})),
)

_INVERSE_OP: dict[ComparisonOperatorEnum, ComparisonOperatorEnum] = {
    ComparisonOperatorEnum.lt: ComparisonOperatorEnum.gt,
    ComparisonOperatorEnum.gt: ComparisonOperatorEnum.lt,
    ComparisonOperatorEnum.le: ComparisonOperatorEnum.ge,
    ComparisonOperatorEnum.ge: ComparisonOperatorEnum.le,
    ComparisonOperatorEnum.eq: ComparisonOperatorEnum.eq,
    ComparisonOperatorEnum.ne: ComparisonOperatorEnum.ne,
}

# Only strict/non-strict orderings have a mirrored opposite direction for diagnostics.
_REVERSE_ORDERING_OP: dict[ComparisonOperatorEnum, ComparisonOperatorEnum] = {
    ComparisonOperatorEnum.lt: ComparisonOperatorEnum.gt,
    ComparisonOperatorEnum.gt: ComparisonOperatorEnum.lt,
    ComparisonOperatorEnum.le: ComparisonOperatorEnum.ge,
    ComparisonOperatorEnum.ge: ComparisonOperatorEnum.le,
}

_NUMERIC_COVERING_FORMATS = frozenset(
    {ValidityFormatEnum.numeric, ValidityFormatEnum.positive, ValidityFormatEnum.non_negative}
)
_AUTO_IMPLICIT_FORMATS = frozenset(
    {ValidityFormatEnum.numeric, ValidityFormatEnum.datetime}
)
_EXTRA_TECHNICAL_FORMATS = frozenset(
    {ValidityFormatEnum.boolean, ValidityFormatEnum.email}
)
_TECHNICAL_FORMATS = _AUTO_IMPLICIT_FORMATS | _EXTRA_TECHNICAL_FORMATS

__all__ = [
    "DIMENSION_KEYS",
    "DIRECTION_WARNING_MARKER",
    "DirectionDiagnostic",
    "EMAIL_MATCH_RATIO_THRESHOLD",
    "EMAIL_MIN_POPULATED_SAMPLES",
    "MAX_SUGGESTED_RULES",
    "OfflineSelectionError",
    "TINY_PAIR_SAMPLE_THRESHOLD",
    "TechnicalFormatCandidate",
    "WEIGHT_SUM_TOLERANCE",
    "are_types_incompatible_for_consistency",
    "build_review_diagnostics",
    "canonical_consistency",
    "canonical_sig",
    "complete_and_explain_draft",
    "detect_eligible_technical_formats",
    "diagnose_comparison_direction",
    "extract_conditional_validation_targets",
    "has_strong_email_evidence",
    "has_type_conflict_for_validity",
    "inverse_operator",
    "is_validity_conditionally_guarded",
    "is_validity_conflicted",
    "is_validity_opted_out",
    "pair_key",
    "rule_label",
    "stable_rule_id",
]


class OfflineSelectionError(RuntimeError):
    """Typed safe error when post-acceptance selection leaves no usable weights or checks."""

    def __init__(self, code: Literal["no_usable_weight", "draft_exhausted"], message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class TechnicalFormatCandidate:
    """An eligible technical format check derived strictly from profile type or email evidence."""

    column: str
    expected_format: ValidityFormatEnum
    inferred_type: str
    source_kind: Literal["profile_type", "email_pattern", "explicit_requirement"]
    populated_count: int
    matched_count: int


@dataclass(frozen=True, slots=True)
class DirectionDiagnostic:
    """Evidence-based comparison between a proposed ordering and its mirrored operator."""

    eligible: bool
    left_col: str
    operator: str
    opposite_operator: str | None
    right_col: str
    comparison_mode: str | None
    checked: int
    passed: int
    failed: int
    failure_percent: float | None
    opposite_passed: int | None
    opposite_failed: int | None
    opposite_failure_percent: float | None
    tie_count: int
    parse_failure_count: int
    tiny_sample: bool
    mixed_evidence: bool
    all_ties: bool
    suspect_reversal: bool
    exclusion_counts_summary: str
    warning_message: str | None


def pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def inverse_operator(op: ComparisonOperatorEnum) -> ComparisonOperatorEnum:
    return _INVERSE_OP[op]


def canonical_consistency(left: str, op: ComparisonOperatorEnum, right: str) -> tuple[str, str, str]:
    if left < right:
        return (left, op.value, right)
    return (right, _INVERSE_OP[op].value, left)


def canonical_sig(
    group: str,
    rule: ValidityRuleLLM | ConsistencyRuleLLM | AccuracyRuleLLM | ValidityRule | ConsistencyRule | AccuracyRule,
) -> tuple[Any, ...]:
    if group == "validity_checks":
        assert isinstance(rule, ValidityRuleLLM)
        return (group, rule.column, rule.expected_format.value)
    if group == "consistency_rules":
        assert isinstance(rule, ConsistencyRuleLLM)
        return (group, *canonical_consistency(rule.left_col, rule.operator, rule.right_col))
    assert isinstance(rule, AccuracyRuleLLM)
    if rule.rule_type == AccuracyRuleTypeEnum.range:
        lo = float(rule.min_val) if rule.min_val is not None else None
        hi = float(rule.max_val) if rule.max_val is not None else None
        return (group, rule.column, "range", lo, hi, ())
    norm_list = tuple(sorted(v.strip().lower() for v in (rule.allowed_values or [])))
    return (group, rule.column, "allowed_values", None, None, norm_list)


def stable_rule_id(group: str, sig: tuple[Any, ...]) -> str:
    prefix = {"validity_checks": "val", "consistency_rules": "con", "accuracy_rules": "acc"}[group]
    digest = hashlib.sha256(repr(sig).encode("utf-8", errors="strict")).hexdigest()[:8]
    return f"{prefix}_{digest}"


def rule_label(group: str, rule: Any) -> str:
    if group == "validity_checks":
        return f"validity:{rule.column}:{rule.expected_format.value}"
    if group == "consistency_rules":
        return f"consistency:{rule.left_col}{rule.operator.value}{rule.right_col}"
    if rule.rule_type == AccuracyRuleTypeEnum.range:
        return f"range:{rule.column}:[{rule.min_val},{rule.max_val}]"
    return f"allowed_values:{rule.column}({len(rule.allowed_values or [])})"


def has_type_conflict_for_validity(inferred_type: str, fmt: ValidityFormatEnum) -> bool:
    if fmt in (ValidityFormatEnum.numeric, ValidityFormatEnum.positive, ValidityFormatEnum.non_negative):
        return inferred_type in ("datetime", "boolean")
    if fmt == ValidityFormatEnum.datetime:
        return inferred_type in ("numeric", "boolean")
    if fmt == ValidityFormatEnum.boolean:
        return inferred_type in ("datetime",)
    if fmt == ValidityFormatEnum.email:
        return inferred_type in ("numeric", "datetime", "boolean")
    return False


def are_types_incompatible_for_consistency(left_type: str, right_type: str) -> bool:
    pair = frozenset((left_type, right_type))
    return pair in (
        frozenset(("numeric", "datetime")),
        frozenset(("numeric", "boolean")),
        frozenset(("datetime", "boolean")),
    )


def is_validity_opted_out(
    col: str,
    fmt: ValidityFormatEnum,
    req_report: RequirementReport,
) -> bool:
    return (
        col in req_report.no_validate_columns
        or col in req_report.no_validate_column_validity
        or fmt in req_report.no_validate_formats
        or (col, fmt) in req_report.no_validate_column_formats
    )


def is_validity_conflicted(
    col: str,
    fmt: ValidityFormatEnum,
    req_report: RequirementReport,
) -> bool:
    return any(
        r.kind == "validity"
        and r.column == col
        and r.expected_format == fmt
        and r.req_id in req_report.conflicting_req_ids
        for r in req_report.requirements
    )


def _has_explicit_unconditional_validity_req(
    col: str,
    fmt: ValidityFormatEnum,
    req_report: RequirementReport,
) -> bool:
    return any(
        r.kind == "validity"
        and r.executable
        and r.req_id not in req_report.conflicting_req_ids
        and r.column == col
        and r.expected_format == fmt
        for r in req_report.requirements
    )


def _first_top_level_comma(text: str) -> int:
    depth = 0
    for idx, ch in enumerate(text):
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            return idx
    return -1


def _conditional_body_part(clause: str) -> str:
    stripped = clause.strip()
    if _LEADING_CONDITIONAL_RE.search(stripped):
        comma_idx = _first_top_level_comma(stripped)
        if comma_idx >= 0 and comma_idx + 1 < len(stripped):
            return stripped[comma_idx + 1 :].strip()
        m_nc = _LEADING_NO_COMMA_STRIP_RE.match(stripped)
        if m_nc and m_nc.end() < len(stripped):
            return stripped[m_nc.end() :].strip()
        return stripped
    m_tr = _TRAILING_COND_SPLIT_RE.search(stripped)
    if m_tr and m_tr.start() > 0:
        return stripped[: m_tr.start()].strip()
    return stripped


def _extract_formats_from_body(body: str) -> frozenset[ValidityFormatEnum] | None:
    found: set[ValidityFormatEnum] = set()
    for pat, fmts in _COND_FORMAT_PATTERNS:
        if pat.search(body):
            found.update(fmts)
    return frozenset(found) if found else None


def _rule_is_explicitly_authorized(rule: ValidityRule, req_report: RequirementReport) -> bool:
    """Return True when rule satisfies a supported, unambiguous, non-conflicting explicit validity req."""
    return any(
        r.kind == "validity"
        and r.executable
        and r.req_id not in req_report.conflicting_req_ids
        and r.column == rule.column
        and (
            r.expected_format == rule.expected_format
            or (
                r.expected_format == ValidityFormatEnum.numeric
                and rule.expected_format in _NUMERIC_COVERING_FORMATS
            )
        )
        for r in req_report.requirements
    )


def _word_boundary_pattern(text: str, inner_pat: str) -> re.Pattern[str]:
    prefix = r"(?<!\w)" if (text and (text[0].isalnum() or text[0] == "_")) else r"(?<![A-Za-z0-9_])"
    suffix = r"(?!\w)" if (text and (text[-1].isalnum() or text[-1] == "_")) else r"(?![A-Za-z0-9_])"
    return re.compile(f"{prefix}{inner_pat}{suffix}", re.I)


def _keep_non_subsumed(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    return [
        (s, e, name)
        for s, e, name in spans
        if not any(s2 <= s and e <= e2 and (e2 - s2) > (e - s) for s2, e2, _ in spans)
    ]


_FORMAT_KEYWORD_PREFIX_RE = re.compile(
    r"\b(?:(?:validate|verify|check|enforce|require)\s+(?:the\s+)?)?"
    r"(?:e-?mail|numeric|positive|non[- ]?negative|bool(?:ean)?|date(?:time)?|timestamp|non[- ]?empty(?:\s+string)?)"
    r"(?:\s+(?:format|check|type|values?))?\s+(?:of|for|on|in)\s+",
    re.I,
)
_FORMAT_KEYWORD_OBJECT_RE = re.compile(
    r"\b(?:have|has|use|uses|follow|follows|satisfy|satisfies|match|matches|pass|passes|meet|meets)\s+"
    r"(?:a\s+|an\s+|the\s+|valid\s+)?"
    r"(e-?mail|numeric|positive|non[- ]?negative|bool(?:ean)?|date(?:time)?|timestamp|non[- ]?empty(?:\s+string)?)"
    r"\s+(?:format|check|type|values?)\b",
    re.I,
)


def _match_columns_in_body(body: str, columns: list[dict[str, Any]]) -> set[str]:
    matched: set[str] = set()
    # Exclude format keywords inside phrases like "email format of <col>" or "have email format"
    # so columns literally named "email"/"date"/"numeric" are not falsely guarded.
    format_label_spans: list[tuple[int, int]] = [
        (m.start(), m.end()) for m in _FORMAT_KEYWORD_PREFIX_RE.finditer(body)
    ] + [
        (m.start(1), m.end(1)) for m in _FORMAT_KEYWORD_OBJECT_RE.finditer(body)
    ]

    def _in_format_keyword(s: int, e: int) -> bool:
        return any(fs <= s and e <= fe for fs, fe in format_label_spans)

    # Pass 1: exact literal header match (preserving punctuation and original separators).
    exact_hits: list[tuple[int, int, str]] = []
    for col_meta in columns:
        name = col_meta["name"]
        stripped = name.strip()
        if not stripped:
            continue
        exact_re = _word_boundary_pattern(stripped, re.escape(stripped))
        for m in exact_re.finditer(body):
            if _in_format_keyword(m.start(), m.end()):
                continue
            exact_hits.append((m.start(), m.end(), name))
    kept_exact = _keep_non_subsumed(exact_hits)
    exact_spans = [(s, e) for s, e, _ in kept_exact]
    matched.update(name for _, _, name in kept_exact)

    # Pass 2: separator-normalized match — split original name on separators FIRST, escape each piece, join safely.
    norm_hits: list[tuple[int, int, str]] = []
    for col_meta in columns:
        name = col_meta["name"]
        if name in matched:
            continue
        stripped = name.strip()
        if not stripped:
            continue
        parts = [p for p in re.split(r"[\s_\-]+", stripped) if p]
        if not parts:
            continue
        norm_pat = r"[\s_\-]+".join(re.escape(p) for p in parts)
        norm_re = _word_boundary_pattern(stripped, norm_pat)
        for m in norm_re.finditer(body):
            s, e = m.start(), m.end()
            if _in_format_keyword(s, e):
                continue
            if any(es <= s and e <= ee for es, ee in exact_spans):
                continue
            norm_hits.append((s, e, name))
    kept_norm = _keep_non_subsumed(norm_hits)
    matched.update(name for _, _, name in kept_norm)

    # Pass 3: conservative column matcher on targeted sub-phrases (catches synonyms/unit-stripped refs).
    specific_phrase_patterns = (
        re.compile(
            r"\b(?:validate|verify|check|enforce|require)\s+(?:the\s+)?"
            r"(?:e-?mail|numeric|positive|non[- ]?negative|bool(?:ean)?|date(?:time)?|timestamp|non[- ]?empty(?:\s+string)?)"
            r"(?:\s+(?:format|check|type|values?))?\s+(?:of|for|on|in)\s+(?:the\s+)?(.+?)(?:\s+(?:is|are|must|should|shall|to|as)\b|$)",
            re.I,
        ),
        re.compile(
            r"\b(?:e-?mail|numeric|positive|non[- ]?negative|bool(?:ean)?|date(?:time)?|timestamp|non[- ]?empty(?:\s+string)?)"
            r"\s+format\s+(?:of|for|on|in)\s+(?:the\s+)?(.+?)(?:\s+(?:is|are|must|should|shall|to|as)\b|$)",
            re.I,
        ),
    )
    generic_phrase_patterns = (
        re.compile(
            r"\b(?:validate|verify|check|enforce|require)\s+(?:that\s+)?(?:the\s+)?(.+?)"
            r"(?:\s+(?:as|for|is|are|has|have|must|should|shall|needs?|matches?|contains?)\b|$)",
            re.I,
        ),
        re.compile(
            r"^(.+?)\s+(?:must|should|shall|needs?\s+to)\s+(?:each\s+)?(?:be|have|contain|match|use|follow|satisfy|pass|meet)\b",
            re.I,
        ),
        re.compile(
            r"^(.+?)\s+(?:is|are)\s+(?:a\s+)?(?:valid|numeric|positive|non[- ]?negative|bool(?:ean)?|e-?mail|date(?:time)?|timestamp)\b",
            re.I,
        ),
    )
    for part in re.split(r"\band\b|,", body, flags=re.I):
        chunk = part.strip()
        if not chunk:
            continue
        refs: list[str] = []
        for pat in specific_phrase_patterns:
            m = pat.search(chunk)
            if m:
                refs.append(m.group(1).strip())
        if not refs:
            for pat in generic_phrase_patterns:
                m = pat.search(chunk)
                if m:
                    refs.append(m.group(1).strip())
        for ref in refs:
            cm = match_column_reference(ref, columns)
            if cm.status == "matched" and cm.column:
                matched.add(cm.column)
            elif cm.status == "ambiguous":
                matched.update(cm.candidates)
    return matched


def _split_clauses_preserving_headers(
    text: str,
    columns: list[dict[str, Any]],
) -> list[str]:
    """Split text into clauses without breaking literal '.' or ';' inside known column names."""
    special_cols = sorted(
        {
            col_meta["name"].strip()
            for col_meta in columns
            if col_meta.get("name") and any(ch in col_meta["name"] for ch in (".", ";", "\r", "\n"))
        },
        key=len,
        reverse=True,
    )
    if not special_cols:
        return [
            clause
            for raw_clause in _split_clauses(text)
            for clause in _split_compound_clause(raw_clause)
        ]

    # Pick a collision-free placeholder prefix guaranteed absent from text.
    salt = "DQHDR"
    while salt in text:
        salt += "X"

    replacements: dict[str, str] = {}
    masked = text
    for col_name in special_cols:
        pat = _word_boundary_pattern(col_name, re.escape(col_name))

        def _swap(m: re.Match[str]) -> str:
            token = f"__{salt}{len(replacements)}__"
            replacements[token] = m.group(0)
            return token

        masked = pat.sub(_swap, masked)

    if not replacements:
        return [
            clause
            for raw_clause in _split_clauses(text)
            for clause in _split_compound_clause(raw_clause)
        ]

    out: list[str] = []
    for raw_clause in _split_clauses(masked):
        for clause in _split_compound_clause(raw_clause):
            restored = clause
            for token, original in replacements.items():
                restored = restored.replace(token, original)
            out.append(restored)
    return out


def extract_conditional_validation_targets(
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
) -> dict[str, frozenset[ValidityFormatEnum] | None]:
    """Extract target columns and optional format scopes governed by conditional clauses."""
    columns = list(profile.get("columns", []))
    targets: dict[str, frozenset[ValidityFormatEnum] | None] = {}
    for text in (questionnaire.business_purpose, questionnaire.critical_rules_notes):
        if not text:
            continue
        for clause in _split_clauses_preserving_headers(text, columns):
            if not _CONDITIONAL_RE.search(clause):
                continue
            body = _conditional_body_part(clause)
            cols = _match_columns_in_body(body, columns)
            if not cols:
                continue
            fmts = _extract_formats_from_body(body)
            for col in cols:
                existing = targets.get(col)
                if existing is None and col in targets:
                    continue
                if fmts is None:
                    targets[col] = None
                elif existing is None:
                    targets[col] = fmts
                else:
                    targets[col] = existing | fmts
    return targets


def is_validity_conditionally_guarded(
    col: str,
    fmt: ValidityFormatEnum,
    cond_targets: dict[str, frozenset[ValidityFormatEnum] | None],
    req_report: RequirementReport,
) -> bool:
    """Return True if (col, fmt) is scoped by a conditional clause without independent unconditional auth."""
    if _has_explicit_unconditional_validity_req(col, fmt, req_report):
        return False
    if col not in cond_targets:
        return False
    scoped_fmts = cond_targets[col]
    return scoped_fmts is None or fmt in scoped_fmts


def _fmt_pct(num: int, denom: int) -> str:
    if denom <= 0:
        return "N/A"
    return f"{(num / denom) * 100.0:.2f}%"


def _fmt_pct_val(pct: float | None) -> str:
    if pct is None:
        return "N/A"
    return f"{pct:.2f}%"


def has_strong_email_evidence(series: pd.Series) -> tuple[bool, int, int]:
    """Check whether populated values meet >=5 samples and >=80% exact scorer email matches."""
    non_missing = series[~is_missing_series(series)]
    populated = int(len(non_missing))
    if populated == 0:
        return (False, 0, 0)
    matched = int(_evaluate_validity_format(non_missing, ValidityFormatEnum.email).sum())
    qualifies = (
        populated >= EMAIL_MIN_POPULATED_SAMPLES
        and (matched * EMAIL_MATCH_DENOMINATOR) >= (populated * EMAIL_MATCH_NUMERATOR)
    )
    return (qualifies, matched, populated)


def detect_eligible_technical_formats(
    df: pd.DataFrame,
    profile: dict[str, Any],
) -> list[TechnicalFormatCandidate]:
    """Return eligible technical format checks in deterministic profile column order."""
    candidates: list[TechnicalFormatCandidate] = []
    for col_meta in profile.get("columns", []):
        col = col_meta["name"]
        inferred = col_meta["inferred_type"]
        if col not in df.columns:
            continue
        if inferred in ("numeric", "datetime", "boolean"):
            non_missing = df[col][~is_missing_series(df[col])]
            populated = int(len(non_missing))
            candidates.append(
                TechnicalFormatCandidate(
                    column=col,
                    expected_format=ValidityFormatEnum(inferred),
                    inferred_type=inferred,
                    source_kind="profile_type",
                    populated_count=populated,
                    matched_count=populated,
                )
            )
        elif not has_type_conflict_for_validity(inferred, ValidityFormatEnum.email):
            qualifies, matched, populated = has_strong_email_evidence(df[col])
            if qualifies:
                candidates.append(
                    TechnicalFormatCandidate(
                        column=col,
                        expected_format=ValidityFormatEnum.email,
                        inferred_type=inferred,
                        source_kind="email_pattern",
                        populated_count=populated,
                        matched_count=matched,
                    )
                )
    return candidates


def _validity_rule_covers_format(
    rule: ValidityRule,
    col: str,
    fmt: ValidityFormatEnum,
) -> bool:
    if rule.column != col:
        return False
    if fmt == ValidityFormatEnum.numeric:
        return rule.expected_format in _NUMERIC_COVERING_FORMATS
    return rule.expected_format == fmt


def diagnose_comparison_direction(
    df: pd.DataFrame,
    rule: ConsistencyRule,
    profile: dict[str, Any],
    *,
    orig_preview: RulePreview | None = None,
    req_report: RequirementReport | None = None,
) -> DirectionDiagnostic:
    """Compare a proposed typed ordering against its mirrored operator on the same operands."""
    col_types = {c["name"]: c["inferred_type"] for c in profile.get("columns", [])}
    prev = orig_preview if orig_preview is not None else preview_rule(df, rule, profile)
    checked = prev.checked
    failed = prev.failed
    passed = max(0, checked - failed)
    opp_op = _REVERSE_ORDERING_OP.get(rule.operator)

    def _ineligible(reason: str) -> DirectionDiagnostic:
        if prev.status == "evaluated" and checked > 0:
            summary = (
                f"Checked '{rule.left_col} {rule.operator.value} {rule.right_col}' "
                f"({prev.comparison_mode}, {checked} eligible pair(s)): "
                f"{passed}/{checked} pass, {failed}/{checked} fail ({_fmt_pct_val(prev.failure_percent)}). "
                f"{reason}"
            )
        else:
            summary = (
                f"'{rule.left_col} {rule.operator.value} {rule.right_col}': "
                f"0 eligible pair(s); {reason}"
            )
        return DirectionDiagnostic(
            eligible=False,
            left_col=rule.left_col,
            operator=rule.operator.value,
            opposite_operator=opp_op.value if opp_op else None,
            right_col=rule.right_col,
            comparison_mode=prev.comparison_mode,
            checked=checked,
            passed=passed,
            failed=failed,
            failure_percent=prev.failure_percent,
            opposite_passed=None,
            opposite_failed=None,
            opposite_failure_percent=None,
            tie_count=0,
            parse_failure_count=0,
            tiny_sample=checked > 0 and checked < TINY_PAIR_SAMPLE_THRESHOLD,
            mixed_evidence=False,
            all_ties=False,
            suspect_reversal=False,
            exclusion_counts_summary=summary,
            warning_message=None,
        )

    if prev.status != "evaluated" or checked <= 0:
        return _ineligible("No direction suggestion (zero eligible pairs or unavailable).")
    if opp_op is None:
        return _ineligible(
            f"No direction suggestion for operator '{rule.operator.value}'."
        )
    if prev.comparison_mode not in ("datetime", "numeric") or prev.unintended_text_ordering:
        return _ineligible("No direction suggestion (lexicographic text fallback).")

    left_type = col_types.get(rule.left_col, "text")
    right_type = col_types.get(rule.right_col, "text")
    if are_types_incompatible_for_consistency(left_type, right_type):
        return _ineligible("No direction suggestion (incompatible column types).")

    if req_report is not None:
        if pair_key(rule.left_col, rule.right_col) in req_report.forbidden_pairs:
            return _ineligible("No direction suggestion (forbidden comparison pair).")
        if detect_unit_conflict(rule.left_col, rule.right_col, req_report) is not None:
            return _ineligible("No direction suggestion (incompatible units).")

    opp_rule = rule.model_copy(update={"id": f"{rule.id}_opp", "operator": opp_op})
    opp_prev = preview_rule(df, opp_rule, profile)
    opp_passed = max(0, opp_prev.checked - opp_prev.failed)
    opp_failed = opp_prev.failed

    pair_ev = count_consistency_pair_evidence(df, rule.left_col, rule.right_col)
    tie_count = pair_ev.tie_count if pair_ev is not None else 0
    parse_fail_count = pair_ev.parse_failure_count if pair_ev is not None else 0
    valid_pairs = max(0, checked - parse_fail_count)
    all_ties = valid_pairs > 0 and tie_count == valid_pairs
    tiny_sample = checked < TINY_PAIR_SAMPLE_THRESHOLD
    mixed_evidence = passed > 0 and opp_passed > 0 and not all_ties
    suspect_reversal = prev.extreme_impact and (opp_passed > passed)

    qualifiers: list[str] = []
    if all_ties:
        qualifiers.append(f"all {tie_count} parsed pair(s) are ties")
    elif tie_count > 0:
        if rule.operator in (ComparisonOperatorEnum.le, ComparisonOperatorEnum.ge):
            qualifiers.append(f"{tie_count} tie(s) pass both directions")
        else:
            qualifiers.append(f"{tie_count} tie(s) fail both directions")
    if parse_fail_count > 0:
        qualifiers.append(f"{parse_fail_count} unparseable pair(s) fail both directions")
    if tiny_sample:
        qualifiers.append(f"tiny sample ({checked} pair(s)); treat with caution")
    if mixed_evidence:
        qualifiers.append("mixed evidence across pairs")

    qual_text = f" ({'; '.join(qualifiers)})" if qualifiers else ""
    counts_clause = (
        f"Checked '{rule.left_col} {rule.operator.value} {rule.right_col}' "
        f"({prev.comparison_mode}, {checked} eligible pair(s)): "
        f"{passed}/{checked} pass, {failed}/{checked} fail ({_fmt_pct_val(prev.failure_percent)}); "
        f"opposite '{rule.left_col} {opp_op.value} {rule.right_col}': "
        f"{opp_passed}/{checked} pass, {opp_failed}/{checked} fail ({_fmt_pct_val(opp_prev.failure_percent)})"
        f"{qual_text}."
    )

    if suspect_reversal:
        warning_msg = (
            f"{DIRECTION_WARNING_MARKER} {counts_clause} "
            "Review business intent before changing; a better data fit does not authorize reversing this check."
        )
        return DirectionDiagnostic(
            eligible=True,
            left_col=rule.left_col,
            operator=rule.operator.value,
            opposite_operator=opp_op.value,
            right_col=rule.right_col,
            comparison_mode=prev.comparison_mode,
            checked=checked,
            passed=passed,
            failed=failed,
            failure_percent=prev.failure_percent,
            opposite_passed=opp_passed,
            opposite_failed=opp_failed,
            opposite_failure_percent=opp_prev.failure_percent,
            tie_count=tie_count,
            parse_failure_count=parse_fail_count,
            tiny_sample=tiny_sample,
            mixed_evidence=mixed_evidence,
            all_ties=all_ties,
            suspect_reversal=True,
            exclusion_counts_summary=warning_msg,
            warning_message=warning_msg,
        )

    return DirectionDiagnostic(
        eligible=True,
        left_col=rule.left_col,
        operator=rule.operator.value,
        opposite_operator=opp_op.value,
        right_col=rule.right_col,
        comparison_mode=prev.comparison_mode,
        checked=checked,
        passed=passed,
        failed=failed,
        failure_percent=prev.failure_percent,
        opposite_passed=opp_passed,
        opposite_failed=opp_failed,
        opposite_failure_percent=opp_prev.failure_percent,
        tie_count=tie_count,
        parse_failure_count=parse_fail_count,
        tiny_sample=tiny_sample,
        mixed_evidence=mixed_evidence,
        all_ties=all_ties,
        suspect_reversal=False,
        exclusion_counts_summary=counts_clause,
        warning_message=None,
    )


def _format_bounded_list(items: list[str], limit: int = MAX_GAP_EXAMPLES) -> str:
    head = ", ".join(items[:limit])
    if len(items) > limit:
        head += f" (+{len(items) - limit} more)"
    return head


def _summarize_gap_reason(
    cand: TechnicalFormatCandidate,
    *,
    req_report: RequirementReport,
    cond_targets: dict[str, frozenset[ValidityFormatEnum] | None],
    suggested_rules: SuggestedRules,
    resolved_val: Sequence[ValidityRule],
    preview_by_id: dict[str, RulePreview],
    capped_labels: set[str],
) -> str | None:
    """Return None when covered and evaluated with >0 eligible rows, else concrete gap reason."""
    matching_resolved = [
        r for r in resolved_val if _validity_rule_covers_format(r, cand.column, cand.expected_format)
    ]
    if matching_resolved:
        if any(
            (p := preview_by_id.get(r.id)) is not None and p.status == "evaluated" and p.checked > 0
            for r in matching_resolved
        ):
            return None
        return "no eligible data"
    if cand.populated_count <= 0:
        return "no eligible data"
    if is_validity_opted_out(cand.column, cand.expected_format, req_report):
        return "opt-out"
    if is_validity_conditionally_guarded(cand.column, cand.expected_format, cond_targets, req_report):
        return "conditional"
    if any(
        (not r.enabled) and _validity_rule_covers_format(r, cand.column, cand.expected_format)
        for r in suggested_rules.validity_checks
    ):
        return "disabled"
    if f"validity:{cand.column}:{cand.expected_format.value}" in capped_labels:
        return "cap"
    return "missing"


def build_review_diagnostics(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    req_report: RequirementReport,
    suggested_rules: SuggestedRules,
    resolved_val: Sequence[ValidityRule],
    previews: Sequence[RulePreview],
    availability: DimensionAvailability,
    raw_weights: DimensionWeights,
    *,
    exec_covered: int,
    exec_total: int,
    omitted_rules: Sequence[Any] = (),
    issue_cls: type[Any],
) -> list[Any]:
    """Build deterministic warning issues for coverage gaps, zero-eligible checks, conditional tension, and weighted N/A dimensions."""
    issues: list[Any] = []
    preview_by_id = {p.rule_id: p for p in previews}
    cond_targets = extract_conditional_validation_targets(profile, questionnaire)
    enabled_ids = {
        r.id
        for grp in (suggested_rules.validity_checks, suggested_rules.consistency_rules, suggested_rules.accuracy_rules)
        for r in grp
        if r.enabled
    }
    capped_labels = {
        om.signature_label
        for om in omitted_rules
        if getattr(om, "reason_code", None) == "capped_limit_12"
    }

    # 0. Disclose when implicit automatic numeric/datetime checks run on conditionally scoped targets
    if not any(r.enabled for r in suggested_rules.validity_checks) and cond_targets:
        for auto_r in resolved_val:
            if is_validity_conditionally_guarded(auto_r.column, auto_r.expected_format, cond_targets, req_report):
                issues.append(
                    issue_cls(
                        code="conditional_implicit_active",
                        severity="warning",
                        column=auto_r.column,
                        message=(
                            f"Automatic {auto_r.expected_format.value} check remains active for '{auto_r.column}' "
                            "even though a conditional instruction scopes validation for this column; "
                            "conditional scoring is not implemented."
                        ),
                    )
                )

    # 1. Technical format coverage gaps compared against effective resolved rules & eligibility
    gaps: list[tuple[str, ValidityFormatEnum, str]] = []
    for cand in detect_eligible_technical_formats(df, profile):
        reason = _summarize_gap_reason(
            cand,
            req_report=req_report,
            cond_targets=cond_targets,
            suggested_rules=suggested_rules,
            resolved_val=resolved_val,
            preview_by_id=preview_by_id,
            capped_labels=capped_labels,
        )
        if reason is not None:
            gaps.append((cand.column, cand.expected_format, reason))

    if gaps:
        examples = [f"{col} ({fmt.value}, {reason})" for col, fmt, reason in gaps]
        reason_counts = Counter(reason for _, _, reason in gaps)
        breakdown = ", ".join(f"{reason}: {count}" for reason, count in sorted(reason_counts.items()))
        req_note = (
            f"Note: {exec_covered}/{exec_total} executable requirement coverage reflects stated requirements only, "
            "not technical format coverage."
        )
        issues.append(
            issue_cls(
                code="technical_coverage_gap",
                severity="warning",
                message=(
                    f"Missing effective technical format checks for {len(gaps)} eligible column(s): "
                    f"{_format_bounded_list(examples)}. Summary by reason: {breakdown}. {req_note}"
                ),
            )
        )

    # 2. Zero-eligible checks among enabled or active implicit rules
    rule_label_by_id: dict[str, str] = {}
    for grp_name in ("validity_checks", "consistency_rules", "accuracy_rules"):
        for r in getattr(suggested_rules, grp_name):
            rule_label_by_id[r.id] = rule_label(grp_name, r)
    for r in resolved_val:
        rule_label_by_id.setdefault(r.id, rule_label("validity_checks", r))

    zero_labels: list[str] = []
    for p in previews:
        if p.status == "zero_eligible" and (p.is_implicit_auto or p.rule_id in enabled_ids):
            zero_labels.append(rule_label_by_id.get(p.rule_id, p.rule_id))
    if zero_labels:
        issues.append(
            issue_cls(
                code="zero_eligible_check",
                severity="warning",
                message=(
                    f"{len(zero_labels)} active check(s) have 0 eligible non-null values/pairs: "
                    f"{_format_bounded_list(zero_labels)}. Zero eligible is distinct from zero failures "
                    "and does not establish dimension availability."
                ),
            )
        )

    # 3. Positively weighted unavailable dimensions
    avail_map = availability.as_dict()
    raw_map = {k: float(getattr(raw_weights, k)) for k in DIMENSION_KEYS}
    usable_sum = sum(raw_map[k] for k in DIMENSION_KEYS if avail_map[k] and raw_map[k] > 0.0)
    redist_note = (
        "Its weight is redistributed across applicable dimensions."
        if usable_sum > 0.0
        else "No usable weight remains across applicable dimensions; weights cannot be redistributed until positive weight is assigned to an applicable dimension."
    )
    enabled_val = [r for r in suggested_rules.validity_checks if r.enabled]
    enabled_con = [r for r in suggested_rules.consistency_rules if r.enabled]
    enabled_acc = [r for r in suggested_rules.accuracy_rules if r.enabled]

    for dim in DIMENSION_KEYS:
        if avail_map[dim] or raw_map[dim] <= 0.0:
            continue
        if dim == "validity":
            if not resolved_val:
                reason = "no enabled or automatic validity checks are active"
            else:
                reason = "active validity checks have 0 eligible non-null values"
            if suggested_rules.validity_checks and not enabled_val and not resolved_val:
                reason = "all explicit validity checks are disabled and no automatic checks apply"
        elif dim == "timeliness":
            if not questionnaire.date_column or questionnaire.date_column not in df.columns:
                reason = "no date column is selected"
            else:
                reason = "dataset freshness is marked historical"
        elif dim == "consistency":
            if not enabled_con:
                reason = "no enabled cross-column comparison rules exist"
            else:
                reason = "enabled cross-column comparison rule(s) have 0 eligible pairs"
        elif dim == "accuracy":
            if not enabled_acc:
                reason = "no enabled numeric range or allowed-values bounds exist"
            else:
                reason = "enabled accuracy rule(s) have 0 eligible values"
        elif dim == "completeness":
            reason = "dataset contains 0 cells"
        else:
            reason = "dataset contains 0 rows"

        issues.append(
            issue_cls(
                code="weighted_unavailable_dimension",
                severity="warning",
                message=(
                    f"Dimension '{dim}' carries {raw_map[dim]:.2f} raw weight point(s) but is unavailable ({reason}). "
                    f"{redist_note} Supply explicit requirements in context "
                    "or add checks in Rule Studio; DataQ does not invent business rules to consume weight."
                ),
            )
        )

    return issues


def _allocate_unique_id(group: str, sig: tuple[Any, ...], used_ids: set[str]) -> str:
    base = stable_rule_id(group, sig)
    if base not in used_ids:
        used_ids.add(base)
        return base
    suffix = 2
    while f"{base}_{suffix}" in used_ids:
        suffix += 1
    chosen = f"{base}_{suffix}"
    used_ids.add(chosen)
    return chosen


def _grounded_rule_description(
    group: str,
    rule: ValidityRule | ConsistencyRule | AccuracyRule,
    *,
    derived_info: TechnicalFormatCandidate | None = None,
) -> str:
    """Return a portable, parameter-and-semantics-only description safe for reusable templates."""
    if group == "validity_checks":
        assert isinstance(rule, ValidityRule)
        source = "DataQ-derived" if derived_info is not None else "Model-proposed"
        fmt = rule.expected_format
        if fmt == ValidityFormatEnum.positive:
            return f"{source} positive (> 0) numeric check on '{rule.column}' (missing values skipped)."
        if fmt == ValidityFormatEnum.non_negative:
            return f"{source} non-negative (>= 0) numeric check on '{rule.column}' (missing values skipped)."
        if fmt == ValidityFormatEnum.non_empty_string:
            return f"{source} non-empty string check on '{rule.column}' after trimming (global missing tokens skipped)."
        if fmt == ValidityFormatEnum.datetime:
            return f"{source} datetime format check on '{rule.column}' (full UTC dates; missing values skipped)."
        if fmt == ValidityFormatEnum.boolean:
            return f"{source} boolean format check on '{rule.column}' (true/false/yes/no/y/n/1/0; missing values skipped)."
        if fmt == ValidityFormatEnum.email:
            if derived_info is not None and derived_info.source_kind == "email_pattern":
                return (
                    f"{source} email format check on '{rule.column}' "
                    "(conservative local pattern threshold >=5 populated and >=80% match; missing values skipped)."
                )
            return f"{source} email format check on '{rule.column}' (matches scorer email pattern; missing values skipped)."
        return f"{source} numeric format check on '{rule.column}' (missing values skipped)."

    if group == "consistency_rules":
        assert isinstance(rule, ConsistencyRule)
        return (
            f"Model-proposed cross-column comparison: '{rule.left_col} {rule.operator.value} {rule.right_col}' "
            "(uses scorer date, numeric, or text comparison semantics; rows missing either column skipped)."
        )

    assert isinstance(rule, AccuracyRule)
    if rule.rule_type == AccuracyRuleTypeEnum.range:
        lo = str(rule.min_val) if rule.min_val is not None else "-inf"
        hi = str(rule.max_val) if rule.max_val is not None else "+inf"
        return (
            f"Model-proposed inclusive range check on '{rule.column}' within [{lo}, {hi}] "
            "(missing values skipped)."
        )
    n_opts = len({v.strip().lower() for v in (rule.allowed_values or []) if v and v.strip()})
    return (
        f"Model-proposed allowed-values check on '{rule.column}' "
        f"({n_opts} approved value(s), case-insensitive after trim; missing values skipped)."
    )


def _format_weight_note(dim: str, weight_report: Any) -> str:
    raw_val = float(getattr(weight_report.raw_weights, dim))
    norm = weight_report.normalized_weights
    if norm is None:
        if dim in weight_report.unavailable_dimensions:
            return f"Weight: {raw_val:.2f} pt raw (unavailable; no usable weight remains, not redistributed)."
        return f"Weight: {raw_val:.2f} pt raw (no usable weight remains, not redistributed)."
    norm_val = float(getattr(norm, dim))
    if dim in weight_report.unavailable_dimensions:
        return f"Weight: {raw_val:.2f} pt raw removed (unavailable), normalized {norm_val:.2f}%."
    return f"Weight: {raw_val:.2f} pt raw, normalized {norm_val:.2f}%."


def _build_grounded_explanations(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    rules: SuggestedRules,
    reverified: Any,
    derived_infos: dict[str, TechnicalFormatCandidate],
    excluded_rules: Sequence[Any],
    omitted_rules: Sequence[Any],
) -> tuple[str, DimensionRationales]:
    row_count, col_count = df.shape
    total_cells = row_count * col_count
    preview_by_id = {p.rule_id: p for p in reverified.previews}
    wr = reverified.weight_report

    # Material blank counts verified directly from df using scorer missing semantics
    blank_cols: list[tuple[str, int, int]] = []
    total_missing = 0
    for idx, col_meta in enumerate(profile.get("columns", [])):
        col_name = col_meta["name"]
        if col_name not in df.columns:
            continue
        null_n = int(is_missing_series(df[col_name]).sum())
        total_missing += null_n
        if null_n > 0:
            blank_cols.append((col_name, null_n, idx))
    blank_cols.sort(key=lambda item: (-item[1], item[2]))
    non_missing_cells = total_cells - total_missing

    if blank_cols:
        col_parts = [
            f"{name}: {null_n}/{row_count} blank ({_fmt_pct(null_n, row_count)})"
            for name, null_n, _ in blank_cols[:MAX_RATIONALE_EXAMPLES]
        ]
        if len(blank_cols) > MAX_RATIONALE_EXAMPLES:
            col_parts.append(f"+{len(blank_cols) - MAX_RATIONALE_EXAMPLES} more column(s) with blanks")
        blank_detail = "Material blank columns: " + ", ".join(col_parts) + "."
    else:
        blank_detail = "No blank cells detected."

    completeness_rat = (
        f"Initial draft — All-cell completeness covers {non_missing_cells}/{total_cells} populated cell(s) "
        f"({_fmt_pct(non_missing_cells, total_cells)}) and {total_missing}/{total_cells} missing cell(s) "
        f"({_fmt_pct(total_missing, total_cells)}) across {row_count} row(s) and {col_count} column(s). "
        f"{blank_detail} Missingness is distinct from business errors; optional or lifecycle-dependent blanks "
        "can be expected, and conditional completeness scoring is not implemented. "
        f"{_format_weight_note('completeness', wr)}"
    )

    pk = questionnaire.primary_key_column
    if pk and pk in df.columns:
        pk_missing_mask = is_missing_series(df[pk])
        pk_missing = int(pk_missing_mask.sum())
        pk_populated = row_count - pk_missing
        pk_dup_mask = duplicate_rows(df, pk, pk_missing_mask)
        pk_dups = int(pk_dup_mask.sum())
        pk_distinct = int(df.loc[~pk_missing_mask, pk].nunique()) if pk_populated > 0 else 0
        uniqueness_rat = (
            f"Initial draft — Checks primary key '{pk}': {pk_distinct}/{pk_populated} populated value(s) distinct "
            f"({_fmt_pct(pk_distinct, pk_populated)}), {pk_missing}/{row_count} missing "
            f"({_fmt_pct(pk_missing, row_count)}), {pk_dups}/{row_count} duplicate occurrence(s) "
            f"({_fmt_pct(pk_dups, row_count)}). "
            f"{_format_weight_note('uniqueness', wr)}"
        )
    else:
        row_dups = int(duplicate_rows(df, None).sum()) if row_count > 0 else 0
        distinct_rows = row_count - row_dups
        uniqueness_rat = (
            f"Initial draft — No primary key selected; checks exact full-row uniqueness: "
            f"{distinct_rows}/{row_count} distinct row(s) ({_fmt_pct(distinct_rows, row_count)}), "
            f"{row_dups}/{row_count} duplicate row(s) ({_fmt_pct(row_dups, row_count)}). "
            f"{_format_weight_note('uniqueness', wr)}"
        )

    # Validity
    enabled_val = [r for r in rules.validity_checks if r.enabled]
    n_derived = sum(1 for r in enabled_val if r.id in derived_infos)
    n_model_val = len(enabled_val) - n_derived
    resolved_val = list(reverified.resolved_validity_checks)
    val_eval = [
        r for r in resolved_val
        if (p := preview_by_id.get(r.id)) is not None and p.status == "evaluated" and p.checked > 0
    ]
    val_zero = [
        r for r in resolved_val
        if (p := preview_by_id.get(r.id)) is not None and p.status == "zero_eligible"
    ]
    val_summaries = [
        f"{r.column} ({r.expected_format.value}: {preview_by_id[r.id].failed}/{preview_by_id[r.id].checked} fail)"
        for r in val_eval[:MAX_RATIONALE_EXAMPLES]
    ]
    if len(val_eval) > MAX_RATIONALE_EXAMPLES:
        val_summaries.append(f"+{len(val_eval) - MAX_RATIONALE_EXAMPLES} more")
    if reverified.implicit_validity_active:
        mode_note = (
            f"Implicit automatic mode active with {len(resolved_val)} resolved numeric/datetime check(s) "
            f"({len(val_eval)} evaluated, {len(val_zero)} zero-eligible)."
        )
    else:
        mode_note = (
            f"Explicit mode with {len(enabled_val)} enabled check(s) "
            f"({n_model_val} model-proposed, {n_derived} DataQ-derived; "
            f"{len(val_eval)} evaluated, {len(val_zero)} zero-eligible)."
        )
    disp_note = (
        f" Displaced {len(reverified.displaced_implicit_checks)} automatic check(s)."
        if reverified.displaced_implicit_checks
        else ""
    )
    val_detail = (" Evaluated: " + ", ".join(val_summaries) + ".") if val_summaries else ""
    validity_rat = (
        f"Initial draft — {mode_note}{val_detail}{disp_note} "
        f"{_format_weight_note('validity', wr)}"
    )

    # Timeliness
    date_col = questionnaire.date_column
    if not date_col or date_col not in df.columns or questionnaire.freshness == FreshnessOptionEnum.historical:
        timeliness_rat = (
            "Initial draft — Not applicable (no date column selected or dataset marked historical). "
            f"{_format_weight_note('timeliness', wr)}"
        )
    elif reverified.availability.timeliness_all_blank:
        timeliness_rat = (
            f"Initial draft — Active freshness ({questionnaire.freshness.value}) on '{date_col}', "
            f"but {row_count}/{row_count} (100.00%) values are missing; timeliness remains applicable and scores 0. "
            f"{_format_weight_note('timeliness', wr)}"
        )
    else:
        dt_miss_mask = is_missing_series(df[date_col])
        dt_missing = int(dt_miss_mask.sum())
        dt_pop = row_count - dt_missing
        dt_parsed = int(parse_datetime_series(df.loc[~dt_miss_mask, date_col]).notna().sum()) if dt_pop > 0 else 0
        prio_note = (
            " Warning: active freshness SLA has 0% normalized timeliness weight."
            if wr.missing_freshness_priority
            else ""
        )
        timeliness_rat = (
            f"Initial draft — Active freshness ({questionnaire.freshness.value}) on '{date_col}': "
            f"{dt_pop}/{row_count} populated ({_fmt_pct(dt_pop, row_count)}), "
            f"{dt_parsed}/{dt_pop} parseable date(s) ({_fmt_pct(dt_parsed, dt_pop)}). "
            f"Freshness pass/fail is evaluated against UTC reference time when scoring runs.{prio_note} "
            f"{_format_weight_note('timeliness', wr)}"
        )

    # Consistency
    enabled_con = [r for r in rules.consistency_rules if r.enabled]
    con_eval = [
        r for r in enabled_con
        if (p := preview_by_id.get(r.id)) is not None and p.status == "evaluated" and p.checked > 0
    ]
    n_dir_warns = sum(1 for i in reverified.unresolved_issues if i.code == "suspect_comparison_direction")
    n_con_excl = sum(1 for e in excluded_rules if e.rule_group == "consistency_rules")
    if not enabled_con:
        excl_note = f" ({n_con_excl} proposed comparison(s) excluded)" if n_con_excl else ""
        consistency_rat = (
            f"Initial draft — Unavailable (0 enabled cross-column comparison rules{excl_note}). "
            "Supply explicit comparisons in context or Rule Studio if required; "
            "DataQ does not infer cross-column business rules. "
            f"{_format_weight_note('consistency', wr)}"
        )
    else:
        con_parts = [
            f"{r.left_col} {r.operator.value} {r.right_col} "
            f"({preview_by_id[r.id].failed}/{preview_by_id[r.id].checked} fail, {preview_by_id[r.id].comparison_mode})"
            for r in con_eval[:4]
        ]
        if len(con_eval) > 4:
            con_parts.append(f"+{len(con_eval) - 4} more")
        con_detail = (" Evaluated: " + ", ".join(con_parts) + ".") if con_parts else " 0 eligible pairs."
        dir_note = (
            f" {n_dir_warns} comparison direction warning(s) flagged without auto-reversal."
            if n_dir_warns
            else ""
        )
        consistency_rat = (
            f"Initial draft — {len(enabled_con)} enabled rule(s), {len(con_eval)} evaluated."
            f"{con_detail}{dir_note} {_format_weight_note('consistency', wr)}"
        )

    # Accuracy
    enabled_acc = [r for r in rules.accuracy_rules if r.enabled]
    acc_eval = [
        r for r in enabled_acc
        if (p := preview_by_id.get(r.id)) is not None and p.status == "evaluated" and p.checked > 0
    ]
    if not enabled_acc:
        accuracy_rat = (
            "Initial draft — Unavailable (0 enabled numeric range or allowed-values rules). "
            "Supply explicit bounds or allowed lists in context or Rule Studio; "
            "DataQ does not infer business limits from data extrema. "
            f"{_format_weight_note('accuracy', wr)}"
        )
    else:
        acc_parts: list[str] = []
        for r in acc_eval[:4]:
            pv = preview_by_id[r.id]
            if r.rule_type == AccuracyRuleTypeEnum.range:
                lo = str(r.min_val) if r.min_val is not None else "-inf"
                hi = str(r.max_val) if r.max_val is not None else "+inf"
                spec = f"[{lo}, {hi}]"
            else:
                n_opts = len({v.strip().lower() for v in (r.allowed_values or []) if v and v.strip()})
                spec = f"allowed_values({n_opts})"
            acc_parts.append(f"{r.column} {spec}: {pv.failed}/{pv.checked} fail")
        if len(acc_eval) > 4:
            acc_parts.append(f"+{len(acc_eval) - 4} more")
        acc_detail = (" Evaluated: " + ", ".join(acc_parts) + ".") if acc_parts else " 0 eligible values."
        accuracy_rat = (
            f"Initial draft — {len(enabled_acc)} enabled rule(s), {len(acc_eval)} evaluated."
            f"{acc_detail} {_format_weight_note('accuracy', wr)}"
        )

    n_enabled_total = (
        len(enabled_val)
        + len(enabled_con)
        + len(enabled_acc)
    )
    n_model_total = n_enabled_total - n_derived
    unavail_str = (
        ", ".join(wr.unavailable_dimensions)
        if wr.unavailable_dimensions
        else "none"
    )
    share_str = (
        f"{wr.na_weight_share_pct:.2f}% of raw total"
        if wr.na_weight_share_pct is not None
        else "N/A (0 raw total)"
    )
    strategy = (
        f"Initial draft summary (reflects the initial verified proposal before analyst edits): "
        f"{row_count} row(s), {col_count} column(s); "
        f"{n_model_total} model-proposed enabled rule(s), {n_derived} DataQ-derived technical check(s)"
        f"{', implicit automatic validity active' if reverified.implicit_validity_active else ''}, "
        f"{len(excluded_rules)} excluded, {len(omitted_rules)} omitted. "
        f"Stated executable requirements covered: {reverified.executable_covered_count}/{reverified.executable_total_count} "
        "(reflects stated requirements only, not technical format coverage). "
        f"Raw weights total {wr.raw_total:.2f} pt; unavailable dimensions: {unavail_str} "
        f"({wr.na_raw_weight:.2f} pt removed, {share_str}; usable weight {wr.usable_weight_sum:.2f} pt). "
        "Explicit analyst review is required before deterministic Python scoring "
        "(all-cell completeness; conditional scoring is not implemented)."
    )

    rationales = DimensionRationales(
        completeness=completeness_rat,
        uniqueness=uniqueness_rat,
        validity=validity_rat,
        timeliness=timeliness_rat,
        consistency=consistency_rat,
        accuracy=accuracy_rat,
    )
    return strategy, rationales


def complete_and_explain_draft(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    draft: Any,
    *,
    reverify_fn: Callable[..., Any],
    correction_cls: type[Any],
    excluded_cls: type[Any],
    attempts_cls: type[Any],
    draft_cls: type[Any],
) -> Any:
    """Apply Wave 1 technical completion, email/conditional gates, deduplicated omissions, and portable descriptions once."""
    req_report = extract_requirements(profile, questionnaire)
    cond_targets = extract_conditional_validation_targets(profile, questionnaire)
    existing_con = list(draft.suggested_rules.consistency_rules)
    existing_acc = list(draft.suggested_rules.accuracy_rules)

    # 1. Enforce conditional guard and consistent local email evidence gate on unrequested model-proposed validity rules.
    existing_val: list[ValidityRule] = []
    post_excluded: list[Any] = list(draft.excluded_rules)
    post_filter_corrections: list[Any] = []
    for r in draft.suggested_rules.validity_checks:
        lbl = f"validity:{r.column}:{r.expected_format.value}"
        explicit_ok = _has_explicit_unconditional_validity_req(r.column, r.expected_format, req_report)
        if not explicit_ok and is_validity_conditionally_guarded(r.column, r.expected_format, cond_targets, req_report):
            post_excluded.append(
                excluded_cls(
                    "validity_checks",
                    "conditional_unvalidated_scope",
                    (
                        f"Excluded {lbl}: scoped by a conditional instruction; "
                        "cannot enforce unconditionally without an independent unconditional requirement."
                    ),
                    lbl,
                )
            )
            post_filter_corrections.append(
                correction_cls(
                    action="excluded",
                    code="conditional_rule_removed",
                    rule_id=r.id,
                    dimension="validity",
                    message=f"Excluded unrequested {lbl} because validation is conditionally scoped.",
                )
            )
            continue
        if r.expected_format == ValidityFormatEnum.email and not explicit_ok:
            if r.column not in df.columns:
                qualifies, matched, populated = (False, 0, 0)
            else:
                qualifies, matched, populated = has_strong_email_evidence(df[r.column])
            if not qualifies:
                post_excluded.append(
                    excluded_cls(
                        "validity_checks",
                        "insufficient_email_evidence",
                        (
                            f"Excluded {lbl}: unrequested email check did not meet local evidence threshold "
                            f"({matched}/{populated}, {_fmt_pct(matched, populated)}; "
                            "requires >=5 populated and >=80% matching scorer regex)."
                        ),
                        lbl,
                    )
                )
                post_filter_corrections.append(
                    correction_cls(
                        action="excluded",
                        code="insufficient_email_evidence",
                        rule_id=r.id,
                        dimension="validity",
                        message=(
                            f"Excluded unrequested {lbl}: local email pattern evidence "
                            f"{matched}/{populated} ({_fmt_pct(matched, populated)}) below >=5 and >=80% threshold."
                        ),
                    )
                )
                continue
        existing_val.append(r)

    seen_sigs: set[tuple[Any, ...]] = set()
    used_ids: set[str] = set()
    for r in existing_val:
        seen_sigs.add(canonical_sig("validity_checks", ValidityRuleLLM(column=r.column, expected_format=r.expected_format, description="")))
        used_ids.add(r.id)
    for r in existing_con:
        seen_sigs.add(canonical_sig("consistency_rules", ConsistencyRuleLLM(left_col=r.left_col, operator=r.operator, right_col=r.right_col, description="")))
        used_ids.add(r.id)
    for r in existing_acc:
        seen_sigs.add(canonical_sig("accuracy_rules", AccuracyRuleLLM(column=r.column, rule_type=r.rule_type, min_val=r.min_val, max_val=r.max_val, allowed_values=r.allowed_values, description="")))
        used_ids.add(r.id)

    enabled_val = [r for r in existing_val if r.enabled]
    col_types = {c["name"]: c["inferred_type"] for c in profile.get("columns", [])}
    eligible = detect_eligible_technical_formats(df, profile)

    missing_by_key: dict[tuple[str, ValidityFormatEnum], TechnicalFormatCandidate] = {}
    for cand in eligible:
        if cand.populated_count <= 0:
            continue
        if has_type_conflict_for_validity(cand.inferred_type, cand.expected_format):
            continue
        if is_validity_opted_out(cand.column, cand.expected_format, req_report):
            continue
        if is_validity_conflicted(cand.column, cand.expected_format, req_report):
            continue
        if is_validity_conditionally_guarded(cand.column, cand.expected_format, cond_targets, req_report):
            continue
        if any(_validity_rule_covers_format(r, cand.column, cand.expected_format) for r in enabled_val):
            continue
        sig = ("validity_checks", cand.column, cand.expected_format.value)
        if sig in seen_sigs:
            continue
        missing_by_key[(cand.column, cand.expected_format)] = cand

    # Include supported, unambiguous, non-conflicting unconditional explicit technical requirements
    # independently of optional inference thresholds (e.g. email >=5 / >=80% floor applies only to suggestions).
    for req in req_report.requirements:
        if (
            req.kind != "validity"
            or not req.executable
            or req.req_id in req_report.conflicting_req_ids
            or req.column is None
            or req.expected_format not in _TECHNICAL_FORMATS
        ):
            continue
        col = req.column
        fmt = req.expected_format
        if (col, fmt) in missing_by_key or col not in df.columns or col not in col_types:
            continue
        inferred = col_types[col]
        if has_type_conflict_for_validity(inferred, fmt):
            continue
        if is_validity_opted_out(col, fmt, req_report):
            continue
        if is_validity_conflicted(col, fmt, req_report):
            continue
        if any(_validity_rule_covers_format(r, col, fmt) for r in enabled_val):
            continue
        sig = ("validity_checks", col, fmt.value)
        if sig in seen_sigs:
            continue
        non_missing = df[col][~is_missing_series(df[col])]
        populated = int(len(non_missing))
        if populated <= 0:
            continue
        matched = int(_evaluate_validity_format(non_missing, fmt).sum())
        missing_by_key[(col, fmt)] = TechnicalFormatCandidate(
            column=col,
            expected_format=fmt,
            inferred_type=inferred,
            source_kind="explicit_requirement",
            populated_count=populated,
            matched_count=matched,
        )

    missing = list(missing_by_key.values())

    # Prioritize matching supported, non-conflicting explicit technical requirements before optional derivations.
    explicit_missing = [
        c for c in missing if _has_explicit_unconditional_validity_req(c.column, c.expected_format, req_report)
    ]
    inferred_missing = [
        c for c in missing if not _has_explicit_unconditional_validity_req(c.column, c.expected_format, req_report)
    ]
    prioritized_missing = [*explicit_missing, *inferred_missing]

    existing_total = len(existing_val) + len(existing_con) + len(existing_acc)
    remaining_cap = max(0, MAX_SUGGESTED_RULES - existing_total)

    # Deduplicate existing omissions by canonical signature label, and consistently gate omitted unrequested email checks.
    deduped_existing_omitted: list[Any] = []
    seen_omitted_labels: set[str] = set()
    existing_omitted_labels: set[str] = set()
    for om in draft.omitted_rules:
        if om.signature_label in seen_omitted_labels:
            continue
        if (
            om.rule_group == "validity_checks"
            and om.signature_label.startswith("validity:")
            and om.signature_label.endswith(":email")
        ):
            col_name = om.signature_label[len("validity:") : -len(":email")]
            if not _has_explicit_unconditional_validity_req(col_name, ValidityFormatEnum.email, req_report):
                if is_validity_conditionally_guarded(col_name, ValidityFormatEnum.email, cond_targets, req_report):
                    post_excluded.append(
                        excluded_cls(
                            "validity_checks",
                            "conditional_unvalidated_scope",
                            (
                                f"Excluded {om.signature_label}: scoped by a conditional instruction; "
                                "cannot enforce unconditionally without an independent unconditional requirement."
                            ),
                            om.signature_label,
                        )
                    )
                    seen_omitted_labels.add(om.signature_label)
                    continue
                if col_name in df.columns:
                    qualifies, matched, populated = has_strong_email_evidence(df[col_name])
                    if not qualifies:
                        post_excluded.append(
                            excluded_cls(
                                "validity_checks",
                                "insufficient_email_evidence",
                                (
                                    f"Excluded {om.signature_label}: unrequested email check did not meet local evidence threshold "
                                    f"({matched}/{populated}, {_fmt_pct(matched, populated)}; "
                                    "requires >=5 populated and >=80% matching scorer regex)."
                                ),
                                om.signature_label,
                            )
                        )
                        seen_omitted_labels.add(om.signature_label)
                        continue
        seen_omitted_labels.add(om.signature_label)
        existing_omitted_labels.add(om.signature_label)
        deduped_existing_omitted.append(om)

    to_add: list[TechnicalFormatCandidate] = []
    new_omitted: list[Any] = []
    omitted_cands_by_label: dict[str, TechnicalFormatCandidate] = {}
    derived_corrections: list[Any] = []
    retained_auto = False

    def _record_omission(cand: TechnicalFormatCandidate, message: str) -> None:
        lbl = f"validity:{cand.column}:{cand.expected_format.value}"
        omitted_cands_by_label[lbl] = cand
        if lbl in seen_omitted_labels:
            return
        seen_omitted_labels.add(lbl)
        new_omitted.append(excluded_cls("validity_checks", "capped_limit_12", message, lbl))

    if enabled_val:
        # Prioritize explicit requirements across the entire candidate pool: displace optional
        # (non-explicit) model validity checks when the cap is full, never evicting accepted requirements.
        if len(explicit_missing) > remaining_cap:
            evictable_indices = [
                idx
                for idx, r in enumerate(existing_val)
                if r.enabled and not _rule_is_explicitly_authorized(r, req_report)
            ]
            need_evict = min(len(explicit_missing) - remaining_cap, len(evictable_indices))
            if need_evict > 0:
                evict_set = set(evictable_indices[-need_evict:])
                kept_existing_val: list[ValidityRule] = []
                for idx, r in enumerate(existing_val):
                    if idx in evict_set:
                        lbl = rule_label("validity_checks", r)
                        if lbl not in seen_omitted_labels:
                            seen_omitted_labels.add(lbl)
                            new_omitted.append(
                                excluded_cls(
                                    "validity_checks",
                                    "capped_limit_12",
                                    (
                                        f"Omitted optional {lbl} to prioritize explicit technical requirement(s) "
                                        f"under the {MAX_SUGGESTED_RULES}-rule cap."
                                    ),
                                    lbl,
                                )
                            )
                        derived_corrections.append(
                            correction_cls(
                                action="displaced_optional_check",
                                code="prioritized_explicit_requirement",
                                rule_id=r.id,
                                dimension="validity",
                                message=(
                                    f"Displaced optional {lbl} to prioritize an explicit technical requirement "
                                    f"under the {MAX_SUGGESTED_RULES}-rule cap."
                                ),
                            )
                        )
                    else:
                        kept_existing_val.append(r)
                existing_val = kept_existing_val
                remaining_cap += need_evict
        to_add = prioritized_missing[:remaining_cap]
        overflow = prioritized_missing[remaining_cap:]
        for cand in overflow:
            lbl = f"validity:{cand.column}:{cand.expected_format.value}"
            _record_omission(
                cand,
                f"Omitted DataQ-derived {lbl} because the draft reached the {MAX_SUGGESTED_RULES}-rule cap.",
            )
    else:
        # Use the actual scorer resolver so mixed text-inferred numeric/datetime columns
        # are never mistakenly assumed to be covered by implicit automatic mode.
        implicit_resolved = resolve_validity_checks(
            profile,
            SuggestedRules(validity_checks=[]),
        )
        active_implicit_keys = {
            (r.column, r.expected_format) for r in implicit_resolved
        }
        auto_eligible = [
            c for c in missing if (c.column, c.expected_format) in active_implicit_keys
        ]
        extra_new = [
            c for c in prioritized_missing if (c.column, c.expected_format) not in active_implicit_keys
        ]
        if not extra_new:
            # Automatic numeric/datetime mode already covers every eligible technical check.
            to_add = []
        elif len(auto_eligible) < remaining_cap:
            # Preserve the entire previously operative eligible technical set inside the cap;
            # explicit requirements in extra_new win remaining slots ahead of optional extras.
            extra_slots = remaining_cap - len(auto_eligible)
            chosen_keys = {
                (c.column, c.expected_format)
                for c in (*auto_eligible, *extra_new[:extra_slots])
            }
            to_add = [c for c in missing if (c.column, c.expected_format) in chosen_keys]
            for cand in extra_new[extra_slots:]:
                lbl = f"validity:{cand.column}:{cand.expected_format.value}"
                _record_omission(
                    cand,
                    f"Omitted DataQ-derived {lbl} because the draft reached the {MAX_SUGGESTED_RULES}-rule cap after preserving automatic checks.",
                )
        else:
            # Adding the first explicit validity rule would exceed the 12-rule cap and drop
            # previously operative automatic checks: retain automatic mode and record unmet extras once.
            retained_auto = True
            to_add = []
            for cand in extra_new:
                lbl = f"validity:{cand.column}:{cand.expected_format.value}"
                _record_omission(
                    cand,
                    (
                        f"Omitted DataQ-derived {lbl}: retained automatic numeric/datetime checks because "
                        f"adding an explicit validity check would exceed the {MAX_SUGGESTED_RULES}-rule cap "
                        f"({len(auto_eligible)} eligible automatic check(s), {remaining_cap} slot(s) remaining)."
                    ),
                )

    derived_infos: dict[str, TechnicalFormatCandidate] = {}
    added_by_label: dict[str, tuple[str, TechnicalFormatCandidate]] = {}
    added_rules: list[ValidityRule] = []
    for cand in to_add:
        sig = ("validity_checks", cand.column, cand.expected_format.value)
        rule_id = _allocate_unique_id("validity_checks", sig, used_ids)
        seen_sigs.add(sig)
        new_rule = ValidityRule(
            id=rule_id,
            enabled=True,
            column=cand.column,
            expected_format=cand.expected_format,
            description=f"DataQ-derived {cand.expected_format.value} check for '{cand.column}'.",
        )
        added_rules.append(new_rule)
        derived_infos[rule_id] = cand
        lbl = f"validity:{cand.column}:{cand.expected_format.value}"
        added_by_label[lbl] = (rule_id, cand)
        is_exp = _has_explicit_unconditional_validity_req(cand.column, cand.expected_format, req_report)
        if cand.source_kind == "email_pattern":
            ev_pct = _fmt_pct(cand.matched_count, cand.populated_count)
            msg = (
                f"Added DataQ-derived email check for '{cand.column}' "
                f"({'explicit stated requirement; ' if is_exp else ''}"
                f"local value-pattern evidence: {cand.matched_count}/{cand.populated_count}, {ev_pct}; "
                "conservative threshold >=5 populated and >=80% match)."
            )
        elif cand.source_kind == "explicit_requirement" and cand.expected_format == ValidityFormatEnum.email:
            ev_pct = _fmt_pct(cand.matched_count, cand.populated_count)
            msg = (
                f"Added DataQ-derived email check for '{cand.column}' "
                f"(explicit stated requirement; completed independently of optional inference threshold; "
                f"local matches: {cand.matched_count}/{cand.populated_count}, {ev_pct})."
            )
        else:
            msg = (
                f"Added DataQ-derived {cand.expected_format.value} check for '{cand.column}' "
                f"({'explicit stated requirement; ' if is_exp else ''}"
                f"verified profile type '{cand.inferred_type}')."
            )
        derived_corrections.append(
            correction_cls(
                action="derived_technical_check",
                code="derived_technical_check",
                rule_id=rule_id,
                dimension="validity",
                message=msg,
            )
        )

    # Reconcile prior header-based unrequested_email_format exclusions against final selection & local evidence.
    final_excluded_list: list[Any] = []
    reconciliation_corrections: list[Any] = []
    for ex in post_excluded:
        if ex.reason_code == "unrequested_email_format" and ex.signature_label in added_by_label:
            r_id, cand = added_by_label[ex.signature_label]
            ev_pct = _fmt_pct(cand.matched_count, cand.populated_count)
            reconciliation_corrections.append(
                correction_cls(
                    action="reconciled_exclusion",
                    code="derived_email_reconciled",
                    rule_id=r_id,
                    dimension="validity",
                    message=(
                        f"Reconciled prior header-based exclusion '{ex.signature_label}' "
                        f"(unrequested_email_format): enabled as DataQ-derived email check after meeting "
                        f"local value-pattern evidence ({cand.matched_count}/{cand.populated_count}, {ev_pct}; "
                        "threshold >=5 populated and >=80% match)."
                    ),
                )
            )
            continue
        if ex.reason_code == "unrequested_email_format" and ex.signature_label in omitted_cands_by_label:
            cand = omitted_cands_by_label[ex.signature_label]
            ev_pct = _fmt_pct(cand.matched_count, cand.populated_count)
            reconciliation_corrections.append(
                correction_cls(
                    action="reconciled_exclusion",
                    code="derived_email_reconciled",
                    dimension="validity",
                    message=(
                        f"Reconciled prior header-based exclusion '{ex.signature_label}' "
                        f"(unrequested_email_format): met local email pattern evidence "
                        f"({cand.matched_count}/{cand.populated_count}, {ev_pct}) but omitted at the "
                        f"{MAX_SUGGESTED_RULES}-rule cap."
                    ),
                )
            )
            continue
        if ex.reason_code == "unrequested_email_format" and ex.signature_label.startswith("validity:") and ex.signature_label.endswith(":email"):
            col_name = ex.signature_label[len("validity:") : -len(":email")]
            if col_name in df.columns:
                _q, matched, populated = has_strong_email_evidence(df[col_name])
                if is_validity_conditionally_guarded(col_name, ValidityFormatEnum.email, cond_targets, req_report):
                    final_excluded_list.append(
                        excluded_cls(
                            "validity_checks",
                            "conditional_unvalidated_scope",
                            (
                                f"Excluded {ex.signature_label}: scoped by a conditional instruction; "
                                "cannot enforce unconditionally without an independent unconditional requirement."
                            ),
                            ex.signature_label,
                        )
                    )
                    continue
                if not _q:
                    final_excluded_list.append(
                        excluded_cls(
                            "validity_checks",
                            "insufficient_email_evidence",
                            (
                                f"Excluded {ex.signature_label}: unrequested email check did not meet local evidence threshold "
                                f"({matched}/{populated}, {_fmt_pct(matched, populated)}; "
                                "requires >=5 populated and >=80% matching scorer regex)."
                            ),
                            ex.signature_label,
                        )
                    )
                    continue
        final_excluded_list.append(ex)

    final_excluded = tuple(final_excluded_list)
    completed_rules = SuggestedRules(
        validity_checks=[*existing_val, *added_rules],
        consistency_rules=existing_con,
        accuracy_rules=existing_acc,
    )

    # Reconcile omissions against the final enabled selection by canonical identity so no enabled rule is also omitted.
    final_enabled_id_by_label: dict[str, str] = {}
    for grp_name in ("validity_checks", "consistency_rules", "accuracy_rules"):
        for r in getattr(completed_rules, grp_name):
            if not r.enabled:
                continue
            final_enabled_id_by_label[rule_label(grp_name, r)] = r.id
            if grp_name == "consistency_rules":
                rev_lbl = f"consistency:{r.right_col}{inverse_operator(r.operator).value}{r.left_col}"
                final_enabled_id_by_label[rev_lbl] = r.id

    reconciled_omitted: list[Any] = []
    seen_final_omitted: set[str] = set()
    restoration_corrections: list[Any] = []
    for om in (*deduped_existing_omitted, *new_omitted):
        if om.signature_label in final_enabled_id_by_label:
            if om.signature_label in existing_omitted_labels:
                restoration_corrections.append(
                    correction_cls(
                        action="restored_omitted_check",
                        code="restored_omitted_check",
                        rule_id=final_enabled_id_by_label[om.signature_label],
                        dimension="validity" if om.rule_group == "validity_checks" else None,
                        message=(
                            f"Restored previously omitted {om.signature_label} into the final selection "
                            "after post-acceptance filtering freed a rule-cap slot."
                        ),
                    )
                )
            continue
        if om.signature_label in seen_final_omitted:
            continue
        seen_final_omitted.add(om.signature_label)
        reconciled_omitted.append(om)
    merged_omitted = tuple(reconciled_omitted)

    final_cap_corrections: list[Any] = []
    if merged_omitted:
        if retained_auto and len(merged_omitted) == len(new_omitted):
            final_cap_corrections.append(
                correction_cls(
                    action="retained_implicit_validity",
                    code="rule_cap_exceeded",
                    dimension="validity",
                    message=(
                        f"Retained automatic numeric/datetime validity mode and omitted {len(merged_omitted)} "
                        f"DataQ-derived check(s) to avoid losing coverage under the {MAX_SUGGESTED_RULES}-rule cap."
                    ),
                )
            )
        else:
            om_dim = "validity" if all(o.rule_group == "validity_checks" for o in merged_omitted) else None
            final_cap_corrections.append(
                correction_cls(
                    action="capped_rules",
                    code="rule_cap_exceeded",
                    dimension=om_dim,
                    message=(
                        f"Omitted {len(merged_omitted)} lower-priority or derived rule(s) "
                        f"beyond the {MAX_SUGGESTED_RULES}-rule limit."
                    ),
                )
            )

    reverified = reverify_fn(
        df,
        profile,
        questionnaire,
        completed_rules,
        draft.raw_weights,
        requirements=req_report,
        omitted_rules=merged_omitted,
    )
    if reverified.weight_report.normalized_weights is None or not reverified.weight_report.is_usable:
        raise OfflineSelectionError(
            "no_usable_weight",
            "No usable dimension weight remained after post-acceptance verification.",
        )

    has_useful_checks = (
        any(
            r.enabled
            for grp in (
                reverified.suggested_rules.validity_checks,
                reverified.suggested_rules.consistency_rules,
                reverified.suggested_rules.accuracy_rules,
            )
            for r in grp
        )
        or bool(reverified.implicit_validity_active and reverified.resolved_validity_checks)
        or any(item.status == "covered_builtin" for item in reverified.coverage)
    )
    if not has_useful_checks and (reverified.executable_total_count > 0 or final_excluded):
        raise OfflineSelectionError(
            "draft_exhausted",
            "No usable checks remained after post-acceptance verification.",
        )

    grounded_rules = SuggestedRules(
        validity_checks=[
            r.model_copy(
                update={
                    "description": _grounded_rule_description(
                        "validity_checks",
                        r,
                        derived_info=derived_infos.get(r.id),
                    )
                }
            )
            for r in reverified.suggested_rules.validity_checks
        ],
        consistency_rules=[
            r.model_copy(
                update={
                    "description": _grounded_rule_description("consistency_rules", r)
                }
            )
            for r in reverified.suggested_rules.consistency_rules
        ],
        accuracy_rules=[
            r.model_copy(
                update={
                    "description": _grounded_rule_description("accuracy_rules", r)
                }
            )
            for r in reverified.suggested_rules.accuracy_rules
        ],
    )

    strategy, rationales = _build_grounded_explanations(
        df,
        profile,
        questionnaire,
        grounded_rules,
        reverified,
        derived_infos,
        final_excluded,
        merged_omitted,
    )

    # Preserve genuine non-weight, non-superseded-cap model corrections and replace recomputed ones.
    preserved_corrections = [
        c
        for c in draft.corrections
        if c.action not in _WEIGHT_CORRECTION_ACTIONS
        and c.code not in _WEIGHT_CORRECTION_CODES
        and c.code != "rule_cap_exceeded"
        and c.action not in ("capped_rules", "retained_implicit_validity")
    ]
    merged_corrections = tuple(
        [
            *preserved_corrections,
            *post_filter_corrections,
            *derived_corrections,
            *restoration_corrections,
            *final_cap_corrections,
            *reconciliation_corrections,
            *reverified.corrections,
        ]
    )

    # Preserve genuine verify_blueprint-only issues (e.g. contradictions, unit conflicts, excluded direction warnings)
    preserved_issues = [
        i
        for i in draft.unresolved_issues
        if i.code not in _RECOMPUTED_ISSUE_CODES
        and not (i.code == "suspect_comparison_direction" and not i.message.startswith("Excluded "))
    ]
    seen_issue_keys: set[tuple[str, str | None, str]] = set()
    merged_issues_list: list[Any] = []
    for iss in (*preserved_issues, *reverified.unresolved_issues):
        key = (iss.code, iss.column, iss.message)
        if key not in seen_issue_keys:
            seen_issue_keys.add(key)
            merged_issues_list.append(iss)
    merged_issues = tuple(merged_issues_list)

    # Update final_status truthfully while preserving original attempt records verbatim
    has_gaps = (
        bool(reverified.repair_codes)
        or any(i.severity == "error" for i in merged_issues)
        or (reverified.executable_covered_count < reverified.executable_total_count)
    )
    if draft.attempts.used_attempt == 2:
        new_status = "accepted_after_retry_with_gaps" if has_gaps else "accepted_after_retry"
    elif has_gaps:
        new_status = "accepted_with_gaps"
    elif merged_corrections or final_excluded or merged_omitted:
        new_status = "accepted_with_corrections"
    else:
        new_status = "accepted"

    updated_attempts = attempts_cls(
        first_attempt=draft.attempts.first_attempt,
        second_attempt=draft.attempts.second_attempt,
        final_status=new_status,
        retry_count=draft.attempts.retry_count,
        used_attempt=draft.attempts.used_attempt,
        total_elapsed_s=draft.attempts.total_elapsed_s,
        correction_codes_sent=draft.attempts.correction_codes_sent,
    )

    return draft_cls(
        suggested_rules=grounded_rules,
        weights=reverified.weight_report.normalized_weights,
        raw_weights=reverified.weight_report.raw_weights,
        overall_strategy=strategy,
        dimension_rationales=rationales,
        requirements=draft.requirements,
        coverage=reverified.coverage,
        previews=reverified.previews,
        resolved_validity_checks=reverified.resolved_validity_checks,
        implicit_validity_active=reverified.implicit_validity_active,
        displaced_implicit_checks=reverified.displaced_implicit_checks,
        corrections=merged_corrections,
        excluded_rules=final_excluded,
        omitted_rules=merged_omitted,
        unresolved_issues=merged_issues,
        weight_report=reverified.weight_report,
        provenance=draft.provenance,
        attempts=updated_attempts,
    )
