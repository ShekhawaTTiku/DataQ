"""Conservative, independent requirement extraction from DataQ metadata and questionnaire.

Derives explicit rules, built-ins, exceptions, ambiguities, conditionals, and
unsupported or uncovered clauses solely from the selected sheet's column
profile and validated ``ContextQuestionnaire``. Never reads model prose,
imports benchmark modules, dispatches on dataset names, or guesses ambiguous
columns, keys, bounds, lists, units, or relationships.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from backend.schemas import (
    ComparisonOperatorEnum,
    ContextQuestionnaire,
    FreshnessOptionEnum,
    ValidityFormatEnum,
)

RequirementKind = Literal[
    "unique_key",
    "timeliness_freshness",
    "validity",
    "consistency",
    "accuracy_range",
    "accuracy_list",
    "forbidden_comparison",
    "allow_negative",
    "no_upper_bound",
    "no_lower_bound",
    "no_allowed_list",
    "optional_blank",
    "conditional",
    "negation",
    "ambiguous",
    "unsupported",
    "contradiction",
    "uncovered_clause",
]

RequirementSource = Literal["questionnaire", "notes", "purpose"]

_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "of",
        "for",
        "to",
        "in",
        "is",
        "are",
        "be",
        "must",
        "should",
        "shall",
        "need",
        "needs",
        "need_to",
        "have",
        "has",
        "each",
        "all",
        "every",
        "valid",
        "validate",
        "verify",
        "check",
        "ensure",
        "keep",
        "only",
        "please",
        "field",
        "column",
        "value",
        "values",
        "record",
        "records",
        "entry",
        "entries",
        "date",
        "dates",
        "time",
        "timestamp",
        "timestamps",
        "unit",
        "units",
        "number",
        "numbers",
        "total",
        "customer",
        "ticket",
    }
)

_UNIT_SUFFIX_RE = re.compile(r"\s*\([^)]{1,24}\)\s*$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?:\r?\n|;|(?<!\d)\.(?!\d)|\.(?=\s|$))")
_NUMBER_TOKEN = r"[-+]?\d+(?:\.\d+)?"

_SYMBOLIC_OP_MAP: dict[str, ComparisonOperatorEnum] = {
    "<=": ComparisonOperatorEnum.le,
    "≤": ComparisonOperatorEnum.le,
    "<": ComparisonOperatorEnum.lt,
    ">=": ComparisonOperatorEnum.ge,
    "≥": ComparisonOperatorEnum.ge,
    ">": ComparisonOperatorEnum.gt,
    "==": ComparisonOperatorEnum.eq,
    "=": ComparisonOperatorEnum.eq,
    "!=": ComparisonOperatorEnum.ne,
    "≠": ComparisonOperatorEnum.ne,
}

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

_NATURAL_OP_PATTERNS: tuple[tuple[re.Pattern[str], ComparisonOperatorEnum], ...] = (
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:on\s+or\s+after|at\s+least|not\s+before|no\s+earlier\s+than|greater\s+than\s+or\s+equal\s+to)\b", re.I), ComparisonOperatorEnum.ge),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:on\s+or\s+before|at\s+most|not\s+after|no\s+later\s+than|less\s+than\s+or\s+equal\s+to)\b", re.I), ComparisonOperatorEnum.le),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:strictly\s+after|later\s+than|after|strictly\s+greater\s+than|greater\s+than)\b", re.I), ComparisonOperatorEnum.gt),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:strictly\s+before|earlier\s+than|before|strictly\s+less\s+than|less\s+than)\b", re.I), ComparisonOperatorEnum.lt),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:not\s+equal\s+to|different\s+from|differ\s+from)\b", re.I), ComparisonOperatorEnum.ne),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:equal\s+to|equals|match(?:es)?)\b", re.I), ComparisonOperatorEnum.eq),
)

_CONDITIONAL_RE = re.compile(
    r"^\s*(?:if|when|whenever|unless|provided\s+that|for\s+(?:only|completed|closed|active|open|cancelled|pending)\b)\b"
    r"|\bif\b.+\b(?:then|must|should|shall)\b"
    r"|\bonly\s+(?:if|when|for|after)\b",
    re.I,
)

_FORBIDDEN_COMP_PATTERNS = (
    re.compile(r"\b(.+?)\s+(?:can|may)\s+be\s+(?:below\s+or\s+above|above\s+or\s+below|less\s+or\s+greater|greater\s+or\s+less|before\s+or\s+after|after\s+or\s+before|lower\s+or\s+higher|higher\s+or\s+lower|either\s+above\s+or\s+below|either\s+below\s+or\s+above)\s+(?:the\s+)?(.+?)$", re.I),
    re.compile(r"\bdo\s+not\s+compare\s+(.+?)\s+(?:and|with|to|against|vs\.?)\s+(.+?)$", re.I),
    re.compile(r"\bno\s+(?:ordering|comparison)\s+(?:constraint|rule|relationship)\s+between\s+(.+?)\s+and\s+(.+?)$", re.I),
)

_ALLOW_NEGATIVE_RE = re.compile(
    r"\bsigned\s+(?:entries|values|amounts|postings|numbers)\s+(?:may|can|are)\s+(?:be\s+)?(?:legitimate|valid|allowed|permitted|expected)\b"
    r"|\b(?:negative|signed)\s+(?:values|amounts|entries|numbers|postings)\s+(?:are|may\s+be|can\s+be)\s+(?:allowed|permitted|valid|legitimate|ok|okay|expected)\b"
    r"|\b(?:may|can)\s+be\s+negative\b"
    r"|\ballow\s+(?:negative|signed)\b",
    re.I,
)

_NO_UPPER_BOUND_RE = re.compile(
    r"\bno\s+(?:approved\s+|fixed\s+|known\s+|explicit\s+|hard\s+)?(?:upper\s+(?:limit|bound)|max(?:imum)?(?:\s+(?:limit|bound|value))?)\b"
    r"|\bdo\s+not\s+(?:invent|add|set|assume)\s+(?:an?\s+)?(?:upper\s+(?:limit|bound)|max(?:imum)?)\b",
    re.I,
)

_NO_LOWER_BOUND_RE = re.compile(
    r"\bno\s+(?:approved\s+|fixed\s+|known\s+|explicit\s+|hard\s+)?(?:lower\s+(?:limit|bound)|min(?:imum)?(?:\s+(?:limit|bound|value))?)\b"
    r"|\bdo\s+not\s+(?:invent|add|set|assume)\s+(?:an?\s+)?(?:lower\s+(?:limit|bound)|min(?:imum)?)\b",
    re.I,
)

_NO_ALLOWED_LIST_RE = re.compile(
    r"\bdo\s+not\s+(?:invent|add|set|assume)\s+(?:an?\s+)?(?:allowed\s+(?:list|values)|allowlist|enum)\b"
    r"|\bno\s+(?:approved|fixed|known)\s+(?:allowed\s+(?:list|values)|allowlist)\b",
    re.I,
)

_OPTIONAL_BLANK_RE = re.compile(
    r"\b(?:may|can)\s+(?:lack|be\s+(?:blank|empty|null|missing|omitted|na|n/a))\b"
    r"|\boptional(?:ly)?\s+(?:blank|empty|null|missing)\b"
    r"|\b(?:are|is)\s+optional\b",
    re.I,
)

_UNSUPPORTED_HINTS_RE = re.compile(
    r"\b(?:regex|pattern|format\s+like|starts\s+with|ends\s+with|length\s+of|characters?\s+long|digits?\s+long|"
    r"sum\s+of|plus|minus|times|divided\s+by|multiplied\s+by|equals\s+the\s+sum|average|mean|median|percentile|"
    r"within\s+\d+\s+(?:day|hour|minute|week|month|year)s?\s+of|foreign\s+key|lookup|reference\s+table|"
    r"unique\s+combination|composite\s+key|cross[- ]?table|across\s+sheets|currency\s+conversion|timezone\s+conversion)\b",
    re.I,
)

_SYMBOLIC_RANGE_DOUBLE_RE = re.compile(
    rf"^\s*({_NUMBER_TOKEN})\s*(<=|<)\s*([A-Za-z0-9_ ()/-]+?)\s*(<=|<)\s*({_NUMBER_TOKEN})\s*$"
)
_SYMBOLIC_RANGE_SINGLE_RE = re.compile(
    rf"^\s*([A-Za-z0-9_ ()/-]+?)\s*(<=|≤|>=|≥|<|>|==|=|!=|≠)\s*({_NUMBER_TOKEN})\s*$"
)
_SYMBOLIC_COMP_RE = re.compile(
    r"^\s*([^<>=!≤≥≠]+?)\s*(<=|≤|>=|≥|<|>|==|=|!=|≠)\s*([^<>=!≤≥≠]+?)\s*$"
)

_BETWEEN_RE = re.compile(
    rf"^(.+?)\s+(?:must|should|shall)?\s*(?:be\s+)?(?:is\s+|are\s+)?(?:in\s+(?:the\s+)?range\s+|between\s+|from\s+)?({_NUMBER_TOKEN})\s+(?:to|and|through|-|–|—)\s+({_NUMBER_TOKEN})(?:\s+inclusive)?$",
    re.I,
)
_AT_LEAST_MOST_RE = re.compile(
    rf"^(.+?)\s+(?:must|should|shall)?\s*(?:be\s+)?at\s+least\s+({_NUMBER_TOKEN})\s+and\s+at\s+most\s+({_NUMBER_TOKEN})(?:\s+inclusive)?$",
    re.I,
)
_SINGLE_BOUND_RE = re.compile(
    rf"^(.+?)\s+(?:must|should|shall)?\s*(?:be\s+)?(at\s+least|no\s+less\s+than|at\s+most|no\s+more\s+than|greater\s+than\s+or\s+equal\s+to|less\s+than\s+or\s+equal\s+to|greater\s+than|less\s+than|more\s+than|above|below|under|over)\s+({_NUMBER_TOKEN})(?:\s+inclusive)?$",
    re.I,
)

_ALLOWED_LIST_PATTERNS = (
    re.compile(r"^(.+?)\s+(?:must|should|shall)?\s*(?:be\s+)?(?:one\s+of|in|restricted\s+to|limited\s+to|allowed\s+values?\s*[:=]?)\s*(?:\[|\(|\{)?(.+?)(?:\]|\)|\})?$", re.I),
    re.compile(r"^(.+?)\s+(?:must|should|shall)\s+be\s+(.+)$", re.I),
    re.compile(r"^allowed\s+(?:values|list)\s+(?:for|of)\s+(.+?)\s*[:=]\s*(?:\[|\(|\{)?(.+?)(?:\]|\)|\})?$", re.I),
)

_NON_NEG_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:each\s+)?(?:be\s+)?|(?:must|should|shall)\s+not\s+be\s+negative|(?:can|cannot)(?:'t)?\s+be\s+negative|is\s+|are\s+)?\s*(non[- ]?negative|zero\s+or\s+(?:more|greater|positive)|>=?\s*0(?:\.0+)?)$",
    re.I,
)
_POSITIVE_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:each\s+)?(?:be\s+)?|is\s+|are\s+)?\s*(strictly\s+positive|positive|>\s*0(?:\.0+)?)$",
    re.I,
)
_MUST_NOT_BE_NEGATIVE_RE = re.compile(
    r"^(.+?)\s+(?:must\s+not|cannot|can't|should\s+not|shall\s+not)\s+be\s+(?:negative|below\s+zero|less\s+than\s+0(?:\.0+)?)$",
    re.I,
)
_MUST_NOT_BE_BLANK_RE = re.compile(
    r"^(.+?)\s+(?:must\s+not|cannot|can't|should\s+not|shall\s+not)\s+be\s+(?:blank|empty|null|missing)$",
    re.I,
)
_MUST_NOT_BE_ZERO_RE = re.compile(
    r"^(.+?)\s+(?:must\s+not|cannot|can't|should\s+not|shall\s+not)\s+be\s+(?:zero|0(?:\.0+)?)$",
    re.I,
)
_EMAIL_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+|contain\s+)?(?:a\s+)?valid\s+email(?:\s+address(?:es)?)?|is\s+(?:a\s+)?valid\s+email|valid\s+email)$",
    re.I,
)
_DATETIME_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+|contain\s+)?(?:a\s+)?valid\s+(?:date(?:time)?|timestamp)(?:s)?|is\s+(?:a\s+)?valid\s+(?:date(?:time)?|timestamp)|valid\s+(?:date(?:time)?|timestamp))$",
    re.I,
)
_BOOLEAN_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+)?(?:a\s+)?(?:valid\s+)?bool(?:ean)?(?:\s+flag)?s?|is\s+(?:a\s+)?bool(?:ean)?)$",
    re.I,
)
_NUMERIC_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+)?(?:a\s+)?(?:valid\s+)?(?:numeric|number)s?|is\s+(?:a\s+)?(?:numeric|number))$",
    re.I,
)
_NON_EMPTY_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+)?(?:non[- ]?empty(?:\s+string)?|populated)|is\s+non[- ]?empty)$",
    re.I,
)
_VALIDATE_PREFIX_RE = re.compile(r"^(?:validate|verify|check|ensure(?:\s+valid)?)\s+(?:the\s+|that\s+)?(.+)$", re.I)
_UNIQUE_RE = re.compile(r"^(.+?)\s+(?:must|should|shall)\s+(?:be|remain)\s+unique$", re.I)
_EXCLUDE_RE = re.compile(r"\b(?:exclude|ignore|omit|skip|drop|do\s+not\s+allow|disallow|forbid)\b", re.I)
_SYNONYM_MAP: dict[str, tuple[str, ...]] = {
    "shipping": ("ship", "shipped"),
    "ship": ("shipping", "shipped"),
    "purchase": ("purchased", "buy"),
    "email": ("e-mail", "mail"),
    "timestamp": ("datetime", "date", "time"),
    "datetime": ("timestamp", "date"),
    "rating": ("ratings", "score"),
    "ratings": ("rating", "score"),
    "resolution": ("resolved",),
    "verification": ("verified",),
    "survey": ("survey",),
    "status": ("state",),
    "amount": ("amt",),
    "price": ("unit_price",),
}

__all__ = [
    "ColumnMatch",
    "ExtractedRequirement",
    "RequirementKind",
    "RequirementReport",
    "extract_requirements",
    "match_column_reference",
]


@dataclass(frozen=True, slots=True)
class ColumnMatch:
    """Result of resolving a text phrase against exact profile column names."""

    status: Literal["matched", "ambiguous", "unmatched"]
    column: str | None = None
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtractedRequirement:
    """A single conservatively derived requirement, exception, or gap."""

    req_id: str
    kind: RequirementKind
    source: RequirementSource
    clause_index: int
    executable: bool
    summary: str
    column: str | None = None
    expected_format: ValidityFormatEnum | None = None
    left_col: str | None = None
    operator: ComparisonOperatorEnum | None = None
    right_col: str | None = None
    min_val: float | None = None
    max_val: float | None = None
    allowed_values: tuple[str, ...] | None = None
    forbidden_pair: tuple[str, str] | None = None
    ambiguous_candidates: tuple[str, ...] = ()
    detail_code: str | None = None
    freshness: FreshnessOptionEnum | None = None


@dataclass(frozen=True, slots=True)
class RequirementReport:
    """Complete independent requirement extraction for a profile and questionnaire."""

    requirements: tuple[ExtractedRequirement, ...]
    forbidden_pairs: frozenset[tuple[str, str]]
    allow_negative_global: bool
    allow_negative_columns: frozenset[str]
    no_upper_bound_global: bool
    no_upper_bound_columns: frozenset[str]
    no_lower_bound_global: bool
    no_lower_bound_columns: frozenset[str]
    optional_blank_columns: frozenset[str]
    has_optional_blank_global: bool
    contradictions: tuple[str, ...]


def _normalize_text(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", text.lower()).strip()


def _normalize_no_unit(text: str) -> str:
    return _normalize_text(_UNIT_SUFFIX_RE.sub("", text))


def _tokenize_core(text: str) -> tuple[str, ...]:
    tokens = [t for t in _normalize_no_unit(text).split() if t]
    core = [t for t in tokens if t not in _STOP_WORDS]
    return tuple(core)


def _singularize(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _clean_ref_phrase(phrase: str) -> str:
    cleaned = phrase.strip().strip("`'\"[](){}")
    cleaned = re.sub(r"^(?:the|a|an|all|each|every|valid|column|field)\s+", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+(?:column|field|values?|entries?)$", "", cleaned, flags=re.I)
    return cleaned.strip()


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def _parse_finite_float(raw: str) -> float | None:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def match_column_reference(
    phrase: str,
    columns: list[dict[str, Any]],
    *,
    exclude: frozenset[str] = frozenset(),
) -> ColumnMatch:
    """Conservatively match a natural-language phrase to a single column name.

    Returns ``ambiguous`` whenever two or more columns could plausibly match.
    """
    raw = _clean_ref_phrase(phrase)
    if not raw:
        return ColumnMatch("unmatched")

    available = [c for c in columns if c["name"] not in exclude]
    if not available:
        return ColumnMatch("unmatched")

    # 1. Exact string match (case-sensitive, then case-insensitive)
    exact_cs = [c["name"] for c in available if c["name"] == raw]
    if len(exact_cs) == 1:
        return ColumnMatch("matched", exact_cs[0])
    if len(exact_cs) > 1:
        return ColumnMatch("ambiguous", candidates=tuple(exact_cs))

    exact_ci = [c["name"] for c in available if c["name"].strip().casefold() == raw.casefold()]
    if len(exact_ci) == 1:
        return ColumnMatch("matched", exact_ci[0])
    if len(exact_ci) > 1:
        return ColumnMatch("ambiguous", candidates=tuple(exact_ci))

    # 2. Normalized full name match (ignoring separators/case)
    norm_raw = _normalize_text(raw)
    if norm_raw:
        norm_hits = [c["name"] for c in available if _normalize_text(c["name"]) == norm_raw]
        if len(norm_hits) == 1:
            return ColumnMatch("matched", norm_hits[0])
        if len(norm_hits) > 1:
            return ColumnMatch("ambiguous", candidates=tuple(norm_hits))

    # 3. Normalized name without trailing unit parenthetical e.g. "(KW)", "(Days)"
    norm_no_unit = _normalize_no_unit(raw)
    if norm_no_unit:
        unit_hits = [c["name"] for c in available if _normalize_no_unit(c["name"]) == norm_no_unit]
        if len(unit_hits) == 1:
            return ColumnMatch("matched", unit_hits[0])
        if len(unit_hits) > 1:
            return ColumnMatch("ambiguous", candidates=tuple(unit_hits))

    # 4. Token-subset match with strict uniqueness and synonym support
    raw_tokens = tuple(_normalize_no_unit(raw).split())
    if not raw_tokens:
        return ColumnMatch("unmatched")

    raw_singular = [_singularize(t) for t in raw_tokens]
    raw_core = [t for t in raw_singular if t not in _STOP_WORDS]
    if not raw_core:
        # Handle bare "timestamp" / "date" against column names
        if len(raw_singular) == 1 and raw_singular[0] in ("timestamp", "datetime", "date"):
            dt_exact = [
                c["name"]
                for c in available
                if _normalize_no_unit(c["name"]) in ("datetime", "timestamp", "date")
            ]
            if len(dt_exact) == 1:
                return ColumnMatch("matched", dt_exact[0])
            if len(dt_exact) > 1:
                return ColumnMatch("ambiguous", candidates=tuple(dt_exact))
            dt_typed = [c["name"] for c in available if c.get("inferred_type") == "datetime"]
            if len(dt_typed) == 1:
                return ColumnMatch("matched", dt_typed[0])
            if len(dt_typed) > 1:
                return ColumnMatch("ambiguous", candidates=tuple(dt_typed))
        return ColumnMatch("unmatched")

    # Reject overly generic single-token matches if multiple share it
    full_subset_hits: list[tuple[str, int]] = []
    for col in available:
        col_norm_tokens = [_singularize(t) for t in _normalize_no_unit(col["name"]).split()]
        col_token_set = set(col_norm_tokens)
        col_core_set = {t for t in col_token_set if t not in _STOP_WORDS}

        # Every raw token must match either directly or via narrow synonym
        matched_all = True
        for tok in raw_core:
            candidates = {tok, *(_singularize(s) for s in _SYNONYM_MAP.get(tok, ()))}
            if not (candidates & col_token_set):
                matched_all = False
                break
        if matched_all:
            # Score closeness: fewer extra unmatched tokens in column is tighter
            extra = len(col_core_set - set(raw_core))
            full_subset_hits.append((col["name"], extra))

    if not full_subset_hits:
        return ColumnMatch("unmatched")

    if len(full_subset_hits) == 1:
        return ColumnMatch("matched", full_subset_hits[0][0])

    # If one candidate matches all non-unit tokens exactly, prefer it ONLY when unique.
    exact_token_hits = [
        name
        for name, _ in full_subset_hits
        if [_singularize(t) for t in _normalize_no_unit(name).split()] == raw_singular
    ]
    if len(exact_token_hits) == 1:
        return ColumnMatch("matched", exact_token_hits[0])

    return ColumnMatch("ambiguous", candidates=tuple(name for name, _ in full_subset_hits))


def _split_clauses(text: str) -> list[str]:
    if not text or not text.strip():
        return []
    parts = _SENTENCE_SPLIT_RE.split(text)
    clauses: list[str] = []
    for raw in parts:
        cleaned = raw.strip().strip("-*•").strip()
        if cleaned:
            clauses.append(cleaned)
    return clauses


def _split_allowed_values(raw_list: str) -> list[str] | None:
    cleaned = raw_list.strip().strip("[](){}.;")
    if not cleaned:
        return None
    # Strip trailing "inclusive" if someone wrote it by mistake? No, only lists.
    if not any(sep in cleaned for sep in (",", " or ", " OR ", "/", "|")):
        return None
    # Protect trailing ", or " / ", and "
    text = re.sub(r",\s*(?:or|and)\s+", ", ", cleaned, flags=re.I)
    if "," in text:
        segments = [seg.strip() for seg in text.split(",")]
        final: list[str] = []
        for idx, seg in enumerate(segments):
            if idx == len(segments) - 1 and re.search(r"\s+or\s+", seg, flags=re.I):
                final.extend(part.strip() for part in re.split(r"\s+or\s+", seg, flags=re.I))
            else:
                final.append(seg)
    elif "|" in text:
        final = [seg.strip() for seg in text.split("|")]
    else:
        final = [seg.strip() for seg in re.split(r"\s+or\s+", text, flags=re.I)]

    values = [v.strip().strip("'\"`") for v in final if v.strip().strip("'\"`")]
    if len(values) < 2:
        return None
    # Sanity check: reject overly verbose prose mistaken for an enum list
    if any(len(v) > 80 or len(v.split()) > 6 for v in values):
        return None
    # Reject lists that look like "below or above ..."
    if any(v.lower() in ("below", "above", "less", "greater", "before", "after", "negative", "positive") for v in values):
        return None
    # Deduplicate case-insensitively preserving first spelling
    deduped: list[str] = []
    seen: set[str] = set()
    for v in values:
        key = v.strip().lower()
        if key not in seen:
            seen.add(key)
            deduped.append(v.strip())
    return deduped if len(deduped) >= 2 else None


def _split_subject_list(subject: str) -> list[str]:
    """Split 'A and B' or 'A, B and C' column subjects safely."""
    norm = re.sub(r",\s*and\s+", ", ", subject.strip(), flags=re.I)
    if "," in norm:
        parts = [p.strip() for p in norm.split(",") if p.strip()]
    elif re.search(r"\s+and\s+", norm, flags=re.I):
        parts = [p.strip() for p in re.split(r"\s+and\s+", norm, flags=re.I) if p.strip()]
    else:
        parts = [subject.strip()]
    return parts


def _parse_single_bound(phrase: str, num: float) -> tuple[float | None, float | None, str | None]:
    low = phrase.lower().strip()
    if low in ("at least", "no less than", "greater than or equal to"):
        return num, None, None
    if low in ("at most", "no more than", "less than or equal to"):
        return None, num, None
    if low in ("greater than", "more than", "above", "over"):
        return num, None, "strict_lower_bound_unsupported"
    if low in ("less than", "below", "under"):
        return None, num, "strict_upper_bound_unsupported"
    return None, None, "unsupported_bound"


def _detect_mentioned_columns(clause: str, columns: list[dict[str, Any]]) -> list[str]:
    low_clause = _normalize_no_unit(clause)
    if not low_clause:
        return []
    hits: list[str] = []
    clause_tokens = set(_singularize(t) for t in low_clause.split() if t not in _STOP_WORDS)
    for col in columns:
        name = col["name"]
        col_norm = _normalize_no_unit(name)
        if col_norm and re.search(rf"(?<![a-z0-9]){re.escape(col_norm)}(?![a-z0-9])", low_clause):
            hits.append(name)
            continue
        core_tokens = [t for t in (_singularize(x) for x in col_norm.split()) if t not in _STOP_WORDS]
        if core_tokens and all(
            any(c_tok in clause_tokens for c_tok in (tok, *(_singularize(s) for s in _SYNONYM_MAP.get(tok, ()))))
            for tok in core_tokens
        ):
            hits.append(name)
    # Also resolve unambiguous single distinctive tokens mentioned in the clause
    # (e.g. "lack resolution or rating" -> unique column containing that token).
    already = set(hits)
    col_token_map: dict[str, set[str]] = {
        c["name"]: {t for t in (_singularize(x) for x in _normalize_no_unit(c["name"]).split()) if t not in _STOP_WORDS}
        for c in columns
    }
    for tok in sorted(clause_tokens):
        if len(tok) < 4:
            continue
        tok_variants = {tok, *(_singularize(s) for s in _SYNONYM_MAP.get(tok, ()))}
        matches = [name for name, ctoks in col_token_map.items() if ctoks & tok_variants]
        if len(matches) == 1 and matches[0] not in already:
            hits.append(matches[0])
            already.add(matches[0])
    return hits


def _parse_clause(
    clause: str,
    columns: list[dict[str, Any]],
    clause_idx: int,
    source: RequirementSource,
    next_id: Any,
) -> tuple[
    list[ExtractedRequirement],
    list[tuple[str, str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
]:
    reqs: list[ExtractedRequirement] = []
    forbidden_pairs: list[tuple[str, str]] = []
    allow_neg_global = False
    allow_neg_cols: set[str] = set()
    no_upper_global = False
    no_upper_cols: set[str] = set()
    no_lower_global = False
    no_lower_cols: set[str] = set()
    opt_blank_global = False
    opt_blank_cols: set[str] = set()

    # 1. Explicit conditional clauses must NEVER become unconditional requirements
    if _CONDITIONAL_RE.search(clause):
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="conditional",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Conditional rule cannot be represented unconditionally: {clause[:160]}",
                detail_code="conditional_rule",
            )
        )
        return (
            reqs,
            forbidden_pairs,
            (allow_neg_global, allow_neg_cols),
            (no_upper_global, no_upper_cols),
            (no_lower_global, no_lower_cols),
            (opt_blank_global, opt_blank_cols),
        )

    # 2. Explicit forbidden comparisons (e.g. "Stock can be below or above the reorder level")
    for pat in _FORBIDDEN_COMP_PATTERNS:
        m = pat.search(clause)
        if m:
            left_m = match_column_reference(m.group(1), columns)
            right_m = match_column_reference(
                m.group(2),
                columns,
                exclude=frozenset({left_m.column}) if left_m.status == "matched" and left_m.column else frozenset(),
            )
            if left_m.status == "matched" and right_m.status == "matched" and left_m.column and right_m.column:
                if left_m.column != right_m.column:
                    pair = _pair_key(left_m.column, right_m.column)
                    forbidden_pairs.append(pair)
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="forbidden_comparison",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"No ordering constraint between '{pair[0]}' and '{pair[1]}'.",
                            forbidden_pair=pair,
                            detail_code="explicit_no_comparison",
                        )
                    )
                    return (
                        reqs,
                        forbidden_pairs,
                        (allow_neg_global, allow_neg_cols),
                        (no_upper_global, no_upper_cols),
                        (no_lower_global, no_lower_cols),
                        (opt_blank_global, opt_blank_cols),
                    )
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous non-comparison exception: {clause[:160]}",
                    ambiguous_candidates=tuple(dict.fromkeys((*left_m.candidates, *right_m.candidates))),
                    detail_code="ambiguous_exception_columns",
                )
            )
            return (
                reqs,
                forbidden_pairs,
                (allow_neg_global, allow_neg_cols),
                (no_upper_global, no_upper_cols),
                (no_lower_global, no_lower_cols),
                (opt_blank_global, opt_blank_cols),
            )

    # 3. Signed/negative allowed exception
    if _ALLOW_NEGATIVE_RE.search(clause):
        mentioned = _detect_mentioned_columns(clause, columns)
        if mentioned:
            allow_neg_cols.update(mentioned)
        else:
            allow_neg_global = True
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="allow_negative",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="Negative/signed values are explicitly permitted.",
                column=mentioned[0] if len(mentioned) == 1 else None,
                detail_code="allow_negative",
            )
        )
        return (
            reqs,
            forbidden_pairs,
            (allow_neg_global, allow_neg_cols),
            (no_upper_global, no_upper_cols),
            (no_lower_global, no_lower_cols),
            (opt_blank_global, opt_blank_cols),
        )

    # 4. No upper bound / no lower bound / no allowed list exceptions
    if _NO_UPPER_BOUND_RE.search(clause):
        mentioned = _detect_mentioned_columns(clause, columns)
        if mentioned:
            no_upper_cols.update(mentioned)
        else:
            no_upper_global = True
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="no_upper_bound",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="No approved upper bound; do not invent max_val.",
                column=mentioned[0] if len(mentioned) == 1 else None,
                detail_code="no_upper_bound",
            )
        )
        return (
            reqs,
            forbidden_pairs,
            (allow_neg_global, allow_neg_cols),
            (no_upper_global, no_upper_cols),
            (no_lower_global, no_lower_cols),
            (opt_blank_global, opt_blank_cols),
        )

    if _NO_LOWER_BOUND_RE.search(clause):
        mentioned = _detect_mentioned_columns(clause, columns)
        if mentioned:
            no_lower_cols.update(mentioned)
        else:
            no_lower_global = True
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="no_lower_bound",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="No approved lower bound; do not invent min_val.",
                column=mentioned[0] if len(mentioned) == 1 else None,
                detail_code="no_lower_bound",
            )
        )
        return (
            reqs,
            forbidden_pairs,
            (allow_neg_global, allow_neg_cols),
            (no_upper_global, no_upper_cols),
            (no_lower_global, no_lower_cols),
            (opt_blank_global, opt_blank_cols),
        )

    if _NO_ALLOWED_LIST_RE.search(clause):
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="no_allowed_list",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="Do not invent allowed values lists from observations.",
                detail_code="no_allowed_list",
            )
        )
        return (
            reqs,
            forbidden_pairs,
            (allow_neg_global, allow_neg_cols),
            (no_upper_global, no_upper_cols),
            (no_lower_global, no_lower_cols),
            (opt_blank_global, opt_blank_cols),
        )

    # 5. Optional blanks exception
    if _OPTIONAL_BLANK_RE.search(clause):
        mentioned = _detect_mentioned_columns(clause, columns)
        if mentioned:
            opt_blank_cols.update(mentioned)
        else:
            opt_blank_global = True
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="optional_blank",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="Optional blank values explicitly permitted (note: completeness still counts all cells).",
                ambiguous_candidates=tuple(mentioned) if len(mentioned) > 1 else (),
                column=mentioned[0] if len(mentioned) == 1 else None,
                detail_code="optional_blank",
            )
        )
        return (
            reqs,
            forbidden_pairs,
            (allow_neg_global, allow_neg_cols),
            (no_upper_global, no_upper_cols),
            (no_lower_global, no_lower_cols),
            (opt_blank_global, opt_blank_cols),
        )

    # 6. Compound "X and Y" sub-clause splitting (only when NOT a range/list/forbidden sentence)
    sub_clauses = _split_compound_clause(clause)
    if len(sub_clauses) > 1:
        any_parsed = False
        sub_results: list[ExtractedRequirement] = []
        for sub in sub_clauses:
            s_reqs, s_fp, s_an, s_nu, s_nl, s_ob = _parse_atomic_clause(sub, columns, clause_idx, source, next_id)
            if s_reqs and all(r.kind != "uncovered_clause" for r in s_reqs):
                any_parsed = True
            sub_results.extend(s_reqs)
            forbidden_pairs.extend(s_fp)
            allow_neg_global = allow_neg_global or s_an[0]
            allow_neg_cols.update(s_an[1])
            no_upper_global = no_upper_global or s_nu[0]
            no_upper_cols.update(s_nu[1])
            no_lower_global = no_lower_global or s_nl[0]
            no_lower_cols.update(s_nl[1])
            opt_blank_global = opt_blank_global or s_ob[0]
            opt_blank_cols.update(s_ob[1])
        if any_parsed:
            reqs.extend(sub_results)
            return (
                reqs,
                forbidden_pairs,
                (allow_neg_global, allow_neg_cols),
                (no_upper_global, no_upper_cols),
                (no_lower_global, no_lower_cols),
                (opt_blank_global, opt_blank_cols),
            )

    # 7. Atomic clause parse
    a_reqs, a_fp, a_an, a_nu, a_nl, a_ob = _parse_atomic_clause(clause, columns, clause_idx, source, next_id)
    reqs.extend(a_reqs)
    forbidden_pairs.extend(a_fp)
    allow_neg_global = allow_neg_global or a_an[0]
    allow_neg_cols.update(a_an[1])
    no_upper_global = no_upper_global or a_nu[0]
    no_upper_cols.update(a_nu[1])
    no_lower_global = no_lower_global or a_nl[0]
    no_lower_cols.update(a_nl[1])
    opt_blank_global = opt_blank_global or a_ob[0]
    opt_blank_cols.update(a_ob[1])
    return (
        reqs,
        forbidden_pairs,
        (allow_neg_global, allow_neg_cols),
        (no_upper_global, no_upper_cols),
        (no_lower_global, no_lower_cols),
        (opt_blank_global, opt_blank_cols),
    )


def _split_compound_clause(clause: str) -> list[str]:
    # Never split "validate X and Y", "between A and B", "at least A and at most B",
    # "on or after", "must be A, B, or C" lists, or "X and Y must each be non-negative".
    low = clause.lower().strip()
    if _VALIDATE_PREFIX_RE.match(clause.strip()):
        return [clause]
    if any(kw in low for kw in ("between ", "at least", "at most", "must each be", "are each", " or ", ", ")):
        return [clause]
    if not re.search(r"\s+and\s+", clause, re.I):
        return [clause]
    # Split only when the second part itself looks like a standalone constraint
    parts = [p.strip() for p in re.split(r"\s+and\s+", clause, flags=re.I) if p.strip()]
    if len(parts) < 2:
        return [clause]
    constraint_hint = re.compile(
        r"\b(?:positive|non[- ]?negative|numeric|boolean|email|datetime|timestamp|date|unique|inclusive|between|valid|non[- ]?empty)\b|[<>=!≤≥≠]",
        re.I,
    )
    if all(constraint_hint.search(p) for p in parts):
        return parts
    return [clause]


def _parse_atomic_clause(
    clause: str,
    columns: list[dict[str, Any]],
    clause_idx: int,
    source: RequirementSource,
    next_id: Any,
) -> tuple[
    list[ExtractedRequirement],
    list[tuple[str, str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
]:
    reqs: list[ExtractedRequirement] = []
    empty_set: set[str] = set()

    def _ret() -> tuple[
        list[ExtractedRequirement],
        list[tuple[str, str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
    ]:
        return reqs, [], (False, empty_set), (False, empty_set), (False, empty_set), (False, empty_set)

    stripped = clause.strip()

    # Check unsupported hints before trying loose parsers (so e.g. "within 7 days of order_date" is unsupported)
    if _UNSUPPORTED_HINTS_RE.search(stripped):
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="unsupported",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Unsupported constraint type: {stripped[:160]}",
                detail_code="unsupported_expression",
            )
        )
        return _ret()

    # Symbolic double-bounded range: 1 <= col <= 5
    m_dbl = _SYMBOLIC_RANGE_DOUBLE_RE.match(stripped)
    if m_dbl:
        low_num = _parse_finite_float(m_dbl.group(1))
        op1 = m_dbl.group(2)
        col_m = match_column_reference(m_dbl.group(3), columns)
        op2 = m_dbl.group(4)
        high_num = _parse_finite_float(m_dbl.group(5))
        if op1 == "<=" and op2 == "<=" and low_num is not None and high_num is not None:
            if col_m.status == "matched" and col_m.column:
                if low_num > high_num:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="contradiction",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"Impossible range for '{col_m.column}': [{low_num}, {high_num}].",
                            column=col_m.column,
                            detail_code="impossible_range",
                        )
                    )
                else:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="accuracy_range",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{col_m.column}' in [{low_num}, {high_num}].",
                            column=col_m.column,
                            min_val=low_num,
                            max_val=high_num,
                        )
                    )
                return _ret()
            if col_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column for range: {stripped[:160]}",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
                return _ret()
        else:
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="unsupported",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Strict inequality range is not supported by inclusive range rules: {stripped[:160]}",
                    detail_code="strict_range_unsupported",
                )
            )
            return _ret()

    # Symbolic single numeric bound: col >= 0, col > 0, col <= 100
    m_snum = _SYMBOLIC_RANGE_SINGLE_RE.match(stripped)
    if m_snum:
        col_m = match_column_reference(m_snum.group(1), columns)
        op_sym = _SYMBOLIC_OP_MAP[m_snum.group(2)]
        num = _parse_finite_float(m_snum.group(3))
        if col_m.status == "matched" and col_m.column and num is not None:
            col = col_m.column
            if op_sym == ComparisonOperatorEnum.ge and num == 0.0:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="validity",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col}' must be non-negative (>= 0).",
                        column=col,
                        expected_format=ValidityFormatEnum.non_negative,
                    )
                )
            elif op_sym == ComparisonOperatorEnum.gt and num == 0.0:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="validity",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col}' must be positive (> 0).",
                        column=col,
                        expected_format=ValidityFormatEnum.positive,
                    )
                )
            elif op_sym == ComparisonOperatorEnum.ge:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="accuracy_range",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col}' >= {num}.",
                        column=col,
                        min_val=num,
                        max_val=None,
                    )
                )
            elif op_sym == ComparisonOperatorEnum.le:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="accuracy_range",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col}' <= {num}.",
                        column=col,
                        min_val=None,
                        max_val=num,
                    )
                )
            else:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="unsupported",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Constant comparison '{op_sym.value} {num}' not directly supported by inclusive range.",
                        column=col,
                        detail_code="unsupported_constant_operator",
                    )
                )
            return _ret()
        if col_m.status == "ambiguous":
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous column for numeric bound: {stripped[:160]}",
                    ambiguous_candidates=col_m.candidates,
                    detail_code="ambiguous_column",
                )
            )
            return _ret()

    # Symbolic column-to-column comparison: left_col >= right_col
    m_scomp = _SYMBOLIC_COMP_RE.match(stripped)
    if m_scomp:
        op = _SYMBOLIC_OP_MAP[m_scomp.group(2)]
        left_m = match_column_reference(m_scomp.group(1), columns)
        right_m = match_column_reference(
            m_scomp.group(3),
            columns,
            exclude=frozenset({left_m.column}) if left_m.status == "matched" and left_m.column else frozenset(),
        )
        if left_m.status == "matched" and right_m.status == "matched" and left_m.column and right_m.column:
            if left_m.column != right_m.column:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="consistency",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{left_m.column}' {op.value} '{right_m.column}'.",
                        left_col=left_m.column,
                        operator=op,
                        right_col=right_m.column,
                    )
                )
                return _ret()
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="ambiguous" if (left_m.status == "ambiguous" or right_m.status == "ambiguous") else "unsupported",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Unresolved comparison operand(s): {stripped[:160]}",
                ambiguous_candidates=tuple(dict.fromkeys((*left_m.candidates, *right_m.candidates))),
                detail_code="unresolved_comparison",
            )
        )
        return _ret()

    # Explicit "Validate X and Y" prefix
    m_val = _VALIDATE_PREFIX_RE.match(stripped)
    if m_val:
        subjects = _split_subject_list(m_val.group(1))
        sub_reqs: list[ExtractedRequirement] = []
        ok = True
        for subj in subjects:
            subj_low = subj.lower()
            col_m = match_column_reference(subj, columns)
            if col_m.status == "matched" and col_m.column:
                col_name = col_m.column
                if "email" in subj_low or "email" in col_name.lower():
                    fmt = ValidityFormatEnum.email
                elif any(w in subj_low for w in ("date", "timestamp", "datetime")):
                    fmt = ValidityFormatEnum.datetime
                elif "bool" in subj_low:
                    fmt = ValidityFormatEnum.boolean
                elif any(w in subj_low for w in ("numeric", "number")):
                    fmt = ValidityFormatEnum.numeric
                else:
                    # Fall back to column inferred type ONLY if unambiguous
                    inferred = next((c["inferred_type"] for c in columns if c["name"] == col_name), "text")
                    if inferred == "datetime":
                        fmt = ValidityFormatEnum.datetime
                    elif inferred == "numeric":
                        fmt = ValidityFormatEnum.numeric
                    elif inferred == "boolean":
                        fmt = ValidityFormatEnum.boolean
                    else:
                        ok = False
                        sub_reqs.append(
                            ExtractedRequirement(
                                req_id=next_id(),
                                kind="ambiguous",
                                source=source,
                                clause_index=clause_idx,
                                executable=False,
                                summary=f"Unclear validation format for '{col_name}'.",
                                column=col_name,
                                detail_code="ambiguous_format",
                            )
                        )
                        continue
                sub_reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="validity",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"Validate '{col_name}' as {fmt.value}.",
                        column=col_name,
                        expected_format=fmt,
                    )
                )
            elif col_m.status == "ambiguous":
                ok = False
                sub_reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column reference '{subj[:80]}'.",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
            else:
                ok = False
                sub_reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="uncovered_clause",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Unmatched column in validation request: {subj[:80]}",
                        detail_code="unmatched_column",
                    )
                )
        reqs.extend(sub_reqs)
        if ok or sub_reqs:
            return _ret()

    # Natural-language column-to-column comparison
    for pat, op in _NATURAL_OP_PATTERNS:
        m_nat = pat.search(stripped)
        if m_nat:
            left_raw = stripped[: m_nat.start()].strip()
            right_raw = stripped[m_nat.end() :].strip()
            # Skip if right side is a pure number (handled by bound parsers below)
            if _parse_finite_float(right_raw.rstrip(" inclusive.")) is not None:
                continue
            left_m = match_column_reference(left_raw, columns)
            exclude = frozenset({left_m.column}) if left_m.status == "matched" and left_m.column else frozenset()
            right_m = match_column_reference(right_raw, columns, exclude=exclude)
            if left_m.status == "matched" and right_m.status == "matched" and left_m.column and right_m.column:
                if left_m.column != right_m.column:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="consistency",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{left_m.column}' {op.value} '{right_m.column}'.",
                            left_col=left_m.column,
                            operator=op,
                            right_col=right_m.column,
                        )
                    )
                    return _ret()
            if left_m.status == "ambiguous" or right_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column(s) in comparison: {stripped[:160]}",
                        ambiguous_candidates=tuple(dict.fromkeys((*left_m.candidates, *right_m.candidates))),
                        detail_code="ambiguous_comparison_columns",
                    )
                )
                return _ret()
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="uncovered_clause",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Unresolved comparison clause: {stripped[:160]}",
                    detail_code="unresolved_comparison",
                )
            )
            return _ret()

    # "X must be at least A and at most B"
    m_alm = _AT_LEAST_MOST_RE.match(stripped)
    if m_alm:
        low_num = _parse_finite_float(m_alm.group(2))
        high_num = _parse_finite_float(m_alm.group(3))
        col_m = match_column_reference(m_alm.group(1), columns)
        if low_num is not None and high_num is not None:
            if col_m.status == "matched" and col_m.column:
                if low_num > high_num:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="contradiction",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"Impossible range for '{col_m.column}': [{low_num}, {high_num}].",
                            column=col_m.column,
                            detail_code="impossible_range",
                        )
                    )
                else:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="accuracy_range",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{col_m.column}' in [{low_num}, {high_num}].",
                            column=col_m.column,
                            min_val=low_num,
                            max_val=high_num,
                        )
                    )
                return _ret()
            if col_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column for range: {stripped[:160]}",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
                return _ret()

    # "Ratings are 1 to 5 inclusive", "score between -10 and 10"
    m_rng = _BETWEEN_RE.match(stripped)
    if m_rng:
        low_num = _parse_finite_float(m_rng.group(2))
        high_num = _parse_finite_float(m_rng.group(3))
        col_m = match_column_reference(m_rng.group(1), columns)
        if low_num is not None and high_num is not None:
            if col_m.status == "matched" and col_m.column:
                if low_num > high_num:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="contradiction",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"Impossible range for '{col_m.column}': [{low_num}, {high_num}].",
                            column=col_m.column,
                            detail_code="impossible_range",
                        )
                    )
                else:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="accuracy_range",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{col_m.column}' in [{low_num}, {high_num}].",
                            column=col_m.column,
                            min_val=low_num,
                            max_val=high_num,
                        )
                    )
                return _ret()
            if col_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column for range: {stripped[:160]}",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
                return _ret()

    # Single natural bound: "X must be at most 100", "X must be at least 1"
    m_sb = _SINGLE_BOUND_RE.match(stripped)
    if m_sb:
        num = _parse_finite_float(m_sb.group(3))
        col_m = match_column_reference(m_sb.group(1), columns)
        if num is not None and col_m.status == "matched" and col_m.column:
            min_v, max_v, err = _parse_single_bound(m_sb.group(2), num)
            if err is not None:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="unsupported",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Strict inequality bound is unsupported by inclusive range rules: {stripped[:160]}",
                        column=col_m.column,
                        detail_code=err,
                    )
                )
            elif min_v == 0.0 and max_v is None:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="validity",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col_m.column}' must be non-negative (>= 0).",
                        column=col_m.column,
                        expected_format=ValidityFormatEnum.non_negative,
                    )
                )
            else:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="accuracy_range",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col_m.column}' in [{min_v if min_v is not None else '-inf'}, {max_v if max_v is not None else '+inf'}].",
                        column=col_m.column,
                        min_val=min_v,
                        max_val=max_v,
                    )
                )
            return _ret()
        if col_m.status == "ambiguous":
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous column for numeric bound: {stripped[:160]}",
                    ambiguous_candidates=col_m.candidates,
                    detail_code="ambiguous_column",
                )
            )
            return _ret()

    # Allowed values list: "Status must be completed, pending, shipped or cancelled"
    for pat in _ALLOWED_LIST_PATTERNS:
        m_al = pat.match(stripped)
        if m_al:
            values = _split_allowed_values(m_al.group(2))
            if values is None:
                continue
            col_m = match_column_reference(m_al.group(1), columns)
            if col_m.status == "matched" and col_m.column:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="accuracy_list",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col_m.column}' must be one of {len(values)} explicit value(s).",
                        column=col_m.column,
                        allowed_values=tuple(values),
                    )
                )
                return _ret()
            if col_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column for allowed values: {stripped[:160]}",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
                return _ret()

    # Negations
    m_nneg = _MUST_NOT_BE_NEGATIVE_RE.match(stripped)
    if m_nneg:
        return _emit_multi_validity(m_nneg.group(1), ValidityFormatEnum.non_negative, columns, clause_idx, source, next_id)

    m_nblank = _MUST_NOT_BE_BLANK_RE.match(stripped)
    if m_nblank:
        return _emit_multi_validity(m_nblank.group(1), ValidityFormatEnum.non_empty_string, columns, clause_idx, source, next_id)

    m_nzero = _MUST_NOT_BE_ZERO_RE.match(stripped)
    if m_nzero:
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="negation",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Non-zero constraint is not directly representable without sign policy: {stripped[:160]}",
                detail_code="non_zero_unsupported",
            )
        )
        return _ret()

    # Validity formats (supports "A and B must each be non-negative")
    format_patterns = (
        (_NON_NEG_RE, ValidityFormatEnum.non_negative),
        (_POSITIVE_RE, ValidityFormatEnum.positive),
        (_EMAIL_RE, ValidityFormatEnum.email),
        (_DATETIME_RE, ValidityFormatEnum.datetime),
        (_BOOLEAN_RE, ValidityFormatEnum.boolean),
        (_NUMERIC_RE, ValidityFormatEnum.numeric),
        (_NON_EMPTY_RE, ValidityFormatEnum.non_empty_string),
    )
    for pat, fmt in format_patterns:
        m_fmt = pat.match(stripped)
        if m_fmt:
            return _emit_multi_validity(m_fmt.group(1), fmt, columns, clause_idx, source, next_id)

    # Uniqueness statement (compare against selected primary_key_column)
    m_uniq = _UNIQUE_RE.match(stripped)
    if m_uniq:
        col_m = match_column_reference(m_uniq.group(1), columns)
        if col_m.status == "matched" and col_m.column:
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="unique_key",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Uniqueness requested for '{col_m.column}'.",
                    column=col_m.column,
                    detail_code="prose_unique_key",
                )
            )
            return _ret()

    # Explicit exclusion/prohibition not matched earlier
    if _EXCLUDE_RE.search(stripped):
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="negation",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Exclusion or negative instruction requires manual review: {stripped[:160]}",
                detail_code="explicit_exclusion",
            )
        )
        return _ret()

    # Fallback: never silently drop an unrecognized clause from notes
    if source == "notes":
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="uncovered_clause",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Unrecognized instruction requires manual review: {stripped[:160]}",
                detail_code="uncovered_clause",
            )
        )
    return _ret()


def _emit_multi_validity(
    subject: str,
    fmt: ValidityFormatEnum,
    columns: list[dict[str, Any]],
    clause_idx: int,
    source: RequirementSource,
    next_id: Any,
) -> tuple[
    list[ExtractedRequirement],
    list[tuple[str, str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
]:
    reqs: list[ExtractedRequirement] = []
    empty_set: set[str] = set()
    for part in _split_subject_list(subject):
        col_m = match_column_reference(part, columns)
        if col_m.status == "matched" and col_m.column:
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="validity",
                    source=source,
                    clause_index=clause_idx,
                    executable=True,
                    summary=f"'{col_m.column}' must satisfy {fmt.value}.",
                    column=col_m.column,
                    expected_format=fmt,
                )
            )
        elif col_m.status == "ambiguous":
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous column reference '{part[:80]}' for {fmt.value}.",
                    ambiguous_candidates=col_m.candidates,
                    detail_code="ambiguous_column",
                )
            )
        else:
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="uncovered_clause",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Unmatched column '{part[:80]}' for {fmt.value}.",
                    detail_code="unmatched_column",
                )
            )
    return reqs, [], (False, empty_set), (False, empty_set), (False, empty_set), (False, empty_set)


def _detect_internal_contradictions(
    reqs: list[ExtractedRequirement],
    allow_neg_global: bool,
    allow_neg_cols: set[str],
    no_upper_global: bool,
    no_upper_cols: set[str],
    no_lower_global: bool,
    no_lower_cols: set[str],
    forbidden_pairs: set[tuple[str, str]],
) -> tuple[str, ...]:
    issues: list[str] = []

    # Sign conflicts
    for r in reqs:
        if r.kind == "validity" and r.column and r.expected_format in (ValidityFormatEnum.positive, ValidityFormatEnum.non_negative):
            if allow_neg_global or r.column in allow_neg_cols:
                issues.append(f"contradiction_sign:{r.column}")
        if r.kind == "accuracy_range" and r.column:
            if r.min_val is not None and r.min_val >= 0 and (allow_neg_global or r.column in allow_neg_cols):
                issues.append(f"contradiction_sign:{r.column}")
            if r.max_val is not None and (no_upper_global or r.column in no_upper_cols):
                issues.append(f"contradiction_no_upper:{r.column}")
            if r.min_val is not None and (no_lower_global or r.column in no_lower_cols):
                issues.append(f"contradiction_no_lower:{r.column}")
        if r.kind == "consistency" and r.left_col and r.right_col:
            if _pair_key(r.left_col, r.right_col) in forbidden_pairs:
                issues.append(f"contradiction_forbidden_pair:{r.left_col}:{r.right_col}")

    # Disjoint ranges on same column
    ranges_by_col: dict[str, list[tuple[float | None, float | None]]] = {}
    for r in reqs:
        if r.kind == "accuracy_range" and r.column:
            ranges_by_col.setdefault(r.column, []).append((r.min_val, r.max_val))
    for col, bounds in ranges_by_col.items():
        if len(bounds) < 2:
            continue
        lows = [lo for lo, _ in bounds if lo is not None]
        highs = [hi for _, hi in bounds if hi is not None]
        if lows and highs and max(lows) > min(highs):
            issues.append(f"contradiction_disjoint_range:{col}")

    # Contradictory allowed lists on same column
    lists_by_col: dict[str, list[frozenset[str]]] = {}
    for r in reqs:
        if r.kind == "accuracy_list" and r.column and r.allowed_values:
            lists_by_col.setdefault(r.column, []).append(frozenset(v.strip().lower() for v in r.allowed_values))
    for col, sets in lists_by_col.items():
        if len(sets) >= 2 and any(s != sets[0] for s in sets[1:]):
            issues.append(f"contradiction_conflicting_lists:{col}")

    # Contradictory consistency operators on same canonical pair
    comps_by_pair: dict[tuple[str, str], list[ComparisonOperatorEnum]] = {}
    for r in reqs:
        if r.kind == "consistency" and r.left_col and r.right_col and r.operator:
            if r.left_col < r.right_col:
                comps_by_pair.setdefault((r.left_col, r.right_col), []).append(r.operator)
            else:
                comps_by_pair.setdefault((r.right_col, r.left_col), []).append(_INVERSE_OP[r.operator])
    for pair, ops in comps_by_pair.items():
        for i, op1 in enumerate(ops):
            for op2 in ops[i + 1 :]:
                if (op1, op2) in _CONTRADICTORY_OP_PAIRS or (op2, op1) in _CONTRADICTORY_OP_PAIRS:
                    issues.append(f"contradiction_comparison:{pair[0]}:{pair[1]}")

    # Contradictory requirement already marked
    for r in reqs:
        if r.kind == "contradiction":
            issues.append(f"contradiction_clause:{r.detail_code or r.req_id}")

    return tuple(dict.fromkeys(issues))


def extract_requirements(
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
) -> RequirementReport:
    """Conservatively derive requirements from profile columns and questionnaire."""
    columns = list(profile.get("columns", []))
    col_names = {c["name"] for c in columns}

    counter = 0

    def next_id() -> str:
        nonlocal counter
        counter += 1
        return f"req_{counter}"

    reqs: list[ExtractedRequirement] = []
    forbidden_pairs: set[tuple[str, str]] = set()
    allow_neg_global = False
    allow_neg_cols: set[str] = set()
    no_upper_global = False
    no_upper_cols: set[str] = set()
    no_lower_global = False
    no_lower_cols: set[str] = set()
    opt_blank_global = False
    opt_blank_cols: set[str] = set()

    # 1. Built-ins directly from questionnaire fields
    pk = questionnaire.primary_key_column
    if pk and pk in col_names:
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="unique_key",
                source="questionnaire",
                clause_index=0,
                executable=False,
                summary=f"Selected primary key '{pk}' checked by built-in uniqueness.",
                column=pk,
                detail_code="builtin_primary_key",
            )
        )

    date_col = questionnaire.date_column
    if date_col and date_col in col_names and questionnaire.freshness != FreshnessOptionEnum.historical:
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="timeliness_freshness",
                source="questionnaire",
                clause_index=0,
                executable=False,
                summary=f"Active freshness '{questionnaire.freshness.value}' on '{date_col}'.",
                column=date_col,
                freshness=questionnaire.freshness,
                detail_code="builtin_timeliness",
            )
        )

    # 2. Purpose clauses (extract explicit rules only; do not treat descriptive text as uncovered)
    if questionnaire.business_purpose:
        for idx, clause in enumerate(_split_clauses(questionnaire.business_purpose), start=1):
            c_reqs, c_fp, c_an, c_nu, c_nl, c_ob = _parse_clause(clause, columns, idx, "purpose", next_id)
            # Keep only executable rules, exceptions, or contradictions from purpose
            for r in c_reqs:
                if r.kind not in ("uncovered_clause",):
                    reqs.append(r)
            forbidden_pairs.update(c_fp)
            allow_neg_global = allow_neg_global or c_an[0]
            allow_neg_cols.update(c_an[1])
            no_upper_global = no_upper_global or c_nu[0]
            no_upper_cols.update(c_nu[1])
            no_lower_global = no_lower_global or c_nl[0]
            no_lower_cols.update(c_nl[1])
            opt_blank_global = opt_blank_global or c_ob[0]
            opt_blank_cols.update(c_ob[1])

    # 3. Critical rules notes (surface EVERY clause including uncovered ones!)
    if questionnaire.critical_rules_notes:
        for idx, clause in enumerate(_split_clauses(questionnaire.critical_rules_notes), start=1):
            c_reqs, c_fp, c_an, c_nu, c_nl, c_ob = _parse_clause(clause, columns, idx, "notes", next_id)
            reqs.extend(c_reqs)
            forbidden_pairs.update(c_fp)
            allow_neg_global = allow_neg_global or c_an[0]
            allow_neg_cols.update(c_an[1])
            no_upper_global = no_upper_global or c_nu[0]
            no_upper_cols.update(c_nu[1])
            no_lower_global = no_lower_global or c_nl[0]
            no_lower_cols.update(c_nl[1])
            opt_blank_global = opt_blank_global or c_ob[0]
            opt_blank_cols.update(c_ob[1])

    contradictions = _detect_internal_contradictions(
        reqs,
        allow_neg_global,
        allow_neg_cols,
        no_upper_global,
        no_upper_cols,
        no_lower_global,
        no_lower_cols,
        forbidden_pairs,
    )

    return RequirementReport(
        requirements=tuple(reqs),
        forbidden_pairs=frozenset(forbidden_pairs),
        allow_negative_global=allow_neg_global,
        allow_negative_columns=frozenset(allow_neg_cols),
        no_upper_bound_global=no_upper_global,
        no_upper_bound_columns=frozenset(no_upper_cols),
        no_lower_bound_global=no_lower_global,
        no_lower_bound_columns=frozenset(no_lower_cols),
        optional_blank_columns=frozenset(opt_blank_cols),
        has_optional_blank_global=opt_blank_global,
        contradictions=contradictions,
    )
