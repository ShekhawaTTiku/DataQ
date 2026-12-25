"""Server-side adapter integrating verified Wave 1D local Ollama planning into DataQ.

Enforces opt-in routing, pinned model identity, sensitive-text blocking,
strict source/profile/analytics/reader binding, safe fixed errors, connection-
free inference, fresh post-inference verification, parent-to-child provenance
consistency, and typed review projection. Never imports benchmark modules,
enables cloud fallback, probes Ollama outside explicit offline planning
requests, or leaks raw prompt, model output, request text, or exception details.
"""

from __future__ import annotations

import hmac
import json
import math
import re
from typing import Any, Literal

import pandas as pd
from fastapi import Request
from pydantic import BaseModel, TypeAdapter, ValidationError

from backend import analytics as analytics_mod
from backend.database import Blueprint, BlueprintDetails
from backend.llm_service import build_prompt_payload, requires_local_planning
from backend.ollama_planner import (
    AttemptDiagnostics,
    AttemptRecord,
    OfflinePlanDraft,
    OfflinePlanError,
    plan_offline,
)
from backend.ollama_prompt import parse_strict_json_object
from backend.ollama_provider import (
    KEEP_ALIVE,
    LocalModel,
    NUM_CTX,
    NUM_PREDICT,
    OLLAMA_BASE_URL,
    OllamaProvider,
    SEED,
    TEMPERATURE,
)
from backend.ollama_review_quality import OfflineSelectionError, complete_and_explain_draft
from backend.ollama_verification import (
    CorrectionRecord,
    CoverageItem,
    ExcludedRule,
    UnresolvedIssue,
    VerificationResult,
    WeightReport,
    reverify_draft,
)
from backend.profiler import profile_dataframe
from backend.schemas import (
    AnalyticsSnapshot,
    ContextQuestionnaire,
    DimensionWeights,
    OfflineApprovalProvenance,
    OfflineAttemptRecord,
    OfflineAttemptSummary,
    OfflineCorrectionRecord,
    OfflineCoverageItem,
    OfflineDisplacedCheck,
    OfflineExcludedRule,
    OfflineInitialDraft,
    OfflineProvenance,
    OfflineReview,
    OfflineRulePreview,
    OfflineUnresolvedIssue,
    OfflineWeightReport,
    ReaderSpec,
    RuleOrigin,
    ScoreInput,
    SuggestedRules,
    ValidityRule,
)
from backend.scoring import SCORING_VERSION
from backend.storage import canonical_hash, schema_hash as compute_schema_hash

PINNED_MODEL_NAME = "qwen3.5:4b-q4_K_M"
PINNED_MODEL_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
REVIEW_VERSION = "offline-review-v1"
PROMPT_VERSION = "offline-1c-v1"
CORRECTION_PROMPT_VERSION = "offline-1d-correction-v1"
CATALOGUE_VERSION = "rule-catalogue-v1"
EVIDENCE_VERSION = "offline-evidence-v1"
REVIEW_HEADER = "X-DataQ-Offline-Review"

# Enough headroom for legacy Rule Studio max (100 custom rules x 200 distinct 200-char values)
# including JSON escaping and duplicated description strings.
MAX_BLUEPRINT_BODY_BYTES = 128 * 1024
MAX_SCORE_BODY_BYTES = 32 * 1024 * 1024
MAX_REVISION_BODY_BYTES = 32 * 1024 * 1024

_ALLOWED_BLUEPRINT_QUERY_KEYS = frozenset({"mode", "use_cloud", "expected_profile_id"})
_ALLOWED_INFERRED_TYPES = frozenset({"numeric", "datetime", "boolean", "categorical", "text"})
_REQUIRED_COL_KEYS = frozenset(
    {"name", "inferred_type", "null_count", "unique_count", "null_percentage", "unique_percentage"}
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_BOOL_ADAPTER = TypeAdapter(bool)

_PINNED_SETTINGS: dict[str, Any] = {
    "num_ctx": NUM_CTX,
    "num_predict": NUM_PREDICT,
    "temperature": TEMPERATURE,
    "seed": SEED,
    "keep_alive": KEEP_ALIVE,
    "stream": False,
    "think": False,
}

# Exact static messages emitted by the protected provider/planner when a call fails
# internally or the local Ollama service returns an unsuccessful/error response.
_SERVICE_FAILURE_MESSAGES = frozenset(
    {
        "Local offline planning call failed internally.",
        "Local Ollama returned an unsuccessful status.",
        "Local Ollama returned an error response.",
        "Local Ollama response cleanup failed.",
    }
)

_ERROR_MAP: dict[str, tuple[int, str, str]] = {
    "structure_warning": (
        422,
        "structure_warning",
        "Structural warning detected on the selected sheet. Verify headers and reprofile before using Offline AI, or choose the local baseline.",
    ),
    "invalid_profile": (
        422,
        "invalid_profile",
        "The active dataset profile or questionnaire is invalid for Offline AI. Review your context or choose the local baseline.",
    ),
    "budget_exceeded": (
        422,
        "budget_exceeded",
        "This dataset context exceeds the local Offline AI prompt size limit. Shorten notes or choose the local baseline.",
    ),
    "invalid_provider": (
        503,
        "invalid_provider",
        "Local Offline AI provider configuration is invalid. Retry or choose the local baseline.",
    ),
    "unavailable": (
        503,
        "unavailable",
        "Local Ollama service is unavailable. Start Ollama locally to retry, or choose the local baseline.",
    ),
    "unsafe_runtime": (
        503,
        "unsafe_runtime",
        "Local Ollama runtime could not be verified as cloud-disabled and safe. Check OLLAMA_NO_CLOUD and HTTP logging settings, or choose the local baseline.",
    ),
    "busy": (
        503,
        "busy",
        "Local Ollama is busy with another request. Wait briefly and retry, or choose the local baseline.",
    ),
    "model_unavailable": (
        409,
        "model_unavailable",
        "The pinned local model qwen3.5:4b-q4_K_M is unavailable in local Ollama. Restore the pinned model to retry, or choose the local baseline.",
    ),
    "model_changed": (
        409,
        "model_changed",
        "The local model digest does not match the pinned qwen3.5:4b-q4_K_M identity. Offline AI stopped for safety; restore the pinned model or choose the local baseline.",
    ),
    "timeout": (
        504,
        "timeout",
        "Local Ollama request timed out. Retry later or choose the local baseline.",
    ),
    "invalid_response": (
        502,
        "invalid_response",
        "Local Ollama returned an invalid or unusable blueprint response. Retry or choose the local baseline.",
    ),
    "no_usable_weight": (
        502,
        "no_usable_weight",
        "Local Ollama did not produce usable dimension weights. Retry or choose the local baseline.",
    ),
    "draft_exhausted": (
        502,
        "draft_exhausted",
        "Local Ollama did not produce a usable draft after verification. Retry or choose the local baseline.",
    ),
}


class OfflineDemoError(RuntimeError):
    """Sanitized API error with fixed safe detail text and machine-readable code."""

    def __init__(self, status_code: int, code: str, detail: str) -> None:
        self.status_code = status_code
        self.code = code
        self.detail = detail
        super().__init__(detail)

    def __repr__(self) -> str:
        return f"OfflineDemoError(status_code={self.status_code!r}, code={self.code!r})"


def json_body_openapi(model: type[BaseModel]) -> dict[str, Any]:
    """Reference a component schema in OpenAPI for Request-parsed routes."""
    return {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"$ref": f"#/components/schemas/{model.__name__}"}
                }
            },
        }
    }


def install_openapi_request_models(app: Any, models: tuple[type[BaseModel], ...]) -> None:
    """Register Request-parsed request models in components.schemas and document the offline review header."""
    from fastapi.openapi.utils import get_openapi

    def custom_openapi() -> dict[str, Any]:
        if getattr(app, "openapi_schema", None) is not None:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            openapi_version=app.openapi_version,
            summary=app.summary,
            description=app.description,
            terms_of_service=app.terms_of_service,
            contact=app.contact,
            license_info=app.license_info,
            routes=app.routes,
            tags=app.openapi_tags,
            servers=app.servers,
        )
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        for model in models:
            model_schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
            defs = model_schema.pop("$defs", {})
            for def_name, def_schema in defs.items():
                components.setdefault(def_name, def_schema)
            components[model.__name__] = model_schema

        score_post = (
            schema.get("paths", {})
            .get("/api/datasets/{dataset_id}/score", {})
            .get("post")
        )
        if isinstance(score_post, dict):
            params = score_post.setdefault("parameters", [])
            if not any(p.get("in") == "header" and p.get("name") == REVIEW_HEADER for p in params):
                params.append(
                    {
                        "name": REVIEW_HEADER,
                        "in": "header",
                        "required": False,
                        "description": (
                            "Required 64-hex review fingerprint header when scoring an "
                            "Offline AI (provider_used=ollama) blueprint."
                        ),
                        "schema": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    }
                )
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi


def parse_blueprint_query(
    request: Request,
) -> tuple[Literal["legacy", "offline"], bool, str | None]:
    """Strictly validate blueprint query params without ignoring unknown or duplicate keys."""
    seen: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key not in _ALLOWED_BLUEPRINT_QUERY_KEYS:
            raise OfflineDemoError(
                422,
                "invalid_request",
                "Unsupported routing parameter on blueprint request.",
            )
        if key in seen:
            raise OfflineDemoError(
                422,
                "invalid_request",
                "Duplicate routing parameters are not allowed.",
            )
        seen[key] = value

    if "mode" in seen:
        mode = seen["mode"]
        if mode != "offline":
            raise OfflineDemoError(
                422,
                "invalid_mode",
                "Unsupported planning mode. Only mode=offline is accepted.",
            )
        if "use_cloud" in seen:
            raw_cloud = seen["use_cloud"].strip().lower()
            if raw_cloud == "false":
                use_cloud = False
            elif raw_cloud == "true":
                raise OfflineDemoError(
                    422,
                    "conflicting_flags",
                    "Offline planning cannot be combined with use_cloud=true.",
                )
            else:
                raise OfflineDemoError(
                    422,
                    "invalid_use_cloud",
                    "Invalid use_cloud flag for offline planning. Omit it or pass false.",
                )
        else:
            use_cloud = False

        expected_profile_id = seen.get("expected_profile_id")
        if (
            expected_profile_id is None
            or not expected_profile_id.strip()
            or expected_profile_id != expected_profile_id.strip()
        ):
            raise OfflineDemoError(
                422,
                "missing_profile_id",
                "Offline planning requires an explicit current expected_profile_id.",
            )
        return "offline", use_cloud, expected_profile_id

    use_cloud = True
    if "use_cloud" in seen:
        try:
            use_cloud = bool(_BOOL_ADAPTER.validate_python(seen["use_cloud"]))
        except ValidationError:
            raise OfflineDemoError(
                422,
                "invalid_use_cloud",
                "Invalid use_cloud flag. Pass true or false.",
            ) from None
    return "legacy", use_cloud, seen.get("expected_profile_id")


def parse_context_questionnaire(body_bytes: bytes) -> ContextQuestionnaire:
    """Strictly parse a ContextQuestionnaire JSON body with safe fixed 422 errors."""
    if not body_bytes or len(body_bytes) > MAX_BLUEPRINT_BODY_BYTES:
        raise OfflineDemoError(
            422,
            "invalid_request",
            "Invalid questionnaire request body. Review the context fields and try again.",
        )
    try:
        raw_text = body_bytes.decode("utf-8", errors="strict")
        parsed = parse_strict_json_object(raw_text)
        return ContextQuestionnaire.model_validate(parsed)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, ValidationError, RecursionError):
        raise OfflineDemoError(
            422,
            "invalid_request",
            "Invalid questionnaire input. Review the required context fields and try again.",
        ) from None


def parse_score_input_raw(body_bytes: bytes) -> tuple[ScoreInput, dict[str, Any]]:
    """Strictly parse ScoreInput JSON body and return both the model and raw object."""
    if not body_bytes or len(body_bytes) > MAX_SCORE_BODY_BYTES:
        raise OfflineDemoError(
            422,
            "invalid_request",
            "Invalid scoring request body. Review weights, rule switches, and context.",
        )
    try:
        raw_text = body_bytes.decode("utf-8", errors="strict")
        parsed = parse_strict_json_object(raw_text)
        return ScoreInput.model_validate(parsed), parsed
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, ValidationError, RecursionError):
        raise OfflineDemoError(
            422,
            "invalid_request",
            "Invalid scoring input. Review weights, rule switches, and context.",
        ) from None


def require_explicit_bool_switches(raw_payload: dict[str, Any]) -> None:
    """Require every rule in an offline preview or approval request to carry a Boolean enabled key."""
    rules_obj = raw_payload.get("rules")
    if not isinstance(rules_obj, dict):
        raise OfflineDemoError(
            422,
            "invalid_request",
            "Every rule in an offline review or approval request must include an explicit Boolean enabled switch.",
        )
    for group in SuggestedRules.model_fields:
        items = rules_obj.get(group)
        if not isinstance(items, list):
            raise OfflineDemoError(
                422,
                "invalid_request",
                "Every rule group in an offline review or approval request must be a list.",
            )
        for item in items:
            if not isinstance(item, dict) or "enabled" not in item or type(item["enabled"]) is not bool:
                raise OfflineDemoError(
                    422,
                    "invalid_request",
                    "Every rule in an offline review or approval request must include an explicit Boolean enabled switch.",
                )


def parse_revision_body(body_bytes: bytes, revision_cls: type[BaseModel]) -> Any:
    """Strictly parse rules.Revision with safe fixed 422 errors (zero marker echo)."""
    if not body_bytes or len(body_bytes) > MAX_REVISION_BODY_BYTES:
        raise OfflineDemoError(
            422,
            "invalid_request",
            "Invalid revision request body. Review weights, switches, and custom rules.",
        )
    try:
        raw_text = body_bytes.decode("utf-8", errors="strict")
        parsed = parse_strict_json_object(raw_text)
        return revision_cls.model_validate(parsed)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, ValidationError, RecursionError):
        raise OfflineDemoError(
            422,
            "invalid_request",
            "Invalid revision input. Review weights, switches, and custom rules.",
        ) from None


def check_no_sensitive_metadata(
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
) -> None:
    """Reject allowed metadata and questionnaire answers containing sensitive patterns before Ollama I/O."""
    try:
        payload = build_prompt_payload(profile, questionnaire)
        has_secret = requires_local_planning(payload)
    except Exception:
        raise OfflineDemoError(
            422,
            "invalid_profile",
            "Could not validate dataset metadata before Offline AI planning.",
        ) from None
    if has_secret:
        raise OfflineDemoError(
            422,
            "sensitive_input",
            "Possible private text or credentials were detected in column names or context answers. Remove sensitive text before using Offline AI, or choose the local baseline.",
        )


def _is_finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(float(value))


def compute_source_binding(
    *,
    dataset_id: str,
    file_sha256: str,
    selected_sheet: str | None,
    reader: ReaderSpec,
    profile_id: str,
    schema_hash: str,
    profile: dict[str, Any],
    analytics_snap: AnalyticsSnapshot | None,
) -> str:
    """Canonical hash binding an offline draft to its exact verified source, reader, profile, and stats."""
    columns = [
        [
            c["name"],
            c["inferred_type"],
            c["null_count"],
            c["unique_count"],
            c["null_percentage"],
            c["unique_percentage"],
        ]
        for c in profile["columns"]
    ]
    return canonical_hash(
        "offline-source:1",
        {
            "dataset_id": dataset_id,
            "file_sha256": file_sha256,
            "selected_sheet": selected_sheet,
            "reader": reader.model_dump(mode="json"),
            "profile_id": profile_id,
            "schema_hash": schema_hash,
            "row_count": profile["row_count"],
            "col_count": profile["col_count"],
            "overall_null_percentage": profile["overall_null_percentage"],
            "columns": columns,
            "warnings": profile["warnings"],
            "analytics_hash": (
                canonical_hash("analytics:1", analytics_snap.model_dump(mode="json"))
                if analytics_snap is not None
                else None
            ),
        },
    )


def validate_profile_shape(profile_json: str) -> dict[str, Any]:
    """Validate stored profile JSON structure and column field types before any column lookup."""
    try:
        profile = json.loads(profile_json)
    except (ValueError, TypeError):
        raise OfflineDemoError(
            409,
            "stale_profile",
            "The stored dataset profile is unreadable. Reselect the sheet or upload again.",
        ) from None

    if not isinstance(profile, dict):
        raise OfflineDemoError(
            409, "stale_profile", "The stored dataset profile is invalid. Reselect the sheet or upload again."
        )

    columns = profile.get("columns")
    row_count = profile.get("row_count")
    col_count = profile.get("col_count")
    warnings = profile.get("warnings")
    overall_null_pct = profile.get("overall_null_percentage")

    if (
        not isinstance(columns, list)
        or type(row_count) is not int
        or row_count < 0
        or type(col_count) is not int
        or col_count < 0
        or len(columns) != col_count
        or not isinstance(warnings, list)
        or not all(type(w) is str for w in warnings)
        or not _is_finite_number(overall_null_pct)
    ):
        raise OfflineDemoError(
            409, "stale_profile", "The stored dataset profile is incomplete or invalid. Reselect the sheet or upload again."
        )

    for col in columns:
        if not isinstance(col, dict) or not _REQUIRED_COL_KEYS.issubset(col.keys()):
            raise OfflineDemoError(
                409, "stale_profile", "Stored column metadata is incomplete. Reselect the sheet or upload again."
            )
        if (
            type(col["name"]) is not str
            or type(col["inferred_type"]) is not str
            or col["inferred_type"] not in _ALLOWED_INFERRED_TYPES
            or type(col["null_count"]) is not int
            or type(col["unique_count"]) is not int
            or not _is_finite_number(col["null_percentage"])
            or not _is_finite_number(col["unique_percentage"])
        ):
            raise OfflineDemoError(
                409, "stale_profile", "Stored column metadata is invalid. Reselect the sheet or upload again."
            )
    return profile


def validate_profile_matches_frame(
    profile_json: str,
    df: pd.DataFrame,
    *,
    filename: str,
    expected_schema_hash: str,
    expected_sheet: str | None,
    reader: ReaderSpec,
    raw_analytics_json: str | None,
) -> tuple[dict[str, Any], list[tuple[str, str]], AnalyticsSnapshot | None]:
    """Validate stored profile JSON, schema hash, warnings, reader sheet, and analytics against the loaded frame."""
    profile = validate_profile_shape(profile_json)
    columns = profile["columns"]
    row_count = profile["row_count"]
    col_count = profile["col_count"]
    warnings = profile["warnings"]
    overall_null_pct = profile["overall_null_percentage"]

    if reader.selected_sheet != expected_sheet:
        raise OfflineDemoError(
            409, "stale_profile", "The saved reader sheet does not match the active worksheet. Reselect the sheet."
        )
    if "selected_sheet" in profile and profile["selected_sheet"] != expected_sheet:
        raise OfflineDemoError(
            409, "stale_profile", "The stored profile sheet does not match the active worksheet. Reselect the sheet."
        )
    if "sheet_name" in profile and profile["sheet_name"] != expected_sheet:
        raise OfflineDemoError(
            409, "stale_profile", "The stored profile sheet does not match the active worksheet. Reselect the sheet."
        )

    fresh_profile = profile_dataframe(df, filename=filename, sheet_name=expected_sheet)
    if (
        row_count != fresh_profile["row_count"]
        or col_count != fresh_profile["col_count"]
        or float(overall_null_pct) != float(fresh_profile["overall_null_percentage"])
        or warnings != fresh_profile["warnings"]
    ):
        raise OfflineDemoError(
            409,
            "stale_profile",
            "The stored profile statistics or warnings no longer match the source data. Reselect the sheet or upload again.",
        )

    for stored_col, fresh_col in zip(columns, fresh_profile["columns"]):
        for key in ("name", "inferred_type", "null_count", "unique_count"):
            if stored_col[key] != fresh_col[key]:
                raise OfflineDemoError(
                    409,
                    "stale_profile",
                    "The stored column profile no longer matches the source data. Reselect the sheet or upload again.",
                )
        if float(stored_col["null_percentage"]) != float(fresh_col["null_percentage"]) or float(
            stored_col["unique_percentage"]
        ) != float(fresh_col["unique_percentage"]):
            raise OfflineDemoError(
                409,
                "stale_profile",
                "The stored column percentages no longer match the source data. Reselect the sheet or upload again.",
            )

    computed_schema = compute_schema_hash(columns)
    if computed_schema != expected_schema_hash or computed_schema != compute_schema_hash(fresh_profile["columns"]):
        raise OfflineDemoError(
            409,
            "stale_profile",
            "The stored schema hash does not match the source columns. Reselect the sheet or upload again.",
        )

    ordered_columns = [(c["name"], c["inferred_type"]) for c in columns]
    analytics_snap = validate_analytics_snapshot(raw_analytics_json, df, ordered_columns, fresh_profile["columns"])
    return profile, ordered_columns, analytics_snap


def validate_analytics_snapshot(
    raw_analytics_json: str | None,
    df: pd.DataFrame,
    ordered_columns: list[tuple[str, str]],
    profile_columns: list[dict[str, Any]] | None = None,
) -> AnalyticsSnapshot | None:
    """Validate optional saved AnalyticsSnapshot against the verified DataFrame and freshly computed stats."""
    if not raw_analytics_json or raw_analytics_json == "null":
        return None
    try:
        snap = AnalyticsSnapshot.model_validate_json(raw_analytics_json)
        if snap.analytics_version != "1" or snap.row_count != len(df):
            raise ValueError("Analytics row count mismatch.")
        if [(c.name, c.inferred_type) for c in snap.columns] != ordered_columns:
            raise ValueError("Analytics column identity mismatch.")
        cols_meta = profile_columns or [{"name": n, "inferred_type": t} for n, t in ordered_columns]
        fresh_snap = analytics_mod.snapshot(df, cols_meta)
        if snap.model_dump(mode="json") != fresh_snap.model_dump(mode="json"):
            raise ValueError("Analytics statistics mismatch.")
        return snap
    except (ValueError, ValidationError):
        raise OfflineDemoError(
            409,
            "stale_profile",
            "Saved dataset statistics do not match the current source. Reselect the sheet or upload again.",
        ) from None


def build_provider() -> OllamaProvider:
    """Construct the fixed, pinned local OllamaProvider instance server-side."""
    return OllamaProvider(LocalModel(name=PINNED_MODEL_NAME, digest=PINNED_MODEL_DIGEST))


def map_offline_plan_error(exc: OfflinePlanError) -> OfflineDemoError:
    """Map an OfflinePlanError to a bounded HTTP status and safe fixed message."""
    if exc.code == "invalid_response" and exc.message in _SERVICE_FAILURE_MESSAGES:
        active_rec = exc.second_attempt if exc.second_attempt is not None else exc.first_attempt
        if active_rec is None or active_rec.error_reason != "draft_rejected":
            return OfflineDemoError(
                503,
                "service_failure",
                "Local Ollama could not complete this request. Check the local Ollama service and retry, or choose the local baseline.",
            )
    status_code, code, detail = _ERROR_MAP.get(
        exc.code,
        (
            502,
            "invalid_response",
            "Local Offline AI planning failed. Retry or choose the local baseline.",
        ),
    )
    return OfflineDemoError(status_code, code, detail)


def run_offline_planning(
    df: pd.DataFrame,
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
    *,
    analytics: AnalyticsSnapshot | None,
) -> OfflinePlanDraft:
    """Invoke approved plan_offline with sensitive-text guard and fixed pinned provider."""
    check_no_sensitive_metadata(profile, questionnaire)
    provider = build_provider()
    draft: OfflinePlanDraft | None = None
    mapped_error: OfflineDemoError | None = None
    try:
        draft = plan_offline(
            df,
            profile,
            questionnaire,
            provider,
            analytics=analytics,
        )
    except OfflinePlanError as exc:
        mapped_error = map_offline_plan_error(exc)
    except MemoryError:
        mapped_error = OfflineDemoError(
            503,
            "service_failure",
            "Local Ollama could not complete this request. Check the local Ollama service and retry, or choose the local baseline.",
        )
    except Exception:
        mapped_error = OfflineDemoError(
            503,
            "service_failure",
            "Local Offline AI planning could not complete safely. Retry or choose the local baseline.",
        )

    if mapped_error is not None or draft is None:
        raise mapped_error or OfflineDemoError(
            503,
            "service_failure",
            "Local Offline AI planning could not complete safely. Retry or choose the local baseline.",
        ) from None

    if (
        draft.provenance.endpoint != OLLAMA_BASE_URL
        or draft.provenance.model_name != PINNED_MODEL_NAME
        or draft.provenance.model_digest != PINNED_MODEL_DIGEST
        or dict(draft.provenance.settings) != _PINNED_SETTINGS
    ):
        raise OfflineDemoError(
            409,
            "model_changed",
            "The returned local model identity or settings did not match the pinned qwen3.5:4b-q4_K_M configuration.",
        )

    try:
        completed = complete_and_explain_draft(
            df,
            profile,
            questionnaire,
            draft,
            reverify_fn=reverify_draft,
            correction_cls=CorrectionRecord,
            excluded_cls=ExcludedRule,
            attempts_cls=AttemptDiagnostics,
            draft_cls=OfflinePlanDraft,
        )
    except OfflineDemoError:
        raise
    except OfflineSelectionError as exc:
        status_code, code, detail = _ERROR_MAP[exc.code]
        raise OfflineDemoError(status_code, code, detail) from None
    except MemoryError:
        raise OfflineDemoError(
            503,
            "service_failure",
            "Local Ollama could not complete this request. Check the local Ollama service and retry, or choose the local baseline.",
        ) from None
    except Exception:
        raise OfflineDemoError(
            503,
            "service_failure",
            "Local Offline AI planning could not complete safely. Retry or choose the local baseline.",
        ) from None
    return completed


def _validate_settings_exact(settings: dict[str, Any]) -> bool:
    if not isinstance(settings, dict) or set(settings.keys()) != set(_PINNED_SETTINGS.keys()):
        return False
    for key, expected in _PINNED_SETTINGS.items():
        actual = settings[key]
        if type(actual) is not type(expected) or actual != expected:
            return False
    return True


def _validate_provenance_and_attempts(
    provenance: OfflineProvenance,
    attempts: OfflineAttemptSummary,
) -> bool:
    if (
        provenance.endpoint != OLLAMA_BASE_URL
        or provenance.model_name != PINNED_MODEL_NAME
        or provenance.model_digest != PINNED_MODEL_DIGEST
        or provenance.prompt_version != PROMPT_VERSION
        or provenance.catalogue_version != CATALOGUE_VERSION
        or provenance.evidence_version != EVIDENCE_VERSION
        or not _validate_settings_exact(provenance.settings)
    ):
        return False
    if attempts.retry_count == 0:
        if (
            attempts.second_attempt is not None
            or attempts.used_attempt != 1
            or provenance.correction_prompt_version is not None
            or attempts.correction_codes_sent
        ):
            return False
    else:
        if (
            attempts.second_attempt is None
            or provenance.correction_prompt_version != CORRECTION_PROMPT_VERSION
            or not attempts.correction_codes_sent
        ):
            return False
    return True


def inspect_blueprint_offline_state(blueprint: Blueprint) -> bool:
    """Return True iff blueprint is a consistent offline draft; reject tampered hybrid states with 409."""
    try:
        parsed = json.loads(blueprint.rationale_json) if blueprint.rationale_json else None
    except (ValueError, TypeError):
        parsed = None

    has_meta = isinstance(parsed, dict) and "offline_meta" in parsed
    claims_ollama = blueprint.provider_used == "ollama"
    claims_pinned_model = blueprint.model_used == PINNED_MODEL_NAME

    if claims_ollama or has_meta or claims_pinned_model:
        if (
            not claims_ollama
            or not has_meta
            or not claims_pinned_model
            or blueprint.fallback_triggered is not False
            or blueprint.fallback_reason is not None
        ):
            raise OfflineDemoError(
                409,
                "pin_mismatch",
                "Stored offline draft metadata is inconsistent with provider, model, or fallback state.",
            )
        return True
    return False


def compute_review_fingerprint(
    *,
    dataset_id: str,
    file_sha256: str,
    selected_sheet: str | None,
    reader: ReaderSpec,
    profile_id: str,
    schema_hash: str,
    source_binding: str,
    ordered_columns: list[tuple[str, str]],
    blueprint_id: str,
    parent_blueprint_id: str | None,
    origins: list[RuleOrigin],
    provenance: OfflineProvenance,
    attempts: OfflineAttemptSummary,
    initial_draft: OfflineInitialDraft,
    initial_corrections: list[OfflineCorrectionRecord],
    initial_weight_report: OfflineWeightReport | None,
    excluded_rules: list[OfflineExcludedRule],
    omitted_rules: list[OfflineExcludedRule],
    questionnaire: ContextQuestionnaire,
    weights: DimensionWeights,
    rules: SuggestedRules,
    resolved_validity_checks: list[ValidityRule],
) -> str:
    """Compute the canonical server-side fingerprint binding review to exact source, provenance, and selection."""
    return canonical_hash(
        "offline-review:1",
        {
            "review_version": REVIEW_VERSION,
            "scoring_version": SCORING_VERSION,
            "dataset_id": dataset_id,
            "file_sha256": file_sha256,
            "selected_sheet": selected_sheet,
            "reader": reader.model_dump(mode="json"),
            "profile_id": profile_id,
            "schema_hash": schema_hash,
            "source_binding": source_binding,
            "columns": [[name, kind] for name, kind in ordered_columns],
            "blueprint_id": blueprint_id,
            "parent_blueprint_id": parent_blueprint_id,
            "origins": [o.model_dump(mode="json") for o in origins],
            "provider_used": "ollama",
            "fallback_triggered": False,
            "fallback_reason": None,
            "provenance": provenance.model_dump(mode="json"),
            "attempts": attempts.model_dump(mode="json"),
            "initial_draft": initial_draft.model_dump(mode="json"),
            "initial_corrections": [c.model_dump(mode="json") for c in initial_corrections],
            "initial_weight_report": (
                initial_weight_report.model_dump(mode="json") if initial_weight_report is not None else None
            ),
            "excluded_rules": [e.model_dump(mode="json") for e in excluded_rules],
            "omitted_rules": [o.model_dump(mode="json") for o in omitted_rules],
            "questionnaire": questionnaire.model_dump(mode="json"),
            "weights": weights.model_dump(mode="json"),
            "rules": rules.model_dump(mode="json"),
            "resolved_validity_checks": [r.model_dump(mode="json") for r in resolved_validity_checks],
        },
    )


def _convert_attempt(record: AttemptRecord) -> OfflineAttemptRecord:
    return OfflineAttemptRecord(
        attempt_number=record.attempt_number,
        status=record.status,
        elapsed_s=record.elapsed_s,
        error_code=record.error_code,
        error_reason=record.error_reason,
        prompt_eval_count=record.prompt_eval_count,
        eval_count=record.eval_count,
        done=record.done,
        done_reason=record.done_reason,
        raw_weight_sum=record.raw_weight_sum,
        usable_after_verification=record.usable_after_verification,
        executable_covered_count=record.executable_covered_count,
        executable_total_count=record.executable_total_count,
        repair_codes=list(record.repair_codes),
    )


def _convert_weight_report(report: WeightReport, *, timeliness_all_blank: bool) -> OfflineWeightReport:
    return OfflineWeightReport(
        raw_weights=report.raw_weights,
        raw_total=report.raw_total,
        raw_total_valid=report.raw_total_valid,
        zero_total=report.zero_total,
        unavailable_dimensions=list(report.unavailable_dimensions),  # type: ignore[arg-type]
        na_raw_weight=report.na_raw_weight,
        na_weight_share_pct=report.na_weight_share_pct,
        normalized_weights=report.normalized_weights,
        usable_weight_sum=report.usable_weight_sum,
        is_usable=report.is_usable,
        missing_freshness_priority=report.missing_freshness_priority,
        timeliness_all_blank=timeliness_all_blank,
        adjusted_dimensions=list(report.adjusted_dimensions),  # type: ignore[arg-type]
    )


def _convert_correction(item: CorrectionRecord) -> OfflineCorrectionRecord:
    return OfflineCorrectionRecord(
        action=item.action,
        code=item.code,
        message=item.message,
        rule_id=item.rule_id,
        dimension=item.dimension,
    )


def _convert_excluded(item: ExcludedRule) -> OfflineExcludedRule:
    return OfflineExcludedRule(
        rule_group=item.rule_group,
        reason_code=item.reason_code,
        message=item.message,
        signature_label=item.signature_label,
    )


def _convert_coverage(item: CoverageItem) -> OfflineCoverageItem:
    return OfflineCoverageItem(
        req_id=item.req_id,
        kind=item.kind,
        status=item.status,
        matched_rule_id=item.matched_rule_id,
        note=item.note,
    )


def _convert_issue(item: UnresolvedIssue) -> OfflineUnresolvedIssue:
    return OfflineUnresolvedIssue(
        code=item.code,
        severity=item.severity,
        message=item.message,
        req_id=item.req_id,
        column=item.column,
    )


def build_meta_and_initial_review(
    df: pd.DataFrame,
    profile: dict[str, Any],
    draft: OfflinePlanDraft,
    *,
    dataset_id: str,
    file_sha256: str,
    selected_sheet: str | None,
    reader: ReaderSpec,
    profile_id: str,
    schema_hash: str,
    source_binding: str,
    ordered_columns: list[tuple[str, str]],
    blueprint_id: str,
    origins: list[RuleOrigin],
    questionnaire: ContextQuestionnaire,
) -> tuple[dict[str, Any], OfflineReview]:
    """Serialize sanitized offline metadata for rationale_json and build the typed initial review."""
    provenance = OfflineProvenance(
        endpoint=draft.provenance.endpoint,
        model_name=draft.provenance.model_name,
        model_digest=draft.provenance.model_digest,
        prompt_version=draft.provenance.prompt_version,
        correction_prompt_version=draft.provenance.correction_prompt_version,
        catalogue_version=draft.provenance.catalogue_version,
        evidence_version=draft.provenance.evidence_version,
        settings=dict(draft.provenance.settings),
    )
    attempts = OfflineAttemptSummary(
        first_attempt=_convert_attempt(draft.attempts.first_attempt),
        second_attempt=_convert_attempt(draft.attempts.second_attempt)
        if draft.attempts.second_attempt is not None
        else None,
        final_status=draft.attempts.final_status,
        retry_count=draft.attempts.retry_count,
        used_attempt=draft.attempts.used_attempt,
        total_elapsed_s=draft.attempts.total_elapsed_s,
        correction_codes_sent=list(draft.attempts.correction_codes_sent),
    )
    if not _validate_provenance_and_attempts(provenance, attempts):
        raise OfflineDemoError(
            409,
            "pin_mismatch",
            "Returned offline draft provenance does not match the pinned model configuration.",
        )

    initial_draft = OfflineInitialDraft(
        suggested_rules=draft.suggested_rules,
        weights=draft.weights,
        raw_weights=draft.raw_weights,
    )
    initial_corrections = [_convert_correction(c) for c in draft.corrections]
    timeliness_all_blank = any(i.code == "timeliness_all_blank" for i in draft.unresolved_issues)
    initial_weight_report = _convert_weight_report(
        draft.weight_report, timeliness_all_blank=timeliness_all_blank
    )
    excluded_rules = [_convert_excluded(e) for e in draft.excluded_rules]
    omitted_rules = [_convert_excluded(e) for e in draft.omitted_rules]

    offline_meta = {
        "review_version": REVIEW_VERSION,
        "source_binding": source_binding,
        "provenance": provenance.model_dump(mode="json"),
        "attempts": attempts.model_dump(mode="json"),
        "initial_draft": initial_draft.model_dump(mode="json"),
        "initial_corrections": [c.model_dump(mode="json") for c in initial_corrections],
        "initial_weight_report": initial_weight_report.model_dump(mode="json"),
        "excluded_rules": [e.model_dump(mode="json") for e in excluded_rules],
        "omitted_rules": [e.model_dump(mode="json") for e in omitted_rules],
    }
    parsed_meta = {
        "source_binding": source_binding,
        "provenance": provenance,
        "attempts": attempts,
        "initial_draft": initial_draft,
        "initial_corrections": initial_corrections,
        "initial_weight_report": initial_weight_report,
        "excluded_rules": excluded_rules,
        "omitted_rules": omitted_rules,
    }
    # Compute current review fields against the configured (normalized) weights so
    # current_weights and weight_report.raw_weights always agree while initial_weight_report
    # preserves the model's un-adjusted raw proposal.
    review, _ver = build_review_from_meta(
        df,
        profile,
        meta=parsed_meta,
        dataset_id=dataset_id,
        file_sha256=file_sha256,
        selected_sheet=selected_sheet,
        reader=reader,
        profile_id=profile_id,
        schema_hash=schema_hash,
        source_binding=source_binding,
        ordered_columns=ordered_columns,
        blueprint_id=blueprint_id,
        parent_blueprint_id=None,
        origins=origins,
        questionnaire=questionnaire,
        current_weights=draft.weights,
        current_rules=draft.suggested_rules,
    )
    return offline_meta, review


def extract_rationale_fields(rationale_json: str) -> dict[str, Any]:
    """Return only overall_strategy and dimension_rationales from Blueprint.rationale_json."""
    parsed = json.loads(rationale_json)
    return {
        "overall_strategy": parsed["overall_strategy"],
        "dimension_rationales": parsed["dimension_rationales"],
    }


def is_valid_review_header(value: str | None) -> bool:
    """Return True if X-DataQ-Offline-Review is a well-formed 64-hex SHA-256 string."""
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def parse_review_header_values(values: list[str]) -> str:
    """Validate a single non-blank 64-hex X-DataQ-Offline-Review header value."""
    if len(values) != 1 or not is_valid_review_header(values[0]):
        raise OfflineDemoError(
            409,
            "stale_review",
            "A current offline review confirmation is required before scoring. Preview and confirm the current rules first.",
        )
    return values[0]


def load_verified_offline_meta(blueprint: Blueprint) -> dict[str, Any]:
    """Load, validate, and pin-check persisted offline metadata from a Blueprint row."""
    if not inspect_blueprint_offline_state(blueprint):
        raise OfflineDemoError(
            409,
            "pin_mismatch",
            "Stored offline draft provenance is missing or does not match the pinned model identity. Generate a new draft.",
        )
    try:
        parsed = json.loads(blueprint.rationale_json)
        meta = parsed["offline_meta"]
        if not isinstance(meta, dict) or meta.get("review_version") != REVIEW_VERSION:
            raise ValueError("Invalid review version.")
        source_binding = meta.get("source_binding")
        if not isinstance(source_binding, str) or not _SHA256_RE.fullmatch(source_binding):
            raise ValueError("Missing source_binding.")
        provenance = OfflineProvenance.model_validate(meta["provenance"])
        attempts = OfflineAttemptSummary.model_validate(meta["attempts"])
        if not _validate_provenance_and_attempts(provenance, attempts):
            raise ValueError("Provenance or settings mismatch.")
        initial_draft = OfflineInitialDraft.model_validate(meta["initial_draft"])
        initial_corrections = [
            OfflineCorrectionRecord.model_validate(item)
            for item in meta.get("initial_corrections", [])
        ]
        raw_iwr = meta.get("initial_weight_report")
        initial_weight_report = (
            OfflineWeightReport.model_validate(raw_iwr) if raw_iwr is not None else None
        )
        excluded_rules = [
            OfflineExcludedRule.model_validate(item) for item in meta.get("excluded_rules", [])
        ]
        omitted_rules = [
            OfflineExcludedRule.model_validate(item) for item in meta.get("omitted_rules", [])
        ]
    except (ValueError, KeyError, TypeError, ValidationError):
        raise OfflineDemoError(
            409,
            "pin_mismatch",
            "Stored offline draft provenance is invalid or does not match the pinned model configuration. Generate a new draft.",
        ) from None

    return {
        "source_binding": source_binding,
        "provenance": provenance,
        "attempts": attempts,
        "initial_draft": initial_draft,
        "initial_corrections": initial_corrections,
        "initial_weight_report": initial_weight_report,
        "excluded_rules": excluded_rules,
        "omitted_rules": omitted_rules,
    }


def _meta_signature(meta: dict[str, Any]) -> str:
    return canonical_hash(
        "offline-meta:1",
        {
            "source_binding": meta["source_binding"],
            "provenance": meta["provenance"].model_dump(mode="json"),
            "attempts": meta["attempts"].model_dump(mode="json"),
            "initial_draft": meta["initial_draft"].model_dump(mode="json"),
            "initial_corrections": [c.model_dump(mode="json") for c in meta["initial_corrections"]],
            "initial_weight_report": (
                meta["initial_weight_report"].model_dump(mode="json")
                if meta["initial_weight_report"] is not None
                else None
            ),
            "excluded_rules": [e.model_dump(mode="json") for e in meta["excluded_rules"]],
            "omitted_rules": [o.model_dump(mode="json") for o in meta["omitted_rules"]],
        },
    )


def verify_offline_lineage(
    db: Any,
    dataset_id: str,
    blueprint: Blueprint,
    details: BlueprintDetails | None,
) -> dict[str, Any]:
    """Validate offline metadata and exact parent-to-child provenance consistency across the revision chain."""
    if details is None:
        raise OfflineDemoError(
            409,
            "stale_profile",
            "Stored offline blueprint details are missing. Generate a new draft.",
        )
    meta = load_verified_offline_meta(blueprint)
    expected_sig = _meta_signature(meta)
    seen: set[str] = {blueprint.id}
    parent_id = details.parent_blueprint_id
    while parent_id is not None:
        if parent_id in seen:
            raise OfflineDemoError(409, "pin_mismatch", "Blueprint revision lineage is invalid.")
        seen.add(parent_id)
        parent_bp = db.get(Blueprint, parent_id)
        parent_det = db.get(BlueprintDetails, parent_id)
        if (
            parent_bp is None
            or parent_det is None
            or parent_bp.dataset_id != dataset_id
            or parent_det.profile_id != details.profile_id
            or parent_det.schema_hash != details.schema_hash
        ):
            raise OfflineDemoError(
                409,
                "pin_mismatch",
                "Offline blueprint revision lineage is missing or inconsistent. Generate a new draft.",
            )
        parent_meta = load_verified_offline_meta(parent_bp)
        if _meta_signature(parent_meta) != expected_sig:
            raise OfflineDemoError(
                409,
                "pin_mismatch",
                "Child blueprint provenance does not match its parent offline draft. Generate a new draft.",
            )
        parent_id = parent_det.parent_blueprint_id
    return meta


def verify_source_binding(meta: dict[str, Any], actual_source_binding: str) -> None:
    """Reject any source, sheet, reader, profile, column, warning, or stats drift since planning."""
    if not hmac.compare_digest(meta["source_binding"], actual_source_binding):
        raise OfflineDemoError(
            409,
            "stale_source",
            "The source file, worksheet, reader, profile, or statistics changed since this offline draft was created. Generate a new draft.",
        )


def verify_offline_approval_provenance(op: OfflineApprovalProvenance) -> None:
    """Verify persisted OfflineApprovalProvenance matches exact pinned model and runtime settings."""
    if (
        op.review_version != REVIEW_VERSION
        or op.mode != "offline"
        or op.endpoint != OLLAMA_BASE_URL
        or op.model_name != PINNED_MODEL_NAME
        or op.model_digest != PINNED_MODEL_DIGEST
        or op.prompt_version != PROMPT_VERSION
        or op.catalogue_version != CATALOGUE_VERSION
        or op.evidence_version != EVIDENCE_VERSION
        or not _validate_settings_exact(op.settings)
        or not is_valid_review_header(op.review_fingerprint)
    ):
        raise OfflineDemoError(
            409,
            "pin_mismatch",
            "Saved offline approval provenance does not match the pinned model configuration. Score the dataset again.",
        )
    if op.retry_count == 0 and (
        op.correction_prompt_version is not None
        or op.second_attempt_status is not None
        or op.used_attempt != 1
        or op.correction_codes_sent
    ):
        raise OfflineDemoError(
            409,
            "pin_mismatch",
            "Saved offline attempt provenance is inconsistent. Score the dataset again.",
        )
    if op.retry_count == 1 and (
        op.correction_prompt_version != CORRECTION_PROMPT_VERSION
        or op.second_attempt_status is None
        or not op.correction_codes_sent
    ):
        raise OfflineDemoError(
            409,
            "pin_mismatch",
            "Saved offline retry provenance is inconsistent. Score the dataset again.",
        )


def build_review_from_meta(
    df: pd.DataFrame,
    profile: dict[str, Any],
    *,
    meta: dict[str, Any],
    dataset_id: str,
    file_sha256: str,
    selected_sheet: str | None,
    reader: ReaderSpec,
    profile_id: str,
    schema_hash: str,
    source_binding: str,
    ordered_columns: list[tuple[str, str]],
    blueprint_id: str,
    parent_blueprint_id: str | None,
    origins: list[RuleOrigin],
    questionnaire: ContextQuestionnaire,
    current_weights: DimensionWeights,
    current_rules: SuggestedRules,
) -> tuple[OfflineReview, VerificationResult]:
    """Re-verify the exact analyst selection without model calls, writes, or final scoring."""
    verify_source_binding(meta, source_binding)
    provenance: OfflineProvenance = meta["provenance"]
    attempts: OfflineAttemptSummary = meta["attempts"]
    initial_draft: OfflineInitialDraft = meta["initial_draft"]
    initial_corrections: list[OfflineCorrectionRecord] = meta["initial_corrections"]
    initial_weight_report: OfflineWeightReport | None = meta["initial_weight_report"]
    excluded_rules: list[OfflineExcludedRule] = meta["excluded_rules"]
    omitted_rules: list[OfflineExcludedRule] = meta["omitted_rules"]
    ver = reverify_draft(
        df,
        profile,
        questionnaire,
        current_rules,
        current_weights,
        omitted_rules=[
            ExcludedRule(
                rule_group=o.rule_group,
                reason_code=o.reason_code,
                message=o.message,
                signature_label=o.signature_label,
            )
            for o in omitted_rules
        ],
    )

    resolved_validity = list(ver.resolved_validity_checks)
    fingerprint = compute_review_fingerprint(
        dataset_id=dataset_id,
        file_sha256=file_sha256,
        selected_sheet=selected_sheet,
        reader=reader,
        profile_id=profile_id,
        schema_hash=schema_hash,
        source_binding=source_binding,
        ordered_columns=ordered_columns,
        blueprint_id=blueprint_id,
        parent_blueprint_id=parent_blueprint_id,
        origins=origins,
        provenance=provenance,
        attempts=attempts,
        initial_draft=initial_draft,
        initial_corrections=initial_corrections,
        initial_weight_report=initial_weight_report,
        excluded_rules=excluded_rules,
        omitted_rules=omitted_rules,
        questionnaire=questionnaire,
        weights=current_weights,
        rules=current_rules,
        resolved_validity_checks=resolved_validity,
    )
    review = OfflineReview(
        review_version=REVIEW_VERSION,
        review_fingerprint=fingerprint,
        blueprint_id=blueprint_id,
        profile_id=profile_id,
        provenance=provenance,
        attempts=attempts,
        initial_draft=initial_draft,
        initial_corrections=initial_corrections,
        initial_weight_report=initial_weight_report,
        current_weights=current_weights,
        current_rules=current_rules,
        current_corrections=[_convert_correction(c) for c in ver.corrections],
        weight_report=_convert_weight_report(
            ver.weight_report, timeliness_all_blank=ver.availability.timeliness_all_blank
        ),
        resolved_validity_checks=resolved_validity,
        implicit_validity_active=ver.implicit_validity_active,
        displaced_implicit_checks=[
            OfflineDisplacedCheck(column=col, expected_format=fmt)
            for col, fmt in ver.displaced_implicit_checks
        ],
        coverage=[_convert_coverage(c) for c in ver.coverage],
        previews=[
            OfflineRulePreview(
                rule_id=p.rule_id,
                rule_group=p.rule_group,
                status=p.status,
                checked=p.checked,
                failed=p.failed,
                failure_percent=p.failure_percent,
                extreme_impact=p.extreme_impact,
                all_failed=p.all_failed,
                comparison_mode=p.comparison_mode,
                unintended_text_ordering=p.unintended_text_ordering,
                is_implicit_auto=p.is_implicit_auto,
                unavailable_reason=p.unavailable_reason,
            )
            for p in ver.previews
        ],
        excluded_rules=excluded_rules,
        omitted_rules=omitted_rules,
        unresolved_issues=[_convert_issue(i) for i in ver.unresolved_issues],
        repair_codes=list(ver.repair_codes),
        executable_covered_count=ver.executable_covered_count,
        executable_total_count=ver.executable_total_count,
    )
    return review, ver


def build_approval_provenance(review: OfflineReview) -> OfflineApprovalProvenance:
    """Build compact, integrity-bound offline provenance saved inside ApprovalEvidence."""
    prov = review.provenance
    att = review.attempts
    return OfflineApprovalProvenance(
        review_version=REVIEW_VERSION,
        review_fingerprint=review.review_fingerprint,
        mode="offline",
        endpoint=prov.endpoint,
        model_name=prov.model_name,
        model_digest=prov.model_digest,
        prompt_version=prov.prompt_version,
        correction_prompt_version=prov.correction_prompt_version,
        catalogue_version=prov.catalogue_version,
        evidence_version=prov.evidence_version,
        settings=dict(prov.settings),
        final_status=att.final_status,
        retry_count=att.retry_count,
        used_attempt=att.used_attempt,
        total_elapsed_s=att.total_elapsed_s,
        first_attempt_status=att.first_attempt.status,
        first_attempt_error_code=att.first_attempt.error_code,
        first_attempt_error_reason=att.first_attempt.error_reason,
        second_attempt_status=att.second_attempt.status if att.second_attempt else None,
        correction_codes_sent=list(att.correction_codes_sent),
        correction_count=len(review.initial_corrections),
        excluded_count=len(review.excluded_rules),
        omitted_count=len(review.omitted_rules),
        unresolved_issue_count=len(review.unresolved_issues),
        executable_covered_count=review.executable_covered_count,
        executable_total_count=review.executable_total_count,
        raw_weights=review.initial_draft.raw_weights,
        initial_normalized_weights=review.initial_draft.weights,
        implicit_validity_active=review.implicit_validity_active,
        displaced_implicit_checks=list(review.displaced_implicit_checks),
    )
