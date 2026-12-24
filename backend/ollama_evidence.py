"""Bounded local evidence preparation and closed-shape validation for Wave 1C.

Reuses the selected sheet's ``profile_dataframe`` result, validated
``ContextQuestionnaire``, profiler parsing helpers, and optional matching
``AnalyticsSnapshot`` without persisting data, calling networks, or mutating
caller-owned inputs.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

import pandas as pd

from backend.llm_service import build_prompt_payload
from backend.ollama_prompt import (
    encode_strict_json_bytes,
    parse_strict_json_object,
    validate_strict_metadata_payload,
)
from backend.profiler import (
    BOOLEAN_TOKENS,
    is_missing_series,
    parse_datetime_series,
    parse_numeric_series,
    strip_unicode_ws_series,
)
from backend.schemas import AnalyticsSnapshot, ContextQuestionnaire, FreshnessOptionEnum

EVIDENCE_VERSION = "offline-evidence-v1"
SUPPORTED_ANALYTICS_VERSION = "1"
MAX_USER_BYTES = 1544
MAX_DETAIL_COLUMNS = 8
MAX_SAMPLE_ROWS = 4096
MIN_POPULATED_SAMPLE = 5
MAX_SAMPLED_STRING_CHARS = 256
MAX_TOP_FREQUENCIES = 3

LocalEvidenceErrorCode = Literal["structure_warning", "invalid_profile", "budget_exceeded"]
_VALID_ERROR_CODES = frozenset({"structure_warning", "invalid_profile", "budget_exceeded"})

_STRUCTURE_WARNING_MSG = (
    "Structural warning detected. Verify the source headers or correct and reprofile "
    "the sheet before preparing offline evidence."
)
_INVALID_PROFILE_MSG = "Profile or metadata input is invalid for local evidence preparation."
_BUDGET_EXCEEDED_MSG = (
    "Essential dataset context exceeds the local evidence byte budget. "
    "Review the request size or choose the local baseline explicitly."
)

_PACKET_TOP_KEYS = frozenset({"dataset_summary", "columns", "questionnaire", "local_evidence"})
_EVIDENCE_KEYS = frozenset({"version", "details"})
_DETAIL_BASE_KEYS = frozenset({"column_index", "kind", "rows_examined", "populated_count"})
_NUMERIC_KEYS = _DETAIL_BASE_KEYS | {"invalid_parse_count", "zero_count", "negative_count"}
_NUMERIC_IQR_KEYS = _NUMERIC_KEYS | {"full_iqr_outlier_count"}
_DATE_KEYS = _DETAIL_BASE_KEYS | {"invalid_parse_count"}
_CATEGORY_KEYS = _DETAIL_BASE_KEYS | {"top_frequencies", "singleton_count"}
_BOOLEAN_KEYS = _DETAIL_BASE_KEYS | {"true_count", "false_count", "unexpected_count"}
_TEXT_KEYS = _DETAIL_BASE_KEYS | {"length_counts", "pattern_counts"}
_IDENTIFIER_KEYS = _TEXT_KEYS | {"leading_zero_count"}

_TYPE_TO_KIND = {
    "numeric": "numeric",
    "datetime": "date",
    "categorical": "category",
    "boolean": "boolean",
    "text": "text",
}
_FRESHNESS_ENUM_MEMBERS = frozenset(FreshnessOptionEnum)
_QUESTIONNAIRE_FIELDS = frozenset(ContextQuestionnaire.model_fields.keys())
_TRUE_TOKENS = frozenset({"true", "yes", "y", "1"})
_FALSE_TOKENS = frozenset({"false", "no", "n", "0"})
if (_TRUE_TOKENS | _FALSE_TOKENS) != BOOLEAN_TOKENS:
    raise RuntimeError("Boolean token partitions diverged from profiler.")

__all__ = [
    "EVIDENCE_VERSION",
    "MAX_DETAIL_COLUMNS",
    "MAX_SAMPLE_ROWS",
    "MAX_USER_BYTES",
    "LocalEvidenceError",
    "PreparedLocalEvidence",
    "prepare_local_evidence",
    "validate_prepared_local_evidence",
]


class LocalEvidenceError(RuntimeError):
    """Sanitized error raised during local evidence preparation."""

    def __init__(self, code: LocalEvidenceErrorCode, message: str) -> None:
        if code not in _VALID_ERROR_CODES:
            raise ValueError("Unsupported local evidence error code.")
        self.code: LocalEvidenceErrorCode = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class PreparedLocalEvidence:
    """Frozen immutable user-message JSON bytes for local Ollama dispatch."""

    user_json_bytes: bytes = field(repr=False)

    def __repr__(self) -> str:
        if type(self.user_json_bytes) is bytes:
            return f"PreparedLocalEvidence(bytes={len(self.user_json_bytes)})"
        return "PreparedLocalEvidence(invalid)"


def _priority_indices(col_names: list[str], pk: str | None, date_col: str | None) -> list[int]:
    index_by_name = {name: idx for idx, name in enumerate(col_names)}
    ordered: list[int] = []
    seen: set[int] = set()
    for chosen in (pk, date_col):
        if chosen is not None and chosen in index_by_name:
            idx = index_by_name[chosen]
            if idx not in seen:
                ordered.append(idx)
                seen.add(idx)
    for idx in range(len(col_names)):
        if len(ordered) >= MAX_DETAIL_COLUMNS:
            break
        if idx not in seen:
            ordered.append(idx)
            seen.add(idx)
    return ordered[:MAX_DETAIL_COLUMNS]


def _expected_kind(col_name: str, inferred_type: str, pk: str | None, date_col: str | None) -> str:
    if col_name == pk:
        return "identifier"
    if col_name == date_col:
        return "date"
    return _TYPE_TO_KIND[inferred_type]


def _has_oversized_sampled_string(series: pd.Series) -> bool:
    if (
        pd.api.types.is_numeric_dtype(series)
        or pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_bool_dtype(series)
    ):
        return False
    for val in series.tolist():
        if isinstance(val, (str, bytes)) and len(val) > MAX_SAMPLED_STRING_CHARS:
            return True
    return False


def _is_nonblank_plain_str(value: Any, *, max_len: int | None = None) -> bool:
    if type(value) is not str or not value.strip():
        return False
    return max_len is None or len(value) <= max_len


def _validate_questionnaire_raw(questionnaire: Any) -> None:
    """Validate raw ``ContextQuestionnaire`` field types and shape without Pydantic serialization."""
    if type(questionnaire) is not ContextQuestionnaire:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    try:
        extra = object.__getattribute__(questionnaire, "__pydantic_extra__")
        q_dict = object.__getattribute__(questionnaire, "__dict__")
    except Exception:
        extra = True
        q_dict = None
    if extra or type(q_dict) is not dict or set(q_dict.keys()) != _QUESTIONNAIRE_FIELDS:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG) from None

    domain = q_dict["business_domain"]
    custom_domain = q_dict["custom_business_domain"]
    purpose = q_dict["business_purpose"]
    primary_key = q_dict["primary_key_column"]
    date_col = q_dict["date_column"]
    freshness = q_dict["freshness"]
    notes = q_dict["critical_rules_notes"]

    if not _is_nonblank_plain_str(domain, max_len=120):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if custom_domain is not None:
        if not _is_nonblank_plain_str(custom_domain, max_len=200) or domain != "Other":
            raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if not _is_nonblank_plain_str(purpose, max_len=1000):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if primary_key is not None and not _is_nonblank_plain_str(primary_key):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if date_col is not None and not _is_nonblank_plain_str(date_col):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if type(freshness) is not FreshnessOptionEnum or freshness not in _FRESHNESS_ENUM_MEMBERS:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if date_col is None and freshness is not FreshnessOptionEnum.historical:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if notes is not None and not _is_nonblank_plain_str(notes, max_len=2000):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)


def _validate_profile_frame_and_warnings(
    df: Any,
    profile: Any,
    questionnaire: Any,
) -> tuple[int, int, list[str]]:
    if not isinstance(df, pd.DataFrame):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if type(profile) is not dict:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    _validate_questionnaire_raw(questionnaire)

    if "warnings" not in profile:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    warnings = profile["warnings"]
    if type(warnings) is not list or not all(type(item) is str for item in warnings):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)

    if "row_count" not in profile or "col_count" not in profile or "columns" not in profile:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    row_count = profile["row_count"]
    col_count = profile["col_count"]
    columns = profile["columns"]
    if type(row_count) is not int or row_count < 0 or row_count != len(df):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if type(col_count) is not int or col_count < 0 or col_count != len(df.columns):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
    if type(columns) is not list or len(columns) != col_count:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)

    df_cols = list(df.columns)
    if not all(type(name) is str for name in df_cols):
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)

    prof_names: list[str] = []
    for col in columns:
        if type(col) is not dict or "name" not in col or type(col["name"]) is not str:
            raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)
        prof_names.append(col["name"])

    if prof_names != df_cols:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG)

    if warnings:
        raise LocalEvidenceError("structure_warning", _STRUCTURE_WARNING_MSG)

    return row_count, col_count, prof_names


def _extract_matching_numeric_iqr(
    analytics: Any,
    columns: list[dict[str, Any]],
    row_count: int,
) -> dict[str, tuple[int, int]]:
    """Return ``{col_name: (full_iqr_outlier_count, full_invalid_count)}`` for coherent matches."""
    if analytics is None or type(analytics) is not AnalyticsSnapshot:
        return {}
    try:
        if type(analytics.analytics_version) is not str or analytics.analytics_version != SUPPORTED_ANALYTICS_VERSION:
            return {}
        if type(analytics.row_count) is not int or analytics.row_count != row_count:
            return {}
        if type(analytics.columns) is not list or len(analytics.columns) != len(columns):
            return {}
        for snap_col, prof_col in zip(analytics.columns, columns):
            if (
                type(snap_col.name) is not str
                or type(snap_col.inferred_type) is not str
                or snap_col.name != prof_col["name"]
                or snap_col.inferred_type != prof_col["inferred_type"]
            ):
                return {}

        bands = analytics.bands
        missing_counts = analytics.missing_counts
        if type(bands) is not list or type(missing_counts) is not list or len(missing_counts) != len(columns):
            return {}

        if row_count == 0:
            if bands or any(type(row) is not list or row for row in missing_counts):
                return {}
        else:
            if not bands:
                return {}
            expected_start = 1
            band_widths: list[int] = []
            for band in bands:
                if type(band.first_row) is not int or type(band.last_row) is not int:
                    return {}
                if band.first_row != expected_start or band.last_row < band.first_row:
                    return {}
                band_widths.append(band.last_row - band.first_row + 1)
                expected_start = band.last_row + 1
            if expected_start - 1 != row_count:
                return {}

            for row_missing, prof_col in zip(missing_counts, columns):
                if type(row_missing) is not list or len(row_missing) != len(band_widths):
                    return {}
                total_missing = 0
                for cell_missing, width in zip(row_missing, band_widths):
                    if type(cell_missing) is not int or not (0 <= cell_missing <= width):
                        return {}
                    total_missing += cell_missing
                if total_missing != prof_col["null_count"]:
                    return {}

        if type(analytics.numeric) is not list:
            return {}

        col_by_name = {col["name"]: col for col in columns}
        seen_names: set[str] = set()
        candidates: dict[str, tuple[int, int]] = {}
        for item in analytics.numeric:
            if type(item.name) is not str or item.name in seen_names:
                return {}
            seen_names.add(item.name)
            prof_col = col_by_name.get(item.name)
            if prof_col is None or prof_col["inferred_type"] != "numeric":
                return {}
            n = item.n
            missing = item.missing_count
            invalid = item.invalid_count
            if type(n) is not int or type(missing) is not int or type(invalid) is not int:
                return {}
            if n < 0 or missing < 0 or invalid < 0:
                return {}
            if missing != prof_col["null_count"] or (n + missing + invalid) != row_count:
                return {}

            iqr = item.iqr_method
            if (
                iqr.status == "evaluated"
                and n >= 2
                and type(iqr.multiplier) in (int, float)
                and math.isfinite(iqr.multiplier)
                and iqr.multiplier > 0
                and type(iqr.count) is int
                and type(iqr.below) is int
                and type(iqr.above) is int
                and iqr.below >= 0
                and iqr.above >= 0
                and (iqr.below + iqr.above) == iqr.count
                and 0 <= iqr.count <= n
            ):
                candidates[item.name] = (iqr.count, invalid)
        return candidates
    except Exception:
        return {}


def _classify_text_patterns(values: list[str], *, is_identifier: bool) -> tuple[list[int], list[int], int]:
    length_counts = [0, 0, 0, 0]
    pattern_counts = [0, 0, 0, 0]
    leading_zero_count = 0

    for text in values:
        length = len(text)
        if length <= 4:
            length_counts[0] += 1
        elif length <= 8:
            length_counts[1] += 1
        elif length <= 16:
            length_counts[2] += 1
        else:
            length_counts[3] += 1

        has_digit = False
        has_letter = False
        only_allowed = True
        for ch in text:
            if ch.isascii() and ch.isdigit():
                has_digit = True
            elif ch.isalpha():
                has_letter = True
            else:
                only_allowed = False
                break

        if only_allowed and has_digit and not has_letter:
            pattern_counts[0] += 1
            if is_identifier and length >= 2 and text[0] == "0":
                leading_zero_count += 1
        elif only_allowed and has_letter and not has_digit:
            pattern_counts[1] += 1
        elif only_allowed and has_digit and has_letter:
            pattern_counts[2] += 1
        else:
            pattern_counts[3] += 1

    return length_counts, pattern_counts, leading_zero_count


def _build_column_detail(
    df: pd.DataFrame,
    col_idx: int,
    col_name: str,
    kind: str,
    row_count: int,
    col_null_count: int,
    iqr_candidates: dict[str, tuple[int, int]],
) -> dict[str, Any] | None:
    sample_rows = min(row_count, MAX_SAMPLE_ROWS)
    if sample_rows < MIN_POPULATED_SAMPLE:
        return None

    raw_slice = df.iloc[:sample_rows, col_idx].reset_index(drop=True)
    if _has_oversized_sampled_string(raw_slice):
        return None

    missing_mask = is_missing_series(raw_slice)
    populated = raw_slice[~missing_mask]
    populated_count = int(len(populated))
    if populated_count < MIN_POPULATED_SAMPLE:
        return None

    detail: dict[str, Any] = {
        "column_index": col_idx,
        "kind": kind,
        "rows_examined": sample_rows,
        "populated_count": populated_count,
    }

    if kind == "numeric":
        parsed = parse_numeric_series(populated)
        invalid_parse_count = int(parsed.isna().sum())
        valid = parsed.dropna()
        zero_count = int((valid == 0).sum())
        negative_count = int((valid < 0).sum())
        detail["invalid_parse_count"] = invalid_parse_count
        detail["zero_count"] = zero_count
        detail["negative_count"] = negative_count
        iqr_match = iqr_candidates.get(col_name)
        if iqr_match is not None:
            iqr_count, full_invalid = iqr_match
            sample_missing = sample_rows - populated_count
            whole_populated = row_count - col_null_count
            unsampled_populated = whole_populated - populated_count
            if (
                0 <= sample_missing <= col_null_count
                and unsampled_populated >= 0
                and invalid_parse_count <= full_invalid <= (invalid_parse_count + unsampled_populated)
            ):
                detail["full_iqr_outlier_count"] = iqr_count
        return detail

    if kind == "date":
        parsed_dt = parse_datetime_series(populated)
        detail["invalid_parse_count"] = int(parsed_dt.isna().sum())
        return detail

    if kind == "category":
        normalized = strip_unicode_ws_series(populated).str.lower()
        counts = Counter(normalized.tolist())
        top_frequencies = sorted((int(c) for c in counts.values() if c > 0), reverse=True)[:MAX_TOP_FREQUENCIES]
        singleton_count = sum(1 for c in counts.values() if c == 1)
        detail["top_frequencies"] = top_frequencies
        detail["singleton_count"] = singleton_count
        return detail

    if kind == "boolean":
        if pd.api.types.is_bool_dtype(populated):
            true_count = int(populated.sum())
            false_count = populated_count - true_count
            unexpected_count = 0
        else:
            normalized_bool = strip_unicode_ws_series(populated).str.lower()
            true_count = int(normalized_bool.isin(_TRUE_TOKENS).sum())
            false_count = int(normalized_bool.isin(_FALSE_TOKENS).sum())
            unexpected_count = populated_count - true_count - false_count
        detail["true_count"] = true_count
        detail["false_count"] = false_count
        detail["unexpected_count"] = unexpected_count
        return detail

    normalized_texts = strip_unicode_ws_series(populated).tolist()
    if any(not text for text in normalized_texts):
        return None
    length_counts, pattern_counts, leading_zero_count = _classify_text_patterns(
        normalized_texts,
        is_identifier=(kind == "identifier"),
    )
    detail["length_counts"] = length_counts
    detail["pattern_counts"] = pattern_counts
    if kind == "identifier":
        detail["leading_zero_count"] = leading_zero_count
    return detail


def _validate_evidence_packet(obj: Any) -> set[str]:
    if type(obj) is not dict or set(obj.keys()) != _PACKET_TOP_KEYS:
        raise ValueError("Evidence packet top-level keys mismatch.")

    columns = obj["columns"]
    if type(columns) is not list:
        raise ValueError("Columns must be an array.")

    compact_cols: list[dict[str, Any]] = []
    for entry in columns:
        if type(entry) is not list or len(entry) != 4:
            raise ValueError("Each column entry must be a 4-item array.")
        compact_cols.append(
            {
                "name": entry[0],
                "inferred_type": entry[1],
                "null_count": entry[2],
                "unique_count": entry[3],
            }
        )

    exact_names = validate_strict_metadata_payload(
        {
            "dataset_summary": obj["dataset_summary"],
            "columns": compact_cols,
            "questionnaire": obj["questionnaire"],
        }
    )

    row_count = obj["dataset_summary"]["row_count"]
    col_count = obj["dataset_summary"]["col_count"]
    questionnaire = obj["questionnaire"]
    pk = questionnaire["primary_key_column"]
    date_col = questionnaire["date_column"]

    evidence = obj["local_evidence"]
    if type(evidence) is not dict or set(evidence.keys()) != _EVIDENCE_KEYS:
        raise ValueError("local_evidence keys mismatch.")
    if type(evidence["version"]) is not str or evidence["version"] != EVIDENCE_VERSION:
        raise ValueError("Unsupported evidence version.")

    details = evidence["details"]
    if type(details) is not list or len(details) > min(MAX_DETAIL_COLUMNS, col_count):
        raise ValueError("Invalid details array.")

    col_names = [entry[0] for entry in columns]
    allowed_order = _priority_indices(col_names, pk, date_col)
    rank_by_idx = {idx: rank for rank, idx in enumerate(allowed_order)}
    seen_indices: set[int] = set()
    last_rank = -1

    for detail in details:
        if type(detail) is not dict:
            raise ValueError("Detail entry must be an object.")
        col_idx = detail.get("column_index")
        if type(col_idx) is not int or not (0 <= col_idx < col_count):
            raise ValueError("Invalid column_index.")
        if col_idx in seen_indices or col_idx not in rank_by_idx:
            raise ValueError("Duplicate or non-priority column_index.")
        rank = rank_by_idx[col_idx]
        if rank <= last_rank:
            raise ValueError("Detail entries are out of priority order.")
        last_rank = rank
        seen_indices.add(col_idx)

        col_name, inferred_type, col_null_count, col_unique_count = columns[col_idx]
        kind = detail.get("kind")
        expected_kind = _expected_kind(col_name, inferred_type, pk, date_col)
        if type(kind) is not str or kind != expected_kind:
            raise ValueError("Detail kind mismatch.")

        rows_examined = detail.get("rows_examined")
        populated_count = detail.get("populated_count")
        max_sample = min(row_count, MAX_SAMPLE_ROWS)
        if type(rows_examined) is not int or not (MIN_POPULATED_SAMPLE <= rows_examined <= max_sample):
            raise ValueError("Invalid rows_examined.")
        if type(populated_count) is not int or not (MIN_POPULATED_SAMPLE <= populated_count <= rows_examined):
            raise ValueError("Invalid populated_count.")

        sample_missing = rows_examined - populated_count
        whole_populated = row_count - col_null_count
        if sample_missing > col_null_count or populated_count > whole_populated:
            raise ValueError("Sample counts conflict with whole-sheet counts.")
        if rows_examined == row_count and populated_count != whole_populated:
            raise ValueError("Full-sheet sample populated_count mismatch.")

        keys = frozenset(detail.keys())
        if kind == "numeric":
            if keys not in (_NUMERIC_KEYS, _NUMERIC_IQR_KEYS):
                raise ValueError("Numeric detail keys mismatch.")
            inv = detail["invalid_parse_count"]
            zero = detail["zero_count"]
            neg = detail["negative_count"]
            if type(inv) is not int or type(zero) is not int or type(neg) is not int:
                raise ValueError("Numeric counts must be integers.")
            if inv < 0 or zero < 0 or neg < 0 or (inv + zero + neg) > populated_count:
                raise ValueError("Invalid numeric partition counts.")
            if "full_iqr_outlier_count" in detail:
                iqr_count = detail["full_iqr_outlier_count"]
                if type(iqr_count) is not int:
                    raise ValueError("full_iqr_outlier_count must be an integer.")
                max_valid_full = whole_populated - inv
                if whole_populated < 2 or not (0 <= iqr_count <= max_valid_full):
                    raise ValueError("Invalid full_iqr_outlier_count.")
        elif kind == "date":
            if keys != _DATE_KEYS:
                raise ValueError("Date detail keys mismatch.")
            inv = detail["invalid_parse_count"]
            if type(inv) is not int or not (0 <= inv <= populated_count):
                raise ValueError("Invalid date parse count.")
        elif kind == "category":
            if keys != _CATEGORY_KEYS:
                raise ValueError("Category detail keys mismatch.")
            top = detail["top_frequencies"]
            singletons = detail["singleton_count"]
            if type(top) is not list or not (1 <= len(top) <= MAX_TOP_FREQUENCIES):
                raise ValueError("Invalid top_frequencies length.")
            if any(type(v) is not int or v < 1 for v in top):
                raise ValueError("Invalid top_frequencies values.")
            if top != sorted(top, reverse=True):
                raise ValueError("top_frequencies must be descending.")
            if type(singletons) is not int or not (0 <= singletons <= populated_count):
                raise ValueError("Invalid singleton_count.")
            singleton_in_top = sum(1 for v in top if v == 1)
            if singleton_in_top > singletons:
                raise ValueError("singleton_count smaller than visible ones.")
            rem_singletons = singletons - singleton_in_top
            rem_rows = populated_count - sum(top) - rem_singletons
            if rem_rows < 0:
                raise ValueError("Category partition exceeds populated_count.")
            if len(top) < MAX_TOP_FREQUENCIES:
                if rem_rows != 0 or rem_singletons != 0:
                    raise ValueError("Incomplete category counts for fewer than 3 categories.")
                min_distinct = len(top)
            else:
                third_freq = top[-1]
                if rem_rows == 0:
                    min_extra_non_singletons = 0
                elif third_freq < 2 or rem_rows == 1:
                    raise ValueError("Category remainder cannot be partitioned into omitted categories.")
                else:
                    min_extra_non_singletons = (rem_rows + third_freq - 1) // third_freq
                    max_extra_non_singletons = rem_rows // 2
                    if min_extra_non_singletons > max_extra_non_singletons:
                        raise ValueError("Category remainder cannot be partitioned under third frequency bound.")
                min_distinct = len(top) + rem_singletons + min_extra_non_singletons
            if min_distinct > col_unique_count:
                raise ValueError("Category counts exceed whole-sheet unique_count.")
        elif kind == "boolean":
            if keys != _BOOLEAN_KEYS:
                raise ValueError("Boolean detail keys mismatch.")
            t_cnt = detail["true_count"]
            f_cnt = detail["false_count"]
            u_cnt = detail["unexpected_count"]
            if type(t_cnt) is not int or type(f_cnt) is not int or type(u_cnt) is not int:
                raise ValueError("Boolean counts must be integers.")
            if t_cnt < 0 or f_cnt < 0 or u_cnt < 0 or (t_cnt + f_cnt + u_cnt) != populated_count:
                raise ValueError("Invalid boolean partition counts.")
        elif kind in ("text", "identifier"):
            expected_keys = _IDENTIFIER_KEYS if kind == "identifier" else _TEXT_KEYS
            if keys != expected_keys:
                raise ValueError("Text/identifier detail keys mismatch.")
            lengths = detail["length_counts"]
            patterns = detail["pattern_counts"]
            if type(lengths) is not list or len(lengths) != 4 or any(type(v) is not int or v < 0 for v in lengths):
                raise ValueError("Invalid length_counts.")
            if type(patterns) is not list or len(patterns) != 4 or any(type(v) is not int or v < 0 for v in patterns):
                raise ValueError("Invalid pattern_counts.")
            if sum(lengths) != populated_count or sum(patterns) != populated_count:
                raise ValueError("Text/identifier partition counts mismatch.")
            if kind == "identifier":
                lz = detail["leading_zero_count"]
                if type(lz) is not int or not (0 <= lz <= patterns[0]):
                    raise ValueError("Invalid leading_zero_count.")
        else:
            raise ValueError("Unsupported detail kind.")

    return exact_names


def validate_prepared_local_evidence(prepared: Any) -> tuple[str, set[str]]:
    """Validate immutable ``PreparedLocalEvidence`` bytes and return ``(text, column_names)``."""
    if type(prepared) is not PreparedLocalEvidence:
        raise ValueError("Expected PreparedLocalEvidence instance.")
    raw_bytes = prepared.user_json_bytes
    if type(raw_bytes) is not bytes:
        raise ValueError("Prepared evidence payload must be immutable bytes.")
    if not raw_bytes or len(raw_bytes) > MAX_USER_BYTES:
        raise ValueError("Prepared evidence payload exceeds size bounds.")
    text = raw_bytes.decode("utf-8", errors="strict")
    parsed = parse_strict_json_object(text)
    canonical_bytes = encode_strict_json_bytes(parsed)
    if canonical_bytes != raw_bytes:
        raise ValueError("Prepared evidence payload is not canonical compact UTF-8 JSON.")
    exact_names = _validate_evidence_packet(parsed)
    return canonical_bytes.decode("utf-8", errors="strict"), exact_names


def prepare_local_evidence(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    *,
    analytics: AnalyticsSnapshot | None = None,
) -> PreparedLocalEvidence:
    """Prepare a bounded, sanitized aggregate packet for standalone local Ollama dispatch."""
    row_count, col_count, prof_names = _validate_profile_frame_and_warnings(df, profile, questionnaire)

    base_failed = False
    base_packet: dict[str, Any] | None = None
    base_bytes = b""
    projected_columns: list[dict[str, Any]] = []
    try:
        projected = build_prompt_payload(profile, questionnaire)
        validate_strict_metadata_payload(projected)
        raw_q = questionnaire.model_dump(mode="json")
        if raw_q != projected["questionnaire"]:
            base_failed = True
        else:
            projected_columns = projected["columns"]
            compact_columns = [
                [col["name"], col["inferred_type"], col["null_count"], col["unique_count"]]
                for col in projected_columns
            ]
            base_packet = {
                "dataset_summary": {
                    "row_count": row_count,
                    "col_count": col_count,
                },
                "columns": compact_columns,
                "questionnaire": projected["questionnaire"],
                "local_evidence": {
                    "version": EVIDENCE_VERSION,
                    "details": [],
                },
            }
            base_bytes = encode_strict_json_bytes(base_packet)
    except Exception:
        base_failed = True

    if base_failed or base_packet is None:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG) from None

    if len(base_bytes) > MAX_USER_BYTES:
        raise LocalEvidenceError("budget_exceeded", _BUDGET_EXCEEDED_MSG)

    iqr_candidates = _extract_matching_numeric_iqr(analytics, projected_columns, row_count)
    pk = questionnaire.primary_key_column
    date_col = questionnaire.date_column
    selected_indices = _priority_indices(prof_names, pk, date_col)

    details: list[dict[str, Any]] = []
    scan_failed = False
    try:
        for col_idx in selected_indices:
            col_name = prof_names[col_idx]
            col_meta = projected_columns[col_idx]
            inferred_type = col_meta["inferred_type"]
            col_null_count = col_meta["null_count"]
            kind = _expected_kind(col_name, inferred_type, pk, date_col)
            detail = _build_column_detail(df, col_idx, col_name, kind, row_count, col_null_count, iqr_candidates)
            if detail is not None:
                details.append(detail)
    except Exception:
        scan_failed = True

    if scan_failed:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG) from None

    final_bytes = base_bytes
    while details:
        base_packet["local_evidence"]["details"] = details
        encode_failed = False
        try:
            candidate_bytes = encode_strict_json_bytes(base_packet)
        except Exception:
            encode_failed = True
            candidate_bytes = b""
        if encode_failed:
            raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG) from None
        if len(candidate_bytes) <= MAX_USER_BYTES:
            final_bytes = candidate_bytes
            break
        details.pop()

    prepared = PreparedLocalEvidence(user_json_bytes=final_bytes)
    check_failed = False
    try:
        validate_prepared_local_evidence(prepared)
    except Exception:
        check_failed = True
    if check_failed:
        raise LocalEvidenceError("invalid_profile", _INVALID_PROFILE_MSG) from None
    return prepared
