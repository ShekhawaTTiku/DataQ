"""Hermetic Stage 1 API tests for opt-in verified local Ollama planning."""

from __future__ import annotations

import copy
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

import httpx
import openpyxl
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PINNED_NAME = "qwen3.5:4b-q4_K_M"
PINNED_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
OTHER_DIGEST = "0" * 64
SENTINEL_ROW = "ROW_SECRET_SENTINEL_4421"
SENTINEL_FILE = "SECRET_FILENAME_7731.csv"
SENTINEL_SHEET = "SECRET_SHEET_8841"
SENTINEL_ERR = "SENSITIVE_EXC_TRACE_9951"
SECRET_API_KEY_MARKER = "api_key=sk-1234567890abcdef"

INVENTORY_CONTEXT = {
    "business_domain": "Supply Chain / Inventory",
    "business_purpose": "Audit inventory records.",
    "primary_key_column": "sku",
    "date_column": None,
    "freshness": "historical",
    "critical_rules_notes": (
        "Units in stock and reorder level must each be non-negative. "
        "Price must be positive. Stock can be below or above the reorder level."
    ),
}

GOOD_INVENTORY_BP: dict[str, Any] = {
    "weights": {
        "completeness": 20.0,
        "uniqueness": 20.0,
        "validity": 30.0,
        "consistency": 0.0,
        "accuracy": 30.0,
        "timeliness": 0.0,
    },
    "overall_strategy": "Check SKU uniqueness, completeness, positive price and non-negative stock.",
    "dimension_rationales": {
        "completeness": "Counts missing values across all cells.",
        "uniqueness": "Checks sku primary key uniqueness.",
        "validity": "Validates numeric formats and positive price.",
        "consistency": "No ordering constraint between stock and reorder level.",
        "accuracy": "Checks non-negative lower bounds on stock and reorder level.",
        "timeliness": "Historical dataset with no date column.",
    },
    "suggested_rules": {
        "validity_checks": [
            {"column": "price", "expected_format": "positive", "description": "Price must be > 0."},
            {"column": "units_in_stock", "expected_format": "non_negative", "description": "Stock >= 0."},
            {"column": "reorder_level", "expected_format": "non_negative", "description": "Reorder >= 0."},
        ],
        "consistency_rules": [],
        "accuracy_rules": [
            {
                "column": "units_in_stock",
                "rule_type": "range",
                "min_val": 0.0,
                "max_val": None,
                "allowed_values": None,
                "description": "Stock non-negative.",
            },
            {
                "column": "reorder_level",
                "rule_type": "range",
                "min_val": 0.0,
                "max_val": None,
                "allowed_values": None,
                "description": "Reorder non-negative.",
            },
        ],
    },
}


@contextmanager
def _isolated_env(**env_overrides: str | None):
    """Establish isolated env, dotenv disabled, and disposable DB BEFORE importing backend.*."""
    with tempfile.TemporaryDirectory(dir=PROJECT_ROOT, prefix=".qa-ollama-api-") as tmp:
        tmp_path = Path(tmp)
        url = "sqlite:///" + (tmp_path / "qa.db").as_posix()
        prior_env = os.environ.copy()
        db_was_loaded = "backend.database" in sys.modules
        orig_model_config: dict[str, Any] | None = None
        orig_engine: Any = None
        orig_factory: Any = None
        temp_engine: Any = None

        env_updates: dict[str, str] = {
            "UPLOAD_DIR": tmp,
            "DATABASE_URL": url,
            "GEMINI_API_KEY": "",
            "GROQ_API_KEY": "",
            "OFFLINE_AI_ENABLED": "false",
        }
        remove_keys = [k for k, v in env_overrides.items() if v is None]
        for k, v in env_overrides.items():
            if v is not None:
                env_updates[k] = v

        os.environ.update(env_updates)
        for k in remove_keys:
            os.environ.pop(k, None)

        config_mod = None
        database_mod = None
        try:
            from backend import config as config_mod

            orig_model_config = dict(config_mod.Settings.model_config)
            config_mod.Settings.model_config["env_file"] = str(tmp_path / ".env.absent")
            config_mod.get_settings.cache_clear()

            from backend import database as database_mod
            from backend.main import app

            orig_engine = database_mod.engine
            orig_factory = database_mod.SessionLocal

            temp_engine = create_engine(url, connect_args={"check_same_thread": False}, future=True)
            temp_factory = sessionmaker(autocommit=False, autoflush=False, bind=temp_engine, class_=Session)
            database_mod.engine = temp_engine
            database_mod.SessionLocal = temp_factory
            config_mod.get_settings.cache_clear()

            with TestClient(app) as client:
                yield client, temp_engine, temp_factory, tmp_path
        finally:
            if temp_engine is not None:
                temp_engine.dispose()
            if database_mod is not None:
                if not db_was_loaded and orig_engine is not None:
                    orig_engine.dispose()
                database_mod.engine = orig_engine
                database_mod.SessionLocal = orig_factory
            if config_mod is not None:
                if orig_model_config is not None:
                    config_mod.Settings.model_config.clear()
                    config_mod.Settings.model_config.update(orig_model_config)
                config_mod.get_settings.cache_clear()
            os.environ.clear()
            os.environ.update(prior_env)


def _inventory_csv_bytes(*, sentinel: bool = False, header_override: str | None = None) -> bytes:
    product = SENTINEL_ROW if sentinel else "Sketchbook"
    product_col = header_override if header_override is not None else "product"
    lines = [
        f"sku,{product_col},category,units_in_stock,reorder_level,price",
        f"DG-001,{product},Paper,24,10,8.00",
        "DG-002,Roller pen,Writing,64,20,1.80",
        "DG-003,Letter tray,Storage,8,6,12.50",
        "DG-004,Paper clips,Accessories,120,30,2.00",
        "DG-005,Desk pad,Paper,17,12,6.25",
        "DG-006,Highlighters,Writing,22,12,3.10",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _tag_entry(
    name: str = PINNED_NAME,
    digest: str = PINNED_DIGEST,
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "model": name,
        "digest": digest,
        "size": 3_200_000_000,
        "details": {
            "format": "gguf",
            "family": "qwen35",
            "families": ["qwen35"],
            "parameter_size": "4B",
            "quantization_level": "Q4_K_M",
        },
        "capabilities": ["completion"],
    }
    if extra:
        entry.update(extra)
    return entry


def _show_payload(
    *,
    digest: str = PINNED_DIGEST,
    capabilities: list[str] | None = None,
    fmt: str = "gguf",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "digest": digest,
        "details": {
            "format": fmt,
            "family": "qwen35",
            "families": ["qwen35"],
            "parameter_size": "4B",
            "quantization_level": "Q4_K_M",
        },
        "model_info": {
            "general.architecture": "qwen35",
            "general.parameter_count": 4_000_000_000,
        },
        "capabilities": capabilities if capabilities is not None else ["completion"],
    }
    if extra:
        payload.update(extra)
    return payload


def _chat_ok(bp_dict: dict[str, Any], *, model: str = PINNED_NAME, digest: str = PINNED_DIGEST) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": model,
            "digest": digest,
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 900,
            "eval_count": 320,
            "message": {"role": "assistant", "content": json.dumps(bp_dict)},
        },
    )


def _make_transport(
    chat_steps: list[Callable[[dict[str, Any]], httpx.Response]],
    *,
    status_payload: dict[str, Any] | None = None,
    tags_seq: list[dict[str, Any]] | None = None,
    show_payload: dict[str, Any] | None = None,
    show_status: int = 200,
    on_call: Callable[[str, str, dict[str, Any] | None], None] | None = None,
) -> tuple[httpx.MockTransport, list[tuple[str, str, dict[str, Any] | None]]]:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []
    tags_idx = {"i": 0}
    chat_idx = {"i": 0}
    default_tags = {"models": [_tag_entry()]}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "http"
        assert request.url.host == "127.0.0.1"
        assert request.url.port == 11434
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append((request.method, request.url.path, body))
        if on_call:
            on_call(request.method, request.url.path, body)

        if (request.method, request.url.path) == ("GET", "/api/status"):
            return httpx.Response(200, json=status_payload if status_payload is not None else {"cloud": {"disabled": True}})
        if (request.method, request.url.path) == ("GET", "/api/tags"):
            if tags_seq is not None:
                idx = min(tags_idx["i"], len(tags_seq) - 1)
                tags_idx["i"] += 1
                return httpx.Response(200, json=tags_seq[idx])
            return httpx.Response(200, json=default_tags)
        if (request.method, request.url.path) == ("POST", "/api/show"):
            return httpx.Response(show_status, json=show_payload if show_payload is not None else _show_payload())
        if (request.method, request.url.path) == ("POST", "/api/chat"):
            idx = chat_idx["i"]
            chat_idx["i"] += 1
            return chat_steps[idx](body or {})
        raise AssertionError(f"Unexpected endpoint {request.method} {request.url.path}")

    return httpx.MockTransport(handler), calls


def _row_counts(factory: sessionmaker) -> dict[str, int]:
    from backend.database import Blueprint, BlueprintDetails, QualityRun, RunDetails

    with factory() as db:
        return {
            "blueprints": db.scalar(select(func.count()).select_from(Blueprint)) or 0,
            "blueprint_details": db.scalar(select(func.count()).select_from(BlueprintDetails)) or 0,
            "runs": db.scalar(select(func.count()).select_from(QualityRun)) or 0,
            "run_details": db.scalar(select(func.count()).select_from(RunDetails)) or 0,
        }


def _upload_csv(client: TestClient, data: bytes, name: str = "inventory.csv") -> dict[str, Any]:
    resp = client.post("/api/datasets/upload", files={"file": (name, data, "text/csv")})
    assert resp.status_code == 200, resp.text
    return resp.json()


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


class TestOllamaDemoApi(unittest.TestCase):
    def test_no_benchmark_import(self):
        with tempfile.TemporaryDirectory(dir=PROJECT_ROOT, prefix=".qa-ollama-imp-") as tmp:
            env = os.environ.copy()
            env["UPLOAD_DIR"] = tmp
            env["DATABASE_URL"] = "sqlite:///" + (Path(tmp) / "imp.db").as_posix()
            env["GEMINI_API_KEY"] = ""
            env["GROQ_API_KEY"] = ""
            env.pop("OFFLINE_AI_ENABLED", None)
            child_script = "\n".join(
                [
                    "import builtins, os, sys",
                    "real_open = builtins.open",
                    "def guarded_open(file, *a, **kw):",
                    "    name = os.path.basename(os.fspath(file)) if isinstance(file, (str, bytes, os.PathLike)) else ''",
                    "    if isinstance(name, bytes):",
                    "        name = name.decode('utf-8', 'ignore')",
                    "    if name == '.env':",
                    "        raise AssertionError('dotenv read forbidden in clean import test')",
                    "    return real_open(file, *a, **kw)",
                    "builtins.open = guarded_open",
                    "from backend import config",
                    "config.Settings.model_config['env_file'] = None",
                    "config.get_settings.cache_clear()",
                    "assert config.get_settings().OFFLINE_AI_ENABLED is False",
                    "import backend.main, backend.ollama_demo",
                    "assert 'backend.benchmark_ollama' not in sys.modules, 'benchmark imported'",
                    "print('CLEAN_IMPORT_OK')",
                ]
            )
            proc = subprocess.run(
                [sys.executable, "-B", "-c", child_script],
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout} stderr={proc.stderr}")
            self.assertIn("CLEAN_IMPORT_OK", proc.stdout)

    def test_capability_flag_off_by_default_and_no_probe(self):
        # Absent flag -> false independent of local .env
        with _isolated_env(OFFLINE_AI_ENABLED=None) as (client, _, factory, _):
            from backend import ollama_demo
            from backend.config import get_settings

            self.assertIs(get_settings().OFFLINE_AI_ENABLED, False)
            self.assertEqual(ollama_demo.PINNED_MODEL_NAME, PINNED_NAME)
            self.assertEqual(ollama_demo.PINNED_MODEL_DIGEST, PINNED_DIGEST)
            with patch.object(ollama_demo, "build_provider", side_effect=AssertionError("Must not probe Ollama")):
                health = client.get("/api/health")
                self.assertEqual(health.status_code, 200)
                self.assertIs(health.json()["offline_ai_enabled"], False)
                up = _upload_csv(client, _inventory_csv_bytes())
                base_url = f"/api/datasets/{up['dataset_id']}/blueprint"
                off = client.post(
                    f"{base_url}?mode=offline&expected_profile_id={up['profile_id']}",
                    json=INVENTORY_CONTEXT,
                )
                self.assertEqual(off.status_code, 409)
                self.assertEqual(off.json()["code"], "offline_disabled")
                self.assertEqual(_row_counts(factory)["blueprints"], 0)
                local = client.post(f"{base_url}?use_cloud=false", json=INVENTORY_CONTEXT)
                self.assertEqual(local.status_code, 200)
                self.assertEqual(local.json()["provider_used"], "default_fallback")
                self.assertIsNone(local.json()["offline_review"])

        # Explicit true -> health flag true, still zero Ollama probes on non-offline routes
        with _isolated_env(OFFLINE_AI_ENABLED="true", GEMINI_API_KEY="fake-gem", GROQ_API_KEY="fake-grq") as (
            client,
            _,
            _,
            _,
        ):
            from backend import ollama_demo
            from backend.schemas import (
                BlueprintLLMOutput,
                DimensionRationales,
                DimensionWeights,
                SuggestedRulesLLM,
            )

            fake_out = BlueprintLLMOutput(
                weights=DimensionWeights(
                    completeness=25, uniqueness=20, validity=20, consistency=15, accuracy=10, timeliness=10
                ),
                overall_strategy="Mocked cloud.",
                dimension_rationales=DimensionRationales(
                    completeness="c", uniqueness="u", validity="v", consistency="co", accuracy="a", timeliness="t"
                ),
                suggested_rules=SuggestedRulesLLM(),
            )
            with (
                patch.object(ollama_demo, "build_provider", side_effect=AssertionError("Must not probe Ollama")),
                patch("backend.llm_service.GeminiProvider.generate", return_value=fake_out) as mock_gem,
            ):
                health = client.get("/api/health")
                self.assertEqual(health.status_code, 200)
                self.assertIs(health.json()["offline_ai_enabled"], True)
                up = _upload_csv(client, _inventory_csv_bytes())
                base_url = f"/api/datasets/{up['dataset_id']}/blueprint"
                cloud = client.post(base_url, json=INVENTORY_CONTEXT)
                self.assertEqual(cloud.status_code, 200)
                self.assertEqual(cloud.json()["provider_used"], "gemini")
                self.assertEqual(mock_gem.call_count, 1)
                baseline = client.post(f"{base_url}?use_cloud=false", json=INVENTORY_CONTEXT)
                self.assertEqual(baseline.status_code, 200)
                self.assertEqual(baseline.json()["provider_used"], "default_fallback")
                self.assertEqual(mock_gem.call_count, 1)

    def test_sensitive_metadata_and_notes_rejected_before_provider(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true", GEMINI_API_KEY="fake-gem", GROQ_API_KEY="fake-grq") as (
            client,
            _,
            factory,
            _,
        ):
            from backend import ollama_demo
            from backend.ollama_provider import LocalModel, OllamaProvider

            root_logger = logging.getLogger()
            handler = _ListLogHandler()
            root_logger.addHandler(handler)
            try:
                # 1. Secret API key marker inside a column name
                up_col = _upload_csv(
                    client,
                    _inventory_csv_bytes(header_override=f"notes_{SECRET_API_KEY_MARKER}"),
                )
                t_col, c_col = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)])
                with (
                    patch.object(
                        ollama_demo,
                        "build_provider",
                        return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=t_col),
                    ),
                    patch("backend.llm_service.GeminiProvider.generate", side_effect=AssertionError("Cloud forbidden")),
                    patch("backend.llm_service.GroqProvider.generate", side_effect=AssertionError("Cloud forbidden")),
                ):
                    r_col = client.post(
                        f"/api/datasets/{up_col['dataset_id']}/blueprint?mode=offline&expected_profile_id={up_col['profile_id']}",
                        json=INVENTORY_CONTEXT,
                    )
                self.assertEqual(r_col.status_code, 422, r_col.text)
                self.assertEqual(r_col.json()["code"], "sensitive_input")
                self.assertEqual(c_col, [])
                self.assertNotIn(SECRET_API_KEY_MARKER, r_col.text)
                self.assertNotIn("sk-1234567890abcdef", r_col.text)
                self.assertIn("baseline", r_col.json()["detail"].lower())

                # 2. Secret API key marker inside questionnaire critical_rules_notes
                up_note = _upload_csv(client, _inventory_csv_bytes())
                t_note, c_note = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)])
                secret_ctx = {**INVENTORY_CONTEXT, "critical_rules_notes": f"Check stock; token {SECRET_API_KEY_MARKER}"}
                with (
                    patch.object(
                        ollama_demo,
                        "build_provider",
                        return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=t_note),
                    ),
                    patch("backend.llm_service.GeminiProvider.generate", side_effect=AssertionError("Cloud forbidden")),
                    patch("backend.llm_service.GroqProvider.generate", side_effect=AssertionError("Cloud forbidden")),
                ):
                    r_note = client.post(
                        f"/api/datasets/{up_note['dataset_id']}/blueprint?mode=offline&expected_profile_id={up_note['profile_id']}",
                        json=secret_ctx,
                    )
                self.assertEqual(r_note.status_code, 422, r_note.text)
                self.assertEqual(r_note.json()["code"], "sensitive_input")
                self.assertEqual(c_note, [])
                self.assertNotIn(SECRET_API_KEY_MARKER, r_note.text)
                self.assertNotIn("sk-1234567890abcdef", r_note.text)
                self.assertIn("baseline", r_note.json()["detail"].lower())

                joined_logs = "\n".join(handler.messages)
                self.assertNotIn(SECRET_API_KEY_MARKER, joined_logs)
                self.assertNotIn("sk-1234567890abcdef", joined_logs)
                self.assertEqual(_row_counts(factory)["blueprints"], 0)
            finally:
                root_logger.removeHandler(handler)

    def test_corrupted_profile_metadata_rejected_before_inference(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend import ollama_demo
            from backend.database import Dataset, DatasetAnalysis
            from backend.ollama_provider import LocalModel, OllamaProvider

            def mutate_analytics(raw: str) -> str:
                snap = json.loads(raw)
                for col in snap.get("columns", []):
                    for key in ("missing_count", "null_count", "missing"):
                        if key in col and isinstance(col[key], int):
                            col[key] = col[key] + 1
                            return json.dumps(snap)
                snap["row_count"] = int(snap.get("row_count", 0)) + 1
                return json.dumps(snap)

            mutations = [
                ("schema_hash", lambda ds, ana: setattr(ana, "schema_hash", "f" * 64)),
                (
                    "unique_count",
                    lambda ds, ana: setattr(
                        ds,
                        "profile_json",
                        json.dumps(
                            {
                                **(p := json.loads(ds.profile_json)),
                                "columns": [
                                    {**p["columns"][0], "unique_count": p["columns"][0]["unique_count"] + 1},
                                    *p["columns"][1:],
                                ],
                            }
                        ),
                    ),
                ),
                (
                    "analytics_missing",
                    lambda ds, ana: setattr(ana, "analytics_json", mutate_analytics(ana.analytics_json)),
                ),
                (
                    "missing_inferred_type",
                    lambda ds, ana: setattr(
                        ds,
                        "profile_json",
                        json.dumps(
                            {
                                **(p := json.loads(ds.profile_json)),
                                "columns": [
                                    {k: v for k, v in p["columns"][0].items() if k != "inferred_type"},
                                    *p["columns"][1:],
                                ],
                            }
                        ),
                    ),
                ),
                (
                    "missing_column_name",
                    lambda ds, ana: setattr(
                        ds,
                        "profile_json",
                        json.dumps(
                            {
                                **(p := json.loads(ds.profile_json)),
                                "columns": [
                                    {k: v for k, v in p["columns"][0].items() if k != "name"},
                                    *p["columns"][1:],
                                ],
                            }
                        ),
                    ),
                ),
                (
                    "list_inferred_type",
                    lambda ds, ana: setattr(
                        ds,
                        "profile_json",
                        json.dumps(
                            {
                                **(p := json.loads(ds.profile_json)),
                                "columns": [
                                    {**p["columns"][0], "inferred_type": ["text"]},
                                    *p["columns"][1:],
                                ],
                            }
                        ),
                    ),
                ),
                (
                    "warnings",
                    lambda ds, ana: setattr(
                        ds,
                        "profile_json",
                        json.dumps({**json.loads(ds.profile_json), "warnings": ["tampered warning"]}),
                    ),
                ),
            ]

            for label, mutator in mutations:
                with self.subTest(mutation=label):
                    up = _upload_csv(client, _inventory_csv_bytes())
                    with factory() as db:
                        ds = db.get(Dataset, up["dataset_id"])
                        ana = db.get(DatasetAnalysis, up["dataset_id"])
                        mutator(ds, ana)
                        db.commit()
                    transport, calls = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)])
                    provider = OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                    with patch.object(ollama_demo, "build_provider", return_value=provider):
                        resp = client.post(
                            f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&expected_profile_id={up['profile_id']}",
                            json=INVENTORY_CONTEXT,
                        )
                    self.assertEqual(resp.status_code, 409, f"{label}: {resp.status_code} {resp.text}")
                    self.assertEqual(resp.json()["code"], "stale_profile")
                    self.assertEqual(calls, [])

            self.assertEqual(_row_counts(factory)["blueprints"], 0)

    def test_legacy_use_cloud_n_and_openapi_schemas(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true", GEMINI_API_KEY="fake-gem", GROQ_API_KEY="fake-grq") as (
            client,
            _,
            _,
            _,
        ):
            from backend.main import app

            up = _upload_csv(client, _inventory_csv_bytes())
            base_url = f"/api/datasets/{up['dataset_id']}/blueprint"
            with (
                patch("backend.llm_service.GeminiProvider.generate", side_effect=AssertionError("Cloud forbidden")),
                patch("backend.llm_service.GroqProvider.generate", side_effect=AssertionError("Cloud forbidden")),
            ):
                ok_n = client.post(f"{base_url}?use_cloud=n", json=INVENTORY_CONTEXT)
            self.assertEqual(ok_n.status_code, 200, ok_n.text)
            self.assertEqual(ok_n.json()["provider_used"], "default_fallback")
            self.assertIsNone(ok_n.json()["offline_review"])

            bad_off_n = client.post(
                f"{base_url}?mode=offline&use_cloud=n&expected_profile_id={up['profile_id']}",
                json=INVENTORY_CONTEXT,
            )
            self.assertEqual(bad_off_n.status_code, 422)
            self.assertEqual(bad_off_n.json()["code"], "invalid_use_cloud")

            spec = client.get("/openapi.json").json()
            self.assertEqual(spec, app.openapi())

            def resolve_ref(doc: dict[str, Any], ref: str) -> dict[str, Any]:
                self.assertTrue(ref.startswith("#/"), f"Non-root ref: {ref}")
                self.assertNotIn("/$defs/", ref, f"Unresolved $defs ref: {ref}")
                cur: Any = doc
                for part in ref[2:].split("/"):
                    self.assertIsInstance(cur, dict, f"Cannot traverse {part} in {ref}")
                    self.assertIn(part, cur, f"Missing target {part} for {ref}")
                    cur = cur[part]
                self.assertIsInstance(cur, dict)
                return cur

            def assert_all_refs_resolve(doc: dict[str, Any], node: Any, seen: set[str]) -> None:
                if isinstance(node, dict):
                    if "$ref" in node:
                        ref = node["$ref"]
                        target = resolve_ref(doc, ref)
                        if ref not in seen:
                            seen.add(ref)
                            assert_all_refs_resolve(doc, target, seen)
                    for val in node.values():
                        assert_all_refs_resolve(doc, val, seen)
                elif isinstance(node, list):
                    for item in node:
                        assert_all_refs_resolve(doc, item, seen)

            paths = spec["paths"]
            bp_op = paths["/api/datasets/{dataset_id}/blueprint"]["post"]
            assert_all_refs_resolve(spec, bp_op["requestBody"], set())
            bp_schema = resolve_ref(spec, bp_op["requestBody"]["content"]["application/json"]["schema"]["$ref"])
            for field in ("business_domain", "business_purpose", "freshness"):
                self.assertIn(field, bp_schema["properties"])
            bp_qnames = {p["name"] for p in bp_op["parameters"] if p["in"] == "query"}
            self.assertTrue({"mode", "use_cloud", "expected_profile_id"}.issubset(bp_qnames))

            for path_key, expected_fields in (
                ("/api/datasets/{dataset_id}/blueprints/{blueprint_id}/preview", ("blueprint_id", "weights", "rules", "questionnaire")),
                ("/api/datasets/{dataset_id}/score", ("blueprint_id", "weights", "rules", "questionnaire")),
                ("/api/datasets/{dataset_id}/blueprints/{blueprint_id}/revisions", ("profile_id", "questionnaire", "weights", "switches", "custom")),
            ):
                op = paths[path_key]["post"]
                assert_all_refs_resolve(spec, op["requestBody"], set())
                assert_all_refs_resolve(spec, op.get("parameters", []), set())
                req_schema = resolve_ref(spec, op["requestBody"]["content"]["application/json"]["schema"]["$ref"])
                for field in expected_fields:
                    self.assertIn(field, req_schema["properties"], f"{path_key} missing {field}")

            score_params = paths["/api/datasets/{dataset_id}/score"]["post"]["parameters"]
            header_params = [p for p in score_params if p.get("in") == "header" and p.get("name") == "X-DataQ-Offline-Review"]
            self.assertEqual(len(header_params), 1, "Score endpoint must document X-DataQ-Offline-Review header")
            self.assertIs(header_params[0]["required"], False)
            self.assertTrue(any(p.get("in") == "path" and p.get("name") == "dataset_id" for p in score_params))

    def test_reject_invalid_routing_flags_controls_and_malformed_body(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend import ollama_demo

            up = _upload_csv(client, _inventory_csv_bytes())
            pid = up["profile_id"]
            base_url = f"/api/datasets/{up['dataset_id']}/blueprint"
            bad_queries = [
                f"mode=&expected_profile_id={pid}",
                f"mode=cloud&expected_profile_id={pid}",
                f"mode=local&expected_profile_id={pid}",
                f"mode=OFFLINE&expected_profile_id={pid}",
                f"mode=offline&mode=offline&expected_profile_id={pid}",
                f"mode=offline&use_cloud=true&expected_profile_id={pid}",
                f"mode=offline&use_cloud=yes&expected_profile_id={pid}",
                f"mode=offline&use_cloud=false&use_cloud=false&expected_profile_id={pid}",
                "mode=offline",
                "mode=offline&expected_profile_id=%20%20",
                f"mode=offline&expected_profile_id={pid}&expected_profile_id={pid}",
                f"mode=offline&expected_profile_id={pid}&model=other",
                f"mode=offline&expected_profile_id={pid}&digest={OTHER_DIGEST}",
                f"mode=offline&expected_profile_id={pid}&ollama_url=http://127.0.0.1:9999",
                f"mode=offline&expected_profile_id={pid}&base_url=http://evil.example",
                f"mode=offline&expected_profile_id={pid}&provider=gemini",
                "use_cloud=false&model=other",
                f"mode=offline&expected_profile_id={pid}&bad={SENTINEL_ROW}",
            ]
            with patch.object(ollama_demo, "build_provider", side_effect=AssertionError("Must not call provider")):
                for qs in bad_queries:
                    with self.subTest(qs=qs):
                        resp = client.post(f"{base_url}?{qs}", json=INVENTORY_CONTEXT)
                        self.assertEqual(resp.status_code, 422, f"{qs} -> {resp.status_code} {resp.text}")
                        self.assertIn("code", resp.json())
                        self.assertNotIn("http://evil", resp.text)
                        self.assertNotIn(SENTINEL_ROW, resp.text)

                for raw in (
                    f'{{"business_purpose":"{SENTINEL_ROW}"',
                    f'{{"business_domain":"Sales","business_domain":"Other","business_purpose":"{SENTINEL_ROW}"}}',
                    json.dumps({**INVENTORY_CONTEXT, "extra_field": SENTINEL_ROW}),
                    json.dumps({**INVENTORY_CONTEXT, "business_purpose": "   "}),
                    json.dumps({**INVENTORY_CONTEXT, "primary_key_column": "no_such_col"}),
                ):
                    resp = client.post(
                        f"{base_url}?mode=offline&expected_profile_id={pid}",
                        content=raw.encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    self.assertEqual(resp.status_code, 422)
                    self.assertNotIn(SENTINEL_ROW, resp.text)

                miss = client.post(
                    f"/api/datasets/nonexistent/blueprint?mode=offline&expected_profile_id={pid}",
                    json=INVENTORY_CONTEXT,
                )
                self.assertEqual(miss.status_code, 404)
                stale = client.post(
                    f"{base_url}?mode=offline&expected_profile_id=wrong-profile",
                    json=INVENTORY_CONTEXT,
                )
                self.assertEqual(stale.status_code, 409)
                self.assertEqual(stale.json()["code"], "stale_profile")

            self.assertEqual(_row_counts(factory)["blueprints"], 0)
            self.assertEqual(_row_counts(factory)["runs"], 0)

    def test_offline_success_sentinel_isolation_no_cloud_and_db_released(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true", GEMINI_API_KEY="fake-gem", GROQ_API_KEY="fake-grq") as (
            client,
            engine,
            factory,
            _,
        ):
            from backend import ollama_demo
            from backend.ollama_provider import LocalModel, OllamaProvider

            up = _upload_csv(client, _inventory_csv_bytes(sentinel=True), name=SENTINEL_FILE)
            pid = up["profile_id"]
            base_url = f"/api/datasets/{up['dataset_id']}/blueprint"
            checked_out_during_chat: list[int] = []

            def on_call(_m: str, path: str, _b: dict[str, Any] | None) -> None:
                if path == "/api/chat":
                    checked_out_during_chat.append(engine.pool.checkedout())

            for qs in (
                f"mode=offline&expected_profile_id={pid}",
                f"mode=offline&use_cloud=false&expected_profile_id={pid}",
            ):
                checked_out_during_chat.clear()
                transport, calls = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], on_call=on_call)
                provider = OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                with (
                    patch.object(ollama_demo, "build_provider", return_value=provider),
                    patch("backend.llm_service.GeminiProvider.generate", side_effect=AssertionError("Cloud forbidden")),
                    patch("backend.llm_service.GroqProvider.generate", side_effect=AssertionError("Cloud forbidden")),
                ):
                    resp = client.post(f"{base_url}?{qs}", json=INVENTORY_CONTEXT)

                self.assertEqual(resp.status_code, 200, resp.text)
                self.assertEqual(
                    [(m, p) for m, p, _ in calls],
                    [
                        ("GET", "/api/status"),
                        ("GET", "/api/tags"),
                        ("POST", "/api/show"),
                        ("POST", "/api/chat"),
                        ("GET", "/api/tags"),
                    ],
                )
                self.assertEqual(checked_out_during_chat, [0], "DB connection must be released during Ollama I/O")

                chat_body = next(b for m, p, b in calls if (m, p) == ("POST", "/api/chat"))
                assert chat_body is not None
                self.assertEqual(chat_body["model"], PINNED_NAME)
                self.assertIs(chat_body["think"], False)
                self.assertIs(chat_body["stream"], False)
                self.assertEqual(chat_body["keep_alive"], "5m")
                self.assertEqual(chat_body["options"], {"num_ctx": 4096, "num_predict": 1400, "temperature": 0, "seed": 42})
                raw_user = chat_body["messages"][1]["content"]
                self.assertLessEqual(len(raw_user.encode("utf-8")), 1544)
                self.assertNotIn(SENTINEL_ROW, raw_user)
                self.assertNotIn(SENTINEL_FILE, raw_user)
                self.assertNotIn("Sketchbook", raw_user)

                body = resp.json()
                self.assertEqual(body["provider_used"], "ollama")
                self.assertEqual(body["model_used"], PINNED_NAME)
                self.assertIs(body["fallback_triggered"], False)
                self.assertIsNone(body["fallback_reason"])
                self.assertEqual(body["profile_id"], pid)
                self.assertTrue(body["origins"])
                self.assertTrue(all(o["origin"] == "planner" and o["editable"] is False for o in body["origins"]))
                rev = body["offline_review"]
                self.assertIsNotNone(rev)
                self.assertEqual(rev["review_version"], "offline-review-v1")
                self.assertRegex(rev["review_fingerprint"], r"^[0-9a-f]{64}$")
                self.assertEqual(rev["provenance"]["model_name"], PINNED_NAME)
                self.assertEqual(rev["provenance"]["model_digest"], PINNED_DIGEST)
                self.assertEqual(rev["provenance"]["endpoint"], "http://127.0.0.1:11434")
                self.assertEqual(rev["attempts"]["retry_count"], 0)
                self.assertEqual(rev["current_weights"], body["weights"])
                self.assertEqual(rev["weight_report"]["raw_weights"], body["weights"])
                self.assertIsNotNone(rev["initial_weight_report"])
                self.assertEqual(rev["initial_weight_report"]["raw_total"], 100.0)
                self.assertIn("Initial draft", body["overall_strategy"])
                self.assertNotIn("Check SKU uniqueness, completeness, positive price", body["overall_strategy"])
                self.assertNotIn("overall_score", body)
                self.assertNotIn("health_status", body)
                self.assertNotIn(SENTINEL_ROW, json.dumps(body))
                self.assertNotIn(SENTINEL_FILE, json.dumps(body))

            counts = _row_counts(factory)
            self.assertEqual(counts["blueprints"], 2)
            self.assertEqual(counts["blueprint_details"], 2)
            self.assertEqual(counts["runs"], 0)
            self.assertEqual(counts["run_details"], 0)

    def test_single_correction_retry_retains_first_attempt(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend import ollama_demo
            from backend.ollama_provider import LocalModel, OllamaProvider

            up = _upload_csv(client, _inventory_csv_bytes())
            pid = up["profile_id"]
            incomplete = copy.deepcopy(GOOD_INVENTORY_BP)
            incomplete["suggested_rules"]["validity_checks"] = [
                r for r in incomplete["suggested_rules"]["validity_checks"] if r["column"] != "price"
            ]
            transport, calls = _make_transport(
                [lambda _b: _chat_ok(incomplete), lambda _b: _chat_ok(GOOD_INVENTORY_BP)]
            )
            provider = OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp = client.post(
                    f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&expected_profile_id={pid}",
                    json=INVENTORY_CONTEXT,
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            chat_calls = [p for m, p, _ in calls if p == "/api/chat"]
            self.assertEqual(len(chat_calls), 2)
            rev = resp.json()["offline_review"]
            self.assertEqual(rev["attempts"]["retry_count"], 1)
            self.assertIsNotNone(rev["attempts"]["second_attempt"])
            self.assertTrue(rev["attempts"]["correction_codes_sent"])
            self.assertEqual(rev["provenance"]["correction_prompt_version"], "offline-1d-correction-v1")
            self.assertEqual(_row_counts(factory)["runs"], 0)

    def test_preflight_blocks_warning_and_budget_with_zero_transport(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, tmp):
            from backend import ollama_demo
            from backend.ollama_provider import LocalModel, OllamaProvider

            wb_path = tmp / "shifted.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = SENTINEL_SHEET
            ws.append(["sku", "units_in_stock", "price", None])
            ws.append([1, "DG-1", 10, 5.0])
            ws.append([2, "DG-2", 20, 6.0])
            wb.save(wb_path)
            with wb_path.open("rb") as f:
                up = client.post(
                    "/api/datasets/upload",
                    files={"file": ("shifted.xlsx", f, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                )
            self.assertEqual(up.status_code, 200)
            up_j = up.json()
            self.assertTrue(up_j["warnings"])
            transport, calls = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)])
            provider = OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp = client.post(
                    f"/api/datasets/{up_j['dataset_id']}/blueprint?mode=offline&expected_profile_id={up_j['profile_id']}",
                    json={
                        "business_domain": "Supply Chain / Inventory",
                        "business_purpose": "Audit.",
                        "primary_key_column": None,
                        "date_column": None,
                        "freshness": "historical",
                        "critical_rules_notes": None,
                    },
                )
            self.assertEqual(resp.status_code, 422)
            self.assertEqual(resp.json()["code"], "structure_warning")
            self.assertEqual(calls, [])
            self.assertNotIn(SENTINEL_SHEET, resp.text)

            up2 = _upload_csv(client, _inventory_csv_bytes())
            huge_ctx = {**INVENTORY_CONTEXT, "critical_rules_notes": "note " * 390}
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp2 = client.post(
                    f"/api/datasets/{up2['dataset_id']}/blueprint?mode=offline&expected_profile_id={up2['profile_id']}",
                    json=huge_ctx,
                )
            self.assertEqual(resp2.status_code, 422)
            self.assertEqual(resp2.json()["code"], "budget_exceeded")
            self.assertEqual(calls, [])
            self.assertEqual(_row_counts(factory)["blueprints"], 0)

    def test_provider_runtime_and_identity_failures(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend import ollama_demo
            from backend.ollama_provider import _INFERENCE_LOCK, LocalModel, OllamaProvider

            up = _upload_csv(client, _inventory_csv_bytes())
            url = f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&expected_profile_id={up['profile_id']}"

            cases = [
                ("cloud_enabled", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], status_payload={"cloud": {"disabled": False}}), 503, "unsafe_runtime"),
                ("status_unknown", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], status_payload={}), 503, "unsafe_runtime"),
                ("missing_tag", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], tags_seq=[{"models": []}]), 409, "model_unavailable"),
                ("ambiguous_tag", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], tags_seq=[{"models": [_tag_entry(), _tag_entry()]}]), 502, "invalid_response"),
                ("remote_tag", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], tags_seq=[{"models": [_tag_entry(extra={"remote_host": "https://cloud.example"})]}]), 502, "invalid_response"),
                ("pre_digest_mismatch", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], tags_seq=[{"models": [_tag_entry(digest=OTHER_DIGEST)]}]), 409, "model_changed"),
                ("bad_show_caps", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], show_payload=_show_payload(capabilities=["embedding"])), 502, "invalid_response"),
                ("chat_digest_mismatch", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP, digest=OTHER_DIGEST)]), 409, "model_changed"),
                ("post_chat_digest_mismatch", _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], tags_seq=[{"models": [_tag_entry()]}, {"models": [_tag_entry(digest=OTHER_DIGEST)]}]), 409, "model_changed"),
                ("timeout", _make_transport([lambda _b: (_ for _ in ()).throw(httpx.ReadTimeout(SENTINEL_ERR))]), 504, "timeout"),
                ("unavailable", _make_transport([lambda _b: (_ for _ in ()).throw(httpx.ConnectError(SENTINEL_ERR))]), 503, "unavailable"),
                ("invalid_json", _make_transport([lambda _b: httpx.Response(200, json={"model": PINNED_NAME, "digest": PINNED_DIGEST, "done": True, "done_reason": "stop", "message": {"role": "assistant", "content": "{not json"}}), lambda _b: httpx.Response(200, json={"model": PINNED_NAME, "digest": PINNED_DIGEST, "done": True, "done_reason": "stop", "message": {"role": "assistant", "content": "{not json"}})]), 502, "draft_exhausted"),
                ("chat_memory_error", _make_transport([lambda _b: (_ for _ in ()).throw(MemoryError(SENTINEL_ERR))]), 503, "service_failure"),
                ("chat_http_500_oom", _make_transport([lambda _b: httpx.Response(500, json={"error": f"out of memory {SENTINEL_ERR}"})]), 503, "service_failure"),
                ("chat_json_error_oom", _make_transport([lambda _b: httpx.Response(200, json={"error": f"cuda oom {SENTINEL_ERR}"})]), 503, "service_failure"),
            ]
            for name, (transport, calls), expected_status, expected_code in cases:
                with self.subTest(case=name):
                    provider = OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                    with patch.object(ollama_demo, "build_provider", return_value=provider):
                        resp = client.post(url, json=INVENTORY_CONTEXT)
                    self.assertEqual(resp.status_code, expected_status, f"{name}: {resp.status_code} {resp.text}")
                    self.assertEqual(resp.json()["code"], expected_code)
                    self.assertNotIn(SENTINEL_ERR, resp.text)
                    if name in ("cloud_enabled", "status_unknown", "missing_tag", "ambiguous_tag", "remote_tag", "pre_digest_mismatch", "bad_show_caps"):
                        self.assertNotIn("/api/chat", [p for _, p, _ in calls])
                    if name in ("chat_memory_error", "chat_http_500_oom", "chat_json_error_oom"):
                        self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 1, f"{name} must not retry")
                        self.assertNotIn("out of memory", resp.text.lower())
                        self.assertNotIn("cuda", resp.text.lower())
                        self.assertNotIn("oom", resp.text.lower())

            # Post-chat mismatch on Attempt 2 retry also fails closed.
            incomplete = copy.deepcopy(GOOD_INVENTORY_BP)
            incomplete["suggested_rules"]["validity_checks"] = []
            retry_transport, _ = _make_transport(
                [lambda _b: _chat_ok(incomplete), lambda _b: _chat_ok(GOOD_INVENTORY_BP)],
                tags_seq=[
                    {"models": [_tag_entry()]},
                    {"models": [_tag_entry()]},
                    {"models": [_tag_entry()]},
                    {"models": [_tag_entry(digest=OTHER_DIGEST)]},
                ],
            )
            with patch.object(
                ollama_demo,
                "build_provider",
                return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=retry_transport),
            ):
                r_retry = client.post(url, json=INVENTORY_CONTEXT)
            self.assertEqual(r_retry.status_code, 409)
            self.assertEqual(r_retry.json()["code"], "model_changed")

            # Busy lock -> 503 busy
            _INFERENCE_LOCK.acquire()
            try:
                t_busy, _ = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)])
                with patch.object(
                    ollama_demo,
                    "build_provider",
                    return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=t_busy),
                ):
                    r_busy = client.post(url, json=INVENTORY_CONTEXT)
                self.assertEqual(r_busy.status_code, 503)
                self.assertEqual(r_busy.json()["code"], "busy")
            finally:
                _INFERENCE_LOCK.release()

            # HTTP debug logging -> 503 unsafe_runtime
            httpx_logger = logging.getLogger("httpx")
            old_level = httpx_logger.level
            httpx_logger.setLevel(logging.DEBUG)
            try:
                t_dbg, dbg_calls = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)])
                with patch.object(
                    ollama_demo,
                    "build_provider",
                    return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=t_dbg),
                ):
                    r_dbg = client.post(url, json=INVENTORY_CONTEXT)
                self.assertEqual(r_dbg.status_code, 503)
                self.assertEqual(r_dbg.json()["code"], "unsafe_runtime")
                self.assertEqual(dbg_calls, [])
            finally:
                httpx_logger.setLevel(old_level)

            # Direct MemoryError raised inside plan_offline -> generic 503 service_failure
            with patch.object(ollama_demo, "plan_offline", side_effect=MemoryError(SENTINEL_ERR)):
                r_oom = client.post(url, json=INVENTORY_CONTEXT)
            self.assertEqual(r_oom.status_code, 503)
            self.assertEqual(r_oom.json()["code"], "service_failure")
            self.assertNotIn(SENTINEL_ERR, r_oom.text)
            self.assertNotIn("memory", r_oom.text.lower())

            self.assertEqual(_row_counts(factory)["blueprints"], 0)
            self.assertEqual(_row_counts(factory)["blueprint_details"], 0)
            self.assertEqual(_row_counts(factory)["runs"], 0)

    def test_source_mutation_aba_sheet_switch_and_storage_rollback(self):
        with _isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, tmp):
            from backend import ollama_demo
            from backend.database import DatasetAnalysis
            from backend.ollama_provider import LocalModel, OllamaProvider

            wb_path = tmp / "multi.xlsx"
            wb = openpyxl.Workbook()
            ws_a = wb.active
            ws_a.title = "SheetA"
            ws_a.append(["sku", "product", "category", "units_in_stock", "reorder_level", "price"])
            for i in range(6):
                ws_a.append([f"DG-00{i+1}", "Item", "Cat", 10 + i, 5, 2.0 + i])
            ws_b = wb.create_sheet("SheetB")
            ws_b.append(["sku", "units_in_stock"])
            ws_b.append(["X-1", 1])
            wb.save(wb_path)
            with wb_path.open("rb") as f:
                up_wb = client.post(
                    "/api/datasets/upload",
                    files={"file": ("multi.xlsx", f, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                ).json()
            ds_id = up_wb["dataset_id"]
            pid_a = up_wb["profile_id"]

            def switch_aba(_m: str, path: str, _b: dict[str, Any] | None) -> None:
                if path == "/api/chat":
                    r1 = client.post(f"/api/datasets/{ds_id}/select-sheet", json={"sheet_name": "SheetB"})
                    assert r1.status_code == 200
                    r2 = client.post(f"/api/datasets/{ds_id}/select-sheet", json={"sheet_name": "SheetA"})
                    assert r2.status_code == 200

            t_aba, _ = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], on_call=switch_aba)
            with patch.object(
                ollama_demo,
                "build_provider",
                return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=t_aba),
            ):
                r_aba = client.post(
                    f"/api/datasets/{ds_id}/blueprint?mode=offline&expected_profile_id={pid_a}",
                    json=INVENTORY_CONTEXT,
                )
            self.assertEqual(r_aba.status_code, 409)
            self.assertEqual(r_aba.json()["code"], "stale_profile")

            up = _upload_csv(client, _inventory_csv_bytes())
            up_path = tmp / f"{up['dataset_id']}.csv"

            def mutate_file(_m: str, path: str, _b: dict[str, Any] | None) -> None:
                if path == "/api/chat":
                    up_path.write_bytes(b"sku,product,category,units_in_stock,reorder_level,price\nMUT,A,B,1,1,1\n")

            t_mut, _ = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)], on_call=mutate_file)
            with patch.object(
                ollama_demo,
                "build_provider",
                return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=t_mut),
            ):
                r_mut = client.post(
                    f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&expected_profile_id={up['profile_id']}",
                    json=INVENTORY_CONTEXT,
                )
            self.assertEqual(r_mut.status_code, 409)
            self.assertEqual(r_mut.json()["code"], "stale_source")

            t_pre, pre_calls = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)])
            with patch.object(
                ollama_demo,
                "build_provider",
                return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=t_pre),
            ):
                r_pre = client.post(
                    f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&expected_profile_id={up['profile_id']}",
                    json=INVENTORY_CONTEXT,
                )
            self.assertEqual(r_pre.status_code, 409)
            self.assertEqual(pre_calls, [])

            up_ok = _upload_csv(client, _inventory_csv_bytes())
            t_ok, _ = _make_transport([lambda _b: _chat_ok(GOOD_INVENTORY_BP)])
            with (
                patch.object(
                    ollama_demo,
                    "build_provider",
                    return_value=OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=t_ok),
                ),
                patch.object(Session, "flush", side_effect=OperationalError("stmt", {}, Exception(f"database is locked {SENTINEL_ERR}"))),
            ):
                r_db = client.post(
                    f"/api/datasets/{up_ok['dataset_id']}/blueprint?mode=offline&expected_profile_id={up_ok['profile_id']}",
                    json=INVENTORY_CONTEXT,
                )
            self.assertEqual(r_db.status_code, 503)
            self.assertEqual(r_db.json()["code"], "storage_busy")
            self.assertNotIn(SENTINEL_ERR, r_db.text)

            with factory() as db:
                db.delete(db.get(DatasetAnalysis, up_ok["dataset_id"]))
                db.commit()
            r_no_ana = client.post(
                f"/api/datasets/{up_ok['dataset_id']}/blueprint?mode=offline&expected_profile_id={up_ok['profile_id']}",
                json=INVENTORY_CONTEXT,
            )
            self.assertEqual(r_no_ana.status_code, 409)
            with factory() as db:
                self.assertIsNone(db.get(DatasetAnalysis, up_ok["dataset_id"]))

            self.assertEqual(_row_counts(factory)["blueprints"], 0)
            self.assertEqual(_row_counts(factory)["blueprint_details"], 0)
            self.assertEqual(_row_counts(factory)["runs"], 0)


if __name__ == "__main__":
    unittest.main()
