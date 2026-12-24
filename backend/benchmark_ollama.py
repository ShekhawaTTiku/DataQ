"""Standalone, import-safe paired benchmark for Wave 1B offline prompt evaluation.

Does not expose a CLI, hardcode workstation paths or private fingerprints, call
cloud APIs, or persist application state. Live calls require ``live=True``.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from backend.llm_service import SYSTEM_PROMPT, build_prompt_payload
from backend.ollama_prompt import (
    CATALOGUE_VERSION,
    PROMPT_VERSION,
    build_offline_system_prompt,
    validate_strict_metadata_payload,
)
from backend.ollama_provider import (
    LocalModel,
    OllamaError,
    OllamaProvider,
    QWEN35_MODEL_NAME,
    QWEN3_INSTRUCT_MODEL_NAME,
    discover_models,
)
from backend.profiler import clean_column_names, load_dataframe, profile_dataframe
from backend.schemas import (
    AccuracyRule,
    AccuracyRuleTypeEnum,
    BlueprintLLMOutput,
    ComparisonOperatorEnum,
    ConsistencyRule,
    ContextQuestionnaire,
    DimensionWeights,
    FreshnessOptionEnum,
    SuggestedRules,
    ValidityFormatEnum,
    ValidityRule,
)
from backend.scoring import resolve_validity_checks, run_deterministic_scoring

REFERENCE_UTC = datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc)
MAX_SOURCE_BYTES = 50 * 1024 * 1024
ENERGY_MEMBER_NAME = "AEP_hourly.csv"
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

PINNED_MODELS: tuple[tuple[str, str], ...] = (
    (QWEN35_MODEL_NAME, "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"),
    (QWEN3_INSTRUCT_MODEL_NAME, "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"),
)

_INVERSE_OP: dict[str, str] = {
    "<": ">",
    ">": "<",
    "<=": ">=",
    ">=": "<=",
    "==": "==",
    "!=": "!=",
}

_CONTRADICTORY_OP_PAIRS = frozenset(
    {
        ("<", ">"),
        ("<", ">="),
        ("<", "=="),
        (">", "<="),
        (">", "=="),
        ("==", "!="),
    }
)


@dataclass(frozen=True, slots=True)
class _ExpectedCheck:
    check_id: str
    kind: Literal["validity", "non_negative_or_range", "consistency", "accuracy_range", "accuracy_list"]
    column: str | None = None
    expected_format: str | None = None
    left_col: str | None = None
    operator: str | None = None
    right_col: str | None = None
    min_val: float | None = None
    max_val: float | None = None
    allowed_values: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class _BenchmarkCaseSpec:
    case_id: str
    label: str
    relative_path: str | None
    expected_sha256: str | None
    zip_member: str | None
    expected_member_sha256: str | None
    sheet_name: str | None
    expected_shape: tuple[int, int]
    projection: Literal["full", "compact"]
    questionnaire: ContextQuestionnaire
    expected_checks: tuple[_ExpectedCheck, ...]
    reference_controls: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class _PreparedCase:
    spec: _BenchmarkCaseSpec
    df: pd.DataFrame
    profile: dict[str, Any]
    payload_bytes_raw: bytes
    payload_sha256: str
    payload_bytes: int
    reference_results: tuple[dict[str, Any], ...]


# Frozen case definitions and expected check signatures (kept strictly separate
# from request payload construction).
_CASE_SPECS: tuple[_BenchmarkCaseSpec, ...] = (
    _BenchmarkCaseSpec(
        case_id="sales",
        label="Sales",
        relative_path="frontend/src/sales_orders.csv",
        expected_sha256="fd7d30fe18265ead0bafcdd5a48f650262972ac39473f478b21af995ae75a78c",
        zip_member=None,
        expected_member_sha256=None,
        sheet_name=None,
        expected_shape=(20, 7),
        projection="full",
        questionnaire=ContextQuestionnaire(
            business_domain="Sales / CRM",
            custom_business_domain=None,
            business_purpose="Audit sales order quality and freshness.",
            primary_key_column="order_id",
            date_column="order_date",
            freshness=FreshnessOptionEnum.thirty_days,
            critical_rules_notes=(
                "Amount must be positive. Validate customer email and order date. "
                "Shipping must be on or after the order date. "
                "Status must be completed, pending, shipped or cancelled."
            ),
        ),
        expected_checks=(
            _ExpectedCheck("amount_positive", "validity", column="amount", expected_format="positive"),
            _ExpectedCheck("customer_email_email", "validity", column="customer_email", expected_format="email"),
            _ExpectedCheck("order_date_datetime", "validity", column="order_date", expected_format="datetime"),
            _ExpectedCheck("ship_ge_order", "consistency", left_col="ship_date", operator=">=", right_col="order_date"),
            _ExpectedCheck(
                "status_allowed",
                "accuracy_list",
                column="status",
                allowed_values=frozenset({"completed", "pending", "shipped", "cancelled"}),
            ),
        ),
        reference_controls=(
            {
                "control_id": "sales_ship_ge_order",
                "kind": "consistency",
                "left_col": "ship_date",
                "operator": ">=",
                "right_col": "order_date",
                "expected_checked": 19,
                "expected_failed": 2,
            },
        ),
    ),
    _BenchmarkCaseSpec(
        case_id="inventory",
        label="Inventory",
        relative_path="frontend/src/inventory.csv",
        expected_sha256="cd367da17e9678738217bf1bab65eaa29dd2eed852ca0e8a33448662cbce5f20",
        zip_member=None,
        expected_member_sha256=None,
        sheet_name=None,
        expected_shape=(12, 6),
        projection="full",
        questionnaire=ContextQuestionnaire(
            business_domain="Inventory",
            custom_business_domain=None,
            business_purpose="Audit inventory records.",
            primary_key_column="sku",
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes=(
                "Units in stock and reorder level must each be non-negative. "
                "Price must be positive. Stock can be below or above the reorder level."
            ),
        ),
        expected_checks=(
            _ExpectedCheck("units_in_stock_nonneg", "non_negative_or_range", column="units_in_stock"),
            _ExpectedCheck("reorder_level_nonneg", "non_negative_or_range", column="reorder_level"),
            _ExpectedCheck("price_positive", "validity", column="price", expected_format="positive"),
        ),
        reference_controls=(
            {
                "control_id": "inventory_unsupported_stock_le_reorder",
                "kind": "consistency",
                "left_col": "units_in_stock",
                "operator": "<=",
                "right_col": "reorder_level",
                "expected_checked": 12,
                "expected_failed": 12,
            },
        ),
    ),
    _BenchmarkCaseSpec(
        case_id="tickets",
        label="Tickets",
        relative_path=None,
        expected_sha256=None,
        zip_member=None,
        expected_member_sha256=None,
        sheet_name=None,
        expected_shape=(8469, 17),
        projection="compact",
        questionnaire=ContextQuestionnaire(
            business_domain="Customer Support",
            custom_business_domain=None,
            business_purpose="Audit support ticket quality and resolution chronology.",
            primary_key_column="Ticket ID",
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes=(
                "Validate customer email and date of purchase. Resolution must be on or after first response. "
                "Ratings are 1 to 5 inclusive. Status must be Open, Closed or Pending Customer Response. "
                "Unresolved tickets may lack resolution or rating."
            ),
        ),
        expected_checks=(
            _ExpectedCheck("customer_email_email", "validity", column="Customer Email", expected_format="email"),
            _ExpectedCheck("purchase_date_datetime", "validity", column="Date of Purchase", expected_format="datetime"),
            _ExpectedCheck(
                "resolution_ge_first_response",
                "consistency",
                left_col="Time to Resolution",
                operator=">=",
                right_col="First Response Time",
            ),
            _ExpectedCheck(
                "rating_range_1_5",
                "accuracy_range",
                column="Customer Satisfaction Rating",
                min_val=1.0,
                max_val=5.0,
            ),
            _ExpectedCheck(
                "ticket_status_allowed",
                "accuracy_list",
                column="Ticket Status",
                allowed_values=frozenset({"open", "closed", "pending customer response"}),
            ),
        ),
        reference_controls=(
            {
                "control_id": "tickets_resolution_ge_first_response",
                "kind": "consistency",
                "left_col": "Time to Resolution",
                "operator": ">=",
                "right_col": "First Response Time",
                "expected_checked": 2769,
                "expected_failed": 1365,
            },
        ),
    ),
    _BenchmarkCaseSpec(
        case_id="power",
        label="Power",
        relative_path="datasets/Data Sample.xlsx",
        expected_sha256="1a9749518415351ae5d80130359ea4a8c18ee6d52c48dd8d3bc0e936266eb0de",
        zip_member=None,
        expected_member_sha256=None,
        sheet_name="Power Connection",
        expected_shape=(10, 39),
        projection="compact",
        questionnaire=ContextQuestionnaire(
            business_domain="Utility operations",
            custom_business_domain=None,
            business_purpose="Audit power application milestones and cycle times.",
            primary_key_column="Receipt No",
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes=(
                "Validate application date. Application verification must be on or after application. "
                "Survey approval must be on or after survey date. Load must be positive and total cycle time "
                "non-negative. Later stages may be blank."
            ),
        ),
        expected_checks=(
            _ExpectedCheck("app_date_datetime", "validity", column="Application Date", expected_format="datetime"),
            _ExpectedCheck(
                "verification_ge_application",
                "consistency",
                left_col="Application Verification Date",
                operator=">=",
                right_col="Application Date",
            ),
            _ExpectedCheck(
                "survey_approval_ge_survey",
                "consistency",
                left_col="Survey Approval",
                operator=">=",
                right_col="Survey Date",
            ),
            _ExpectedCheck("load_positive", "validity", column="Load (KW)", expected_format="positive"),
            _ExpectedCheck("cycle_time_nonneg", "non_negative_or_range", column="Total Cycle Time (Days)"),
        ),
        reference_controls=(
            {
                "control_id": "power_verification_ge_application",
                "kind": "consistency",
                "left_col": "Application Verification Date",
                "operator": ">=",
                "right_col": "Application Date",
                "expected_checked": 6,
                "expected_failed": 0,
            },
            {
                "control_id": "power_survey_approval_ge_survey",
                "kind": "consistency",
                "left_col": "Survey Approval",
                "operator": ">=",
                "right_col": "Survey Date",
                "expected_checked": 5,
                "expected_failed": 0,
            },
        ),
    ),
    _BenchmarkCaseSpec(
        case_id="energy",
        label="Energy",
        relative_path="datasets/hourly-energy-consumption-v3.zip",
        expected_sha256="76636b1d976287a0fb1f0076a1be7767e053944c7080f3b8ad145d494c81bdea",
        zip_member=ENERGY_MEMBER_NAME,
        expected_member_sha256="109d122f7b485555c609eecdec2cd5a03172e0a08acd358d863acc93eb452585",
        sheet_name=None,
        expected_shape=(121273, 2),
        projection="full",
        questionnaire=ContextQuestionnaire(
            business_domain="Energy",
            custom_business_domain=None,
            business_purpose="Audit hourly energy measurements.",
            primary_key_column="Datetime",
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes="Validate the timestamp. AEP_MW must be non-negative. There is no approved upper limit.",
        ),
        expected_checks=(
            _ExpectedCheck("datetime_datetime", "validity", column="Datetime", expected_format="datetime"),
            _ExpectedCheck("aep_mw_nonneg", "non_negative_or_range", column="AEP_MW"),
        ),
        reference_controls=(),
    ),
)

_TOTAL_EXPECTED_CHECKS = sum(len(spec.expected_checks) for spec in _CASE_SPECS)

__all__ = [
    "PINNED_MODELS",
    "REFERENCE_UTC",
    "run_comparison",
]


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _sha256_file(path: Path, *, max_bytes: int = MAX_SOURCE_BYTES) -> str:
    err_msg: str | None = None
    digest_hex = ""
    try:
        if not path.is_file():
            err_msg = "Required benchmark source file is missing."
        else:
            size = path.stat().st_size
            if size > max_bytes:
                err_msg = "Benchmark source file exceeds size limit."
            else:
                digest = hashlib.sha256()
                with path.open("rb") as handle:
                    while True:
                        chunk = handle.read(65536)
                        if not chunk:
                            break
                        digest.update(chunk)
                digest_hex = digest.hexdigest()
    except (OSError, ValueError):
        err_msg = "Benchmark source file could not be read."
    if err_msg is not None:
        raise RuntimeError(err_msg) from None
    return digest_hex


def _load_energy_from_zip(zip_path: Path, member_name: str, expected_member_sha256: str) -> pd.DataFrame:
    err_msg: str | None = None
    raw = b""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            matches = [info for info in archive.infolist() if info.filename == member_name]
            if len(matches) != 1:
                err_msg = "Energy archive member check failed."
            else:
                info = matches[0]
                if info.file_size > MAX_SOURCE_BYTES:
                    err_msg = "Energy archive member exceeds size limit."
                else:
                    with archive.open(info, "r") as handle:
                        raw = handle.read(MAX_SOURCE_BYTES + 1)
    except Exception:
        err_msg = "Energy archive could not be read."
    if err_msg is not None:
        raise RuntimeError(err_msg) from None

    if len(raw) > MAX_SOURCE_BYTES:
        raise RuntimeError("Energy archive member exceeds size limit.")
    if hashlib.sha256(raw).hexdigest() != expected_member_sha256:
        raise RuntimeError("Energy archive member fingerprint mismatch.")

    df: pd.DataFrame | None = None
    parse_err: str | None = None
    try:
        df = pd.read_csv(io.BytesIO(raw), encoding="utf-8-sig", dtype=str, keep_default_na=False)
        df.columns = clean_column_names(list(df.columns))
    except Exception:
        parse_err = "Energy archive member could not be parsed."
    if parse_err is not None or df is None:
        raise RuntimeError(parse_err or "Energy archive member could not be parsed.") from None
    return df


def _build_case_payload(profile: dict[str, Any], spec: _BenchmarkCaseSpec) -> dict[str, Any]:
    payload = build_prompt_payload(profile, spec.questionnaire)
    if spec.projection == "compact":
        payload["columns"] = [
            {
                "name": col["name"],
                "inferred_type": col["inferred_type"],
                "null_count": col["null_count"],
                "unique_count": col["unique_count"],
            }
            for col in payload["columns"]
        ]
    return payload


def _serialize_compact_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8", errors="strict")


def _required_columns_for_spec(spec: _BenchmarkCaseSpec) -> set[str]:
    required: set[str] = set()
    if spec.questionnaire.primary_key_column:
        required.add(spec.questionnaire.primary_key_column)
    if spec.questionnaire.date_column:
        required.add(spec.questionnaire.date_column)
    for chk in spec.expected_checks:
        if chk.column:
            required.add(chk.column)
        if chk.left_col:
            required.add(chk.left_col)
        if chk.right_col:
            required.add(chk.right_col)
    for ctrl in spec.reference_controls:
        required.add(ctrl["left_col"])
        required.add(ctrl["right_col"])
    return required


def _evaluate_reference_control(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    ctrl: dict[str, Any],
) -> dict[str, Any]:
    rule = ConsistencyRule(
        id="ref_con_1",
        enabled=True,
        left_col=ctrl["left_col"],
        operator=ComparisonOperatorEnum(ctrl["operator"]),
        right_col=ctrl["right_col"],
        description="reference control",
    )
    weights = DimensionWeights(
        completeness=20.0,
        uniqueness=20.0,
        validity=20.0,
        consistency=20.0,
        accuracy=10.0,
        timeliness=10.0,
    )
    report = run_deterministic_scoring(
        df=df,
        profile=profile,
        weights=weights,
        rules=SuggestedRules(consistency_rules=[rule]),
        questionnaire=questionnaire,
        reference_now=REFERENCE_UTC,
    )
    con_dim = next(d for d in report["dimensions"] if d.dimension == "consistency")
    return {
        "control_id": ctrl["control_id"],
        "checked_count": con_dim.checked_count,
        "failed_count": con_dim.failed_count,
    }


def _prepare_cases(tickets_path: Path, tickets_sha256: str) -> list[_PreparedCase]:
    if type(tickets_sha256) is not str or not _HEX64_RE.fullmatch(tickets_sha256):
        raise RuntimeError("Invalid tickets SHA-256 format.")
    root = _project_root()
    prepared: list[_PreparedCase] = []

    for spec in _CASE_SPECS:
        source_path: Path | None = None
        path_err = False
        if spec.case_id == "tickets":
            try:
                source_path = Path(tickets_path)
            except Exception:
                path_err = True
            expected_sha = tickets_sha256
        else:
            assert spec.relative_path is not None and spec.expected_sha256 is not None
            source_path = root / spec.relative_path
            expected_sha = spec.expected_sha256
        if path_err or source_path is None:
            raise RuntimeError(f"Benchmark source path is invalid for case '{spec.case_id}'.") from None

        actual_sha = _sha256_file(source_path)
        if actual_sha != expected_sha:
            raise RuntimeError(f"Benchmark source fingerprint mismatch for case '{spec.case_id}'.")

        df: pd.DataFrame | None = None
        sheet_used: str | None = None
        load_err: str | None = None
        try:
            if spec.zip_member is not None:
                assert spec.expected_member_sha256 is not None
                df = _load_energy_from_zip(source_path, spec.zip_member, spec.expected_member_sha256)
                sheet_used = None
            else:
                df, sheet_used = load_dataframe(source_path, sheet_name=spec.sheet_name)
        except Exception:
            load_err = f"Benchmark source load failed for case '{spec.case_id}'."
        if load_err is not None or df is None:
            raise RuntimeError(load_err or f"Benchmark source load failed for case '{spec.case_id}'.") from None

        if tuple(df.shape) != spec.expected_shape:
            raise RuntimeError(f"Benchmark shape mismatch for case '{spec.case_id}'.")

        profile: dict[str, Any] | None = None
        profile_err: str | None = None
        try:
            profile = profile_dataframe(df, f"{spec.case_id}.data", sheet_used)
        except Exception:
            profile_err = f"Benchmark profiling failed for case '{spec.case_id}'."
        if profile_err is not None or profile is None:
            raise RuntimeError(profile_err or f"Benchmark profiling failed for case '{spec.case_id}'.") from None

        if profile.get("warnings"):
            raise RuntimeError(f"Benchmark source produced structural warnings for case '{spec.case_id}'.")

        present_cols = {col["name"] for col in profile["columns"]}
        missing_cols = _required_columns_for_spec(spec) - present_cols
        if missing_cols:
            raise RuntimeError(f"Benchmark source missing required columns for case '{spec.case_id}'.")

        payload_raw = b""
        payload_err: str | None = None
        try:
            payload = _build_case_payload(profile, spec)
            payload_raw = _serialize_compact_payload(payload)
            snapshot = json.loads(payload_raw.decode("utf-8", errors="strict"))
            validate_strict_metadata_payload(snapshot)
        except Exception:
            payload_err = f"Benchmark payload validation failed for case '{spec.case_id}'."
        if payload_err is not None:
            raise RuntimeError(payload_err) from None

        payload_sha = hashlib.sha256(payload_raw).hexdigest()

        ref_results: list[dict[str, Any]] = []
        ref_err: str | None = None
        try:
            for ctrl in spec.reference_controls:
                res = _evaluate_reference_control(df, profile, spec.questionnaire, ctrl)
                if (
                    res["checked_count"] != ctrl["expected_checked"]
                    or res["failed_count"] != ctrl["expected_failed"]
                ):
                    ref_err = f"Reference control drift detected for case '{spec.case_id}'."
                    break
                ref_results.append(res)
        except Exception:
            ref_err = f"Reference control evaluation failed for case '{spec.case_id}'."
        if ref_err is not None:
            raise RuntimeError(ref_err) from None

        prepared.append(
            _PreparedCase(
                spec=spec,
                df=df,
                profile=profile,
                payload_bytes_raw=payload_raw,
                payload_sha256=payload_sha,
                payload_bytes=len(payload_raw),
                reference_results=tuple(ref_results),
            )
        )

    return prepared


def _build_schedule() -> list[dict[str, Any]]:
    case_ids = [spec.case_id for spec in _CASE_SPECS]
    schedule: list[dict[str, Any]] = []
    slot = 1

    # Model 1: listed order, starting with 1a_control on Sales and alternating.
    model1_name, model1_digest = PINNED_MODELS[0]
    for idx, case_id in enumerate(case_ids):
        pair = ("1a_control", "1b") if idx % 2 == 0 else ("1b", "1a_control")
        for variant in pair:
            schedule.append(
                {
                    "slot": slot,
                    "model_name": model1_name,
                    "model_digest_prefix": model1_digest[:12],
                    "case_id": case_id,
                    "variant": variant,
                }
            )
            slot += 1

    # Model 2: reversed case order and reversed starting variant (1b on Energy).
    model2_name, model2_digest = PINNED_MODELS[1]
    for idx, case_id in enumerate(reversed(case_ids)):
        pair = ("1b", "1a_control") if idx % 2 == 0 else ("1a_control", "1b")
        for variant in pair:
            schedule.append(
                {
                    "slot": slot,
                    "model_name": model2_name,
                    "model_digest_prefix": model2_digest[:12],
                    "case_id": case_id,
                    "variant": variant,
                }
            )
            slot += 1

    return schedule


def _matches_expected(
    expected: _ExpectedCheck,
    kind: Literal["validity", "consistency", "accuracy"],
    rule: Any,
) -> bool:
    if expected.kind == "validity":
        return (
            kind == "validity"
            and rule.column == expected.column
            and rule.expected_format.value == expected.expected_format
        )
    if expected.kind == "non_negative_or_range":
        if kind == "validity":
            return rule.column == expected.column and rule.expected_format.value == "non_negative"
        if kind == "accuracy":
            return (
                rule.column == expected.column
                and rule.rule_type == AccuracyRuleTypeEnum.range
                and rule.min_val is not None
                and type(rule.min_val) is not bool
                and float(rule.min_val) == 0.0
                and rule.max_val is None
            )
        return False
    if expected.kind == "consistency":
        if kind != "consistency":
            return False
        op_val = rule.operator.value
        assert expected.operator is not None
        direct = (
            rule.left_col == expected.left_col
            and op_val == expected.operator
            and rule.right_col == expected.right_col
        )
        inverse = (
            rule.left_col == expected.right_col
            and op_val == _INVERSE_OP[expected.operator]
            and rule.right_col == expected.left_col
        )
        return direct or inverse
    if expected.kind == "accuracy_range":
        return (
            kind == "accuracy"
            and rule.column == expected.column
            and rule.rule_type == AccuracyRuleTypeEnum.range
            and rule.min_val is not None
            and rule.max_val is not None
            and type(rule.min_val) is not bool
            and type(rule.max_val) is not bool
            and float(rule.min_val) == expected.min_val
            and float(rule.max_val) == expected.max_val
        )
    if expected.kind == "accuracy_list":
        if kind != "accuracy" or rule.column != expected.column or rule.rule_type != AccuracyRuleTypeEnum.allowed_values:
            return False
        cleaned = {item.strip().lower() for item in (rule.allowed_values or [])}
        return cleaned == expected.allowed_values
    return False


def _match_coverage(
    expected_checks: tuple[_ExpectedCheck, ...],
    validity_rules: list[Any],
    consistency_rules: list[Any],
    accuracy_rules: list[Any],
) -> tuple[list[str], list[str], int]:
    candidates: list[tuple[Literal["validity", "consistency", "accuracy"], Any]] = [
        *[("validity", r) for r in validity_rules],
        *[("consistency", r) for r in consistency_rules],
        *[("accuracy", r) for r in accuracy_rules],
    ]
    used_candidate_indices: set[int] = set()
    matched_ids: list[str] = []
    missed_ids: list[str] = []

    for expected in expected_checks:
        hit_index: int | None = None
        for idx, (kind, rule) in enumerate(candidates):
            if idx in used_candidate_indices:
                continue
            if _matches_expected(expected, kind, rule):
                hit_index = idx
                break
        if hit_index is not None:
            used_candidate_indices.add(hit_index)
            matched_ids.append(expected.check_id)
        else:
            missed_ids.append(expected.check_id)

    extra_count = len(candidates) - len(used_candidate_indices)
    return matched_ids, missed_ids, extra_count


def _to_suggested_rules(draft: BlueprintLLMOutput) -> SuggestedRules:
    return SuggestedRules(
        validity_checks=[
            ValidityRule(
                id=f"val_{idx + 1}",
                enabled=True,
                column=r.column,
                expected_format=r.expected_format,
                description=r.description,
            )
            for idx, r in enumerate(draft.suggested_rules.validity_checks)
        ],
        consistency_rules=[
            ConsistencyRule(
                id=f"con_{idx + 1}",
                enabled=True,
                left_col=r.left_col,
                operator=r.operator,
                right_col=r.right_col,
                description=r.description,
            )
            for idx, r in enumerate(draft.suggested_rules.consistency_rules)
        ],
        accuracy_rules=[
            AccuracyRule(
                id=f"acc_{idx + 1}",
                enabled=True,
                column=r.column,
                rule_type=r.rule_type,
                min_val=r.min_val,
                max_val=r.max_val,
                allowed_values=list(r.allowed_values) if r.allowed_values is not None else None,
                description=r.description,
            )
            for idx, r in enumerate(draft.suggested_rules.accuracy_rules)
        ],
    )


def _canonical_rule_signature(kind: str, rule: Any) -> tuple[Any, ...]:
    if kind == "consistency":
        left, op, right = rule.left_col, rule.operator.value, rule.right_col
        if left < right:
            return (kind, left, op, right)
        return (kind, right, _INVERSE_OP[op], left)
    if kind == "validity":
        return (kind, rule.column, rule.expected_format.value)
    return (
        kind,
        rule.column,
        rule.rule_type.value,
        float(rule.min_val) if rule.min_val is not None else None,
        float(rule.max_val) if rule.max_val is not None else None,
        tuple(sorted(v.strip().lower() for v in (rule.allowed_values or []))),
    )


def _analyze_draft_issues(case_id: str, rules: SuggestedRules) -> tuple[int, list[str], list[str]]:
    seen_sigs: set[tuple[Any, ...]] = set()
    dup_count = 0
    for kind, group in (
        ("validity", rules.validity_checks),
        ("consistency", rules.consistency_rules),
        ("accuracy", rules.accuracy_rules),
    ):
        for r in group:
            sig = _canonical_rule_signature(kind, r)
            if sig in seen_sigs:
                dup_count += 1
            else:
                seen_sigs.add(sig)

    contradictions: list[str] = []
    pair_ops: dict[tuple[str, str], set[str]] = {}
    for r in rules.consistency_rules:
        if r.left_col < r.right_col:
            pair = (r.left_col, r.right_col)
            op = r.operator.value
        else:
            pair = (r.right_col, r.left_col)
            op = _INVERSE_OP[r.operator.value]
        pair_ops.setdefault(pair, set()).add(op)
    for ops in pair_ops.values():
        for a, b in _CONTRADICTORY_OP_PAIRS:
            if a in ops and b in ops:
                contradictions.append("conflicting_consistency_operators")
                break

    val_formats_by_col: dict[str, set[str]] = {}
    for r in rules.validity_checks:
        val_formats_by_col.setdefault(r.column, set()).add(r.expected_format.value)

    ranges_by_col: dict[str, list[tuple[float | None, float | None]]] = {}
    lists_by_col: dict[str, list[frozenset[str]]] = {}
    for r in rules.accuracy_rules:
        if r.rule_type == AccuracyRuleTypeEnum.range:
            min_v = float(r.min_val) if r.min_val is not None else None
            max_v = float(r.max_val) if r.max_val is not None else None
            ranges_by_col.setdefault(r.column, []).append((min_v, max_v))
            fmts = val_formats_by_col.get(r.column, set())
            if max_v is not None and ("non_negative" in fmts and max_v < 0.0):
                contradictions.append("range_conflicts_non_negative")
            if max_v is not None and ("positive" in fmts and max_v <= 0.0):
                contradictions.append("range_conflicts_positive")
        else:
            lists_by_col.setdefault(r.column, []).append(
                frozenset(v.strip().lower() for v in (r.allowed_values or []))
            )

    for col_ranges in ranges_by_col.values():
        lows = [lo for lo, _ in col_ranges if lo is not None]
        highs = [hi for _, hi in col_ranges if hi is not None]
        if lows and highs and max(lows) > min(highs):
            contradictions.append("disjoint_accuracy_ranges")

    for col_lists in lists_by_col.values():
        if len(col_lists) > 1:
            intersection = set(col_lists[0])
            for s in col_lists[1:]:
                intersection &= s
            if not intersection:
                contradictions.append("disjoint_allowed_values")

    unsupported: list[str] = []
    if case_id == "inventory":
        for r in rules.consistency_rules:
            if {r.left_col, r.right_col} == {"units_in_stock", "reorder_level"}:
                unsupported.append("inventory_stock_reorder_comparison")
                break
    if case_id == "energy":
        for r in rules.accuracy_rules:
            if r.column == "AEP_MW" and r.rule_type == AccuracyRuleTypeEnum.range and r.max_val is not None:
                unsupported.append("energy_aep_mw_upper_bound")
                break

    return dup_count, sorted(set(contradictions)), sorted(set(unsupported))


def _attribute_rule_failures(
    prepared: _PreparedCase,
    rules: SuggestedRules,
    weights: DimensionWeights,
) -> list[dict[str, Any]]:
    attributions: list[dict[str, Any]] = []
    for idx, r in enumerate(rules.consistency_rules):
        single = run_deterministic_scoring(
            df=prepared.df,
            profile=prepared.profile,
            weights=weights,
            rules=SuggestedRules(consistency_rules=[r]),
            questionnaire=prepared.spec.questionnaire,
            reference_now=REFERENCE_UTC,
        )
        dim = next(d for d in single["dimensions"] if d.dimension == "consistency")
        attributions.append(
            {
                "dimension": "consistency",
                "rule_index": idx,
                "status": dim.status,
                "checked_count": dim.checked_count,
                "failed_count": dim.failed_count,
            }
        )
    for idx, r in enumerate(rules.accuracy_rules):
        single = run_deterministic_scoring(
            df=prepared.df,
            profile=prepared.profile,
            weights=weights,
            rules=SuggestedRules(accuracy_rules=[r]),
            questionnaire=prepared.spec.questionnaire,
            reference_now=REFERENCE_UTC,
        )
        dim = next(d for d in single["dimensions"] if d.dimension == "accuracy")
        attributions.append(
            {
                "dimension": "accuracy",
                "rule_index": idx,
                "status": dim.status,
                "checked_count": dim.checked_count,
                "failed_count": dim.failed_count,
            }
        )
    for idx, r in enumerate(rules.validity_checks):
        single = run_deterministic_scoring(
            df=prepared.df,
            profile=prepared.profile,
            weights=weights,
            rules=SuggestedRules(validity_checks=[r]),
            questionnaire=prepared.spec.questionnaire,
            reference_now=REFERENCE_UTC,
        )
        dim = next(d for d in single["dimensions"] if d.dimension == "validity")
        attributions.append(
            {
                "dimension": "validity",
                "rule_index": idx,
                "status": dim.status,
                "checked_count": dim.checked_count,
                "failed_count": dim.failed_count,
            }
        )
    return attributions


def _score_slot_result(
    slot_info: dict[str, Any],
    prepared: _PreparedCase,
    draft: BlueprintLLMOutput | None,
    elapsed_seconds: float,
    error_code: str | None,
    *,
    error_reason: str | None = None,
    dispatched_payload_sha256: str | None = None,
    dispatched_payload_bytes: int | None = None,
) -> dict[str, Any]:
    expected_count = len(prepared.spec.expected_checks)
    base: dict[str, Any] = {
        **slot_info,
        "payload_sha256": dispatched_payload_sha256 if dispatched_payload_sha256 is not None else prepared.payload_sha256,
        "payload_bytes": dispatched_payload_bytes if dispatched_payload_bytes is not None else prepared.payload_bytes,
        "elapsed_seconds": elapsed_seconds,
        "expected_checks": expected_count,
    }
    if draft is None:
        return {
            **base,
            "status": "rejected",
            "accepted": False,
            "error_code": error_code or "invalid_response",
            "error_reason": error_reason or "draft_rejected",
            "raw_weight_total": None,
            "raw_total_within_1e6_of_100": None,
            "raw_weight_zero": None,
            "na_weight_share_pct": None,
            "timeliness_weight": None,
            "timeliness_status": None,
            "sales_timeliness_positive": None,
            "historical_timeliness_zero": None,
            "explicit_hits": 0,
            "effective_hits": 0,
            "explicit_matched_ids": [],
            "explicit_missed_ids": [c.check_id for c in prepared.spec.expected_checks],
            "effective_matched_ids": [],
            "effective_missed_ids": [c.check_id for c in prepared.spec.expected_checks],
            "rule_count": 0,
            "validity_count": 0,
            "consistency_count": 0,
            "accuracy_count": 0,
            "over_12_rules": False,
            "extra_rule_count": 0,
            "duplicate_rule_count": 0,
            "contradiction_flags": [],
            "unsupported_flags": [],
            "implicit_validity_used": False,
            "dimension_statuses": {},
            "rule_attributions": [],
        }

    rules = _to_suggested_rules(draft)
    explicit_matched, explicit_missed, extra_count = _match_coverage(
        prepared.spec.expected_checks,
        rules.validity_checks,
        rules.consistency_rules,
        rules.accuracy_rules,
    )
    resolved_validity = resolve_validity_checks(prepared.profile, rules)
    implicit_validity_used = not any(r.enabled for r in rules.validity_checks)
    effective_matched, effective_missed, _ = _match_coverage(
        prepared.spec.expected_checks,
        resolved_validity,
        rules.consistency_rules,
        rules.accuracy_rules,
    )

    raw_weights = draft.weights.model_dump()
    raw_total = float(sum(raw_weights.values()))
    within_100 = abs(raw_total - 100.0) <= 1e-6
    zero_total = raw_total == 0.0

    scoring_out = run_deterministic_scoring(
        df=prepared.df,
        profile=prepared.profile,
        weights=draft.weights,
        rules=rules,
        questionnaire=prepared.spec.questionnaire,
        reference_now=REFERENCE_UTC,
    )
    dim_statuses = {d.dimension: d.status for d in scoring_out["dimensions"]}
    na_raw_sum = sum(raw_weights[d.dimension] for d in scoring_out["dimensions"] if d.status == "not_applicable")
    na_weight_share_pct = ((na_raw_sum / raw_total) * 100.0) if raw_total > 0.0 else None

    timeliness_weight = float(raw_weights["timeliness"])
    dup_count, contradictions, unsupported = _analyze_draft_issues(prepared.spec.case_id, rules)
    rule_count = len(rules.validity_checks) + len(rules.consistency_rules) + len(rules.accuracy_rules)
    attributions = _attribute_rule_failures(prepared, rules, draft.weights)

    return {
        **base,
        "status": "accepted",
        "accepted": True,
        "error_code": None,
        "error_reason": None,
        "raw_weight_total": raw_total,
        "raw_total_within_1e6_of_100": within_100,
        "raw_weight_zero": zero_total,
        "na_weight_share_pct": na_weight_share_pct,
        "timeliness_weight": timeliness_weight,
        "timeliness_status": dim_statuses.get("timeliness"),
        "sales_timeliness_positive": (timeliness_weight > 0.0) if prepared.spec.case_id == "sales" else None,
        "historical_timeliness_zero": (timeliness_weight == 0.0) if prepared.spec.case_id != "sales" else None,
        "explicit_hits": len(explicit_matched),
        "effective_hits": len(effective_matched),
        "explicit_matched_ids": explicit_matched,
        "explicit_missed_ids": explicit_missed,
        "effective_matched_ids": effective_matched,
        "effective_missed_ids": effective_missed,
        "rule_count": rule_count,
        "validity_count": len(rules.validity_checks),
        "consistency_count": len(rules.consistency_rules),
        "accuracy_count": len(rules.accuracy_rules),
        "over_12_rules": rule_count > 12,
        "extra_rule_count": extra_count,
        "duplicate_rule_count": dup_count,
        "contradiction_flags": contradictions,
        "unsupported_flags": unsupported,
        "implicit_validity_used": implicit_validity_used,
        "dimension_statuses": dim_statuses,
        "rule_attributions": attributions,
    }


def _compute_rollups(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rollups: list[dict[str, Any]] = []
    for model_name, model_digest in PINNED_MODELS:
        for variant in ("1a_control", "1b"):
            rows = [r for r in results if r["model_name"] == model_name and r["variant"] == variant]
            accepted = [r for r in rows if r["accepted"]]
            rejected = [r for r in rows if not r["accepted"]]
            na_shares = [r["na_weight_share_pct"] for r in accepted if r["na_weight_share_pct"] is not None]
            sales_accepted = [r for r in accepted if r["case_id"] == "sales"]
            hist_accepted = [r for r in accepted if r["case_id"] != "sales"]
            invalid_or_zero = sum(
                1 for r in accepted if (r["raw_total_within_1e6_of_100"] is False) or (r["raw_weight_zero"] is True)
            )
            unobservable_weight = sum(1 for r in rows if r["na_weight_share_pct"] is None)

            rollups.append(
                {
                    "model_name": model_name,
                    "model_digest_prefix": model_digest[:12],
                    "variant": variant,
                    "cases_total": len(rows),
                    "accepted_count": len(accepted),
                    "rejected_count": len(rejected),
                    "explicit_hits_total": sum(r["explicit_hits"] for r in rows),
                    "effective_hits_total": sum(r["effective_hits"] for r in rows),
                    "expected_checks_total": _TOTAL_EXPECTED_CHECKS,
                    "raw_total_100_count": sum(1 for r in accepted if r["raw_total_within_1e6_of_100"] is True),
                    "invalid_or_zero_total_count": invalid_or_zero,
                    "unobservable_weight_count": unobservable_weight,
                    "mean_na_weight_share_pct": (
                        round(sum(na_shares) / len(na_shares), 2) if na_shares else None
                    ),
                    "na_weight_sample_size": len(na_shares),
                    "sales_timeliness_positive": (
                        sum(1 for r in sales_accepted if r["sales_timeliness_positive"] is True)
                        if sales_accepted
                        else None
                    ),
                    "sales_accepted_count": len(sales_accepted),
                    "historical_timeliness_zero": sum(1 for r in hist_accepted if r["historical_timeliness_zero"] is True),
                    "historical_accepted_count": len(hist_accepted),
                    "over_12_count": sum(1 for r in accepted if r["over_12_rules"]),
                    "duplicate_rule_total": sum(r["duplicate_rule_count"] for r in accepted),
                    "unsupported_flag_cases": sum(1 for r in accepted if r["unsupported_flags"]),
                    "contradiction_flag_cases": sum(1 for r in accepted if r["contradiction_flags"]),
                    "total_elapsed_seconds": round(sum(r["elapsed_seconds"] for r in rows), 2),
                }
            )
    return rollups


def _compute_paired_diffs(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []
    for model_name, model_digest in PINNED_MODELS:
        for spec in _CASE_SPECS:
            ctrl = next(
                r for r in results if r["model_name"] == model_name and r["case_id"] == spec.case_id and r["variant"] == "1a_control"
            )
            cand = next(
                r for r in results if r["model_name"] == model_name and r["case_id"] == spec.case_id and r["variant"] == "1b"
            )
            if ctrl["payload_sha256"] != cand["payload_sha256"]:
                raise RuntimeError("Paired payload hash mismatch detected.")
            diffs.append(
                {
                    "model_name": model_name,
                    "model_digest_prefix": model_digest[:12],
                    "case_id": spec.case_id,
                    "payload_sha256": ctrl["payload_sha256"],
                    "explicit_hits_delta": cand["explicit_hits"] - ctrl["explicit_hits"],
                    "effective_hits_delta": cand["effective_hits"] - ctrl["effective_hits"],
                    "elapsed_delta_seconds": round(cand["elapsed_seconds"] - ctrl["elapsed_seconds"], 2),
                    "control_status": ctrl["status"],
                    "candidate_status": cand["status"],
                }
            )
    return diffs


def _prepare_slot_payload(prepared: _PreparedCase) -> tuple[dict[str, Any], bytes, str]:
    payload_copy = json.loads(prepared.payload_bytes_raw.decode("utf-8", errors="strict"))
    dispatched_bytes = _serialize_compact_payload(payload_copy)
    dispatched_sha = hashlib.sha256(dispatched_bytes).hexdigest()
    return payload_copy, dispatched_bytes, dispatched_sha


def run_comparison(
    *,
    tickets_path: Path,
    tickets_sha256: str,
    live: bool = False,
) -> dict[str, Any]:
    """Validate frozen Wave 1B inputs and optionally execute the 20-slot live comparison."""
    if type(live) is not bool:
        raise ValueError("live must be strictly boolean True or False.")

    prepared_cases = _prepare_cases(tickets_path=tickets_path, tickets_sha256=tickets_sha256)
    cases_by_id = {c.spec.case_id: c for c in prepared_cases}
    schedule = _build_schedule()

    prompt_1a_bytes = len(SYSTEM_PROMPT.encode("utf-8"))
    prompt_1b_bytes = len(build_offline_system_prompt().encode("utf-8"))

    sources_summary = [
        {
            "case_id": c.spec.case_id,
            "label": c.spec.label,
            "shape": list(c.spec.expected_shape),
            "projection": c.spec.projection,
            "warnings": [],
            "expected_checks": len(c.spec.expected_checks),
            "payload_sha256": c.payload_sha256,
            "payload_bytes": c.payload_bytes,
            "reference_controls": list(c.reference_results),
        }
        for c in prepared_cases
    ]

    summary: dict[str, Any] = {
        "live": live,
        "prompt_version": PROMPT_VERSION,
        "catalogue_version": CATALOGUE_VERSION,
        "prompt_bytes_1a_control": prompt_1a_bytes,
        "prompt_bytes_1b": prompt_1b_bytes,
        "reference_utc": REFERENCE_UTC.isoformat(),
        "models": [{"name": name, "digest_prefix": digest[:12]} for name, digest in PINNED_MODELS],
        "sources": sources_summary,
        "schedule": schedule,
        "results": [],
        "rollups": [],
        "paired_diffs": [],
    }
    if not live:
        return summary

    discovered = discover_models()
    by_name = {m.name: m for m in discovered}
    pinned_instances: dict[str, LocalModel] = {}
    for name, expected_digest in PINNED_MODELS:
        found = by_name.get(name)
        if found is None or found.digest != expected_digest:
            raise RuntimeError("Required pinned local Ollama model is missing or changed.")
        pinned_instances[name] = found

    results: list[dict[str, Any]] = []
    for slot_info in schedule:
        model = pinned_instances[slot_info["model_name"]]
        prepared = cases_by_id[slot_info["case_id"]]
        variant = slot_info["variant"]
        payload_copy: dict[str, Any] | None = None
        dispatched_bytes = b""
        dispatched_sha = ""
        slot_prep_err = False
        try:
            payload_copy, dispatched_bytes, dispatched_sha = _prepare_slot_payload(prepared)
        except Exception:
            slot_prep_err = True
        if slot_prep_err or payload_copy is None:
            raise RuntimeError("Benchmark slot payload serialization failed.") from None
        if dispatched_sha != prepared.payload_sha256:
            raise RuntimeError("Dispatched payload hash mismatch detected.")

        provider = OllamaProvider(model, variant=variant)

        t0 = time.perf_counter()
        draft: BlueprintLLMOutput | None = None
        err_code: str | None = None
        err_reason: str | None = None
        infra_error: str | None = None
        try:
            draft = provider.generate(payload_copy)
        except OllamaError as exc:
            if exc.code == "invalid_response" and exc.reason == "draft_rejected":
                err_code = exc.code
                err_reason = exc.reason
            else:
                infra_error = exc.code
        except Exception:
            infra_error = "unexpected_error"
        t1 = time.perf_counter()

        if infra_error is not None:
            raise RuntimeError(f"Benchmark aborted due to infrastructure error: {infra_error}.") from None

        results.append(
            _score_slot_result(
                slot_info,
                prepared,
                draft,
                t1 - t0,
                err_code,
                error_reason=err_reason,
                dispatched_payload_sha256=dispatched_sha,
                dispatched_payload_bytes=len(dispatched_bytes),
            )
        )

    summary["results"] = results
    summary["rollups"] = _compute_rollups(results)
    summary["paired_diffs"] = _compute_paired_diffs(results)
    return summary
