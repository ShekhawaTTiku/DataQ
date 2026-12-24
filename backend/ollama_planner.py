"""Isolated, verified offline planner for DataQ Wave 1D.

Coordinates Wave 1C evidence preflight, independent requirement extraction,
verified local Ollama generation, full-sheet read-only preview, weight checks,
and at most one bounded targeted correction retry. Never persists model text,
creates a final grade or run, mutates source data, falls back silently to an
empty baseline, or routes to cloud providers.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

import pandas as pd

from backend.ollama_evidence import (
    EVIDENCE_VERSION,
    LocalEvidenceError,
    prepare_local_evidence,
    validate_prepared_local_evidence,
)
from backend.ollama_preview import RulePreview
from backend.ollama_prompt import (
    ALLOWED_CORRECTION_CODES,
    CATALOGUE_VERSION,
    PROMPT_VERSION_1C,
    PROMPT_VERSION_1D_CORRECTION,
)
from backend.ollama_provider import (
    KEEP_ALIVE,
    NUM_CTX,
    NUM_PREDICT,
    OLLAMA_BASE_URL,
    OllamaError,
    OllamaProvider,
    QWEN35_MODEL_NAME,
    SEED,
    TEMPERATURE,
)
from backend.ollama_requirements import ExtractedRequirement, extract_requirements
from backend.ollama_verification import (
    CorrectionRecord,
    CoverageItem,
    ExcludedRule,
    UnresolvedIssue,
    VerificationResult,
    WeightReport,
    verify_blueprint,
)
from backend.schemas import (
    AnalyticsSnapshot,
    BlueprintLLMOutput,
    ContextQuestionnaire,
    DimensionRationales,
    DimensionWeights,
    SuggestedRules,
    ValidityRule,
)

OfflinePlanErrorCode = Literal[
    "structure_warning",
    "invalid_profile",
    "budget_exceeded",
    "invalid_provider",
    "unavailable",
    "unsafe_runtime",
    "model_unavailable",
    "model_changed",
    "timeout",
    "busy",
    "invalid_response",
    "no_usable_weight",
    "draft_exhausted",
]

_VALID_PLAN_ERROR_CODES = frozenset(
    {
        "structure_warning",
        "invalid_profile",
        "budget_exceeded",
        "invalid_provider",
        "unavailable",
        "unsafe_runtime",
        "model_unavailable",
        "model_changed",
        "timeout",
        "busy",
        "invalid_response",
        "no_usable_weight",
        "draft_exhausted",
    }
)

_SECURITY_OR_RUNTIME_CODES = frozenset(
    {
        "unsafe_runtime",
        "model_changed",
        "model_unavailable",
        "unavailable",
        "timeout",
        "busy",
    }
)

_NON_RETRYABLE_EXCLUSION_REASONS = frozenset(
    {
        "contradictory_constraint",
        "contradicts_no_validate",
        "contradicts_allow_negative",
        "contradicts_no_upper_bound",
        "contradicts_no_lower_bound",
        "contradicts_optional_blank",
        "contradicts_explicit_exception",
        "contradicts_sign_exception",
        "incompatible_units",
    }
)

AttemptStatus = Literal["accepted", "accepted_with_gaps", "draft_rejected", "error"]
FinalPlanStatus = Literal[
    "accepted",
    "accepted_with_corrections",
    "accepted_with_gaps",
    "accepted_after_retry",
    "accepted_after_retry_with_gaps",
]

__all__ = [
    "AttemptDiagnostics",
    "AttemptRecord",
    "OfflinePlanDraft",
    "OfflinePlanError",
    "PlanProvenance",
    "plan_offline",
]


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    """In-memory sanitized observable record for one model call (never persisted)."""

    attempt_number: int
    status: AttemptStatus
    elapsed_s: float
    error_code: str | None = None
    error_reason: str | None = None
    prompt_eval_count: int | None = None
    eval_count: int | None = None
    done: bool | None = None
    done_reason: str | None = None
    raw_weight_sum: float | None = None
    usable_after_verification: bool = False
    executable_covered_count: int | None = None
    executable_total_count: int | None = None
    repair_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AttemptDiagnostics:
    """Preserves both first-attempt and final outcomes plus retry count for Wave 1F."""

    first_attempt: AttemptRecord
    second_attempt: AttemptRecord | None
    final_status: FinalPlanStatus
    retry_count: int
    used_attempt: int
    total_elapsed_s: float
    correction_codes_sent: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlanProvenance:
    """Exact model, prompt, catalogue, evidence, and runtime settings provenance."""

    endpoint: str
    model_name: str
    model_digest: str
    prompt_version: str
    correction_prompt_version: str | None
    catalogue_version: str
    evidence_version: str
    settings: dict[str, Any] = field(repr=False)


class OfflinePlanError(RuntimeError):
    """Sanitized planning failure offering explicit baseline guidance when applicable."""

    def __init__(
        self,
        code: OfflinePlanErrorCode,
        message: str,
        *,
        baseline_recommended: bool = False,
        retry_count: int = 0,
        first_attempt: AttemptRecord | None = None,
        second_attempt: AttemptRecord | None = None,
        correction_codes_sent: tuple[str, ...] = (),
    ) -> None:
        if code not in _VALID_PLAN_ERROR_CODES:
            raise ValueError("Unsupported offline plan error code.")
        self.code: OfflinePlanErrorCode = code
        self.message = message
        self.baseline_recommended = baseline_recommended
        self.retry_count = retry_count
        self.first_attempt = first_attempt
        self.second_attempt = second_attempt
        self.correction_codes_sent = correction_codes_sent
        super().__init__(message)

    def __repr__(self) -> str:
        return (
            f"OfflinePlanError(code={self.code!r}, "
            f"baseline_recommended={self.baseline_recommended!r}, "
            f"retry_count={self.retry_count!r})"
        )


@dataclass(frozen=True, slots=True)
class OfflinePlanDraft:
    """Typed, safe, review-only offline planning draft (no final grade or writes)."""

    suggested_rules: SuggestedRules = field(repr=False)
    weights: DimensionWeights
    raw_weights: DimensionWeights
    overall_strategy: str = field(repr=False)
    dimension_rationales: DimensionRationales = field(repr=False)
    requirements: tuple[ExtractedRequirement, ...] = field(repr=False)
    coverage: tuple[CoverageItem, ...] = field(repr=False)
    previews: tuple[RulePreview, ...] = field(repr=False)
    resolved_validity_checks: tuple[ValidityRule, ...] = field(repr=False)
    implicit_validity_active: bool
    displaced_implicit_checks: tuple[tuple[str, str], ...] = field(repr=False)
    corrections: tuple[CorrectionRecord, ...] = field(repr=False)
    excluded_rules: tuple[ExcludedRule, ...] = field(repr=False)
    omitted_rules: tuple[ExcludedRule, ...] = field(repr=False)
    unresolved_issues: tuple[UnresolvedIssue, ...] = field(repr=False)
    weight_report: WeightReport = field(repr=False)
    provenance: PlanProvenance
    attempts: AttemptDiagnostics

    def __repr__(self) -> str:
        n_rules = (
            len(self.suggested_rules.validity_checks)
            + len(self.suggested_rules.consistency_rules)
            + len(self.suggested_rules.accuracy_rules)
        )
        return (
            f"OfflinePlanDraft(model={self.provenance.model_name!r}, "
            f"status={self.attempts.final_status!r}, "
            f"rules={n_rules}, "
            f"retries={self.attempts.retry_count}, "
            f"issues={len(self.unresolved_issues)})"
        )


def _filter_allowlisted_codes(codes: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted({c for c in codes if c in ALLOWED_CORRECTION_CODES}))


def _has_useful_checks(ver: VerificationResult) -> bool:
    """Return True when the verified draft has at least one executable, implicit, or built-in check."""
    has_explicit = any(
        r.enabled
        for grp in (
            ver.suggested_rules.validity_checks,
            ver.suggested_rules.consistency_rules,
            ver.suggested_rules.accuracy_rules,
        )
        for r in grp
    )
    has_implicit = bool(ver.implicit_validity_active and ver.resolved_validity_checks)
    has_builtin = any(item.status == "covered_builtin" for item in ver.coverage)
    return has_explicit or has_implicit or has_builtin


def _is_usable_draft(ver: VerificationResult) -> bool:
    """Require usable weights and reject empty drafts stripped of checks or omitting requirements."""
    if not ver.weight_report.is_usable:
        return False
    if _has_useful_checks(ver):
        return True
    if ver.executable_total_count > 0 or ver.excluded_rules:
        return False
    return True


def _is_better_verification(candidate: VerificationResult, incumbent: VerificationResult) -> bool:
    """Compare two verified results conservatively without inventing quality claims."""
    cand_usable = _is_usable_draft(candidate)
    inc_usable = _is_usable_draft(incumbent)
    if cand_usable != inc_usable:
        return cand_usable
    if candidate.executable_covered_count != incumbent.executable_covered_count:
        return candidate.executable_covered_count > incumbent.executable_covered_count
    if len(candidate.repair_codes) != len(incumbent.repair_codes):
        return len(candidate.repair_codes) < len(incumbent.repair_codes)
    if candidate.weight_report.missing_freshness_priority != incumbent.weight_report.missing_freshness_priority:
        return not candidate.weight_report.missing_freshness_priority
    if len(candidate.excluded_rules) != len(incumbent.excluded_rules):
        return len(candidate.excluded_rules) < len(incumbent.excluded_rules)
    return False


def _build_draft(
    blueprint: BlueprintLLMOutput,
    verified: VerificationResult,
    requirements: tuple[ExtractedRequirement, ...],
    provenance: PlanProvenance,
    attempts: AttemptDiagnostics,
) -> OfflinePlanDraft:
    assert verified.weight_report.normalized_weights is not None
    return OfflinePlanDraft(
        suggested_rules=verified.suggested_rules,
        weights=verified.weight_report.normalized_weights,
        raw_weights=verified.weight_report.raw_weights,
        overall_strategy=blueprint.overall_strategy,
        dimension_rationales=blueprint.dimension_rationales,
        requirements=requirements,
        coverage=verified.coverage,
        previews=verified.previews,
        resolved_validity_checks=verified.resolved_validity_checks,
        implicit_validity_active=verified.implicit_validity_active,
        displaced_implicit_checks=verified.displaced_implicit_checks,
        corrections=verified.corrections,
        excluded_rules=verified.excluded_rules,
        omitted_rules=verified.omitted_rules,
        unresolved_issues=verified.unresolved_issues,
        weight_report=verified.weight_report,
        provenance=provenance,
        attempts=attempts,
    )


def _final_status(used_attempt: int, verified: VerificationResult) -> FinalPlanStatus:
    has_gaps = bool(verified.repair_codes) or any(
        issue.severity == "error" for issue in verified.unresolved_issues
    ) or (verified.executable_covered_count < verified.executable_total_count)
    if used_attempt == 2:
        return "accepted_after_retry_with_gaps" if has_gaps else "accepted_after_retry"
    if has_gaps:
        return "accepted_with_gaps"
    if verified.corrections or verified.excluded_rules or verified.omitted_rules:
        return "accepted_with_corrections"
    return "accepted"


def _make_provenance(provider: OllamaProvider, *, retried: bool) -> PlanProvenance:
    settings: dict[str, Any] = {
        "num_ctx": NUM_CTX,
        "num_predict": NUM_PREDICT,
        "temperature": TEMPERATURE,
        "seed": SEED,
        "keep_alive": KEEP_ALIVE,
        "stream": False,
    }
    if provider.model_name == QWEN35_MODEL_NAME:
        settings["think"] = False
    return PlanProvenance(
        endpoint=OLLAMA_BASE_URL,
        model_name=provider.model_name,
        model_digest=provider.model_digest,
        prompt_version=PROMPT_VERSION_1C,
        correction_prompt_version=PROMPT_VERSION_1D_CORRECTION if retried else None,
        catalogue_version=CATALOGUE_VERSION,
        evidence_version=EVIDENCE_VERSION,
        settings=settings,
    )


def _safe_call(
    provider: OllamaProvider,
    prepared: Any,
    *,
    attempt_number: int,
    correction_codes: tuple[str, ...] | None = None,
) -> tuple[BlueprintLLMOutput | None, dict[str, Any], float, OllamaError | None]:
    started = time.monotonic()
    metrics: dict[str, Any] = {
        "prompt_eval_count": None,
        "eval_count": None,
        "done": None,
        "done_reason": None,
    }
    blueprint: BlueprintLLMOutput | None = None
    caught: OllamaError | None = None
    unexpected = False
    try:
        blueprint, _returned_metrics = provider._generate_evidence_with_metrics(
            prepared,
            correction_codes=correction_codes,
            metrics_out=metrics,
        )
    except OllamaError as exc:
        caught = exc
    except Exception:
        unexpected = True
    elapsed = round(max(0.0, time.monotonic() - started), 4)
    if unexpected:
        metrics = {
            "prompt_eval_count": None,
            "eval_count": None,
            "done": None,
            "done_reason": None,
        }
        caught = OllamaError("invalid_response", "Local offline planning call failed internally.")
    elif caught is not None and not (caught.code == "invalid_response" and caught.reason == "draft_rejected"):
        # Never attribute infrastructure, envelope, runtime, or identity errors to the model.
        metrics = {
            "prompt_eval_count": None,
            "eval_count": None,
            "done": None,
            "done_reason": None,
        }
    return blueprint, metrics, elapsed, caught


def plan_offline(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    provider: OllamaProvider,
    *,
    analytics: AnalyticsSnapshot | None = None,
) -> OfflinePlanDraft:
    """Run isolated, verified local planning with at most one targeted correction retry."""
    if not isinstance(provider, OllamaProvider):
        raise OfflinePlanError(
            "invalid_provider",
            "Offline planning requires an explicit OllamaProvider instance.",
            baseline_recommended=True,
        )

    expected_model_name = provider.model_name
    expected_model_digest = provider.model_digest

    # 1. Wave 1C preflight before any I/O or lock acquisition
    prepared = None
    ev_err: LocalEvidenceError | None = None
    ev_unexpected = False
    try:
        prepared = prepare_local_evidence(df, profile, questionnaire, analytics=analytics)
        validate_prepared_local_evidence(prepared)
    except LocalEvidenceError as exc:
        ev_err = exc
    except Exception:
        ev_unexpected = True

    if ev_err is not None:
        raise OfflinePlanError(
            ev_err.code,
            ev_err.message,
            baseline_recommended=True,
        ) from None
    if ev_unexpected or prepared is None:
        raise OfflinePlanError(
            "invalid_profile",
            "Prepared local evidence failed preflight validation.",
            baseline_recommended=True,
        ) from None

    # 2. Independent requirement extraction (never reads model output)
    req_report = extract_requirements(profile, questionnaire)

    # 3. Primary model call (Attempt 1)
    t_start = time.monotonic()
    bp1, m1, elapsed1, err1 = _safe_call(provider, prepared, attempt_number=1)

    if err1 is not None:
        if err1.code == "invalid_response" and err1.reason == "draft_rejected":
            rec1 = AttemptRecord(
                attempt_number=1,
                status="draft_rejected",
                elapsed_s=elapsed1,
                error_code=err1.code,
                error_reason=err1.reason,
                prompt_eval_count=m1["prompt_eval_count"],
                eval_count=m1["eval_count"],
                done=m1["done"],
                done_reason=m1["done_reason"],
                usable_after_verification=False,
                repair_codes=("draft_rejected",),
            )
            correction_codes: tuple[str, ...] = ("draft_rejected",)
            ver1: VerificationResult | None = None
        else:
            rec1 = AttemptRecord(
                attempt_number=1,
                status="error",
                elapsed_s=elapsed1,
                error_code=err1.code,
                error_reason=err1.reason,
                prompt_eval_count=m1["prompt_eval_count"],
                eval_count=m1["eval_count"],
                done=m1["done"],
                done_reason=m1["done_reason"],
                usable_after_verification=False,
            )
            # Never retry transport, timeout, runtime, identity, busy, or internal errors
            plan_code: OfflinePlanErrorCode = (
                err1.code if err1.code in _VALID_PLAN_ERROR_CODES else "invalid_response"  # type: ignore[assignment]
            )
            raise OfflinePlanError(
                plan_code,
                err1.message,
                baseline_recommended=True,
                retry_count=0,
                first_attempt=rec1,
            ) from None
    else:
        assert bp1 is not None
        ver1 = verify_blueprint(df, profile, questionnaire, bp1, requirements=req_report)
        usable1 = _is_usable_draft(ver1)
        has_gap1 = bool(ver1.repair_codes) or not usable1
        rec1 = AttemptRecord(
            attempt_number=1,
            status="accepted_with_gaps" if has_gap1 else "accepted",
            elapsed_s=elapsed1,
            prompt_eval_count=m1["prompt_eval_count"],
            eval_count=m1["eval_count"],
            done=m1["done"],
            done_reason=m1["done_reason"],
            raw_weight_sum=ver1.weight_report.raw_total,
            usable_after_verification=usable1,
            executable_covered_count=ver1.executable_covered_count,
            executable_total_count=ver1.executable_total_count,
            repair_codes=ver1.repair_codes,
        )
        correction_codes = _filter_allowlisted_codes(ver1.retryable_repair_codes)

    # 4. Clean usable draft with no retryable issues -> return immediately (1 call)
    if ver1 is not None and _is_usable_draft(ver1) and not correction_codes:
        diagnostics = AttemptDiagnostics(
            first_attempt=rec1,
            second_attempt=None,
            final_status=_final_status(1, ver1),
            retry_count=0,
            used_attempt=1,
            total_elapsed_s=round(max(0.0, time.monotonic() - t_start), 4),
            correction_codes_sent=(),
        )
        return _build_draft(
            bp1,  # type: ignore[arg-type]
            ver1,
            req_report.requirements,
            _make_provenance(provider, retried=False),
            diagnostics,
        )

    # Never retry solely for unresolved business conflicts, opt-outs, exceptions, or unit guards.
    if (
        ver1 is not None
        and not _is_usable_draft(ver1)
        and not correction_codes
        and ver1.weight_report.is_usable
        and ver1.executable_total_count == 0
        and ver1.excluded_rules
        and all(e.reason_code in _NON_RETRYABLE_EXCLUSION_REASONS for e in ver1.excluded_rules)
    ):
        raise OfflinePlanError(
            "draft_exhausted",
            "No executable offline checks survived after applying unresolved conflicts, exclusions, or unit guards. Choose the local baseline explicitly.",
            baseline_recommended=True,
            retry_count=0,
            first_attempt=rec1,
        ) from None

    # Ensure there is at least one valid allowlisted correction code for retry
    if not correction_codes:
        if ver1 is not None and not ver1.weight_report.is_usable:
            correction_codes = ("weights_zero_total",) if ver1.weight_report.zero_total else ("weights_on_unavailable",)
        else:
            correction_codes = ("draft_rejected",)

    # 5. Confirm exact same verified model identity before retry
    if provider.model_name != expected_model_name or provider.model_digest != expected_model_digest:
        raise OfflinePlanError(
            "model_changed",
            "Selected local model identity changed before correction attempt.",
            baseline_recommended=True,
            retry_count=0,
            first_attempt=rec1,
        ) from None

    # 6. Single bounded correction retry (Attempt 2)
    bp2, m2, elapsed2, err2 = _safe_call(
        provider,
        prepared,
        attempt_number=2,
        correction_codes=correction_codes,
    )

    if err2 is not None:
        is_recoverable_draft = err2.code == "invalid_response" and err2.reason == "draft_rejected"
        rec2_status: AttemptStatus = "draft_rejected" if is_recoverable_draft else "error"
        rec2 = AttemptRecord(
            attempt_number=2,
            status=rec2_status,
            elapsed_s=elapsed2,
            error_code=err2.code,
            error_reason=err2.reason,
            prompt_eval_count=m2["prompt_eval_count"],
            eval_count=m2["eval_count"],
            done=m2["done"],
            done_reason=m2["done_reason"],
            usable_after_verification=False,
        )
        # Fail closed on every non-draft_rejected error on Attempt 2
        # (provider, transport, timeout, envelope, remote indicator, internal, or identity).
        if not is_recoverable_draft:
            plan_code2: OfflinePlanErrorCode = (
                err2.code if err2.code in _VALID_PLAN_ERROR_CODES else "invalid_response"  # type: ignore[assignment]
            )
            raise OfflinePlanError(
                plan_code2,
                err2.message,
                baseline_recommended=True,
                retry_count=1,
                first_attempt=rec1,
                second_attempt=rec2,
                correction_codes_sent=correction_codes,
            ) from None
        # Only after a genuine identity-verified draft rejection may a usable
        # Attempt 1 partial draft be returned with explicit residual gaps.
        if bp1 is not None and ver1 is not None and _is_usable_draft(ver1):
            diagnostics = AttemptDiagnostics(
                first_attempt=rec1,
                second_attempt=rec2,
                final_status="accepted_with_gaps",
                retry_count=1,
                used_attempt=1,
                total_elapsed_s=round(max(0.0, time.monotonic() - t_start), 4),
                correction_codes_sent=correction_codes,
            )
            return _build_draft(
                bp1,
                ver1,
                req_report.requirements,
                _make_provenance(provider, retried=True),
                diagnostics,
            )
        raise OfflinePlanError(
            "draft_exhausted",
            "Offline planning could not produce a valid draft after one correction attempt. Choose the local baseline explicitly.",
            baseline_recommended=True,
            retry_count=1,
            first_attempt=rec1,
            second_attempt=rec2,
            correction_codes_sent=correction_codes,
        ) from None

    assert bp2 is not None
    ver2 = verify_blueprint(df, profile, questionnaire, bp2, requirements=req_report)
    usable2 = _is_usable_draft(ver2)
    has_gap2 = bool(ver2.repair_codes) or not usable2
    rec2 = AttemptRecord(
        attempt_number=2,
        status="accepted_with_gaps" if has_gap2 else "accepted",
        elapsed_s=elapsed2,
        prompt_eval_count=m2["prompt_eval_count"],
        eval_count=m2["eval_count"],
        done=m2["done"],
        done_reason=m2["done_reason"],
        raw_weight_sum=ver2.weight_report.raw_total,
        usable_after_verification=usable2,
        executable_covered_count=ver2.executable_covered_count,
        executable_total_count=ver2.executable_total_count,
        repair_codes=ver2.repair_codes,
    )

    # Select best usable safe draft without losing Attempt 1 or Attempt 2 records
    chosen_bp: BlueprintLLMOutput | None = None
    chosen_ver: VerificationResult | None = None
    used_attempt = 0

    if ver1 is not None and bp1 is not None and _is_usable_draft(ver1):
        if usable2 and _is_better_verification(ver2, ver1):
            chosen_bp, chosen_ver, used_attempt = bp2, ver2, 2
        else:
            chosen_bp, chosen_ver, used_attempt = bp1, ver1, 1
    elif usable2:
        chosen_bp, chosen_ver, used_attempt = bp2, ver2, 2

    if chosen_bp is None or chosen_ver is None:
        fail_code: OfflinePlanErrorCode = (
            "no_usable_weight"
            if (ver1 is not None or ver2 is not None) and not ver2.weight_report.is_usable
            else "draft_exhausted"
        )
        raise OfflinePlanError(
            fail_code,
            "No usable offline draft remained after verification and one correction attempt. Choose the local baseline explicitly.",
            baseline_recommended=True,
            retry_count=1,
            first_attempt=rec1,
            second_attempt=rec2,
            correction_codes_sent=correction_codes,
        ) from None

    diagnostics = AttemptDiagnostics(
        first_attempt=rec1,
        second_attempt=rec2,
        final_status=_final_status(used_attempt, chosen_ver),
        retry_count=1,
        used_attempt=used_attempt,
        total_elapsed_s=round(max(0.0, time.monotonic() - t_start), 4),
        correction_codes_sent=correction_codes,
    )
    return _build_draft(
        chosen_bp,
        chosen_ver,
        req_report.requirements,
        _make_provenance(provider, retried=True),
        diagnostics,
    )
