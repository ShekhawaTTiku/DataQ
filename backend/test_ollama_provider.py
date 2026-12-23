"""Isolated offline tests for backend.ollama_provider."""

from __future__ import annotations

import copy
import importlib
import json
import logging
import os
import sys
import threading
import traceback
import unittest
from typing import Any, Callable
from unittest.mock import patch

import httpx

from backend.llm_service import LLMProvider, SYSTEM_PROMPT
from backend.schemas import BlueprintLLMOutput, ContextQuestionnaire

QWEN35_NAME = "qwen3.5:4b-q4_K_M"
QWEN35_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
QWEN3_NAME = "qwen3:4b-instruct"
QWEN3_DIGEST = "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"
OTHER_A_NAME = "alpha-local:7b"
OTHER_A_DIGEST = "a" * 64
OTHER_B_NAME = "zeta-local:3b"
OTHER_B_DIGEST = "b" * 64

SENTINEL_ERROR = "SENTINEL_PROVIDER_ERR_4291"
SENTINEL_PROMPT = "SENTINEL_PRIVATE_PROMPT_8821"
SENTINEL_PATH = r"C:\private\customer_secret_dump.csv"
SENTINEL_KEY = "sk-sentinel998877665544"
SENTINEL_MODFILE = "SENTINEL_MODELFILE_PATH_3310"
SENTINEL_LICENSE = "SENTINEL_LICENSE_BLOB_7741"
SENTINEL_REASON = "SENTINEL_REASON_PHRASE_6602"
SENTINEL_HEADER = "SENTINEL_PRIVATE_HEADER_5519"
SENTINEL_CLOSE = "SENTINEL_CLOSE_ERR_9034"
_REAL_HTTP_TRANSPORT_HANDLE_REQUEST = httpx.HTTPTransport.handle_request


def make_tags_entry(
    name: str,
    digest: str,
    *,
    size: int = 2_497_293_803,
    details: dict[str, Any] | None = None,
    capabilities: list[str] | None = None,
    modified_at: str = "2026-12-22T21:37:03.0218328+05:30",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "model": name,
        "modified_at": modified_at,
        "size": size,
        "digest": digest,
        "details": details
        if details is not None
        else {
            "parent_model": "",
            "format": "gguf",
            "family": "qwen3",
            "families": ["qwen3"],
            "parameter_size": "4.0B",
            "quantization_level": "Q4_K_M",
            "context_length": 262144,
            "embedding_length": 2560,
            "runner": "ggml",
        },
        "capabilities": capabilities
        if capabilities is not None
        else ["tools", "thinking", "completion"],
    }
    if extra:
        entry.update(extra)
    return entry


def make_qwen35_tags_entry() -> dict[str, Any]:
    return make_tags_entry(
        QWEN35_NAME,
        QWEN35_DIGEST,
        size=3_324_173_934,
        modified_at="2026-12-22T21:51:54.5810015+05:30",
        details={
            "parent_model": "model.gguf",
            "format": "gguf",
            "family": "qwen35",
            "families": ["qwen35"],
            "parameter_size": "4.2B",
            "quantization_level": "Q4_K_M",
            "context_length": 262144,
            "embedding_length": 2560,
            "runner": "llamacpp",
        },
        capabilities=["completion", "vision", "tools", "thinking"],
    )


def make_qwen3_tags_entry() -> dict[str, Any]:
    return make_tags_entry(QWEN3_NAME, QWEN3_DIGEST)


def make_show_payload(
    *,
    architecture: str = "qwen3",
    parameter_count: int = 4_022_468_096,
    fmt: str = "gguf",
    family: str = "qwen3",
    families: list[str] | None = None,
    parameter_size: str = "4.0B",
    quantization_level: str = "Q4_K_M",
    capabilities: list[str] | None = None,
    modified_at: str = "2026-12-22T21:37:03.0218328+05:30",
    extra_model_info: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    model_info: dict[str, Any] = {
        "general.architecture": architecture,
        "general.parameter_count": parameter_count,
        "general.type": "model",
    }
    if extra_model_info:
        model_info.update(extra_model_info)
    payload: dict[str, Any] = {
        "modelfile": f"FROM {SENTINEL_MODFILE}",
        "template": "{{ .Prompt }}",
        "license": SENTINEL_LICENSE,
        "licenses": [SENTINEL_LICENSE],
        "system": "System instructions",
        "tensors": [],
        "details": {
            "parent_model": "",
            "format": fmt,
            "family": family,
            "families": families if families is not None else [family],
            "parameter_size": parameter_size,
            "quantization_level": quantization_level,
        },
        "model_info": model_info,
        "capabilities": capabilities
        if capabilities is not None
        else ["tools", "thinking", "completion"],
        "modified_at": modified_at,
        "serving_context_length": 4096,
    }
    if extra:
        payload.update(extra)
    return payload


def make_qwen35_show_payload() -> dict[str, Any]:
    return make_show_payload(
        architecture="qwen35",
        parameter_count=4_205_751_296,
        family="qwen35",
        families=["qwen35"],
        parameter_size="4.2B",
        capabilities=["completion", "vision", "tools", "thinking"],
        modified_at="2026-12-22T21:51:54.5810015+05:30",
        extra_model_info={
            "general.base_model.0.repo_url": "https://huggingface.co/Qwen/Qwen3.5-4B-Base",
            "general.license.link": "https://huggingface.co/Qwen/Qwen3.5-4B/blob/main/LICENSE",
            "general.tags": ["image-text-to-text"],
        },
        extra={
            "projector_info": {"general.architecture": "clip"},
            "thinking": {"values": [False, True], "default": True},
            "details": {
                "parent_model": "model.gguf",
                "format": "gguf",
                "family": "qwen35",
                "families": ["qwen35"],
                "parameter_size": "4.2B",
                "quantization_level": "Q4_K_M",
                "runner": "llamacpp",
            },
        },
    )


def make_qwen3_show_payload() -> dict[str, Any]:
    return make_show_payload(
        extra_model_info={
            "general.license.link": "https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507/blob/main/LICENSE",
            "general.tags": ["text-generation"],
        }
    )


def make_valid_blueprint_dict() -> dict[str, Any]:
    return {
        "weights": {
            "completeness": 25.0,
            "uniqueness": 20.0,
            "validity": 30.0,
            "consistency": 0.0,
            "accuracy": 25.0,
            "timeliness": 0.0,
        },
        "overall_strategy": "Focus on key uniqueness, formats, and explicit positive amounts.",
        "dimension_rationales": {
            "completeness": "Checks all cells for missing values.",
            "uniqueness": "Checks duplicate order_id values.",
            "validity": "Checks email and numeric amount formats.",
            "consistency": "No cross-column comparison requested.",
            "accuracy": "Checks positive amount bound requested by user.",
            "timeliness": "Historical dataset; timeliness is not applicable.",
        },
        "suggested_rules": {
            "validity_checks": [
                {
                    "column": "email",
                    "expected_format": "email",
                    "description": "Verify email syntax.",
                }
            ],
            "consistency_rules": [],
            "accuracy_rules": [
                {
                    "column": "amount",
                    "rule_type": "range",
                    "min_val": 0.01,
                    "max_val": None,
                    "allowed_values": None,
                    "description": "Amount must be positive.",
                }
            ],
        },
    }


def make_chat_response(
    model: str,
    content: Any = None,
    *,
    done: Any = True,
    done_reason: Any = "stop",
    role: str = "assistant",
) -> dict[str, Any]:
    if content is None:
        content = json.dumps(make_valid_blueprint_dict(), separators=(",", ":"))
    return {
        "model": model,
        "message": {"role": role, "content": content},
        "done": done,
        "done_reason": done_reason,
    }


def make_sample_payload(*, include_sentinel: bool = False) -> dict[str, Any]:
    q = ContextQuestionnaire(
        business_domain="Sales / CRM",
        business_purpose="Audit historical orders",
        primary_key_column="order_id",
        date_column=None,
        critical_rules_notes=f"Amount must be positive. {SENTINEL_PROMPT}" if include_sentinel else "Amount must be positive.",
    )
    return {
        "dataset_summary": {"row_count": 2, "col_count": 3},
        "columns": [
            {
                "name": "order_id",
                "inferred_type": "text",
                "null_count": 0,
                "null_percentage": 0.0,
                "unique_count": 2,
                "unique_percentage": 100.0,
            },
            {
                "name": "amount",
                "inferred_type": "numeric",
                "null_count": 0,
                "null_percentage": 0.0,
                "unique_count": 2,
                "unique_percentage": 100.0,
            },
            {
                "name": "email",
                "inferred_type": "text",
                "null_count": 0,
                "null_percentage": 0.0,
                "unique_count": 2,
                "unique_percentage": 100.0,
            },
        ],
        "questionnaire": q.model_dump(mode="json"),
    }


class TrackingMockTransport(httpx.MockTransport):
    """MockTransport that records every request and tracks close calls."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[tuple[str, str, str, bytes]] = []
        self.close_count = 0
        self._inner = handler
        super().__init__(self._dispatch)

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        origin = f"{request.url.scheme}://{request.url.host}:{request.url.port}"
        self.requests.append((request.method, origin, request.url.path, bytes(request.content)))
        return self._inner(request)

    def close(self) -> None:
        self.close_count += 1
        super().close()

    def call_sequence(self) -> list[tuple[str, str]]:
        return [(method, path) for method, _, path, _ in self.requests]

    def origins(self) -> set[str]:
        return {origin for _, origin, _, _ in self.requests}


def json_response(status_code: int, payload: Any, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status_code=status_code, json=payload, headers=headers)


class _InMemoryHttpSocket:
    """Minimal in-memory socket for testing the real httpx.HTTPTransport without networking."""

    def __init__(
        self,
        responder: Callable[[str, str], bytes],
        *,
        close_error: BaseException | None = None,
    ) -> None:
        self._responder = responder
        self._close_error = close_error
        self._req_buf = bytearray()
        self._resp_buf = bytearray()
        self.requests: list[tuple[str, str]] = []
        self.close_count = 0

    def setsockopt(self, *args: Any) -> None:
        pass

    def settimeout(self, timeout: float | None) -> None:
        pass

    def send(self, data: bytes) -> int:
        self._req_buf.extend(data)
        header_end = self._req_buf.find(b"\r\n\r\n")
        if header_end == -1:
            return len(data)
        head = bytes(self._req_buf[:header_end]).decode("latin-1")
        lines = head.split("\r\n")
        method, path, _ = lines[0].split(" ", 2)
        content_length = 0
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip().lower() == "content-length":
                    content_length = int(v.strip())
        body_start = header_end + 4
        if len(self._req_buf) < body_start + content_length:
            return len(data)
        del self._req_buf[: body_start + content_length]
        self.requests.append((method, path))
        self._resp_buf.extend(self._responder(method, path))
        return len(data)

    def recv(self, max_bytes: int) -> bytes:
        if not self._resp_buf:
            return b""
        chunk = bytes(self._resp_buf[:max_bytes])
        del self._resp_buf[:max_bytes]
        return chunk

    def close(self) -> None:
        self.close_count += 1
        if self._close_error is not None:
            raise self._close_error

    def fileno(self) -> int:
        return -1


def _build_http11_response(
    status_code: int,
    reason: str,
    body_obj: dict[str, Any],
    *,
    extra_headers: dict[str, str] | None = None,
    connection: str = "close",
) -> bytes:
    body = json.dumps(body_obj, separators=(",", ":")).encode("utf-8")
    headers = [
        f"HTTP/1.1 {status_code} {reason}",
        "Content-Type: application/json",
        f"Content-Length: {len(body)}",
        f"Connection: {connection}",
    ]
    for key, val in (extra_headers or {}).items():
        headers.append(f"{key}: {val}")
    return ("\r\n".join(headers) + "\r\n\r\n").encode("latin-1") + body


class _FailingCloseStream(httpx.SyncByteStream):
    def __init__(self, body: bytes, close_error: BaseException) -> None:
        self._body = body
        self._close_error = close_error
        self.close_count = 0

    def __iter__(self) -> Any:
        yield self._body

    def close(self) -> None:
        self.close_count += 1
        raise self._close_error


class TestOllamaProvider(unittest.TestCase):
    def setUp(self) -> None:
        def fail_real_network(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("Real network transport must never be used in unit tests.")

        self._transport_patch = patch.object(httpx.HTTPTransport, "handle_request", fail_real_network)
        self._transport_patch.start()
        self.addCleanup(self._transport_patch.stop)

    def _load_module(self):
        import backend.ollama_provider as mod

        return mod

    def _standard_handler(
        self,
        *,
        status_resp: httpx.Response | None = None,
        tags_entries: list[dict[str, Any]] | None = None,
        show_map: dict[str, dict[str, Any]] | None = None,
        chat_resp: httpx.Response | None = None,
        tags_sequence: list[httpx.Response] | None = None,
    ) -> Callable[[httpx.Request], httpx.Response]:
        entries = tags_entries if tags_entries is not None else [make_qwen35_tags_entry(), make_qwen3_tags_entry()]
        shows = show_map if show_map is not None else {
            QWEN35_NAME: make_qwen35_show_payload(),
            QWEN3_NAME: make_qwen3_show_payload(),
        }
        tags_iter = iter(tags_sequence) if tags_sequence is not None else None

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and request.url.path == "/api/status":
                return status_resp or json_response(200, {"cloud": {"disabled": True, "source": "env"}})
            if request.method == "GET" and request.url.path == "/api/tags":
                if tags_iter is not None:
                    return next(tags_iter)
                return json_response(200, {"models": entries})
            if request.method == "POST" and request.url.path == "/api/show":
                body = json.loads(request.content.decode("utf-8"))
                self.assertEqual(set(body.keys()), {"model"})
                model = body["model"]
                if model not in shows:
                    return json_response(404, {"error": f"model not found: {SENTINEL_ERROR}"})
                return json_response(200, shows[model])
            if request.method == "POST" and request.url.path == "/api/chat":
                if chat_resp is not None:
                    return chat_resp
                body = json.loads(request.content.decode("utf-8"))
                return json_response(200, make_chat_response(body["model"]))
            return json_response(404, {"error": "unexpected path"})

        return handler

    def _capture_ollama_error(
        self,
        fn: Callable[[], Any],
        expected_code: str,
    ) -> tuple[Any, str]:
        mod = self._load_module()
        try:
            fn()
        except mod.OllamaError as exc:
            # Format the traceback while handling the exception (assertRaises clears it).
            tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            self.assertEqual(exc.code, expected_code)
            return exc, tb_text
        self.fail(f"Expected OllamaError({expected_code!r}) to be raised.")

    def _capture_all_logs(self, *, level: int = logging.INFO) -> tuple[list[str], Callable[[], None]]:
        records: list[str] = []
        targets = [
            logging.getLogger("backend"),
            logging.getLogger("httpx"),
            logging.getLogger("httpcore"),
            logging.getLogger("httpcore.http11"),
            logging.getLogger(),
        ]
        saved_levels = {logger: logger.level for logger in targets}

        class _CaptureHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(self.format(record))

        handler = _CaptureHandler()
        for logger in targets:
            logger.addHandler(handler)
        logging.getLogger("httpx").setLevel(level)
        logging.getLogger("httpcore").setLevel(level)

        def cleanup() -> None:
            for logger in targets:
                logger.removeHandler(handler)
                logger.setLevel(saved_levels[logger])

        return records, cleanup

    def _assert_no_sentinels(
        self,
        exc: BaseException,
        tb_text: str | None = None,
        captured_logs: list[str] | None = None,
    ) -> None:
        if tb_text is None:
            tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        combined = "\n".join(
            [str(exc), repr(exc), repr(exc.args), tb_text, *(captured_logs or [])]
        )
        self.assertIsNone(exc.__cause__, "OllamaError must not chain __cause__")
        self.assertIsNone(exc.__context__, "OllamaError must not chain __context__")
        for sentinel in (
            SENTINEL_ERROR,
            SENTINEL_PROMPT,
            SENTINEL_PATH,
            SENTINEL_KEY,
            SENTINEL_MODFILE,
            SENTINEL_LICENSE,
            SENTINEL_REASON,
            SENTINEL_HEADER,
            SENTINEL_CLOSE,
        ):
            self.assertNotIn(sentinel, combined)

    def test_no_contact_on_import_or_reload(self) -> None:
        mod = self._load_module()
        with (
            patch("socket.create_connection", side_effect=AssertionError("socket used on import")),
            patch.object(httpx.Client, "request", side_effect=AssertionError("httpx used on import")),
        ):
            importlib.reload(mod)
        self.assertTrue(issubclass(mod.OllamaProvider, LLMProvider))
        self.assertEqual(mod.OLLAMA_BASE_URL, "http://127.0.0.1:11434")

    def test_discovery_real_shapes_ordering_and_immutability(self) -> None:
        mod = self._load_module()
        entries = [
            make_tags_entry(OTHER_B_NAME, OTHER_B_DIGEST),
            make_qwen3_tags_entry(),
            make_tags_entry(OTHER_A_NAME, OTHER_A_DIGEST),
            make_qwen35_tags_entry(),
        ]
        shows = {
            QWEN35_NAME: make_qwen35_show_payload(),
            QWEN3_NAME: make_qwen3_show_payload(),
            OTHER_A_NAME: make_show_payload(),
            OTHER_B_NAME: make_show_payload(),
        }
        transport = TrackingMockTransport(self._standard_handler(tags_entries=entries, show_map=shows))
        env = {
            "HTTP_PROXY": "http://10.0.0.1:8080",
            "HTTPS_PROXY": "http://10.0.0.1:8080",
            "ALL_PROXY": "http://10.0.0.1:8080",
            "OLLAMA_HOST": "http://evil.invalid:9999",
        }
        with patch.dict(os.environ, env, clear=False):
            models = mod.discover_models(transport=transport)

        self.assertEqual([m.name for m in models], [QWEN35_NAME, QWEN3_NAME, OTHER_A_NAME, OTHER_B_NAME])
        self.assertEqual(models[0].digest, QWEN35_DIGEST)
        self.assertEqual(models[1].digest, QWEN3_DIGEST)
        self.assertEqual(transport.origins(), {"http://127.0.0.1:11434"})
        self.assertEqual(transport.call_sequence()[0:2], [("GET", "/api/status"), ("GET", "/api/tags")])
        self.assertEqual(transport.close_count, 1)

        # Immutable dataclass with exact name and full digest only
        with self.assertRaises(AttributeError):
            models[0].name = "other"  # type: ignore[misc]
        serialized = repr(models)
        self.assertNotIn(SENTINEL_MODFILE, serialized)
        self.assertNotIn(SENTINEL_LICENSE, serialized)

    def test_discovery_ignores_env_proxy_and_host_overrides_and_disables_redirects(self) -> None:
        mod = self._load_module()
        captured_kwargs: list[dict[str, Any]] = []
        orig_client = httpx.Client

        def spy_client(*args: Any, **kwargs: Any) -> httpx.Client:
            captured_kwargs.append(dict(kwargs))
            return orig_client(*args, **kwargs)

        transport = TrackingMockTransport(self._standard_handler())
        with (
            patch.dict(os.environ, {"OLLAMA_HOST": "evil.invalid:1", "HTTP_PROXY": "http://proxy.invalid:3128"}),
            patch("backend.ollama_provider.httpx.Client", side_effect=spy_client),
        ):
            models = mod.discover_models(transport=transport)

        self.assertEqual(len(models), 2)
        self.assertEqual(len(captured_kwargs), 1)
        self.assertEqual(captured_kwargs[0]["base_url"], "http://127.0.0.1:11434")
        self.assertIs(captured_kwargs[0]["trust_env"], False)
        self.assertIs(captured_kwargs[0]["follow_redirects"], False)
        self.assertIsInstance(captured_kwargs[0]["timeout"], httpx.Timeout)
        timeout: httpx.Timeout = captured_kwargs[0]["timeout"]
        self.assertIsNotNone(timeout.connect)
        self.assertIsNotNone(timeout.read)
        self.assertIsNotNone(timeout.write)
        self.assertIsNotNone(timeout.pool)

    def test_default_transport_sets_retries_zero_and_trust_env_false(self) -> None:
        mod = self._load_module()
        captured: list[Any] = []
        orig_http_transport = httpx.HTTPTransport

        def spy_transport(*args: Any, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return orig_http_transport(*args, **kwargs)

        cert_env = {
            "SSL_CERT_FILE": r"C:\nonexistent\missing-cert.pem",
            "SSL_CERT_DIR": r"C:\nonexistent\missing-certs",
        }
        with (
            patch.dict(os.environ, cert_env, clear=False),
            patch("backend.ollama_provider.httpx.HTTPTransport", side_effect=spy_transport),
        ):
            with mod._open_session(None, mod.METADATA_TIMEOUT) as (client, _):
                self.assertEqual(str(client.base_url).rstrip("/"), "http://127.0.0.1:11434")
                self.assertIs(client.trust_env, False)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].get("retries"), 0)
        self.assertIs(captured[0].get("trust_env"), False)

        # Real network stays blocked, nonexistent cert overrides are ignored,
        # transport failure sanitizes cleanly, and mock transport recovers.
        with (
            patch.dict(os.environ, cert_env, clear=False),
            patch("socket.create_connection", side_effect=AssertionError("socket must never open")),
            patch.object(httpx.HTTPTransport, "handle_request", side_effect=httpx.ConnectError("blocked")),
        ):
            exc, tb_text = self._capture_ollama_error(
                lambda: mod.discover_models(),
                "unavailable",
            )
            self._assert_no_sentinels(exc, tb_text)

        # Transport setup failures (e.g. OSError) sanitize cleanly and recover.
        with patch("backend.ollama_provider.httpx.HTTPTransport", side_effect=FileNotFoundError(SENTINEL_PATH)):
            exc_init, tb_init = self._capture_ollama_error(
                lambda: mod.discover_models(),
                "unavailable",
            )
            self._assert_no_sentinels(exc_init, tb_init)

        with patch.dict(os.environ, cert_env, clear=False):
            t_recover = TrackingMockTransport(self._standard_handler())
            models = mod.discover_models(transport=t_recover)
            self.assertEqual([m.name for m in models], [QWEN35_NAME, QWEN3_NAME])
            recovered = mod.OllamaProvider(models[0], transport=t_recover).generate(make_sample_payload())
            self.assertIsInstance(recovered, BlueprintLLMOutput)

    def test_discovery_refresh_and_empty_inventory(self) -> None:
        mod = self._load_module()
        transport = TrackingMockTransport(
            self._standard_handler(
                tags_sequence=[
                    json_response(200, {"models": [make_qwen3_tags_entry()]}),
                    json_response(200, {"models": []}),
                    json_response(200, {"models": [make_qwen35_tags_entry()]}),
                ]
            )
        )
        first = mod.discover_models(transport=transport)
        second = mod.discover_models(transport=transport)
        third = mod.discover_models(transport=transport)

        self.assertEqual([m.name for m in first], [QWEN3_NAME])
        self.assertEqual(second, [])
        self.assertEqual([m.name for m in third], [QWEN35_NAME])
        self.assertEqual(transport.close_count, 3)

    def test_discovery_rejects_remote_aliases_flags_malformed_duplicates_and_incompatible(self) -> None:
        mod = self._load_module()
        bad_entries = [
            make_tags_entry("qwen3:cloud", "1" * 64),
            make_tags_entry("deepseek-v3.1:671b-cloud", "2" * 64),
            make_tags_entry("local-cloud", "3" * 64),
            make_tags_entry("ollama.com/library/qwen3:4b", "4" * 64),
            make_tags_entry("hf.co/Qwen/Qwen3-4B-GGUF", "5" * 64),
            make_tags_entry("http://evil.invalid/m:1", "6" * 64),
            make_tags_entry("bad name:1", "7" * 64),
            make_tags_entry("dup:1", "8" * 64),
            make_tags_entry("dup:1", "9" * 64),
            make_tags_entry("case:1", "c" * 64),
            make_tags_entry("CASE:1", "d" * 64),
            make_tags_entry("short-digest:1", "abcd"),
            make_tags_entry("upper-digest:1", "A" * 64),
            make_tags_entry("prefixed-digest:1", "sha256:" + "a" * 64),
            make_tags_entry("zero-size:1", "e" * 64, size=0),
            make_tags_entry("bool-size:1", "f" * 64, size=True),  # type: ignore[arg-type]
            make_tags_entry("remote-tag:1", "1" * 63 + "a", extra={"remote_model": "gpt-oss:120b"}),
            make_tags_entry("remote-host:1", "1" * 63 + "b", extra={"remote_host": "https://ollama.com"}),
            make_tags_entry("mismatch-model:1", "1" * 63 + "c", extra={"model": "other:1"}),
            make_tags_entry("alias-target:1", "1" * 63 + "d"),
            make_tags_entry("alias-src:1", "1" * 63 + "e", extra={"model": "alias-target:1"}),
            make_tags_entry("embed:1", "1" * 63 + "f", capabilities=["embedding"]),
            make_tags_entry("not-gguf:1", "2" * 63 + "a", details={"format": "safetensors"}),
            make_tags_entry("no-arch:1", "2" * 63 + "b"),
            make_tags_entry("zero-params:1", "2" * 63 + "c"),
            make_tags_entry("bool-params:1", "2" * 63 + "d"),
            make_tags_entry("show-remote:1", "2" * 63 + "e"),
            make_tags_entry("conflict-quant:1", "2" * 63 + "f"),
            make_tags_entry("conflict-digest:1", "3" * 63 + "a"),
            make_tags_entry("conflict-caps:1", "3" * 63 + "b"),
            make_tags_entry("conflict-modtime:1", "3" * 63 + "c"),
            make_tags_entry("missing-show:1", "3" * 63 + "d"),
            make_tags_entry("show-embed:1", "3" * 63 + "e"),
            make_tags_entry("show-non-gguf:1", "3" * 63 + "f"),
            make_tags_entry("conflict-family:1", "4" * 63 + "a"),
            make_tags_entry("show-bad-model:1", "4" * 63 + "b"),
        ]
        show_map = {
            "embed:1": make_show_payload(capabilities=["embedding"]),
            "not-gguf:1": make_show_payload(fmt="safetensors"),
            "no-arch:1": make_show_payload(architecture="  "),
            "zero-params:1": make_show_payload(parameter_count=0),
            "bool-params:1": make_show_payload(parameter_count=True),  # type: ignore[arg-type]
            "show-remote:1": make_show_payload(extra={"remote_host": "https://ollama.com"}),
            "conflict-quant:1": make_show_payload(quantization_level="Q8_0"),
            "conflict-digest:1": make_show_payload(extra={"digest": "0" * 64}),
            "conflict-caps:1": make_show_payload(capabilities=["completion"]),
            "conflict-modtime:1": make_show_payload(modified_at="2020-01-01T00:00:00Z"),
            "show-embed:1": make_show_payload(capabilities=["embedding"]),
            "show-non-gguf:1": make_show_payload(fmt="onnx"),
            "conflict-family:1": make_show_payload(family="llama"),
            "show-bad-model:1": make_show_payload(extra={"model": "something-else:1"}),
        }
        # Only valid model has minimal show without digest
        valid_entry = make_tags_entry("clean-local:1", "5" * 64)
        valid_show = make_show_payload()
        self.assertNotIn("digest", valid_show)

        transport = TrackingMockTransport(
            self._standard_handler(
                tags_entries=[*bad_entries, valid_entry],
                show_map={**show_map, "clean-local:1": valid_show},
            )
        )
        models = mod.discover_models(transport=transport)
        self.assertEqual([m.name for m in models], ["clean-local:1"])
        # Ensure /api/show was never even called for remote/malformed/duplicate entries
        show_targets = [
            json.loads(body.decode("utf-8"))["model"]
            for method, _, path, body in transport.requests
            if method == "POST" and path == "/api/show"
        ]
        self.assertNotIn("qwen3:cloud", show_targets)
        self.assertNotIn("ollama.com/library/qwen3:4b", show_targets)
        self.assertNotIn("dup:1", show_targets)
        self.assertNotIn("case:1", show_targets)
        self.assertNotIn("CASE:1", show_targets)
        self.assertNotIn("alias-target:1", show_targets)

    def test_discovery_returns_empty_for_all_incompatible(self) -> None:
        mod = self._load_module()
        transport = TrackingMockTransport(
            self._standard_handler(
                tags_entries=[make_tags_entry("embed:1", "1" * 64, capabilities=["embedding"])],
                show_map={"embed:1": make_show_payload(capabilities=["embedding"])},
            )
        )
        self.assertEqual(mod.discover_models(transport=transport), [])

    def test_status_fails_closed_for_false_missing_or_non_boolean(self) -> None:
        mod = self._load_module()
        bad_statuses = [
            json_response(200, {"cloud": {"disabled": False}}),
            json_response(200, {"cloud": {"disabled": "true"}}),
            json_response(200, {"cloud": {"disabled": 1}}),
            json_response(200, {"cloud": {"disabled": None}}),
            json_response(200, {"cloud": {}}),
            json_response(200, {}),
            json_response(200, {"cloud": {"disabled": True}, "error": SENTINEL_ERROR}),
            json_response(500, {"error": SENTINEL_ERROR}),
            httpx.Response(200, text=f"not json {SENTINEL_ERROR}"),
            httpx.Response(302, headers={"Location": "http://evil.invalid/status"}),
        ]
        model = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
        for resp in bad_statuses:
            with self.subTest(status=resp.status_code, body=resp.text[:40]):
                transport = TrackingMockTransport(self._standard_handler(status_resp=resp))
                exc, tb_text = self._capture_ollama_error(
                    lambda: mod.discover_models(transport=transport),
                    "unsafe_runtime",
                )
                self.assertEqual(transport.call_sequence(), [("GET", "/api/status")])
                self._assert_no_sentinels(exc, tb_text)

                transport2 = TrackingMockTransport(self._standard_handler(status_resp=resp))
                provider = mod.OllamaProvider(model, transport=transport2)
                exc2, tb_text2 = self._capture_ollama_error(
                    lambda: provider.generate(make_sample_payload(include_sentinel=True)),
                    "unsafe_runtime",
                )
                self.assertEqual(transport2.call_sequence(), [("GET", "/api/status")])
                self._assert_no_sentinels(exc2, tb_text2)

    def test_generate_controls_for_both_models_and_payload_immutability(self) -> None:
        mod = self._load_module()
        for name, digest, expect_think_false in (
            (QWEN35_NAME, QWEN35_DIGEST, True),
            (QWEN3_NAME, QWEN3_DIGEST, False),
        ):
            with self.subTest(model=name):
                transport = TrackingMockTransport(self._standard_handler())
                model = mod.LocalModel(name=name, digest=digest)
                provider = mod.OllamaProvider(model, transport=transport)
                self.assertEqual(provider.provider_name, "ollama")
                self.assertEqual(provider.model_name, name)
                self.assertEqual(provider.model_digest, digest)

                payload = make_sample_payload()
                payload["options"] = {"temperature": 99}
                payload["model"] = "evil:cloud"
                payload["think"] = True
                snapshot = copy.deepcopy(payload)

                result = provider.generate(payload)
                self.assertIsInstance(result, BlueprintLLMOutput)
                self.assertEqual(payload, snapshot)
                self.assertEqual(
                    transport.call_sequence(),
                    [
                        ("GET", "/api/status"),
                        ("GET", "/api/tags"),
                        ("POST", "/api/show"),
                        ("POST", "/api/chat"),
                        ("GET", "/api/tags"),
                    ],
                )
                self.assertEqual(transport.origins(), {"http://127.0.0.1:11434"})
                self.assertEqual(transport.close_count, 3)

                chat_body = json.loads(transport.requests[3][3].decode("utf-8"))
                self.assertEqual(chat_body["model"], name)
                self.assertIs(chat_body["stream"], False)
                self.assertEqual(chat_body["format"], BlueprintLLMOutput.model_json_schema())
                self.assertEqual(chat_body["keep_alive"], "5m")
                self.assertEqual(
                    chat_body["options"],
                    {"num_ctx": 4096, "num_predict": 1400, "temperature": 0, "seed": 42},
                )
                if expect_think_false:
                    self.assertIn("think", chat_body)
                    self.assertIs(chat_body["think"], False)
                else:
                    self.assertNotIn("think", chat_body)

                messages = chat_body["messages"]
                self.assertEqual(len(messages), 2)
                self.assertEqual(messages[0], {"role": "system", "content": SYSTEM_PROMPT})
                self.assertEqual(messages[1]["role"], "user")
                self.assertEqual(
                    messages[1]["content"],
                    json.dumps(snapshot, separators=(",", ":"), ensure_ascii=False, allow_nan=False),
                )

    def test_identity_absent_or_changed_before_chat_sends_zero_prompts(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN3_NAME, digest=QWEN3_DIGEST)

        # Absent (even though priority model qwen3.5 is present - must NOT fallback)
        t_absent = TrackingMockTransport(self._standard_handler(tags_entries=[make_qwen35_tags_entry()]))
        with self.assertRaises(mod.OllamaError) as ctx_absent:
            mod.OllamaProvider(selected, transport=t_absent).generate(make_sample_payload(include_sentinel=True))
        self.assertEqual(ctx_absent.exception.code, "model_unavailable")
        self.assertEqual(t_absent.call_sequence(), [("GET", "/api/status"), ("GET", "/api/tags")])
        self._assert_no_sentinels(ctx_absent.exception)

        # Digest changed before chat
        changed_entry = make_tags_entry(QWEN3_NAME, "9" * 64)
        t_changed = TrackingMockTransport(self._standard_handler(tags_entries=[changed_entry]))
        with self.assertRaises(mod.OllamaError) as ctx_changed:
            mod.OllamaProvider(selected, transport=t_changed).generate(make_sample_payload(include_sentinel=True))
        self.assertEqual(ctx_changed.exception.code, "model_changed")
        self.assertEqual(t_changed.call_sequence(), [("GET", "/api/status"), ("GET", "/api/tags")])
        self._assert_no_sentinels(ctx_changed.exception)

        # Duplicate / ambiguous identity before chat
        t_dup = TrackingMockTransport(
            self._standard_handler(tags_entries=[make_qwen3_tags_entry(), make_tags_entry(QWEN3_NAME, "8" * 64)])
        )
        with self.assertRaises(mod.OllamaError) as ctx_dup:
            mod.OllamaProvider(selected, transport=t_dup).generate(make_sample_payload())
        self.assertEqual(ctx_dup.exception.code, "invalid_response")
        self.assertNotIn(("POST", "/api/chat"), t_dup.call_sequence())

        # Incompatible /api/show before chat
        t_bad_show = TrackingMockTransport(
            self._standard_handler(
                tags_entries=[make_qwen3_tags_entry()],
                show_map={QWEN3_NAME: make_show_payload(capabilities=["embedding"])},
            )
        )
        with self.assertRaises(mod.OllamaError) as ctx_show:
            mod.OllamaProvider(selected, transport=t_bad_show).generate(make_sample_payload())
        self.assertEqual(ctx_show.exception.code, "invalid_response")
        self.assertNotIn(("POST", "/api/chat"), t_bad_show.call_sequence())

    def test_identity_drift_or_removal_during_chat_discards_draft(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)

        # Digest changed during chat
        t_changed = TrackingMockTransport(
            self._standard_handler(
                tags_sequence=[
                    json_response(200, {"models": [make_qwen35_tags_entry()]}),
                    json_response(200, {"models": [make_tags_entry(QWEN35_NAME, "7" * 64)]}),
                ]
            )
        )
        with self.assertRaises(mod.OllamaError) as ctx1:
            mod.OllamaProvider(selected, transport=t_changed).generate(make_sample_payload())
        self.assertEqual(ctx1.exception.code, "model_changed")
        self.assertEqual(t_changed.call_sequence().count(("POST", "/api/chat")), 1)
        self._assert_no_sentinels(ctx1.exception)

        # Removed during chat
        t_removed = TrackingMockTransport(
            self._standard_handler(
                tags_sequence=[
                    json_response(200, {"models": [make_qwen35_tags_entry()]}),
                    json_response(200, {"models": []}),
                ]
            )
        )
        with self.assertRaises(mod.OllamaError) as ctx2:
            mod.OllamaProvider(selected, transport=t_removed).generate(make_sample_payload())
        self.assertEqual(ctx2.exception.code, "model_unavailable")
        self.assertEqual(t_removed.call_sequence().count(("POST", "/api/chat")), 1)

        # Ambiguous during chat
        t_ambig = TrackingMockTransport(
            self._standard_handler(
                tags_sequence=[
                    json_response(200, {"models": [make_qwen35_tags_entry()]}),
                    json_response(
                        200,
                        {"models": [make_qwen35_tags_entry(), make_tags_entry(QWEN35_NAME, "6" * 64)]},
                    ),
                ]
            )
        )
        with self.assertRaises(mod.OllamaError) as ctx3:
            mod.OllamaProvider(selected, transport=t_ambig).generate(make_sample_payload())
        self.assertEqual(ctx3.exception.code, "invalid_response")

    def test_concurrency_busy_and_recovery_after_exception(self) -> None:
        mod = self._load_module()
        entered_chat = threading.Event()
        release_chat = threading.Event()
        fail_first = True

        def blocking_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/status":
                return json_response(200, {"cloud": {"disabled": True}})
            if request.url.path == "/api/tags":
                return json_response(200, {"models": [make_qwen35_tags_entry()]})
            if request.url.path == "/api/show":
                return json_response(200, make_qwen35_show_payload())
            if request.url.path == "/api/chat":
                if fail_first:
                    entered_chat.set()
                    release_chat.wait(timeout=5.0)
                    raise httpx.ReadTimeout(SENTINEL_ERROR, request=request)
                return json_response(200, make_chat_response(QWEN35_NAME))
            return json_response(404, {})

        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
        t1 = TrackingMockTransport(blocking_handler)
        t2 = TrackingMockTransport(self._standard_handler())
        errors: list[Exception] = []

        def run_first() -> None:
            try:
                mod.OllamaProvider(selected, transport=t1).generate(make_sample_payload())
            except Exception as exc:  # pragma: no cover - captured for assertion
                errors.append(exc)

        thread = threading.Thread(target=run_first)
        thread.start()
        self.assertTrue(entered_chat.wait(timeout=5.0))

        with self.assertRaises(mod.OllamaError) as busy_ctx:
            mod.OllamaProvider(selected, transport=t2).generate(make_sample_payload())
        self.assertEqual(busy_ctx.exception.code, "busy")
        self.assertEqual(t2.requests, [])

        release_chat.set()
        thread.join(timeout=5.0)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], mod.OllamaError)
        self.assertEqual(errors[0].code, "timeout")  # type: ignore[attr-defined]
        self._assert_no_sentinels(errors[0])

        # Recovery after failure
        fail_first = False
        t3 = TrackingMockTransport(self._standard_handler())
        result = mod.OllamaProvider(selected, transport=t3).generate(make_sample_payload())
        self.assertIsInstance(result, BlueprintLLMOutput)

    def test_failure_paths_and_sentinel_redaction(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)

        # 1. Connection refusal and timeout on status / tags / chat
        for exc_factory, expected_code in (
            (lambda req: httpx.ConnectError(f"refused {SENTINEL_ERROR} {SENTINEL_PATH}", request=req), "unavailable"),
            (lambda req: httpx.ReadTimeout(f"timed out {SENTINEL_ERROR} {SENTINEL_KEY}", request=req), "timeout"),
            (lambda req: httpx.ConnectTimeout(f"connect timeout {SENTINEL_ERROR}", request=req), "timeout"),
        ):
            def fail_handler(request: httpx.Request, factory=exc_factory) -> httpx.Response:
                raise factory(request)

            t = TrackingMockTransport(fail_handler)
            with self.assertRaises(mod.OllamaError) as ctx:
                mod.discover_models(transport=t)
            self.assertEqual(ctx.exception.code, expected_code)
            self._assert_no_sentinels(ctx.exception)

        # 2. Malformed inventory responses
        bad_tags_responses = [
            httpx.Response(200, text=f"not-json {SENTINEL_ERROR}"),
            json_response(200, {}),
            json_response(200, {"models": "not-a-list"}),
            json_response(200, {"models": ["not-a-dict"]}),
            json_response(200, {"error": f"{SENTINEL_ERROR} {SENTINEL_KEY}"}),
            json_response(500, {"error": SENTINEL_ERROR}),
            json_response(503, {"error": SENTINEL_ERROR}),
            httpx.Response(302, headers={"Location": f"http://evil.invalid/{SENTINEL_KEY}"}),
            httpx.Response(307, headers={"Location": "http://127.0.0.1:9999/api/tags"}),
        ]
        for resp in bad_tags_responses:
            with self.subTest(tags_status=resp.status_code, body=resp.text[:35]):
                t = TrackingMockTransport(
                    self._standard_handler(tags_sequence=[resp])
                )
                with self.assertRaises(mod.OllamaError) as ctx:
                    mod.discover_models(transport=t)
                self.assertEqual(ctx.exception.code, "invalid_response")
                self._assert_no_sentinels(ctx.exception)

        # 3. Chat failure responses
        invalid_bp_missing_key = make_valid_blueprint_dict()
        del invalid_bp_missing_key["dimension_rationales"]
        invalid_bp_weight_oob = make_valid_blueprint_dict()
        invalid_bp_weight_oob["weights"]["completeness"] = 150.0
        invalid_bp_bad_enum = make_valid_blueprint_dict()
        invalid_bp_bad_enum["suggested_rules"]["validity_checks"][0]["expected_format"] = SENTINEL_ERROR

        bad_chat_responses = [
            httpx.Response(302, headers={"Location": "http://evil.invalid/steal"}),
            json_response(400, {"error": f"{SENTINEL_ERROR} {SENTINEL_PROMPT}"}),
            json_response(500, {"error": f"{SENTINEL_ERROR} {SENTINEL_PATH}"}),
            json_response(200, {"error": f"{SENTINEL_ERROR} {SENTINEL_KEY}"}),
            httpx.Response(200, text=f"bad json {SENTINEL_ERROR}"),
            json_response(200, make_chat_response(QWEN35_NAME, done=False)),
            json_response(200, make_chat_response(QWEN35_NAME, done="true")),
            json_response(200, make_chat_response(QWEN35_NAME, done_reason="length")),
            json_response(200, make_chat_response(QWEN35_NAME, done_reason="unload")),
            json_response(200, make_chat_response(QWEN35_NAME, done_reason=None)),
            json_response(200, make_chat_response(QWEN3_NAME)),
            json_response(200, make_chat_response(QWEN35_NAME, role="user")),
            json_response(200, make_chat_response(QWEN35_NAME, content="")),
            json_response(200, make_chat_response(QWEN35_NAME, content="   \n\t  ")),
            json_response(200, make_chat_response(QWEN35_NAME, content=f"{{bad {SENTINEL_ERROR}")),
            json_response(200, make_chat_response(QWEN35_NAME, content=json.dumps([1, 2, 3]))),
            json_response(
                200,
                make_chat_response(
                    QWEN35_NAME,
                    content='{"weights":{"completeness":NaN,"uniqueness":0,"validity":0,"consistency":0,"accuracy":0,"timeliness":0},"overall_strategy":"s","dimension_rationales":{"completeness":"c","uniqueness":"u","validity":"v","consistency":"co","accuracy":"a","timeliness":"t"},"suggested_rules":{}}',
                ),
            ),
            json_response(200, make_chat_response(QWEN35_NAME, content=json.dumps(invalid_bp_missing_key))),
            json_response(200, make_chat_response(QWEN35_NAME, content=json.dumps(invalid_bp_weight_oob))),
            json_response(200, make_chat_response(QWEN35_NAME, content=json.dumps(invalid_bp_bad_enum))),
        ]

        logger_records, cleanup_logs = self._capture_all_logs()
        try:
            for idx, resp in enumerate(bad_chat_responses):
                with self.subTest(case=idx, status=resp.status_code):
                    t = TrackingMockTransport(self._standard_handler(chat_resp=resp))
                    logger_records.clear()
                    exc, tb_text = self._capture_ollama_error(
                        lambda: mod.OllamaProvider(selected, transport=t).generate(
                            make_sample_payload(include_sentinel=True)
                        ),
                        "invalid_response",
                    )
                    self.assertEqual(t.call_sequence().count(("POST", "/api/chat")), 1)
                    self._assert_no_sentinels(exc, tb_text, logger_records)
        finally:
            cleanup_logs()

    def test_duplicate_keys_and_deep_nesting_rejected(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)

        # Both orders of duplicate cloud.disabled in raw status bytes
        for raw_status in (
            b'{"cloud":{"disabled":false,"disabled":true}}',
            b'{"cloud":{"disabled":true,"disabled":false}}',
        ):
            with self.subTest(raw_status=raw_status):
                t = TrackingMockTransport(
                    self._standard_handler(
                        status_resp=httpx.Response(200, content=raw_status, headers={"Content-Type": "application/json"})
                    )
                )
                exc, tb = self._capture_ollama_error(lambda: mod.discover_models(transport=t), "unsafe_runtime")
                self.assertEqual(t.call_sequence(), [("GET", "/api/status")])
                self._assert_no_sentinels(exc, tb)

                t2 = TrackingMockTransport(
                    self._standard_handler(
                        status_resp=httpx.Response(200, content=raw_status, headers={"Content-Type": "application/json"})
                    )
                )
                exc2, tb2 = self._capture_ollama_error(
                    lambda: mod.OllamaProvider(selected, transport=t2).generate(make_sample_payload()),
                    "unsafe_runtime",
                )
                self.assertEqual(t2.call_sequence(), [("GET", "/api/status")])
                self._assert_no_sentinels(exc2, tb2)

        # 1,100-level nested status body -> unsafe_runtime (no RecursionError)
        deep_status = (b'{"a":' * 1100) + b"1" + (b"}" * 1100)
        t_deep_status = TrackingMockTransport(
            self._standard_handler(
                status_resp=httpx.Response(200, content=deep_status, headers={"Content-Type": "application/json"})
            )
        )
        exc_ds, tb_ds = self._capture_ollama_error(
            lambda: mod.discover_models(transport=t_deep_status),
            "unsafe_runtime",
        )
        self.assertEqual(t_deep_status.call_sequence(), [("GET", "/api/status")])
        self._assert_no_sentinels(exc_ds, tb_ds)

        # Duplicate digest in raw tags JSON (both orders) -> zero chats
        for first_d, second_d in ((QWEN35_DIGEST, "9" * 64), ("9" * 64, QWEN35_DIGEST)):
            raw_tags = (
                f'{{"models":[{{"name":"{QWEN35_NAME}","model":"{QWEN35_NAME}",'
                f'"size":3324173934,"digest":"{first_d}","digest":"{second_d}"}}]}}'
            ).encode("utf-8")
            t_dup_tags = TrackingMockTransport(
                self._standard_handler(
                    tags_sequence=[
                        httpx.Response(200, content=raw_tags, headers={"Content-Type": "application/json"})
                    ]
                )
            )
            exc_dt, tb_dt = self._capture_ollama_error(
                lambda: mod.OllamaProvider(selected, transport=t_dup_tags).generate(make_sample_payload()),
                "invalid_response",
            )
            self.assertNotIn(("POST", "/api/chat"), t_dup_tags.call_sequence())
            self._assert_no_sentinels(exc_dt, tb_dt)

        # Duplicate model key in raw chat envelope -> 1 chat, no draft, no retry
        valid_content = json.dumps(json.dumps(make_valid_blueprint_dict(), separators=(",", ":")))
        raw_chat_dup_model = (
            f'{{"model":"{QWEN3_NAME}","model":"{QWEN35_NAME}",'
            f'"message":{{"role":"assistant","content":{valid_content}}},'
            f'"done":true,"done_reason":"stop"}}'
        ).encode("utf-8")
        t_dup_model = TrackingMockTransport(
            self._standard_handler(
                chat_resp=httpx.Response(200, content=raw_chat_dup_model, headers={"Content-Type": "application/json"})
            )
        )
        exc_cm, tb_cm = self._capture_ollama_error(
            lambda: mod.OllamaProvider(selected, transport=t_dup_model).generate(make_sample_payload()),
            "invalid_response",
        )
        self.assertEqual(t_dup_model.call_sequence().count(("POST", "/api/chat")), 1)
        self._assert_no_sentinels(exc_cm, tb_cm)

        # Duplicate key inside blueprint JSON content -> 1 chat, no draft, no retry
        dup_bp_content = (
            '{"weights":{"completeness":50,"completeness":25,"uniqueness":20,"validity":30,'
            '"consistency":0,"accuracy":25,"timeliness":0},'
            '"overall_strategy":"s","dimension_rationales":{"completeness":"c","uniqueness":"u",'
            '"validity":"v","consistency":"co","accuracy":"a","timeliness":"t"},'
            '"suggested_rules":{}}'
        )
        t_dup_bp = TrackingMockTransport(
            self._standard_handler(chat_resp=json_response(200, make_chat_response(QWEN35_NAME, content=dup_bp_content)))
        )
        exc_bp, tb_bp = self._capture_ollama_error(
            lambda: mod.OllamaProvider(selected, transport=t_dup_bp).generate(make_sample_payload()),
            "invalid_response",
        )
        self.assertEqual(t_dup_bp.call_sequence().count(("POST", "/api/chat")), 1)
        self._assert_no_sentinels(exc_bp, tb_bp)

        # 1,100-level nested blueprint content -> invalid_response (no RecursionError)
        deep_bp = ('{"a":' * 1100) + "1" + ("}" * 1100)
        t_deep_bp = TrackingMockTransport(
            self._standard_handler(chat_resp=json_response(200, make_chat_response(QWEN35_NAME, content=deep_bp)))
        )
        exc_dbp, tb_dbp = self._capture_ollama_error(
            lambda: mod.OllamaProvider(selected, transport=t_deep_bp).generate(make_sample_payload()),
            "invalid_response",
        )
        self.assertEqual(t_deep_bp.call_sequence().count(("POST", "/api/chat")), 1)
        self._assert_no_sentinels(exc_dbp, tb_dbp)

    def test_remote_boundary_namespaces_flags_and_chat_response_markers(self) -> None:
        mod = self._load_module()
        four_part_name = "team/cloud/extra/model:tag"
        single_ns_name = "localns/qwen-test:v1"
        single_ns_digest = "e" * 64

        bad_entries = [
            make_tags_entry(four_part_name, "1" * 64),
            make_tags_entry("a/b/c:1", "2" * 64),
            make_tags_entry("cloud/model:1", "3" * 64),
            make_tags_entry("remote-prefix:1", "3" * 63 + "a"),
            make_tags_entry("alpha-tag-str:1", "4" * 64, extra={"remote": "true"}),
            make_tags_entry("alpha-tag-obj:1", "5" * 64, extra={"remote": {"host": "https://ollama.com"}}),
            make_tags_entry("beta-local-str:1", "6" * 64, extra={"local": "true"}),
            make_tags_entry("beta-local-false:1", "7" * 64, extra={"local": False}),
            make_tags_entry("gamma-show-str:1", "8" * 64),
            make_tags_entry("gamma-show-obj:1", "9" * 64),
            make_tags_entry("delta-info-host:1", "a" * 63 + "1"),
            make_tags_entry("epsilon-host:1", "a" * 63 + "2"),
        ]
        show_map = {
            four_part_name: make_show_payload(),
            "gamma-show-str:1": make_show_payload(extra={"is_remote": "true"}),
            "gamma-show-obj:1": make_show_payload(extra={"remote": {"host": "https://ollama.com"}}),
            "delta-info-host:1": make_show_payload(extra_model_info={"general.remote_host": "https://ollama.com"}),
            "epsilon-host:1": make_show_payload(extra={"host": "https://ollama.com"}),
            single_ns_name: make_show_payload(
                extra_model_info={
                    "general.base_model.0.repo_url": "https://huggingface.co/example/model",
                    "general.license.link": "https://huggingface.co/example/LICENSE",
                }
            ),
        }
        good_entry = make_tags_entry(single_ns_name, single_ns_digest, extra={"remote": False, "local": True})
        t_disc = TrackingMockTransport(
            self._standard_handler(tags_entries=[*bad_entries, good_entry], show_map=show_map)
        )
        discovered = mod.discover_models(transport=t_disc)
        self.assertEqual(discovered, [mod.LocalModel(name=single_ns_name, digest=single_ns_digest)])

        # Zero chats on bad preflight entries (remote: "true", show is_remote: "true", show remote obj, LocalModel 4-part rejected)
        with self.assertRaises(ValueError):
            mod.LocalModel(name=four_part_name, digest="1" * 64)
        with self.assertRaises(ValueError):
            mod.LocalModel(name="remote-prefix:1", digest="3" * 63 + "a")

        for target_name, target_digest, entries, shows in (
            (
                "alpha-tag-str:1",
                "4" * 64,
                [make_tags_entry("alpha-tag-str:1", "4" * 64, extra={"remote": "true"})],
                {"alpha-tag-str:1": make_show_payload()},
            ),
            (
                "gamma-show-str:1",
                "8" * 64,
                [make_tags_entry("gamma-show-str:1", "8" * 64)],
                {"gamma-show-str:1": make_show_payload(extra={"is_remote": "true"})},
            ),
            (
                "gamma-show-obj:1",
                "9" * 64,
                [make_tags_entry("gamma-show-obj:1", "9" * 64)],
                {"gamma-show-obj:1": make_show_payload(extra={"remote": {"host": "https://ollama.com"}})},
            ),
        ):
            t_bad = TrackingMockTransport(self._standard_handler(tags_entries=entries, show_map=shows))
            exc_bad, tb_bad = self._capture_ollama_error(
                lambda: mod.OllamaProvider(
                    mod.LocalModel(name=target_name, digest=target_digest),
                    transport=t_bad,
                ).generate(make_sample_payload()),
                "invalid_response",
            )
            self.assertNotIn(("POST", "/api/chat"), t_bad.call_sequence())
            self._assert_no_sentinels(exc_bad, tb_bad)

        # Chat response with matching model name + remote markers must discard draft (1 chat)
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
        for marker in (
            {"remote_host": "https://ollama.com", "remote_model": "qwen3.5:cloud"},
            {"remote": "true"},
            {"local": False},
        ):
            chat_body = make_chat_response(QWEN35_NAME)
            chat_body.update(marker)
            t_chat_remote = TrackingMockTransport(self._standard_handler(chat_resp=json_response(200, chat_body)))
            exc_cr, tb_cr = self._capture_ollama_error(
                lambda: mod.OllamaProvider(selected, transport=t_chat_remote).generate(make_sample_payload()),
                "invalid_response",
            )
            self.assertEqual(t_chat_remote.call_sequence().count(("POST", "/api/chat")), 1)
            self._assert_no_sentinels(exc_cr, tb_cr)

        # Optional single local namespace succeeds with benign URLs and explicit local flags
        t_good = TrackingMockTransport(self._standard_handler(tags_entries=[good_entry], show_map=show_map))
        good_out = mod.OllamaProvider(discovered[0], transport=t_good).generate(make_sample_payload())
        self.assertIsInstance(good_out, BlueprintLLMOutput)

    def test_identity_error_codes_for_show_and_chat(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)

        # Show without digest succeeds
        show_no_digest = make_qwen35_show_payload()
        self.assertNotIn("digest", show_no_digest)
        t_ok = TrackingMockTransport(self._standard_handler(show_map={QWEN35_NAME: show_no_digest}))
        self.assertIsInstance(mod.OllamaProvider(selected, transport=t_ok).generate(make_sample_payload()), BlueprintLLMOutput)

        # Mismatched valid digest in show -> model_changed, zero chats
        show_wrong_digest = make_qwen35_show_payload()
        show_wrong_digest["digest"] = "0" * 64
        t_show_drift = TrackingMockTransport(self._standard_handler(show_map={QWEN35_NAME: show_wrong_digest}))
        exc_sd, tb_sd = self._capture_ollama_error(
            lambda: mod.OllamaProvider(selected, transport=t_show_drift).generate(make_sample_payload()),
            "model_changed",
        )
        self.assertNotIn(("POST", "/api/chat"), t_show_drift.call_sequence())
        self._assert_no_sentinels(exc_sd, tb_sd)

        # Mismatched valid digest in chat response -> model_changed, 1 chat, draft discarded
        chat_wrong_digest = make_chat_response(QWEN35_NAME)
        chat_wrong_digest["digest"] = "1" * 64
        t_chat_drift = TrackingMockTransport(self._standard_handler(chat_resp=json_response(200, chat_wrong_digest)))
        exc_cd, tb_cd = self._capture_ollama_error(
            lambda: mod.OllamaProvider(selected, transport=t_chat_drift).generate(make_sample_payload()),
            "model_changed",
        )
        self.assertEqual(t_chat_drift.call_sequence().count(("POST", "/api/chat")), 1)
        self._assert_no_sentinels(exc_cd, tb_cd)

        # Model removed right at chat (HTTP 404) -> model_unavailable, 1 chat, draft discarded
        t_chat_404 = TrackingMockTransport(
            self._standard_handler(chat_resp=json_response(404, {"error": f"missing {SENTINEL_ERROR}"}))
        )
        exc_404, tb_404 = self._capture_ollama_error(
            lambda: mod.OllamaProvider(selected, transport=t_chat_404).generate(make_sample_payload()),
            "model_unavailable",
        )
        self.assertEqual(t_chat_404.call_sequence().count(("POST", "/api/chat")), 1)
        self._assert_no_sentinels(exc_404, tb_404)

    def test_lone_surrogate_payload_redacted_and_recovers(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
        t = TrackingMockTransport(self._standard_handler())
        bad_payload = make_sample_payload()
        bad_payload["questionnaire"]["critical_rules_notes"] = f"\ud800{SENTINEL_PROMPT}"

        exc, tb_text = self._capture_ollama_error(
            lambda: mod.OllamaProvider(selected, transport=t).generate(bad_payload),
            "invalid_response",
        )
        self.assertEqual(t.requests, [])
        self._assert_no_sentinels(exc, tb_text)

        # Lock is clean and subsequent valid call succeeds.
        t_ok = TrackingMockTransport(self._standard_handler())
        out = mod.OllamaProvider(selected, transport=t_ok).generate(make_sample_payload())
        self.assertIsInstance(out, BlueprintLLMOutput)

    def test_http_info_logger_does_not_leak_reason_phrase(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
        httpx_logger = logging.getLogger("httpx")
        orig_level = httpx_logger.level
        records, cleanup_logs = self._capture_all_logs()
        try:
            resp = httpx.Response(
                500,
                json={"error": SENTINEL_ERROR},
                extensions={"reason_phrase": SENTINEL_REASON.encode("ascii")},
            )
            t = TrackingMockTransport(self._standard_handler(chat_resp=resp))
            exc, tb_text = self._capture_ollama_error(
                lambda: mod.OllamaProvider(selected, transport=t).generate(make_sample_payload(include_sentinel=True)),
                "invalid_response",
            )
            self.assertEqual(httpx_logger.level, logging.INFO)
            self.assertEqual(t.call_sequence().count(("POST", "/api/chat")), 1)
            self._assert_no_sentinels(exc, tb_text, records)
        finally:
            cleanup_logs()
        self.assertEqual(httpx_logger.level, orig_level)

    def test_default_http_transport_blocks_debug_tracing_and_hides_500_headers(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
        sockets: list[_InMemoryHttpSocket] = []
        chat_status_mode = "ok"
        flip_debug_on_show = False
        root_logger = logging.getLogger()
        http11_logger = logging.getLogger("httpcore.http11")
        orig_root_level = root_logger.level
        orig_http11_level = http11_logger.level
        records: list[str] = []

        class _CaptureHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(self.format(record))

        handler = _CaptureHandler()
        root_logger.addHandler(handler)
        http11_logger.addHandler(handler)

        def respond(method: str, path: str) -> bytes:
            nonlocal flip_debug_on_show
            if method == "GET" and path == "/api/status":
                return _build_http11_response(200, "OK", {"cloud": {"disabled": True, "source": "env"}})
            if method == "GET" and path == "/api/tags":
                return _build_http11_response(200, "OK", {"models": [make_qwen35_tags_entry()]})
            if method == "POST" and path == "/api/show":
                if flip_debug_on_show:
                    flip_debug_on_show = False
                    root_logger.setLevel(logging.DEBUG)
                return _build_http11_response(200, "OK", make_qwen35_show_payload())
            if method == "POST" and path == "/api/chat":
                if chat_status_mode == "500":
                    return _build_http11_response(
                        500,
                        SENTINEL_REASON,
                        {"error": SENTINEL_ERROR},
                        extra_headers={"X-Private": SENTINEL_HEADER},
                    )
                return _build_http11_response(200, "OK", make_chat_response(QWEN35_NAME))
            return _build_http11_response(404, "Not Found", {"error": "unexpected"})

        def fake_connect(address: Any, timeout: float | None = None, source_address: Any = None) -> _InMemoryHttpSocket:
            self.assertEqual(address, ("127.0.0.1", 11434))
            sock = _InMemoryHttpSocket(respond)
            sockets.append(sock)
            return sock

        try:
            with (
                patch.object(httpx.HTTPTransport, "handle_request", _REAL_HTTP_TRANSPORT_HANDLE_REQUEST),
                patch("socket.create_connection", side_effect=fake_connect),
            ):
                # 1. Root DEBUG alone is refused before any socket/request is made
                root_logger.setLevel(logging.DEBUG)
                exc_dbg, tb_dbg = self._capture_ollama_error(
                    lambda: mod.OllamaProvider(selected).generate(make_sample_payload(include_sentinel=True)),
                    "unsafe_runtime",
                )
                self.assertEqual(root_logger.level, logging.DEBUG)
                self.assertEqual(sockets, [])
                self._assert_no_sentinels(exc_dbg, tb_dbg, records)

                # 2. Targeted httpcore.http11 DEBUG is refused before any socket/request
                root_logger.setLevel(logging.WARNING)
                http11_logger.setLevel(logging.DEBUG)
                exc_h11, tb_h11 = self._capture_ollama_error(
                    lambda: mod.discover_models(),
                    "unsafe_runtime",
                )
                self.assertEqual(http11_logger.level, logging.DEBUG)
                self.assertEqual(sockets, [])
                self._assert_no_sentinels(exc_h11, tb_h11, records)

                # 3. Enabling root DEBUG mid-preflight refuses /api/chat before sending it
                http11_logger.setLevel(orig_http11_level)
                root_logger.setLevel(logging.INFO)
                flip_debug_on_show = True
                sockets.clear()
                records.clear()
                exc_mid, tb_mid = self._capture_ollama_error(
                    lambda: mod.OllamaProvider(selected).generate(make_sample_payload(include_sentinel=True)),
                    "unsafe_runtime",
                )
                self.assertEqual(root_logger.level, logging.DEBUG)
                sent_mid = [req for sock in sockets for req in sock.requests]
                self.assertNotIn(("POST", "/api/chat"), sent_mid)
                self._assert_no_sentinels(exc_mid, tb_mid, records)

                # 4. At INFO level, real HTTPTransport handles 500 reason/header without logging sentinels or retrying
                root_logger.setLevel(logging.INFO)
                chat_status_mode = "500"
                sockets.clear()
                records.clear()
                exc_500, tb_500 = self._capture_ollama_error(
                    lambda: mod.OllamaProvider(selected).generate(make_sample_payload(include_sentinel=True)),
                    "invalid_response",
                )
                sent_500 = [req for sock in sockets for req in sock.requests]
                self.assertEqual(sent_500.count(("POST", "/api/chat")), 1)
                self.assertEqual(root_logger.level, logging.INFO)
                self._assert_no_sentinels(exc_500, tb_500, records)

                # 5. Normal operation succeeds cleanly once unsafe condition ends
                chat_status_mode = "ok"
                sockets.clear()
                records.clear()
                result = mod.OllamaProvider(selected).generate(make_sample_payload())
                self.assertIsInstance(result, BlueprintLLMOutput)
                sent_ok = [req for sock in sockets for req in sock.requests]
                self.assertEqual(
                    sent_ok,
                    [
                        ("GET", "/api/status"),
                        ("GET", "/api/tags"),
                        ("POST", "/api/show"),
                        ("POST", "/api/chat"),
                        ("GET", "/api/tags"),
                    ],
                )
        finally:
            root_logger.removeHandler(handler)
            http11_logger.removeHandler(handler)
            root_logger.setLevel(orig_root_level)
            http11_logger.setLevel(orig_http11_level)

    def test_cleanup_failures_sanitized_for_stream_and_transport(self) -> None:
        mod = self._load_module()
        selected = mod.LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
        records, cleanup_logs = self._capture_all_logs()
        try:
            # 1 & 2. Failing response stream close on HTTP 200 and HTTP 500
            for status_code, expected_code in ((200, "unavailable"), (500, "invalid_response")):
                with self.subTest(stream_close_status=status_code):
                    records.clear()
                    body_obj = make_chat_response(QWEN35_NAME) if status_code == 200 else {"error": SENTINEL_ERROR}
                    stream = _FailingCloseStream(
                        json.dumps(body_obj, separators=(",", ":")).encode("utf-8"),
                        OSError(SENTINEL_CLOSE),
                    )
                    resp = httpx.Response(status_code=status_code, stream=stream)
                    t = TrackingMockTransport(self._standard_handler(chat_resp=resp))
                    exc, tb_text = self._capture_ollama_error(
                        lambda: mod.OllamaProvider(selected, transport=t).generate(make_sample_payload()),
                        expected_code,
                    )
                    self.assertEqual(stream.close_count, 1)
                    self.assertEqual(t.close_count, 2)
                    self.assertEqual(t.call_sequence().count(("POST", "/api/chat")), 1)
                    self._assert_no_sentinels(exc, tb_text, records)

            # 3 & 4. Failing injected transport close (and combined stream+transport close failure)
            for status_code, expected_code, fail_stream in (
                (200, "unavailable", False),
                (500, "invalid_response", False),
                (200, "unavailable", True),
                (500, "invalid_response", True),
            ):
                with self.subTest(transport_close_status=status_code, fail_stream=fail_stream):
                    records.clear()
                    body_obj = make_chat_response(QWEN35_NAME) if status_code == 200 else {"error": SENTINEL_ERROR}
                    if fail_stream:
                        stream = _FailingCloseStream(
                            json.dumps(body_obj, separators=(",", ":")).encode("utf-8"),
                            OSError(SENTINEL_CLOSE),
                        )
                        chat_resp = httpx.Response(status_code=status_code, stream=stream)
                    else:
                        stream = None
                        chat_resp = json_response(status_code, body_obj)

                    base_handler = self._standard_handler(chat_resp=chat_resp)

                    class _FailingCloseTransport(TrackingMockTransport):
                        def close(self) -> None:
                            self.close_count += 1
                            if any(path == "/api/chat" for _, _, path, _ in self.requests):
                                raise OSError(SENTINEL_CLOSE)

                    ft = _FailingCloseTransport(base_handler)
                    exc, tb_text = self._capture_ollama_error(
                        lambda: mod.OllamaProvider(selected, transport=ft).generate(make_sample_payload()),
                        expected_code,
                    )
                    self.assertEqual(ft.call_sequence().count(("POST", "/api/chat")), 1)
                    self.assertGreaterEqual(ft.close_count, 2)
                    if stream is not None:
                        self.assertEqual(stream.close_count, 1)
                    self._assert_no_sentinels(exc, tb_text, records)

            # 5 & 6. Real HTTPTransport socket close() raising OSError on HTTP 200 and HTTP 500
            # (both Connection: close failing in response.close() and keep-alive failing in client.close()).
            for status_code, expected_code, connection in (
                (200, "unavailable", "close"),
                (500, "invalid_response", "close"),
                (200, "unavailable", "keep-alive"),
                (500, "invalid_response", "keep-alive"),
            ):
                with self.subTest(socket_close_status=status_code, connection=connection):
                    records.clear()
                    sockets: list[_InMemoryHttpSocket] = []

                    def make_sock(
                        address: Any,
                        timeout: float | None = None,
                        source_address: Any = None,
                        sc: int = status_code,
                        conn_hdr: str = connection,
                    ) -> _InMemoryHttpSocket:
                        self.assertEqual(address, ("127.0.0.1", 11434))
                        sock_ref: list[_InMemoryHttpSocket] = []

                        def sock_respond(method: str, path: str) -> bytes:
                            if method == "GET" and path == "/api/status":
                                return _build_http11_response(200, "OK", {"cloud": {"disabled": True}})
                            if method == "GET" and path == "/api/tags":
                                return _build_http11_response(200, "OK", {"models": [make_qwen35_tags_entry()]})
                            if method == "POST" and path == "/api/show":
                                return _build_http11_response(200, "OK", make_qwen35_show_payload())
                            if method == "POST" and path == "/api/chat":
                                sock_ref[0]._close_error = OSError(SENTINEL_CLOSE)
                                if sc == 200:
                                    return _build_http11_response(
                                        200, "OK", make_chat_response(QWEN35_NAME), connection=conn_hdr
                                    )
                                return _build_http11_response(
                                    500, SENTINEL_REASON, {"error": SENTINEL_ERROR}, connection=conn_hdr
                                )
                            return _build_http11_response(404, "Not Found", {"error": "unexpected"})

                        sock = _InMemoryHttpSocket(sock_respond)
                        sock_ref.append(sock)
                        sockets.append(sock)
                        return sock

                    with (
                        patch.object(httpx.HTTPTransport, "handle_request", _REAL_HTTP_TRANSPORT_HANDLE_REQUEST),
                        patch("socket.create_connection", side_effect=make_sock),
                        patch("httpcore._backends.sync.is_socket_readable", side_effect=lambda s: bool(getattr(s, "_resp_buf", b""))),
                    ):
                        exc, tb_text = self._capture_ollama_error(
                            lambda: mod.OllamaProvider(selected).generate(make_sample_payload()),
                            expected_code,
                        )
                    sent = [req for sock in sockets for req in sock.requests]
                    self.assertEqual(sent.count(("POST", "/api/chat")), 1)
                    chat_sockets = [sock for sock in sockets if ("POST", "/api/chat") in sock.requests]
                    self.assertEqual(len(chat_sockets), 1)
                    self.assertGreaterEqual(chat_sockets[0].close_count, 1)
                    self._assert_no_sentinels(exc, tb_text, records)

            # 7. Next valid generation succeeds cleanly after all cleanup errors
            t_ok = TrackingMockTransport(self._standard_handler())
            out = mod.OllamaProvider(selected, transport=t_ok).generate(make_sample_payload())
            self.assertIsInstance(out, BlueprintLLMOutput)
        finally:
            cleanup_logs()

    def test_request_allowlist_and_invalid_model_object(self) -> None:
        mod = self._load_module()
        with self.assertRaises(TypeError):
            mod.OllamaProvider(QWEN35_NAME)  # type: ignore[arg-type]

        transport = TrackingMockTransport(self._standard_handler())
        with mod._open_session(transport, mod.METADATA_TIMEOUT) as (client, active_transport):
            with self.assertRaises(mod.OllamaError) as ctx:
                mod._request_json(
                    client,
                    active_transport,
                    "POST",
                    "/api/pull",
                    json_body={"name": QWEN35_NAME},
                    http_error_code="invalid_response",
                )
        self.assertEqual(ctx.exception.code, "unsafe_runtime")
        self.assertEqual(transport.requests, [])

        # LocalModel rejects invalid direct construction
        with self.assertRaises(ValueError):
            mod.LocalModel(name="qwen3:cloud", digest=QWEN35_DIGEST)
        with self.assertRaises(ValueError):
            mod.LocalModel(name=QWEN35_NAME, digest="short")


if __name__ == "__main__":
    unittest.main()
