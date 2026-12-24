"""Isolated, offline-only Ollama provider for DataQ Phase 1A.

This module is intentionally standalone and is not registered in the live
planner, FastAPI routes, or UI. All network calls target the fixed loopback
origin ``http://127.0.0.1:11434`` with environment proxies, redirects, and
retries disabled.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Literal

import httpx

from pydantic import ValidationError

from backend.llm_service import LLMProvider, SYSTEM_PROMPT
from backend.ollama_evidence import (
    MAX_USER_BYTES,
    PreparedLocalEvidence,
    validate_prepared_local_evidence,
)
from backend.ollama_prompt import (
    MAX_CORRECTION_SYSTEM_BYTES,
    assert_plain_json_tree as _assert_plain_json_tree,
    build_offline_1c_system_prompt,
    build_offline_1d_correction_system_prompt,
    build_offline_response_schema,
    build_offline_system_prompt,
    encode_strict_json_bytes as _encode_strict_json_bytes,
    parse_strict_json_object as _parse_strict_json_object,
    validate_strict_blueprint_json,
    validate_strict_metadata_payload,
)
from backend.schemas import BlueprintLLMOutput

ProviderVariant = Literal["1a", "1a_control", "1b"]
_VALID_VARIANTS = frozenset({"1a", "1a_control", "1b"})
OllamaErrorReason = Literal["draft_rejected"]
_VALID_ERROR_REASONS = frozenset({"draft_rejected"})

OLLAMA_BASE_URL = "http://127.0.0.1:11434"
QWEN35_MODEL_NAME = "qwen3.5:4b-q4_K_M"
QWEN3_INSTRUCT_MODEL_NAME = "qwen3:4b-instruct"
PRIORITY_MODELS = (QWEN35_MODEL_NAME, QWEN3_INSTRUCT_MODEL_NAME)

NUM_CTX = 4096
NUM_PREDICT = 1400
TEMPERATURE = 0
SEED = 42
KEEP_ALIVE = "5m"

ALLOWED_ENDPOINTS = frozenset(
    {
        ("GET", "/api/status"),
        ("GET", "/api/tags"),
        ("POST", "/api/show"),
        ("POST", "/api/chat"),
    }
)

METADATA_TIMEOUT = httpx.Timeout(connect=3.0, read=10.0, write=10.0, pool=3.0)
CHAT_TIMEOUT = httpx.Timeout(connect=5.0, read=180.0, write=30.0, pool=5.0)
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_MODEL_NAME_LENGTH = 128

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_HOSTED_TAG_SUFFIXES = ("-cloud", "_cloud", ".cloud", "-remote", "_remote", ".remote")
_HOSTED_TAG_PREFIXES = ("cloud-", "cloud_", "cloud.", "remote-", "remote_", "remote.")
_HOSTED_NAMES = frozenset({"cloud", "remote"})
_REMOTE_VALUE_KEYS = (
    "remote_model",
    "remote_host",
    "remote_url",
    "cloud_model",
    "cloud_host",
    "host",
    "endpoint",
    "upstream",
)
_REMOTE_FLAG_KEYS = ("remote", "is_remote", "cloud", "is_cloud", "hosted")
_LOCAL_FLAG_KEYS = ("local", "is_local")
_MODEL_INFO_REMOTE_VALUE_SUFFIXES = (
    ".remote_model",
    ".remote_host",
    ".remote_url",
    ".cloud_model",
    ".cloud_host",
)
_MODEL_INFO_REMOTE_FLAG_SUFFIXES = (
    ".remote",
    ".is_remote",
    ".cloud",
    ".is_cloud",
    ".hosted",
)
_HTTP_TRACE_LOGGERS = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)

OllamaErrorCode = Literal[
    "unavailable",
    "unsafe_runtime",
    "model_unavailable",
    "model_changed",
    "timeout",
    "busy",
    "invalid_response",
]
_VALID_ERROR_CODES = frozenset(
    {
        "unavailable",
        "unsafe_runtime",
        "model_unavailable",
        "model_changed",
        "timeout",
        "busy",
        "invalid_response",
    }
)

_INFERENCE_LOCK = threading.Lock()

__all__ = [
    "OLLAMA_BASE_URL",
    "LocalModel",
    "OllamaError",
    "OllamaProvider",
    "discover_models",
]


class OllamaError(RuntimeError):
    """Sanitized error raised by the isolated Ollama provider."""

    def __init__(
        self,
        code: OllamaErrorCode,
        message: str,
        *,
        reason: OllamaErrorReason | None = None,
    ) -> None:
        if code not in _VALID_ERROR_CODES:
            raise ValueError("Unsupported Ollama error code.")
        if reason is not None and reason not in _VALID_ERROR_REASONS:
            raise ValueError("Unsupported Ollama error reason.")
        self.code: OllamaErrorCode = code
        self.reason: OllamaErrorReason | None = reason
        self.message = message
        super().__init__(message)


def _is_hosted_token(token: str) -> bool:
    lowered = token.lower()
    return (
        lowered in _HOSTED_NAMES
        or lowered.endswith(_HOSTED_TAG_SUFFIXES)
        or lowered.startswith(_HOSTED_TAG_PREFIXES)
    )


def _is_valid_segment(segment: str) -> bool:
    return bool(_SEGMENT_RE.fullmatch(segment)) and not segment.endswith(".")


def _is_valid_local_model_name(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if not value or len(value) > MAX_MODEL_NAME_LENGTH:
        return False
    if value != value.strip() or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value):
        return False
    if "://" in value or "\\" in value or ".." in value or "//" in value or "@" in value:
        return False

    name_part, sep, tag_part = value.partition(":")
    if not name_part or (sep and (not tag_part or ":" in tag_part)):
        return False

    segments = name_part.split("/")
    if len(segments) not in (1, 2):
        return False
    if any(not _is_valid_segment(seg) for seg in segments):
        return False

    if len(segments) == 2:
        namespace = segments[0]
        if "." in namespace or _is_hosted_token(namespace):
            return False

    if _is_hosted_token(segments[-1]):
        return False

    if sep:
        if not _is_valid_segment(tag_part) or _is_hosted_token(tag_part):
            return False

    return True


def _is_valid_digest(value: Any) -> bool:
    return isinstance(value, str) and bool(_DIGEST_RE.fullmatch(value))


@dataclass(frozen=True, slots=True)
class LocalModel:
    """Verified local model identity containing only exact name and full digest."""

    name: str
    digest: str

    def __post_init__(self) -> None:
        if not _is_valid_local_model_name(self.name):
            raise ValueError("Invalid local model name.")
        if not _is_valid_digest(self.digest):
            raise ValueError("Invalid local model digest.")


@dataclass(frozen=True, slots=True)
class _TagSnapshot:
    raw_by_key: dict[str, dict[str, Any]]
    ambiguous_keys: frozenset[str]
    ordered_keys: tuple[str, ...]


def _has_remote_indicators(obj: dict[str, Any], *, is_model_info: bool = False) -> bool:
    for key in _REMOTE_VALUE_KEYS:
        if key in obj:
            val = obj[key]
            if val is not None and val != "":
                return True
    for key in _REMOTE_FLAG_KEYS:
        if key in obj and obj[key] is not False:
            return True
    for key in _LOCAL_FLAG_KEYS:
        if key in obj and obj[key] is not True:
            return True
    if is_model_info:
        for key, val in obj.items():
            lowered = key.lower()
            if lowered.endswith(_MODEL_INFO_REMOTE_VALUE_SUFFIXES):
                if val is not None and val != "":
                    return True
            elif lowered.endswith(_MODEL_INFO_REMOTE_FLAG_SUFFIXES):
                if val is not False:
                    return True
    return False


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _verify_safe_transport_logging() -> None:
    # httpcore logs raw status reasons and response headers when DEBUG is active;
    # refuse unsafe tracing without mutating shared logging configuration.
    for logger_name in _HTTP_TRACE_LOGGERS:
        if logging.getLogger(logger_name).isEnabledFor(logging.DEBUG):
            raise OllamaError(
                "unsafe_runtime",
                "Local Ollama refused request while HTTP debug logging is enabled.",
            )


@contextmanager
def _open_session(
    transport: httpx.BaseTransport | None,
    timeout: httpx.Timeout,
) -> Iterator[tuple[httpx.Client, httpx.BaseTransport]]:
    _verify_safe_transport_logging()
    setup_failed = False
    created_transport: httpx.BaseTransport | None = None
    client: httpx.Client | None = None
    try:
        if transport is None:
            created_transport = httpx.HTTPTransport(retries=0, trust_env=False)
            active_transport: httpx.BaseTransport = created_transport
        else:
            active_transport = transport
        client = httpx.Client(
            base_url=OLLAMA_BASE_URL,
            transport=active_transport,
            trust_env=False,
            follow_redirects=False,
            timeout=timeout,
        )
    except (OSError, ValueError, httpx.HTTPError):
        setup_failed = True
        if created_transport is not None and client is None:
            try:
                created_transport.close()
            except Exception:
                pass

    if setup_failed or client is None:
        raise OllamaError("unavailable", "Local Ollama transport could not be initialized.") from None

    primary_exc: BaseException | None = None
    cleanup_failed = False
    try:
        yield client, active_transport
    except BaseException as exc:
        primary_exc = exc
    finally:
        try:
            client.close()
        except Exception:
            cleanup_failed = True
            try:
                active_transport.close()
            except Exception:
                pass

    if primary_exc is not None:
        raise primary_exc
    if cleanup_failed:
        raise OllamaError("unavailable", "Local Ollama transport cleanup failed.") from None


def _request_json(
    client: httpx.Client,
    active_transport: httpx.BaseTransport,
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    http_error_code: OllamaErrorCode,
    not_found_code: OllamaErrorCode | None = None,
) -> dict[str, Any]:
    if (method, path) not in ALLOWED_ENDPOINTS:
        raise OllamaError("unsafe_runtime", "Blocked disallowed local Ollama endpoint.")
    if str(client.base_url).rstrip("/") != OLLAMA_BASE_URL:
        raise OllamaError("unsafe_runtime", "Blocked non-loopback Ollama origin.")
    _verify_safe_transport_logging()

    body_bytes: bytes | None = None
    headers: dict[str, str] | None = None
    encode_failed = False
    if json_body is not None:
        try:
            body_bytes = _encode_strict_json_bytes(json_body)
        except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
            encode_failed = True
        if encode_failed:
            raise OllamaError("invalid_response", "Request payload could not be encoded as valid UTF-8 JSON.") from None
        headers = {"Content-Type": "application/json"}

    request = client.build_request(method, path, content=body_bytes, headers=headers)
    if str(request.url) != f"{OLLAMA_BASE_URL}{path}":
        raise OllamaError("unsafe_runtime", "Blocked disallowed local Ollama request URL.")

    err_code: OllamaErrorCode | None = None
    err_message = ""
    status_code = 0
    oversized = False
    close_failed = False
    raw_bytes = b""
    response: httpx.Response | None = None
    try:
        # Dispatch through the transport directly so httpx does not log
        # untrusted response reason phrases at INFO level.
        response = active_transport.handle_request(request)
        status_code = response.status_code
        if status_code == 200:
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    oversized = True
                    break
                chunks.append(chunk)
            if not oversized:
                raw_bytes = b"".join(chunks)
    except httpx.TimeoutException:
        err_code = "timeout"
        err_message = "Local Ollama request timed out."
    except (httpx.HTTPError, OSError):
        err_code = "unavailable"
        err_message = "Local Ollama service is unavailable."
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                close_failed = True

    # Raise outside the except block so __context__ never retains raw transport errors.
    if err_code is not None:
        raise OllamaError(err_code, err_message) from None

    if 300 <= status_code < 400:
        raise OllamaError(http_error_code, "Local Ollama redirect response rejected.")
    if status_code == 404 and not_found_code is not None:
        raise OllamaError(not_found_code, "Requested local model is unavailable.")
    if status_code != 200:
        raise OllamaError(http_error_code, "Local Ollama returned an unsuccessful status.")
    if oversized:
        raise OllamaError(http_error_code, "Local Ollama response exceeded the size limit.")

    parsed: dict[str, Any] | None = None
    try:
        parsed = _parse_strict_json_object(raw_bytes.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        err_code = http_error_code
        err_message = "Local Ollama returned invalid or contradictory JSON."

    if err_code is not None or parsed is None:
        raise OllamaError(http_error_code, err_message or "Local Ollama returned invalid JSON.") from None

    if "error" in parsed:
        raise OllamaError(http_error_code, "Local Ollama returned an error response.")
    if close_failed:
        raise OllamaError("unavailable", "Local Ollama response cleanup failed.") from None
    return parsed


def _verify_cloud_disabled(client: httpx.Client, active_transport: httpx.BaseTransport) -> None:
    payload = _request_json(
        client,
        active_transport,
        "GET",
        "/api/status",
        http_error_code="unsafe_runtime",
    )
    cloud = payload.get("cloud")
    if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
        raise OllamaError(
            "unsafe_runtime",
            "Local Ollama runtime has not verified cloud features are disabled.",
        )


def _fetch_tags(client: httpx.Client, active_transport: httpx.BaseTransport) -> _TagSnapshot:
    payload = _request_json(
        client,
        active_transport,
        "GET",
        "/api/tags",
        http_error_code="invalid_response",
    )
    models = payload.get("models")
    if not isinstance(models, list):
        raise OllamaError("invalid_response", "Local model inventory response is invalid.")

    counts: dict[str, int] = {}
    for entry in models:
        if not isinstance(entry, dict):
            raise OllamaError("invalid_response", "Local model inventory contains a malformed entry.")
        name = entry.get("name")
        model_field = entry.get("model")
        if isinstance(name, str) and name:
            name_key = name.casefold()
            counts[name_key] = counts.get(name_key, 0) + 1
        if isinstance(model_field, str) and model_field:
            model_key = model_field.casefold()
            if not isinstance(name, str) or model_key != name.casefold():
                counts[model_key] = counts.get(model_key, 0) + 1

    ambiguous = frozenset(key for key, count in counts.items() if count > 1)
    raw_by_key: dict[str, dict[str, Any]] = {}
    ordered_keys: list[str] = []
    for entry in models:
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        key = name.casefold()
        if key in ambiguous or key in raw_by_key:
            continue
        raw_by_key[key] = entry
        ordered_keys.append(key)

    return _TagSnapshot(
        raw_by_key=raw_by_key,
        ambiguous_keys=ambiguous,
        ordered_keys=tuple(ordered_keys),
    )


def _validate_tag_entry(entry: dict[str, Any], *, expected_name: str | None = None) -> tuple[str, str] | None:
    name = entry.get("name")
    if not _is_valid_local_model_name(name):
        return None
    if expected_name is not None and name != expected_name:
        return None

    model_field = entry.get("model")
    if model_field is not None and model_field != name:
        return None

    digest = entry.get("digest")
    if not _is_valid_digest(digest):
        return None

    size = entry.get("size")
    if type(size) is not int or size <= 0:
        return None

    if _has_remote_indicators(entry):
        return None

    details = entry.get("details")
    if details is not None:
        if not isinstance(details, dict) or _has_remote_indicators(details):
            return None
        for id_key in ("name", "model"):
            id_val = details.get(id_key)
            if id_val is not None and id_val != name:
                return None
        tag_format = details.get("format")
        if tag_format is not None and tag_format != "gguf":
            return None

    capabilities = entry.get("capabilities")
    if capabilities is not None:
        if not _is_string_list(capabilities) or "completion" not in capabilities:
            return None

    return name, digest


def _verify_show_payload(
    name: str,
    digest: str,
    tag_entry: dict[str, Any],
    show_payload: dict[str, Any],
) -> OllamaErrorCode | None:
    if _has_remote_indicators(show_payload):
        return "invalid_response"

    for id_key in ("name", "model"):
        id_val = show_payload.get(id_key)
        if id_val is not None and id_val != name:
            return "invalid_response"

    show_digest = show_payload.get("digest")
    if show_digest is not None:
        if not _is_valid_digest(show_digest):
            return "invalid_response"
        if show_digest != digest:
            return "model_changed"

    details = show_payload.get("details")
    if not isinstance(details, dict) or _has_remote_indicators(details):
        return "invalid_response"
    for id_key in ("name", "model"):
        id_val = details.get(id_key)
        if id_val is not None and id_val != name:
            return "invalid_response"
    if details.get("format") != "gguf":
        return "invalid_response"

    model_info = show_payload.get("model_info")
    if not isinstance(model_info, dict) or _has_remote_indicators(model_info, is_model_info=True):
        return "invalid_response"
    architecture = model_info.get("general.architecture")
    if not isinstance(architecture, str) or not architecture.strip():
        return "invalid_response"
    parameter_count = model_info.get("general.parameter_count")
    if type(parameter_count) is not int or parameter_count <= 0:
        return "invalid_response"
    if model_info.get("general.type") == "embedding":
        return "invalid_response"

    show_caps = show_payload.get("capabilities")
    if not _is_string_list(show_caps) or "completion" not in show_caps:
        return "invalid_response"

    tag_caps = tag_entry.get("capabilities")
    if tag_caps is not None and set(tag_caps) != set(show_caps):
        return "invalid_response"

    tag_details = tag_entry.get("details")
    if isinstance(tag_details, dict):
        for field in ("format", "family", "parameter_size", "quantization_level"):
            t_val = tag_details.get(field)
            s_val = details.get(field)
            if t_val is not None and s_val is not None and t_val != s_val:
                return "invalid_response"
        t_families = tag_details.get("families")
        s_families = details.get("families")
        if t_families is not None and s_families is not None:
            if not _is_string_list(t_families) or not _is_string_list(s_families):
                return "invalid_response"
            if set(t_families) != set(s_families):
                return "invalid_response"

    tag_mod = tag_entry.get("modified_at")
    show_mod = show_payload.get("modified_at")
    if tag_mod is not None and show_mod is not None and tag_mod != show_mod:
        return "invalid_response"

    return None


def _model_sort_key(model: LocalModel) -> tuple[int, str]:
    try:
        return PRIORITY_MODELS.index(model.name), model.name
    except ValueError:
        return len(PRIORITY_MODELS), model.name


def _verify_selected_tag(
    snapshot: _TagSnapshot,
    selected: LocalModel,
    *,
    phase: str,
) -> dict[str, Any]:
    key = selected.name.casefold()
    if key in snapshot.ambiguous_keys:
        raise OllamaError("invalid_response", f"Selected model identity is ambiguous {phase}.")
    entry = snapshot.raw_by_key.get(key)
    if entry is None:
        raise OllamaError("model_unavailable", f"Selected local model is unavailable {phase}.")

    entry_name = entry.get("name")
    if entry_name != selected.name:
        raise OllamaError("model_unavailable", f"Selected local model is unavailable {phase}.")

    entry_digest = entry.get("digest")
    if not _is_valid_digest(entry_digest):
        raise OllamaError("invalid_response", f"Selected local model digest is invalid {phase}.")
    if entry_digest != selected.digest:
        raise OllamaError("model_changed", f"Selected local model digest changed {phase}.")

    if _validate_tag_entry(entry, expected_name=selected.name) is None:
        raise OllamaError("invalid_response", f"Selected local model failed verification {phase}.")
    return entry


def discover_models(*, transport: httpx.BaseTransport | None = None) -> list[LocalModel]:
    """Return a fresh, deterministically ordered list of verified local models."""
    with _open_session(transport, METADATA_TIMEOUT) as (client, active_transport):
        _verify_cloud_disabled(client, active_transport)
        snapshot = _fetch_tags(client, active_transport)

        verified: list[LocalModel] = []
        for key in snapshot.ordered_keys:
            entry = snapshot.raw_by_key[key]
            validated = _validate_tag_entry(entry)
            if validated is None:
                continue
            name, digest = validated

            show_payload: dict[str, Any] | None = None
            try:
                show_payload = _request_json(
                    client,
                    active_transport,
                    "POST",
                    "/api/show",
                    json_body={"model": name},
                    http_error_code="invalid_response",
                    not_found_code="model_unavailable",
                )
            except OllamaError as exc:
                if exc.code == "model_unavailable":
                    continue
                raise

            if _verify_show_payload(name, digest, entry, show_payload) is None:
                verified.append(LocalModel(name=name, digest=digest))

    verified.sort(key=_model_sort_key)
    return verified


def _build_chat_body(
    model: LocalModel,
    compact_payload: str,
    *,
    system_prompt: str = SYSTEM_PROMPT,
    response_format: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model.name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": compact_payload},
        ],
        "stream": False,
        "format": response_format if response_format is not None else BlueprintLLMOutput.model_json_schema(),
        "keep_alive": KEEP_ALIVE,
        "options": {
            "num_ctx": NUM_CTX,
            "num_predict": NUM_PREDICT,
            "temperature": TEMPERATURE,
            "seed": SEED,
        },
    }
    if model.name == QWEN35_MODEL_NAME:
        body["think"] = False
    return body


def _parse_chat_blueprint(
    expected_model: str,
    expected_digest: str,
    chat_payload: dict[str, Any],
    *,
    strict_columns: set[str] | None = None,
) -> BlueprintLLMOutput:
    if _has_remote_indicators(chat_payload):
        raise OllamaError("invalid_response", "Local model response contained remote runtime indicators.")
    details = chat_payload.get("details")
    if isinstance(details, dict) and _has_remote_indicators(details):
        raise OllamaError("invalid_response", "Local model response details contained remote indicators.")

    if chat_payload.get("model") != expected_model:
        raise OllamaError("invalid_response", "Local model response identity did not match selection.")

    chat_digest = chat_payload.get("digest")
    if chat_digest is not None:
        if not _is_valid_digest(chat_digest):
            raise OllamaError("invalid_response", "Local model response digest was invalid.")
        if chat_digest != expected_digest:
            raise OllamaError("model_changed", "Local model response digest did not match selection.")

    if chat_payload.get("done") is not True:
        raise OllamaError("invalid_response", "Local model response did not complete.")

    done_reason = chat_payload.get("done_reason")
    message = chat_payload.get("message")
    if not isinstance(message, dict) or _has_remote_indicators(message):
        raise OllamaError("invalid_response", "Local model response message was invalid.")
    if message.get("role") != "assistant":
        raise OllamaError("invalid_response", "Local model response message was invalid.")

    # Require an assistant message with plain string content before attributing
    # stop or length outcomes to the model draft.
    if "content" not in message or type(message["content"]) is not str:
        raise OllamaError("invalid_response", "Local model response message content was invalid.")
    content = message["content"]

    draft_reason: OllamaErrorReason | None = "draft_rejected" if strict_columns is not None else None
    if done_reason == "length":
        raise OllamaError(
            "invalid_response",
            "Local model response stopped at output length limit.",
            reason=draft_reason,
        )
    if done_reason != "stop":
        raise OllamaError("invalid_response", "Local model response stopped before normal completion.")

    if not content.strip():
        raise OllamaError(
            "invalid_response",
            "Local model returned empty content.",
            reason=draft_reason,
        )

    parsed: dict[str, Any] | None = None
    parse_failed = False
    try:
        parsed = _parse_strict_json_object(content)
    except (json.JSONDecodeError, ValueError, RecursionError):
        parse_failed = True
    if parse_failed or parsed is None:
        raise OllamaError(
            "invalid_response",
            "Local model returned malformed or contradictory blueprint JSON.",
            reason=draft_reason,
        ) from None

    blueprint: BlueprintLLMOutput | None = None
    validation_failed = False
    internal_validation_failed = False
    if strict_columns is not None:
        try:
            blueprint = validate_strict_blueprint_json(parsed, strict_columns)
        except (ValueError, ValidationError, RecursionError):
            validation_failed = True
        except Exception:
            internal_validation_failed = True
        if internal_validation_failed:
            raise OllamaError(
                "invalid_response",
                "Local model blueprint validation failed internally.",
            ) from None
        if validation_failed:
            raise OllamaError(
                "invalid_response",
                "Local model returned an invalid blueprint schema.",
                reason="draft_rejected",
            ) from None
        if type(blueprint) is not BlueprintLLMOutput:
            raise OllamaError(
                "invalid_response",
                "Local model blueprint validation returned an invalid result.",
            ) from None
        return blueprint

    try:
        blueprint = BlueprintLLMOutput.model_validate(parsed)
    except Exception:
        validation_failed = True
    if validation_failed or blueprint is None:
        raise OllamaError(
            "invalid_response",
            "Local model returned an invalid blueprint schema.",
        ) from None

    return blueprint


class OllamaProvider(LLMProvider):
    """Standalone synchronous provider backed by a verified local Ollama model."""

    provider_name = "ollama"

    def __init__(
        self,
        model: LocalModel,
        *,
        transport: httpx.BaseTransport | None = None,
        variant: ProviderVariant = "1a",
    ) -> None:
        if not isinstance(model, LocalModel):
            raise TypeError("model must be a LocalModel instance.")
        if type(variant) is not str or variant not in _VALID_VARIANTS:
            raise ValueError("Unsupported Ollama provider variant.")
        self._model = model
        self._transport = transport
        self._variant: ProviderVariant = variant

    @property
    def variant(self) -> ProviderVariant:
        return self._variant

    @property
    def model_name(self) -> str:
        return self._model.name

    @property
    def model_digest(self) -> str:
        return self._model.digest

    def generate(self, prompt_payload: dict[str, Any]) -> BlueprintLLMOutput:
        if self._variant in ("1a_control", "1b"):
            if type(prompt_payload) is not dict:
                raise OllamaError(
                    "invalid_response",
                    "Prompt payload did not satisfy strict metadata allowlist.",
                )
            compact_payload = ""
            strict_columns: set[str] | None = None
            prep_failed = False
            try:
                _assert_plain_json_tree(prompt_payload)
                compact_bytes = _encode_strict_json_bytes(prompt_payload)
                compact_payload = compact_bytes.decode("utf-8", errors="strict")
                # Validate the exact immutable serialized JSON snapshot (with
                # duplicate-key protection) that will be sent as messages[1].
                snapshot_obj = _parse_strict_json_object(compact_payload)
                strict_columns = validate_strict_metadata_payload(snapshot_obj)
            except Exception:
                prep_failed = True
            if prep_failed or strict_columns is None:
                raise OllamaError(
                    "invalid_response",
                    "Prompt payload did not satisfy strict metadata allowlist.",
                ) from None
            system_prompt = (
                build_offline_system_prompt() if self._variant == "1b" else SYSTEM_PROMPT
            )
            response_format = build_offline_response_schema()
        else:
            if not isinstance(prompt_payload, dict):
                raise OllamaError("invalid_response", "Prompt payload must be a JSON object.")

            compact_payload = ""
            encode_failed = False
            try:
                compact_bytes = _encode_strict_json_bytes(prompt_payload)
                compact_payload = compact_bytes.decode("utf-8", errors="strict")
            except (TypeError, ValueError, UnicodeEncodeError, UnicodeDecodeError, RecursionError):
                encode_failed = True
            if encode_failed:
                raise OllamaError("invalid_response", "Prompt payload could not be serialized as valid UTF-8 JSON.") from None

            strict_columns = None
            system_prompt = SYSTEM_PROMPT
            response_format = BlueprintLLMOutput.model_json_schema()

        return self._generate_validated(
            compact_payload,
            system_prompt=system_prompt,
            response_format=response_format,
            strict_columns=strict_columns,
        )

    def generate_with_evidence(self, prepared: PreparedLocalEvidence) -> BlueprintLLMOutput:
        """Generate a strict blueprint from a validated Wave 1C prepared evidence packet."""
        blueprint, _ = self._generate_evidence_with_metrics(prepared)
        return blueprint

    def generate_correction_with_evidence(
        self,
        prepared: PreparedLocalEvidence,
        error_codes: Sequence[str],
    ) -> BlueprintLLMOutput:
        """Generate a single bounded correction blueprint using allowlisted error codes only."""
        blueprint, _ = self._generate_evidence_with_metrics(prepared, correction_codes=error_codes)
        return blueprint

    def _generate_evidence_with_metrics(
        self,
        prepared: PreparedLocalEvidence,
        *,
        correction_codes: Sequence[str] | None = None,
        metrics_out: dict[str, Any] | None = None,
    ) -> tuple[BlueprintLLMOutput, dict[str, Any]]:
        compact_payload = ""
        strict_columns: set[str] | None = None
        prep_failed = False
        try:
            compact_payload, strict_columns = validate_prepared_local_evidence(prepared)
        except Exception:
            prep_failed = True
        if prep_failed or type(compact_payload) is not str or type(strict_columns) is not set:
            raise OllamaError(
                "invalid_response",
                "Prepared local evidence failed validation.",
            ) from None

        system_prompt = ""
        if correction_codes is None:
            system_prompt = build_offline_1c_system_prompt()
        else:
            code_failed = False
            try:
                system_prompt = build_offline_1d_correction_system_prompt(correction_codes)
                sys_bytes = len(system_prompt.encode("utf-8", errors="strict"))
                user_bytes = len(compact_payload.encode("utf-8", errors="strict"))
                if sys_bytes > MAX_CORRECTION_SYSTEM_BYTES or user_bytes > MAX_USER_BYTES:
                    code_failed = True
            except Exception:
                code_failed = True
            if code_failed or not system_prompt:
                raise OllamaError(
                    "invalid_response",
                    "Correction error codes failed validation or budget check.",
                ) from None

        metrics: dict[str, Any] = {
            "prompt_eval_count": None,
            "eval_count": None,
            "done": None,
            "done_reason": None,
        }
        target_metrics = metrics_out if metrics_out is not None else metrics
        blueprint = self._generate_validated(
            compact_payload,
            system_prompt=system_prompt,
            response_format=build_offline_response_schema(),
            strict_columns=strict_columns,
            metrics_out=target_metrics,
        )
        return blueprint, target_metrics

    def _generate_validated(
        self,
        compact_payload: str,
        *,
        system_prompt: str,
        response_format: dict[str, Any],
        strict_columns: set[str] | None,
        metrics_out: dict[str, Any] | None = None,
    ) -> BlueprintLLMOutput:
        if not _INFERENCE_LOCK.acquire(blocking=False):
            raise OllamaError("busy", "Another local Ollama generation is already in progress.")

        try:
            with _open_session(self._transport, METADATA_TIMEOUT) as (client, active_transport):
                _verify_cloud_disabled(client, active_transport)
                pre_tags = _fetch_tags(client, active_transport)
                tag_entry = _verify_selected_tag(pre_tags, self._model, phase="before generation")
                show_payload = _request_json(
                    client,
                    active_transport,
                    "POST",
                    "/api/show",
                    json_body={"model": self._model.name},
                    http_error_code="invalid_response",
                    not_found_code="model_unavailable",
                )
                show_err = _verify_show_payload(
                    self._model.name,
                    self._model.digest,
                    tag_entry,
                    show_payload,
                )
                if show_err == "model_changed":
                    raise OllamaError(
                        "model_changed",
                        "Selected local model digest changed in model metadata.",
                    )
                if show_err is not None:
                    raise OllamaError(
                        "invalid_response",
                        "Selected local model failed compatibility verification.",
                    )

            chat_body = _build_chat_body(
                self._model,
                compact_payload,
                system_prompt=system_prompt,
                response_format=response_format,
            )
            with _open_session(self._transport, CHAT_TIMEOUT) as (client, active_transport):
                chat_payload = _request_json(
                    client,
                    active_transport,
                    "POST",
                    "/api/chat",
                    json_body=chat_body,
                    http_error_code="invalid_response",
                    not_found_code="model_unavailable",
                )
            observed_metrics: dict[str, Any] | None = None
            if metrics_out is not None and isinstance(chat_payload, dict):
                pec = chat_payload.get("prompt_eval_count")
                ec = chat_payload.get("eval_count")
                done_val = chat_payload.get("done")
                raw_reason = chat_payload.get("done_reason")
                if raw_reason in ("stop", "length", "load", "unload"):
                    safe_reason: str | None = raw_reason
                elif raw_reason is not None:
                    safe_reason = "other"
                else:
                    safe_reason = None
                observed_metrics = {
                    "prompt_eval_count": pec if (type(pec) is int and pec >= 0) else None,
                    "eval_count": ec if (type(ec) is int and ec >= 0) else None,
                    "done": done_val if type(done_val) is bool else None,
                    "done_reason": safe_reason,
                }

            blueprint: BlueprintLLMOutput | None = None
            draft_rejected_msg: str | None = None
            try:
                blueprint = _parse_chat_blueprint(
                    self._model.name,
                    self._model.digest,
                    chat_payload,
                    strict_columns=strict_columns,
                )
            except OllamaError as exc:
                if (
                    strict_columns is not None
                    and exc.code == "invalid_response"
                    and exc.reason == "draft_rejected"
                ):
                    draft_rejected_msg = exc.message
                else:
                    raise

            with _open_session(self._transport, METADATA_TIMEOUT) as (client, active_transport):
                post_tags = _fetch_tags(client, active_transport)
                _verify_selected_tag(post_tags, self._model, phase="during generation")

            # Publish observed metrics only after post-chat identity verification
            # confirms the response came from the selected verified local model.
            if metrics_out is not None and observed_metrics is not None:
                metrics_out.update(observed_metrics)

            if draft_rejected_msg is not None:
                raise OllamaError(
                    "invalid_response",
                    draft_rejected_msg,
                    reason="draft_rejected",
                ) from None
            assert blueprint is not None
            return blueprint
        finally:
            _INFERENCE_LOCK.release()
