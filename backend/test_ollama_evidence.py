"""Offline unit tests and reusable budget smoke fixture for Wave 1C local evidence."""

from __future__ import annotations

import copy
import json
import logging
import traceback
import unittest
import warnings
from pathlib import Path
from typing import Any, Callable
from unittest.mock import MagicMock, patch

import httpx
import pandas as pd

from backend.analytics import snapshot as build_analytics_snapshot
from backend.config import Settings
from backend.llm_service import (
    GeminiProvider,
    GroqProvider,
    SYSTEM_PROMPT,
    build_prompt_payload,
    requires_local_planning,
)
from backend.ollama_evidence import (
    EVIDENCE_VERSION,
    MAX_DETAIL_COLUMNS,
    MAX_SAMPLE_ROWS,
    MAX_USER_BYTES,
    LocalEvidenceError,
    PreparedLocalEvidence,
    prepare_local_evidence,
    validate_prepared_local_evidence,
)
from backend.ollama_prompt import (
    CATALOGUE_VERSION,
    PROMPT_VERSION,
    PROMPT_VERSION_1C,
    build_offline_1c_system_prompt,
    build_offline_response_schema,
    build_offline_system_prompt,
)
from backend.ollama_provider import LocalModel, OllamaError, OllamaProvider
from backend.profiler import load_dataframe, profile_dataframe
from backend.schemas import (
    AnalyticsSnapshot,
    BlueprintLLMOutput,
    ContextQuestionnaire,
    FreshnessOptionEnum,
)

QWEN35_NAME = "qwen3.5:4b-q4_K_M"
QWEN35_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
QWEN3_NAME = "qwen3:4b-instruct"
QWEN3_DIGEST = "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"

SENTINEL_SAMPLE = "SENTINEL_RAW_SAMPLE_1101"
SENTINEL_CATEGORY = "SENTINEL_CAT_LABEL_2202"
SENTINEL_WARNING = "SENTINEL_WARNING_TEXT_3303"
SENTINEL_EXTREMA_LOW = -987654321
SENTINEL_EXTREMA_HIGH = 987654321
SENTINEL_FILENAME = "SENTINEL_SECRET_FILE_4404.csv"
SENTINEL_SHEET = "SENTINEL_SHEET_NAME_5505"
SENTINEL_ANALYTICS_OUTLIER = 777666555
SENTINEL_ANALYTICS_MODE = 123456789
SENTINEL_EMAIL = "private.person@example.invalid"
SENTINEL_PHONE = "555-867-5309"


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _make_valid_blueprint_dict(col_names: list[str], *, left_col: str | None = None, right_col: str | None = None) -> dict[str, Any]:
    primary = col_names[0]
    consistency = []
    if left_col is not None and right_col is not None and left_col != right_col:
        consistency.append(
            {
                "left_col": left_col,
                "operator": ">=",
                "right_col": right_col,
                "description": "Verify chronology.",
            }
        )
    return {
        "weights": {
            "completeness": 25.0,
            "uniqueness": 20.0,
            "validity": 25.0,
            "consistency": 15.0 if consistency else 0.0,
            "accuracy": 0.0,
            "timeliness": 15.0 if not consistency else 15.0,
        },
        "overall_strategy": "Audit completeness, uniqueness, formats, and explicit rules.",
        "dimension_rationales": {
            "completeness": "Checks all cells including blanks.",
            "uniqueness": "Checks the selected primary key.",
            "validity": "Checks required formats.",
            "consistency": "Checks stated comparison." if consistency else "No comparison requested.",
            "accuracy": "No accuracy rule requested.",
            "timeliness": "Evaluates configured freshness window.",
        },
        "suggested_rules": {
            "validity_checks": [
                {
                    "column": primary,
                    "expected_format": "non_empty_string",
                    "description": "Primary key should be populated.",
                }
            ],
            "consistency_rules": consistency,
            "accuracy_rules": [],
        },
    }


def _mock_transport(
    model_name: str,
    digest: str,
    *,
    chat_response: dict[str, Any] | None = None,
    captured_chats: list[dict[str, Any]] | None = None,
    captured_paths: list[tuple[str, str]] | None = None,
    default_cols: list[str] | None = None,
    consistency_pair: tuple[str, str] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured_paths is not None:
            captured_paths.append((request.method, request.url.path))
        if request.url.path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": True}})
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": model_name,
                            "model": model_name,
                            "digest": digest,
                            "size": 1000,
                            "details": {"format": "gguf", "family": "qwen3"},
                            "capabilities": ["completion"],
                        }
                    ]
                },
            )
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "details": {"format": "gguf", "family": "qwen3"},
                    "model_info": {"general.architecture": "qwen3", "general.parameter_count": 4000000000},
                    "capabilities": ["completion"],
                },
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            if captured_chats is not None:
                captured_chats.append(body)
            if chat_response is not None:
                return httpx.Response(200, json=chat_response)
            cols = default_cols or ["id"]
            pair = consistency_pair
            bp = _make_valid_blueprint_dict(cols, left_col=pair[0] if pair else None, right_col=pair[1] if pair else None)
            return httpx.Response(
                200,
                json={
                    "model": model_name,
                    "message": {"role": "assistant", "content": json.dumps(bp)},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 1200,
                    "eval_count": 200,
                },
            )
        return httpx.Response(404, json={"error": "unexpected"})

    return httpx.MockTransport(handler)


def make_budget_smoke_fixture() -> tuple[pd.DataFrame, dict[str, Any], ContextQuestionnaire]:
    """Build a synthetic in-memory fixture with non-ASCII and escaped headers in [1400, 1544] user bytes."""
    rows = 12
    data = {
        'id_é"k': [f"00{i:02d}" for i in range(1, rows + 1)],
        "dt_\\event": [
            f"2026-12-{i:02d}" if i <= 10 else ("bad_date" if i == 11 else "")
            for i in range(1, rows + 1)
        ],
        "amount_€": ["10", "20", "0", "-5", "30", "40", "50", "60", "bad", "70", "80", "90"],
        "cost_¥": ["5", "10", "15", "20", "25", "30", "35", "40", "45", "50", "55", "60"],
        "flag_✓": ["true", "false", "yes", "no", "y", "n", "1", "0", "maybe", "true", "false", ""],
        "state_α": ["open", "open", "open", "closed", "closed", "hold", "hold", "new", "void", "open", "closed", ""],
        "note_日本語": [
            "alpha",
            "beta12",
            "12345678",
            "longer-note-value",
            "xy",
            "12345",
            "abc",
            "z9",
            "test-val",
            "ok",
            "done",
            "final",
        ],
        "tag_extra": [f"t{i}" for i in range(1, rows + 1)],
    }
    df = pd.DataFrame(data, dtype=object)
    profile = profile_dataframe(df, "synthetic_budget_smoke.csv", None)
    questionnaire = ContextQuestionnaire(
        business_domain="Operations",
        custom_business_domain=None,
        business_purpose=(
            "Audit synthetic event records for local context budget verification "
            "across mixed numeric, date, flag, category, and code fields."
        ),
        primary_key_column='id_é"k',
        date_column="dt_\\event",
        freshness=FreshnessOptionEnum.thirty_days,
        critical_rules_notes=(
            "Identifiers must remain unique and non-empty. Amounts must be numeric; "
            "do not invent upper bounds or allowed lists from observations alone. "
            "Verify event dates are valid UTC dates within the 30-day window. "
            "Keep flags restricted to standard boolean spellings only if required by policy."
        ),
    )
    return df, profile, questionnaire


def _make_shifted_17x194() -> tuple[pd.DataFrame, dict[str, Any], ContextQuestionnaire]:
    data: dict[str, list[str]] = {"DocumentNumber": [str(i) for i in range(1, 18)]}
    for idx in range(2, 194):
        data[f"Col_{idx:03d}"] = [f"v{r}_{idx}" for r in range(1, 18)]
    data["Unnamed_194"] = ["" for _ in range(17)]
    df = pd.DataFrame(data, dtype=object)
    profile = profile_dataframe(df, "shifted_synthetic.csv", None)
    q = ContextQuestionnaire(
        business_domain="Finance",
        business_purpose="Audit synthetic wide ledger.",
        primary_key_column=None,
        date_column=None,
        freshness=FreshnessOptionEnum.historical,
        critical_rules_notes="Signed postings may be legitimate.",
    )
    return df, profile, q


def _make_wide_df(col_names: list[str], rows: int = 10) -> tuple[pd.DataFrame, dict[str, Any]]:
    data = {name: [f"val{r}" if idx != 2 else str(r + 1) for r in range(rows)] for idx, name in enumerate(col_names)}
    df = pd.DataFrame(data, dtype=object)
    profile = profile_dataframe(df, "wide_synthetic.csv", None)
    return df, profile


def _decode_packet(prepared: PreparedLocalEvidence) -> dict[str, Any]:
    return json.loads(prepared.user_json_bytes.decode("utf-8"))


class TestOllamaEvidence(unittest.TestCase):
    def setUp(self) -> None:
        self._net_patch = patch("socket.create_connection", side_effect=AssertionError("socket blocked"))
        self._http_patch = patch.object(
            httpx.HTTPTransport, "handle_request", side_effect=AssertionError("real HTTP blocked")
        )
        self._genai_patch = patch("google.genai.Client", side_effect=AssertionError("cloud genai blocked"))
        self._groq_patch = patch("groq.Groq", side_effect=AssertionError("cloud groq blocked"))
        for p in (self._net_patch, self._http_patch, self._genai_patch, self._groq_patch):
            p.start()
            self.addCleanup(p.stop)

    def _capture_evidence_error(self, fn: Callable[[], Any], expected_code: str) -> tuple[LocalEvidenceError, str]:
        try:
            fn()
        except LocalEvidenceError as exc:
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            self.assertEqual(exc.code, expected_code)
            self.assertIsNone(exc.__cause__)
            self.assertIsNone(exc.__context__)
            return exc, tb
        self.fail(f"Expected LocalEvidenceError({expected_code!r}).")

    def _capture_ollama_error(self, fn: Callable[[], Any], expected_code: str) -> tuple[OllamaError, str]:
        try:
            fn()
        except OllamaError as exc:
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            self.assertEqual(exc.code, expected_code)
            self.assertIsNone(exc.__cause__)
            self.assertIsNone(exc.__context__)
            return exc, tb
        self.fail(f"Expected OllamaError({expected_code!r}).")

    def test_prompt_1c_retains_catalogue_and_explains_compact_evidence(self) -> None:
        self.assertEqual(PROMPT_VERSION, "offline-1b-v1")
        self.assertEqual(PROMPT_VERSION_1C, "offline-1c-v1")
        p1b = build_offline_system_prompt()
        p1c = build_offline_1c_system_prompt()
        self.assertEqual(p1c, build_offline_1c_system_prompt())
        self.assertIn(PROMPT_VERSION_1C, p1c)
        self.assertIn(CATALOGUE_VERSION, p1c)
        self.assertNotIn(PROMPT_VERSION, p1c)
        self.assertIn(p1b.split("\n", 1)[1], p1c)
        for phrase in (
            "[name,inferred_type,null_count,unique_count]",
            "column_index",
            EVIDENCE_VERSION,
            "rows_examined",
            "full_iqr_outlier_count",
            "observation",
            "exact column name",
        ):
            self.assertIn(phrase.lower(), p1c.lower())
        for forbidden in ("sales_orders", "inventory.csv", "sku", "order_id", "acdoca", "aep_mw"):
            self.assertNotIn(forbidden, p1c.lower())

    def test_budget_smoke_fixture_boundary_and_properties(self) -> None:
        df, profile, q = make_budget_smoke_fixture()
        self.assertEqual(profile["warnings"], [])
        self.assertEqual(df.shape, (12, 8))
        df_before = df.copy(deep=True)
        prof_before = copy.deepcopy(profile)
        q_before = q.model_dump()

        prepared = prepare_local_evidence(df, profile, q)
        self.assertIsInstance(prepared, PreparedLocalEvidence)
        self.assertGreaterEqual(len(prepared.user_json_bytes), 1400)
        self.assertLessEqual(len(prepared.user_json_bytes), MAX_USER_BYTES)
        # Contains non-ASCII and escaped names
        raw_text = prepared.user_json_bytes.decode("utf-8")
        self.assertIn('id_é\\"k', raw_text)
        self.assertIn("dt_\\\\event", raw_text)
        self.assertIn("amount_€", raw_text)

        pkt = _decode_packet(prepared)
        self.assertEqual(pkt["local_evidence"]["version"], EVIDENCE_VERSION)
        self.assertGreaterEqual(len(pkt["local_evidence"]["details"]), 2)
        self.assertEqual(pkt["local_evidence"]["details"][0]["kind"], "identifier")
        self.assertEqual(pkt["local_evidence"]["details"][0]["leading_zero_count"], 12)
        self.assertEqual(pkt["local_evidence"]["details"][1]["kind"], "date")

        # Source immutability
        pd.testing.assert_frame_equal(df, df_before)
        self.assertEqual(profile, prof_before)
        self.assertEqual(q.model_dump(), q_before)

        # repr excludes raw bytes
        rep = repr(prepared)
        self.assertNotIn("id_é", rep)
        self.assertNotIn("amount_€", rep)
        self.assertNotIn("Operations", rep)

    def test_shifted_17x194_warning_pauses_before_projection_stats_or_io(self) -> None:
        df, profile, q = _make_shifted_17x194()
        self.assertEqual(df.shape, (17, 194))
        self.assertEqual(len(profile["warnings"]), 1)
        self.assertIn("header shift", profile["warnings"][0].lower())

        # Inject sentinel into warning text and confirm complete redaction
        profile["warnings"][0] = f"{profile['warnings'][0]} {SENTINEL_WARNING}"
        with (
            patch("backend.ollama_evidence.build_prompt_payload", side_effect=AssertionError("projection called")),
            patch("backend.ollama_evidence.is_missing_series", side_effect=AssertionError("missing scan called")),
            patch("backend.ollama_evidence.parse_numeric_series", side_effect=AssertionError("numeric scan called")),
            patch("backend.ollama_evidence.parse_datetime_series", side_effect=AssertionError("date scan called")),
        ):
            exc, tb = self._capture_evidence_error(
                lambda: prepare_local_evidence(df, profile, q),
                "structure_warning",
            )
        self.assertIn("header", exc.message.lower())
        self.assertNotIn(SENTINEL_WARNING, "\n".join([str(exc), repr(exc), tb]))

    def test_missing_or_malformed_warnings_and_stale_profile_fail_closed(self) -> None:
        df = pd.DataFrame({"id": ["1", "2", "3", "4", "5"], "amt": ["1", "2", "3", "4", "5"]}, dtype=object)
        prof = profile_dataframe(df, "benign.csv", None)
        q = ContextQuestionnaire(business_domain="Ops", business_purpose="Check", primary_key_column="id")

        # Benign succeeds
        ok = prepare_local_evidence(df, prof, q)
        self.assertIsInstance(ok, PreparedLocalEvidence)

        # Missing or malformed warnings
        for bad_warnings in ("__MISSING__", None, "shift", [123], {"w": 1}, ["ok", 9]):
            with self.subTest(bad_warnings=bad_warnings):
                p = copy.deepcopy(prof)
                if bad_warnings == "__MISSING__":
                    del p["warnings"]
                else:
                    p["warnings"] = bad_warnings
                self._capture_evidence_error(lambda: prepare_local_evidence(df, p, q), "invalid_profile")

        # Stale shape, wrong col order, renamed, whitespace diff, duplicate, invalid questionnaire
        p_rows = copy.deepcopy(prof)
        p_rows["row_count"] = 6
        self._capture_evidence_error(lambda: prepare_local_evidence(df, p_rows, q), "invalid_profile")

        p_cols = copy.deepcopy(prof)
        p_cols["col_count"] = 3
        self._capture_evidence_error(lambda: prepare_local_evidence(df, p_cols, q), "invalid_profile")

        p_order = copy.deepcopy(prof)
        p_order["columns"] = list(reversed(p_order["columns"]))
        self._capture_evidence_error(lambda: prepare_local_evidence(df, p_order, q), "invalid_profile")

        p_ws = copy.deepcopy(prof)
        p_ws["columns"][0]["name"] = " id"
        self._capture_evidence_error(lambda: prepare_local_evidence(df, p_ws, q), "invalid_profile")

        df_dup = pd.DataFrame([["1", "2"]] * 5, columns=["dup", "DUP"], dtype=object)
        p_dup = profile_dataframe(df_dup, "dup.csv", None)
        q_none = ContextQuestionnaire(business_domain="Ops", business_purpose="Check")
        self._capture_evidence_error(lambda: prepare_local_evidence(df_dup, p_dup, q_none), "invalid_profile")

        q_bad_pk = ContextQuestionnaire(business_domain="Ops", business_purpose="Check", primary_key_column="missing")
        self._capture_evidence_error(lambda: prepare_local_evidence(df, prof, q_bad_pk), "invalid_profile")

        q_bad_dt = ContextQuestionnaire(business_domain="Ops", business_purpose="Check", date_column="missing")
        self._capture_evidence_error(lambda: prepare_local_evidence(df, prof, q_bad_dt), "invalid_profile")

        q_sneaky = ContextQuestionnaire.model_construct(
            business_domain="Ops",
            custom_business_domain=SENTINEL_SAMPLE,
            business_purpose="Check",
            primary_key_column=None,
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes=None,
        )
        exc_s, tb_s = self._capture_evidence_error(lambda: prepare_local_evidence(df, prof, q_sneaky), "invalid_profile")
        self.assertNotIn(SENTINEL_SAMPLE, "\n".join([str(exc_s), repr(exc_s), tb_s]))

        # Non-plain profile or non-DataFrame
        self._capture_evidence_error(lambda: prepare_local_evidence("not_df", prof, q), "invalid_profile")  # type: ignore[arg-type]
        self._capture_evidence_error(lambda: prepare_local_evidence(df, "not_dict", q), "invalid_profile")  # type: ignore[arg-type]

        class _DictSub(dict):
            pass

        self._capture_evidence_error(lambda: prepare_local_evidence(df, _DictSub(prof), q), "invalid_profile")

    def test_aligned_over_budget_pauses_before_detail_scan_and_preserves_inputs(self) -> None:
        names = [f"very_descriptive_aligned_field_{i:03d}" for i in range(60)]
        df, prof = _make_wide_df(names, rows=10)
        self.assertEqual(prof["warnings"], [])
        q = ContextQuestionnaire(
            business_domain="Operations",
            business_purpose="Audit wide aligned sheet.",
            primary_key_column=names[0],
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes="Keep every name intact.",
        )
        prof_before = copy.deepcopy(prof)
        with (
            patch("backend.ollama_evidence.is_missing_series", side_effect=AssertionError("scan must not run")),
            patch("backend.ollama_evidence.parse_numeric_series", side_effect=AssertionError("numeric must not run")),
            patch("backend.ollama_evidence.parse_datetime_series", side_effect=AssertionError("date must not run")),
        ):
            exc, _ = self._capture_evidence_error(
                lambda: prepare_local_evidence(df, prof, q),
                "budget_exceeded",
            )
        self.assertIn("baseline", exc.message.lower())
        self.assertEqual(prof, prof_before)

    def test_exact_counts_for_all_detail_kinds_and_analytics_reuse(self) -> None:
        df = pd.DataFrame(
            {
                "id_code": ["001", "002", "0003", "004", "105", "0", "AB-9", "99999999999999999", "", "N/A"],
                "event_text_date": ["2026-12-01", "2026-12-02", "not-a-date", "12:30", "2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06", "n/a", "\u00a0"],
                "metric_num": ["$1,000.50", "0", "-0.0", "-5", "-10", "bad", "inf", "1000000", "2", "3"],
                "flag_col": ["true", "YES", "y", "1", "false", "No", "n", "0", "maybe", "-"],
                "cat_col": ["Open", " open ", "OPEN", "Closed", "closed", "Pending", "Solo1", "Solo2", "none", "null"],
                "txt_col": ["abcd", "abcdef", "abcdefghij", "abcdefghijklmnopq", "1234", "abcdEF", "ab12CD", "a-b!", "  ", "nan"],
                "low_pop": ["a", "b", "c", "d", "", "N/A", "null", "none", "nan", "-"],
                "long_str": ["short", "short", "short", "short", "x" * 257, "short", "short", "short", "short", "short"],
            },
            dtype=object,
        )
        # Force event_text_date inferred as text via a dedicated 21-row fixture below;
        # here 8 distinct strings in 10 rows infer as categorical, and selected date_column
        # still emits kind="date".
        prof = profile_dataframe(df, "counts.csv", None)
        col_types = {c["name"]: c["inferred_type"] for c in prof["columns"]}
        self.assertEqual(col_types["event_text_date"], "categorical")
        self.assertEqual(col_types["id_code"], "numeric")
        snap = build_analytics_snapshot(df, prof["columns"])
        # Ensure metric_num has an evaluated IQR outlier (1000000)
        metric_summary = next(item for item in snap.numeric if item.name == "metric_num")
        self.assertEqual(metric_summary.iqr_method.status, "evaluated")
        expected_iqr_count = metric_summary.iqr_method.count
        self.assertIsNotNone(expected_iqr_count)
        self.assertGreaterEqual(expected_iqr_count, 1)

        q = ContextQuestionnaire(
            business_domain="Test",
            business_purpose="Counts",
            primary_key_column="id_code",
            date_column="event_text_date",
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes=None,
        )
        # Patch analytics builders to prove we reuse snapshot and never recompute IQR
        with (
            patch("backend.analytics.summarize", side_effect=AssertionError("must not recompute summarize")),
            patch("backend.analytics.snapshot", side_effect=AssertionError("must not recompute snapshot")),
        ):
            prepared = prepare_local_evidence(df, prof, q, analytics=snap)

        pkt = _decode_packet(prepared)
        details = {d["column_index"]: d for d in pkt["local_evidence"]["details"]}
        # low_pop (idx 6) and long_str (idx 7) must be skipped
        self.assertEqual(set(details.keys()), {0, 1, 2, 3, 4, 5})

        # 0: identifier (even if inferred numeric or text)
        d_id = details[0]
        self.assertEqual(d_id["kind"], "identifier")
        self.assertEqual(d_id["rows_examined"], 10)
        self.assertEqual(d_id["populated_count"], 8)
        # Values: "001"(3,dig,lz), "002"(3,dig,lz), "0003"(4,dig,lz), "004"(3,dig,lz), "105"(3,dig), "0"(1,dig), "AB-9"(4,other), "999..."(17,dig)
        self.assertEqual(d_id["length_counts"], [7, 0, 0, 1])
        self.assertEqual(d_id["pattern_counts"], [7, 0, 0, 1])
        self.assertEqual(d_id["leading_zero_count"], 4)

        # 1: selected date inferred as text -> date evidence
        d_dt = details[1]
        self.assertEqual(d_dt["kind"], "date")
        self.assertEqual(d_dt["rows_examined"], 10)
        self.assertEqual(d_dt["populated_count"], 8)
        self.assertEqual(d_dt["invalid_parse_count"], 2)

        # 2: numeric with IQR reuse
        d_num = details[2]
        self.assertEqual(d_num["kind"], "numeric")
        self.assertEqual(d_num["rows_examined"], 10)
        self.assertEqual(d_num["populated_count"], 10)
        self.assertEqual(d_num["invalid_parse_count"], 2)  # "bad", "inf"
        self.assertEqual(d_num["zero_count"], 2)  # "0", "-0.0"
        self.assertEqual(d_num["negative_count"], 2)  # "-5", "-10"
        self.assertEqual(d_num["full_iqr_outlier_count"], expected_iqr_count)

        # 3: boolean (profile flag_col cleanly via TEXT_BOOLEAN_TOKENS, and also test
        # all normalized boolean spellings incl. 1/0 and unexpected token against a
        # boolean-typed profile matching the same schema contract).
        d_cat_flag = details[3]
        self.assertEqual(d_cat_flag["kind"], "category")
        df_bool_mix = pd.DataFrame(
            {"flag": ["true", "YES", "y", "1", "false", "No", "n", "0", "maybe", "-"]},
            dtype=object,
        )
        prof_bool_mix = profile_dataframe(df_bool_mix, "boolmix.csv", None)
        prof_bool_mix["columns"][0]["inferred_type"] = "boolean"
        pkt_bool_mix = _decode_packet(
            prepare_local_evidence(
                df_bool_mix,
                prof_bool_mix,
                ContextQuestionnaire(business_domain="Test", business_purpose="Bool spellings"),
            )
        )
        d_bool = pkt_bool_mix["local_evidence"]["details"][0]
        self.assertEqual(d_bool["kind"], "boolean")
        self.assertEqual(d_bool["rows_examined"], 10)
        self.assertEqual(d_bool["populated_count"], 9)  # "-" is missing
        self.assertEqual(d_bool["true_count"], 4)
        self.assertEqual(d_bool["false_count"], 4)
        self.assertEqual(d_bool["unexpected_count"], 1)  # "maybe"

        # Real-profile text boolean tokens (without 1/0/maybe) infer directly as boolean
        df_bool_clean = pd.DataFrame({"flag": ["true", "YES", "y", "false", "No", "n", "-"]}, dtype=object)
        prof_bool_clean = profile_dataframe(df_bool_clean, "boolclean.csv", None)
        self.assertEqual(prof_bool_clean["columns"][0]["inferred_type"], "boolean")
        pkt_bool_clean = _decode_packet(
            prepare_local_evidence(
                df_bool_clean,
                prof_bool_clean,
                ContextQuestionnaire(business_domain="Test", business_purpose="Bool clean"),
            )
        )
        self.assertEqual(pkt_bool_clean["local_evidence"]["details"][0]["true_count"], 3)
        self.assertEqual(pkt_bool_clean["local_evidence"]["details"][0]["false_count"], 3)
        self.assertEqual(pkt_bool_clean["local_evidence"]["details"][0]["unexpected_count"], 0)

        # 4: category (no labels anywhere in packet bytes)
        d_cat = details[4]
        self.assertEqual(d_cat["kind"], "category")
        self.assertEqual(d_cat["rows_examined"], 10)
        self.assertEqual(d_cat["populated_count"], 8)
        self.assertEqual(d_cat["top_frequencies"], [3, 2, 1])  # open:3, closed:2, pending/solo1/solo2:1
        self.assertEqual(d_cat["singleton_count"], 3)
        raw_json = prepared.user_json_bytes.decode("utf-8").lower()
        for label in ("solo1", "solo2", "pending"):
            self.assertNotIn(label, raw_json)

        # 5: text (8 distinct values in 8 rows -> row_count < 10 and unique_pct == 100% -> inferred_type="text")
        df_txt = pd.DataFrame(
            {"txt_col": ["abcd", "abcdef", "abcdefghij", "abcdefghijklmnopq", "1234", "abcdEF", "ab12CD", "a-b!"]},
            dtype=object,
        )
        prof_txt = profile_dataframe(df_txt, "txt.csv", None)
        self.assertEqual(prof_txt["columns"][0]["inferred_type"], "text")
        pkt_txt = _decode_packet(
            prepare_local_evidence(
                df_txt,
                prof_txt,
                ContextQuestionnaire(business_domain="Test", business_purpose="Text patterns"),
            )
        )
        d_txt = pkt_txt["local_evidence"]["details"][0]
        self.assertEqual(d_txt["kind"], "text")
        self.assertEqual(d_txt["rows_examined"], 8)
        self.assertEqual(d_txt["populated_count"], 8)
        # "abcd"(4,let), "abcdef"(6,let), "abcdefghij"(10,let), "abcdef...q"(17,let), "1234"(4,dig), "abcdEF"(6,let), "ab12CD"(6,mix), "a-b!"(4,other)
        self.assertEqual(d_txt["length_counts"], [3, 3, 1, 1])
        self.assertEqual(d_txt["pattern_counts"], [1, 5, 1, 1])

        # Key+date same field uses identifier evidence; integer-dtype key has leading_zero_count == 0
        df_same = pd.DataFrame({"k": [1, 2, 3, 4, 5]})
        prof_same = profile_dataframe(df_same, "same.csv", None)
        q_same = ContextQuestionnaire(business_domain="Test", business_purpose="Same", primary_key_column="k", date_column="k")
        pkt_same = _decode_packet(prepare_local_evidence(df_same, prof_same, q_same))
        self.assertEqual(len(pkt_same["local_evidence"]["details"]), 1)
        self.assertEqual(pkt_same["local_evidence"]["details"][0]["kind"], "identifier")
        self.assertEqual(pkt_same["local_evidence"]["details"][0]["leading_zero_count"], 0)

        # Leading-zero identifier genuinely inferred as numeric (5/5 numeric parse)
        df_lz_num = pd.DataFrame({"zip": ["00101", "00102", "00103", "00104", "00105"]}, dtype=object)
        prof_lz_num = profile_dataframe(df_lz_num, "lz.csv", None)
        self.assertEqual(prof_lz_num["columns"][0]["inferred_type"], "numeric")
        q_lz_num = ContextQuestionnaire(business_domain="Test", business_purpose="LZ", primary_key_column="zip")
        pkt_lz_num = _decode_packet(prepare_local_evidence(df_lz_num, prof_lz_num, q_lz_num))
        self.assertEqual(pkt_lz_num["local_evidence"]["details"][0]["kind"], "identifier")
        self.assertEqual(pkt_lz_num["local_evidence"]["details"][0]["leading_zero_count"], 5)

        # Selected date_column genuinely inferred as text still emits kind="date"
        df_txt_dt = pd.DataFrame(
            {"dtxt": [f"2026-12-{i:02d}" for i in range(1, 17)] + [f"bad_date_{i}" for i in range(1, 6)]},
            dtype=object,
        )
        prof_txt_dt = profile_dataframe(df_txt_dt, "txtdt.csv", None)
        self.assertEqual(prof_txt_dt["columns"][0]["inferred_type"], "text")
        q_txt_dt = ContextQuestionnaire(business_domain="Test", business_purpose="TD", date_column="dtxt")
        pkt_txt_dt = _decode_packet(prepare_local_evidence(df_txt_dt, prof_txt_dt, q_txt_dt))
        self.assertEqual(pkt_txt_dt["local_evidence"]["details"][0]["kind"], "date")
        self.assertEqual(pkt_txt_dt["local_evidence"]["details"][0]["invalid_parse_count"], 5)

        # 256-char exact inclusive boundary is retained (whereas 257 is skipped above)
        df_256 = pd.DataFrame({"s": ["x" * 256, "a", "b", "c", "d"]}, dtype=object)
        prof_256 = profile_dataframe(df_256, "s256.csv", None)
        pkt_256 = _decode_packet(prepare_local_evidence(df_256, prof_256, ContextQuestionnaire(business_domain="Test", business_purpose="S")))
        self.assertEqual(len(pkt_256["local_evidence"]["details"]), 1)
        self.assertEqual(pkt_256["local_evidence"]["details"][0]["length_counts"], [4, 0, 0, 1])

        # Bool dtype boolean series
        df_bool = pd.DataFrame({"b": [True, False, True, True, False]})
        prof_bool = profile_dataframe(df_bool, "b.csv", None)
        pkt_bool = _decode_packet(prepare_local_evidence(df_bool, prof_bool, ContextQuestionnaire(business_domain="Test", business_purpose="B")))
        self.assertEqual(pkt_bool["local_evidence"]["details"][0]["true_count"], 3)
        self.assertEqual(pkt_bool["local_evidence"]["details"][0]["false_count"], 2)
        self.assertEqual(pkt_bool["local_evidence"]["details"][0]["unexpected_count"], 0)

        # Analytics omission cases: None, wrong version, wrong row_count, wrong col identity,
        # bad missing_counts, duplicate numeric entry, mismatched invalid_count, insufficient IQR, malformed type
        bad_analytics: list[tuple[str, Any]] = [("none", None), ("string", "bad"), ("dict", snap.model_dump())]
        s_ver = AnalyticsSnapshot.model_construct(**{**snap.model_dump(), "analytics_version": "2"})
        bad_analytics.append(("version", s_ver))
        s_rows = snap.model_copy(update={"row_count": 11})
        bad_analytics.append(("row_count", s_rows))
        s_cols = copy.deepcopy(snap.model_dump())
        s_cols["columns"][2]["name"] = "wrong_name"
        bad_analytics.append(("col_name", AnalyticsSnapshot.model_validate(s_cols)))
        s_type = copy.deepcopy(snap.model_dump())
        s_type["columns"][2]["inferred_type"] = "text"
        bad_analytics.append(("col_type", AnalyticsSnapshot.model_validate(s_type)))
        s_miss = copy.deepcopy(snap.model_dump())
        s_miss["missing_counts"][0][0] = 5
        bad_analytics.append(("missing_counts", AnalyticsSnapshot.model_validate(s_miss)))
        s_dup = copy.deepcopy(snap.model_dump())
        s_dup["numeric"].append(copy.deepcopy(s_dup["numeric"][0]))
        bad_analytics.append(("dup_numeric", AnalyticsSnapshot.model_validate(s_dup)))
        s_inv = copy.deepcopy(snap.model_dump())
        for item in s_inv["numeric"]:
            if item["name"] == "metric_num":
                item["invalid_count"] = 1
                item["n"] += 1
        bad_analytics.append(("invalid_mismatch", AnalyticsSnapshot.model_validate(s_inv)))
        s_insuff = copy.deepcopy(snap.model_dump())
        for item in s_insuff["numeric"]:
            if item["name"] == "metric_num":
                item["iqr_method"]["status"] = "insufficient"
        bad_analytics.append(("iqr_insufficient", AnalyticsSnapshot.model_validate(s_insuff)))
        s_bad_iqr = copy.deepcopy(snap.model_dump())
        for item in s_bad_iqr["numeric"]:
            if item["name"] == "metric_num":
                item["iqr_method"]["below"] = 99
        bad_analytics.append(("iqr_sum_mismatch", AnalyticsSnapshot.model_validate(s_bad_iqr)))

        for label, bad_snap in bad_analytics:
            with self.subTest(analytics=label):
                pkt_bad = _decode_packet(prepare_local_evidence(df, prof, q, analytics=bad_snap))
                d_bad = next(d for d in pkt_bad["local_evidence"]["details"] if d["column_index"] == 2)
                self.assertNotIn("full_iqr_outlier_count", d_bad)

    def test_above_limit_row_count_samples_prefix_and_keeps_whole_sheet_metadata(self) -> None:
        n = MAX_SAMPLE_ROWS + 9
        vals = ["10"] * MAX_SAMPLE_ROWS + ["bad", "bad", "-5", "-5", "0", "", "", "1000000", "2000000"]
        df = pd.DataFrame({"val": vals}, dtype=object)
        prof = profile_dataframe(df, "large.csv", None)
        snap = build_analytics_snapshot(df, prof["columns"])
        q = ContextQuestionnaire(business_domain="Ops", business_purpose="Large prefix")

        pkt = _decode_packet(prepare_local_evidence(df, prof, q, analytics=snap))
        self.assertEqual(pkt["dataset_summary"], {"row_count": n, "col_count": 1})
        # Whole-sheet null count is 2 (from rows beyond 4096); 6 distinct non-missing values
        self.assertEqual(pkt["columns"][0], ["val", "numeric", 2, 6])
        d = pkt["local_evidence"]["details"][0]
        self.assertEqual(d["rows_examined"], MAX_SAMPLE_ROWS)
        self.assertEqual(d["populated_count"], MAX_SAMPLE_ROWS)
        self.assertEqual(d["invalid_parse_count"], 0)
        self.assertEqual(d["zero_count"], 0)
        self.assertEqual(d["negative_count"], 0)
        # Full-sheet analytics still contributes evaluated IQR outlier count (Q1=Q3=10 -> 5 outliers: -5,-5,0,1M,2M)
        self.assertEqual(d["full_iqr_outlier_count"], snap.numeric[0].iqr_method.count)
        self.assertEqual(d["full_iqr_outlier_count"], 5)

    def test_bundled_sales_inventory_and_synthetic_17_39_and_longer_wide(self) -> None:
        root = _project_root()
        # Sales (20 x 7)
        sales_df, _ = load_dataframe(root / "frontend/src/sales_orders.csv")
        sales_prof = profile_dataframe(sales_df, "sales_orders.csv", None)
        sales_q = ContextQuestionnaire(
            business_domain="Sales / CRM",
            business_purpose="Audit sales order quality and freshness.",
            primary_key_column="order_id",
            date_column="order_date",
            freshness=FreshnessOptionEnum.thirty_days,
            critical_rules_notes="Amount must be positive. Shipping on or after order date.",
        )
        sales_prep = prepare_local_evidence(sales_df, sales_prof, sales_q)
        self.assertLessEqual(len(sales_prep.user_json_bytes), MAX_USER_BYTES)
        sales_pkt = _decode_packet(sales_prep)
        self.assertGreaterEqual(len(sales_pkt["local_evidence"]["details"]), 5)

        # Inventory (12 x 6)
        inv_df, _ = load_dataframe(root / "frontend/src/inventory.csv")
        inv_prof = profile_dataframe(inv_df, "inventory.csv", None)
        inv_q = ContextQuestionnaire(
            business_domain="Inventory",
            business_purpose="Audit inventory records.",
            primary_key_column="sku",
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes="Stock and reorder level non-negative. Price positive.",
        )
        inv_prep = prepare_local_evidence(inv_df, inv_prof, inv_q)
        self.assertLessEqual(len(inv_prep.user_json_bytes), MAX_USER_BYTES)
        inv_pkt = _decode_packet(inv_prep)
        self.assertEqual(len(inv_pkt["local_evidence"]["details"]), 6)

        # Synthetic 17-column case
        df17, prof17 = _make_wide_df([f"f{i:02d}" for i in range(1, 18)], rows=12)
        q17 = ContextQuestionnaire(
            business_domain="Support",
            business_purpose="Audit 17-column ticket table.",
            primary_key_column="f01",
            critical_rules_notes="Check statuses and ratings.",
        )
        prep17 = prepare_local_evidence(df17, prof17, q17)
        self.assertLessEqual(len(prep17.user_json_bytes), MAX_USER_BYTES)
        pkt17 = _decode_packet(prep17)
        self.assertEqual(len(pkt17["local_evidence"]["details"]), 5)

        # Synthetic short-name 39-column case (all 39 names + key detail fit with concise questionnaire)
        df39s, prof39s = _make_wide_df([f"c{i}" for i in range(1, 40)], rows=10)
        q39s = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Wide check.",
            primary_key_column="c1",
            critical_rules_notes=None,
        )
        prep39s = prepare_local_evidence(df39s, prof39s, q39s)
        self.assertLessEqual(len(prep39s.user_json_bytes), MAX_USER_BYTES)
        pkt39s = _decode_packet(prep39s)
        self.assertEqual(len(pkt39s["columns"]), 39)
        self.assertEqual(len(pkt39s["local_evidence"]["details"]), 1)
        self.assertEqual(pkt39s["local_evidence"]["details"][0]["kind"], "identifier")

        # Synthetic longer-name 39-column case exceeds allowance cleanly
        df39l, prof39l = _make_wide_df([f"Application Milestone Column {i:02d}" for i in range(1, 40)], rows=10)
        q39l = ContextQuestionnaire(
            business_domain="Utility",
            business_purpose="Audit longer-name 39-column sheet.",
            primary_key_column="Application Milestone Column 01",
            critical_rules_notes="Check milestones.",
        )
        self._capture_evidence_error(lambda: prepare_local_evidence(df39l, prof39l, q39l), "budget_exceeded")

    def test_exact_inclusive_byte_limit_plus_one_utf8_and_deterministic_trimming(self) -> None:
        # Base packet tuned to hit exact 1544 and 1545 bytes with UTF-8 + JSON-escaped characters
        df = pd.DataFrame(
            {
                'k"\\é': ["001", "002", "003", "004", "005"],
                "d": ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"],
                "n": ["1", "2", "3", "4", "5"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "edge.csv", None)
        base_q = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="P",
            primary_key_column='k"\\é',
            date_column="d",
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes="A",
        )
        # Compute exact empty-details base length for the SAME profile/columns
        base_obj = {
            "dataset_summary": {"row_count": prof["row_count"], "col_count": prof["col_count"]},
            "columns": [[c["name"], c["inferred_type"], c["null_count"], c["unique_count"]] for c in prof["columns"]],
            "questionnaire": base_q.model_dump(mode="json"),
            "local_evidence": {"version": EVIDENCE_VERSION, "details": []},
        }
        base_len = len(json.dumps(base_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        pad_exact = MAX_USER_BYTES - base_len + 1  # replacing "A" (1 byte)
        q_1544 = base_q.model_copy(update={"critical_rules_notes": "A" * pad_exact})
        q_1545 = base_q.model_copy(update={"critical_rules_notes": "A" * (pad_exact + 1)})

        prep_1544 = prepare_local_evidence(df, prof, q_1544)
        self.assertEqual(len(prep_1544.user_json_bytes), MAX_USER_BYTES)
        pkt_1544 = _decode_packet(prep_1544)
        self.assertEqual(pkt_1544["local_evidence"]["details"], [])
        self.assertEqual(pkt_1544["questionnaire"]["critical_rules_notes"], "A" * pad_exact)

        self._capture_evidence_error(lambda: prepare_local_evidence(df, prof, q_1545), "budget_exceeded")

        # Deterministic trimming drops lowest-priority whole details while keeping key, date, all names & notes
        df_trim = pd.DataFrame(
            {f"col_{i}": [str(r + i) if i > 1 else (f"00{r}" if i == 0 else f"2026-12-0{r}") for r in range(1, 6)] for i in range(10)},
            dtype=object,
        )
        prof_trim = profile_dataframe(df_trim, "trim.csv", None)
        q_base_trim = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Trim test",
            primary_key_column="col_0",
            date_column="col_1",
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes="N",
        )
        full_trim = prepare_local_evidence(df_trim, prof_trim, q_base_trim)
        full_pkt = _decode_packet(full_trim)
        self.assertEqual(len(full_pkt["local_evidence"]["details"]), 7)
        # Increase notes so only 2 details (key + date) fit
        two_details_pkt = copy.deepcopy(full_pkt)
        two_details_pkt["local_evidence"]["details"] = full_pkt["local_evidence"]["details"][:2]
        two_details_len = len(json.dumps(two_details_pkt, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        # Add multibyte "é" (2 UTF-8 bytes each), replacing 1-byte "N" so 2 details fit and 3+ trim away
        extra_bytes = MAX_USER_BYTES - two_details_len
        notes_len = (1 + extra_bytes) // 2
        q_trimmed = q_base_trim.model_copy(update={"critical_rules_notes": "é" * notes_len})
        trimmed = prepare_local_evidence(df_trim, prof_trim, q_trimmed)
        self.assertLessEqual(len(trimmed.user_json_bytes), MAX_USER_BYTES)
        t_pkt = _decode_packet(trimmed)
        self.assertEqual([d["column_index"] for d in t_pkt["local_evidence"]["details"]], [0, 1])
        self.assertEqual(len(t_pkt["columns"]), 10)
        self.assertEqual(t_pkt["questionnaire"]["critical_rules_notes"], "é" * notes_len)

    def test_generate_with_evidence_both_models_reuse_and_strict_rejection(self) -> None:
        df, profile, q = make_budget_smoke_fixture()
        prepared = prepare_local_evidence(df, profile, q)
        exact_bytes_text = prepared.user_json_bytes.decode("utf-8")
        col_names = [c["name"] for c in profile["columns"]]

        m35 = LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
        m3 = LocalModel(name=QWEN3_NAME, digest=QWEN3_DIGEST)

        # Reuse exact same PreparedLocalEvidence across both models without recomputing stats
        with (
            patch("backend.ollama_evidence.is_missing_series", side_effect=AssertionError("must not rescan")),
            patch("backend.ollama_evidence.parse_numeric_series", side_effect=AssertionError("must not reparse")),
            patch("backend.ollama_evidence.parse_datetime_series", side_effect=AssertionError("must not reparse")),
        ):
            for model, expect_think in ((m35, True), (m3, False)):
                chats: list[dict[str, Any]] = []
                paths: list[tuple[str, str]] = []
                transport = _mock_transport(
                    model.name,
                    model.digest,
                    captured_chats=chats,
                    captured_paths=paths,
                    default_cols=col_names,
                    consistency_pair=('id_é"k', "dt_\\event"),
                )
                provider = OllamaProvider(model, transport=transport)
                out = provider.generate_with_evidence(prepared)
                self.assertIsInstance(out, BlueprintLLMOutput)
                self.assertEqual(out.suggested_rules.consistency_rules[0].left_col, 'id_é"k')
                self.assertEqual(out.suggested_rules.consistency_rules[0].right_col, "dt_\\event")
                self.assertEqual([p for p in paths if p[1] == "/api/chat"], [("POST", "/api/chat")])
                self.assertEqual(paths[-1], ("GET", "/api/tags"))
                self.assertEqual(len(chats), 1)
                body = chats[0]
                self.assertEqual(body["messages"][0]["content"], build_offline_1c_system_prompt())
                self.assertEqual(body["messages"][1]["content"], exact_bytes_text)
                self.assertEqual(body["format"], build_offline_response_schema())
                self.assertIs(body["stream"], False)
                self.assertEqual(body["keep_alive"], "5m")
                self.assertEqual(body["options"], {"num_ctx": 4096, "num_predict": 1400, "temperature": 0, "seed": 42})
                if expect_think:
                    self.assertIs(body["think"], False)
                else:
                    self.assertNotIn("think", body)

        # Unknown column name in response rejected as draft_rejected after post-chat tags check
        bad_bp = _make_valid_blueprint_dict(col_names)
        bad_bp["suggested_rules"]["validity_checks"][0]["column"] = "hallucinated_col"
        paths_rej: list[tuple[str, str]] = []
        p_rej = OllamaProvider(
            m35,
            transport=_mock_transport(
                QWEN35_NAME,
                QWEN35_DIGEST,
                chat_response={
                    "model": QWEN35_NAME,
                    "message": {"role": "assistant", "content": json.dumps(bad_bp)},
                    "done": True,
                    "done_reason": "stop",
                },
                captured_paths=paths_rej,
            ),
        )
        exc_rej, _ = self._capture_ollama_error(lambda: p_rej.generate_with_evidence(prepared), "invalid_response")
        self.assertEqual(exc_rej.reason, "draft_rejected")
        self.assertEqual(paths_rej.count(("GET", "/api/tags")), 2)

        # Existing generate(variant="1a") stays compatible
        chats_1a: list[dict[str, Any]] = []
        p_1a = OllamaProvider(
            m35,
            transport=_mock_transport(QWEN35_NAME, QWEN35_DIGEST, captured_chats=chats_1a, default_cols=col_names),
        )
        p_1a.generate(build_prompt_payload(profile, q))
        self.assertEqual(chats_1a[0]["messages"][0]["content"], SYSTEM_PROMPT)

    def test_forged_and_malformed_packets_rejected_before_lock_or_transport(self) -> None:
        df = pd.DataFrame(
            {
                "id": ["001", "002", "003", "004", "005"],
                "amt": ["1", "2", "3", "4", "5"],
                "cat": ["a", "a", "b", "c", "d"],
                "flag": ["true", "false", "yes", "no", "1"],
                "dt": ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "valid.csv", None)
        q = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Valid",
            primary_key_column="id",
            date_column="dt",
        )
        valid_obj = _decode_packet(prepare_local_evidence(df, prof, q))

        def mutate_bytes(fn: Callable[[dict[str, Any]], None]) -> bytes:
            obj = copy.deepcopy(valid_obj)
            fn(obj)
            return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

        forged_inputs: list[tuple[str, Any]] = [
            ("not_prepared", {"raw": True}),
            ("bytearray", PreparedLocalEvidence(user_json_bytes=bytearray(json.dumps(valid_obj).encode("utf-8")))),  # type: ignore[arg-type]
            ("empty_bytes", PreparedLocalEvidence(user_json_bytes=b"")),
            ("oversized_bytes", PreparedLocalEvidence(user_json_bytes=b" " * (MAX_USER_BYTES + 1))),
            ("duplicate_key", PreparedLocalEvidence(user_json_bytes=b'{"dataset_summary":{"row_count":0,"col_count":0},"dataset_summary":{"row_count":0,"col_count":0}}')),
            ("nonfinite_nan", PreparedLocalEvidence(user_json_bytes=b'{"dataset_summary":{"row_count":NaN,"col_count":0}}')),
            ("extra_root_key", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d.__setitem__("extra", SENTINEL_SAMPLE)))),
            ("extra_evidence_key", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"].__setitem__("extra", 1)))),
            ("bad_version", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"].__setitem__("version", "v0")))),
            ("extra_detail_key", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][0].__setitem__("sample", SENTINEL_SAMPLE)))),
            ("str_in_aggregate", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][0].__setitem__("rows_examined", "5")))),
            ("bool_in_aggregate", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][0].__setitem__("leading_zero_count", True)))),
            ("float_in_aggregate", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][2].__setitem__("zero_count", 0.0)))),
            ("dup_index", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"].append(copy.deepcopy(d["local_evidence"]["details"][0]))))),
            ("wrong_kind", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][0].__setitem__("kind", "numeric")))),
            ("bad_numeric_partition", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][2].__setitem__("negative_count", 6)))),
            ("bad_bool_partition", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][4].__setitem__("true_count", 9)))),
            ("bad_len_partition", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][0].__setitem__("length_counts", [1, 1, 1, 1])))),
            ("bad_pat_partition", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][0].__setitem__("pattern_counts", [1, 1, 1, 1])))),
            ("bad_lz_bound", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][0].__setitem__("leading_zero_count", 6)))),
            ("bad_cat_order", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][3].__setitem__("top_frequencies", [1, 2, 1])))),
            ("bad_cat_singleton", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"]["details"][3].__setitem__("singleton_count", 9)))),
            ("bad_order", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["local_evidence"].__setitem__("details", list(reversed(d["local_evidence"]["details"])))))),
            ("bad_col_tuple_len", PreparedLocalEvidence(user_json_bytes=mutate_bytes(lambda d: d["columns"][0].append("extra")))),
        ]

        m35 = LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)

        class _FailLock:
            def acquire(self, *args: Any, **kwargs: Any) -> bool:
                raise AssertionError("lock must not be acquired")

            def release(self) -> None:
                raise AssertionError("lock must not be released")

        for label, forged in forged_inputs:
            with self.subTest(forged=label):
                paths: list[tuple[str, str]] = []
                provider = OllamaProvider(m35, transport=_mock_transport(QWEN35_NAME, QWEN35_DIGEST, captured_paths=paths))
                with patch("backend.ollama_provider._INFERENCE_LOCK", _FailLock()):
                    exc, tb = self._capture_ollama_error(lambda: provider.generate_with_evidence(forged), "invalid_response")
                self.assertIsNone(exc.reason)
                self.assertEqual(paths, [])
                self.assertNotIn(SENTINEL_SAMPLE, "\n".join([str(exc), repr(exc), tb]))

        # Also validate helper rejects valid packet if tampered with leading/trailing space? No, exact bytes > 1544 rejected.
        # Verify transport error stays sanitized with no fallback
        valid_prep = prepare_local_evidence(df, prof, q)

        def fail_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"boom {SENTINEL_SAMPLE}")

        exc_tr, tb_tr = self._capture_ollama_error(
            lambda: OllamaProvider(m35, transport=httpx.MockTransport(fail_handler)).generate_with_evidence(valid_prep),
            "unavailable",
        )
        self.assertNotIn(SENTINEL_SAMPLE, "\n".join([str(exc_tr), repr(exc_tr), tb_tr]))

    def test_malformed_questionnaire_fields_rejected_without_serializer_warnings(self) -> None:
        df = pd.DataFrame(
            {
                "id": ["001", "002", "003", "004", "005"],
                "dt": ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "q_warn.csv", None)
        base_fields = {
            "business_domain": "Operations",
            "custom_business_domain": None,
            "business_purpose": "Audit synthetic rows.",
            "primary_key_column": "id",
            "date_column": "dt",
            "freshness": FreshnessOptionEnum.thirty_days,
            "critical_rules_notes": "Keep checks explicit.",
        }

        bad_cases: list[tuple[str, dict[str, Any]]] = [
            ("list_purpose", {**base_fields, "business_purpose": [SENTINEL_SAMPLE]}),
            ("list_freshness", {**base_fields, "freshness": [SENTINEL_SAMPLE]}),
            ("list_pk", {**base_fields, "primary_key_column": [SENTINEL_SAMPLE]}),
            ("list_date", {**base_fields, "date_column": [SENTINEL_SAMPLE]}),
            ("list_domain", {**base_fields, "business_domain": [SENTINEL_SAMPLE]}),
            ("list_custom_domain", {**base_fields, "business_domain": "Other", "custom_business_domain": [SENTINEL_SAMPLE]}),
            ("list_notes", {**base_fields, "critical_rules_notes": [SENTINEL_SAMPLE]}),
            ("str_freshness", {**base_fields, "freshness": "30_days"}),
        ]

        records: list[str] = []

        class _Cap(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(self.format(record))

        handler = _Cap()
        targets = [logging.getLogger("backend"), logging.getLogger("pydantic"), logging.getLogger("httpx"), logging.getLogger("httpcore"), logging.getLogger()]
        for logger in targets:
            logger.addHandler(handler)
        try:
            for label, fields in bad_cases:
                with self.subTest(case=label):
                    records.clear()
                    projection_calls: list[int] = []

                    def spy_projection(*args: Any, **kwargs: Any) -> Any:
                        projection_calls.append(1)
                        return build_prompt_payload(*args, **kwargs)

                    bad_q = ContextQuestionnaire.model_construct(**fields)
                    with (
                        warnings.catch_warnings(record=True) as caught_warnings,
                        patch("backend.ollama_evidence.build_prompt_payload", side_effect=spy_projection),
                    ):
                        warnings.simplefilter("always")
                        exc, tb = self._capture_evidence_error(
                            lambda: prepare_local_evidence(df, prof, bad_q),
                            "invalid_profile",
                        )
                    self.assertEqual(projection_calls, [])
                    self.assertEqual(caught_warnings, [])
                    self.assertEqual(records, [])
                    combined = "\n".join([str(exc), repr(exc), repr(exc.args), tb, *records])
                    self.assertNotIn(SENTINEL_SAMPLE, combined)
        finally:
            for logger in targets:
                logger.removeHandler(handler)

        # Valid Other custom domain and active freshness projections remain intact
        valid_q = ContextQuestionnaire(
            business_domain="Other",
            custom_business_domain="  Fleet Telemetry  ",
            business_purpose="Audit fleet events.",
            primary_key_column="id",
            date_column="dt",
            freshness=FreshnessOptionEnum.thirty_days,
            critical_rules_notes="Verify event dates.",
        )
        pkt = _decode_packet(prepare_local_evidence(df, prof, valid_q))
        self.assertEqual(pkt["questionnaire"]["business_domain"], "Other")
        self.assertEqual(pkt["questionnaire"]["custom_business_domain"], "Fleet Telemetry")
        self.assertEqual(pkt["questionnaire"]["freshness"], "30_days")

    def test_lone_surrogate_noncanonical_bytes_and_infeasible_category_partitions_rejected(self) -> None:
        df = pd.DataFrame(
            {
                "k_é": ["001", "002", "003", "004", "005", "006", "007", "008", "009", "010"],
                "cat": ["a", "a", "b", "b", "c", "c", "d", "d", "e", "e"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "cat_edge.csv", None)
        q = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Check",
            primary_key_column="k_é",
            critical_rules_notes="SAFE",
        )
        valid_prep = prepare_local_evidence(df, prof, q)
        valid_obj = _decode_packet(valid_prep)
        valid_compact = valid_prep.user_json_bytes

        def make_cat_bytes(populated: int, unique_count: int, top: list[int], singletons: int) -> bytes:
            obj = copy.deepcopy(valid_obj)
            obj["dataset_summary"]["row_count"] = populated
            obj["columns"][0][2] = 0
            obj["columns"][0][3] = populated
            obj["columns"][1][2] = 0
            obj["columns"][1][3] = unique_count
            obj["local_evidence"]["details"] = [
                {
                    "column_index": 1,
                    "kind": "category",
                    "rows_examined": populated,
                    "populated_count": populated,
                    "top_frequencies": top,
                    "singleton_count": singletons,
                }
            ]
            return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")

        lone_surrogate_notes = valid_compact.replace(b'"SAFE"', b'"\\ud800"')
        lone_surrogate_col = valid_compact.replace(b"k_\xc3\xa9", b"k_\\ud800")
        noncanonical_ws = valid_compact.replace(b":", b": ", 1)
        noncanonical_unicode = valid_compact.replace("é".encode("utf-8"), b"\\u00e9")

        bad_cases: list[tuple[str, PreparedLocalEvidence]] = [
            ("lone_surrogate_notes", PreparedLocalEvidence(user_json_bytes=lone_surrogate_notes)),
            ("lone_surrogate_col", PreparedLocalEvidence(user_json_bytes=lone_surrogate_col)),
            ("noncanonical_whitespace", PreparedLocalEvidence(user_json_bytes=noncanonical_ws)),
            ("noncanonical_unicode_escape", PreparedLocalEvidence(user_json_bytes=noncanonical_unicode)),
            ("cat_rem_1", PreparedLocalEvidence(user_json_bytes=make_cat_bytes(7, 3, [2, 2, 2], 0))),
            ("cat_rem_3_t3_2", PreparedLocalEvidence(user_json_bytes=make_cat_bytes(9, 5, [2, 2, 2], 0))),
            ("cat_distinct_overflow", PreparedLocalEvidence(user_json_bytes=make_cat_bytes(10, 4, [2, 2, 2], 0))),
            ("cat_rem_1_t3_1", PreparedLocalEvidence(user_json_bytes=make_cat_bytes(7, 5, [2, 2, 1], 2))),
        ]

        m35 = LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)

        class _FailLock:
            def acquire(self, *args: Any, **kwargs: Any) -> bool:
                raise AssertionError("lock must not be acquired")

            def release(self) -> None:
                raise AssertionError("lock must not be released")

        for label, bad_prep in bad_cases:
            with self.subTest(bad=label):
                self.assertLessEqual(len(bad_prep.user_json_bytes), MAX_USER_BYTES)
                paths: list[tuple[str, str]] = []
                provider = OllamaProvider(m35, transport=_mock_transport(QWEN35_NAME, QWEN35_DIGEST, captured_paths=paths))
                with patch("backend.ollama_provider._INFERENCE_LOCK", _FailLock()):
                    exc, _ = self._capture_ollama_error(lambda: provider.generate_with_evidence(bad_prep), "invalid_response")
                self.assertIsNone(exc.reason)
                self.assertEqual(paths, [])

        # Valid truncated category frequencies remain accepted (10 rows [2,2,2,2,2] and 7 rows [2,2,2,1])
        for label, good_bytes in (
            ("cat_10_five_pairs", make_cat_bytes(10, 5, [2, 2, 2], 0)),
            ("cat_7_three_pairs_one_singleton", make_cat_bytes(7, 4, [2, 2, 2], 1)),
        ):
            with self.subTest(valid=label):
                good_prep = PreparedLocalEvidence(user_json_bytes=good_bytes)
                chats: list[dict[str, Any]] = []
                out = OllamaProvider(
                    m35,
                    transport=_mock_transport(QWEN35_NAME, QWEN35_DIGEST, captured_chats=chats, default_cols=list(df.columns)),
                ).generate_with_evidence(good_prep)
                self.assertIsInstance(out, BlueprintLLMOutput)
                self.assertEqual(len(chats), 1)

    def test_above_limit_numeric_invalid_count_reconciliation(self) -> None:
        # 4106 rows: 1 invalid parse in prefix (first 4096 rows), 10 populated tail rows with outliers
        vals = ["bad"] + ["10"] * (MAX_SAMPLE_ROWS - 1) + ["0", "-5", "1000000", "2000000", "10", "10", "10", "10", "10", "10"]
        self.assertEqual(len(vals), MAX_SAMPLE_ROWS + 10)
        df = pd.DataFrame({"val": vals}, dtype=object)
        prof = profile_dataframe(df, "reconcile.csv", None)
        snap = build_analytics_snapshot(df, prof["columns"])
        self.assertEqual(snap.numeric[0].invalid_count, 1)
        self.assertEqual(snap.numeric[0].iqr_method.status, "evaluated")
        q = ContextQuestionnaire(business_domain="Ops", business_purpose="Reconcile invalid count")

        # Matching analytics reuses full_iqr_outlier_count and keeps prefix stats
        pkt_ok = _decode_packet(prepare_local_evidence(df, prof, q, analytics=snap))
        d_ok = pkt_ok["local_evidence"]["details"][0]
        self.assertEqual(d_ok["rows_examined"], MAX_SAMPLE_ROWS)
        self.assertEqual(d_ok["invalid_parse_count"], 1)
        self.assertEqual(d_ok["full_iqr_outlier_count"], snap.numeric[0].iqr_method.count)

        # Contradictory full invalid_count=0 (< prefix invalid=1) omits IQR but preserves prefix stats
        low_dump = snap.model_dump()
        low_dump["numeric"][0]["invalid_count"] = 0
        low_dump["numeric"][0]["n"] += 1
        snap_low = AnalyticsSnapshot.model_validate(low_dump)
        pkt_low = _decode_packet(prepare_local_evidence(df, prof, q, analytics=snap_low))
        d_low = pkt_low["local_evidence"]["details"][0]
        self.assertNotIn("full_iqr_outlier_count", d_low)
        self.assertEqual(d_low["invalid_parse_count"], 1)
        self.assertEqual(d_low["zero_count"], 0)
        self.assertEqual(d_low["negative_count"], 0)

        # Contradictory full invalid_count=12 (> 1 prefix invalid + 10 unsampled populated rows) omits IQR
        high_dump = snap.model_dump()
        high_dump["numeric"][0]["invalid_count"] = 12
        high_dump["numeric"][0]["n"] -= 11
        snap_high = AnalyticsSnapshot.model_validate(high_dump)
        pkt_high = _decode_packet(prepare_local_evidence(df, prof, q, analytics=snap_high))
        d_high = pkt_high["local_evidence"]["details"][0]
        self.assertNotIn("full_iqr_outlier_count", d_high)
        self.assertEqual(d_high["invalid_parse_count"], 1)

        # Valid tail invalids (1 in prefix + 2 in tail = 3 within [1, 11]) still reuse IQR
        vals_tail = ["bad"] + ["10"] * (MAX_SAMPLE_ROWS - 1) + ["bad2", "bad3", "1000000", "2000000", "10", "10", "10", "10", "10", "10"]
        df_tail = pd.DataFrame({"val": vals_tail}, dtype=object)
        prof_tail = profile_dataframe(df_tail, "reconcile_tail.csv", None)
        snap_tail = build_analytics_snapshot(df_tail, prof_tail["columns"])
        self.assertEqual(snap_tail.numeric[0].invalid_count, 3)
        pkt_tail = _decode_packet(prepare_local_evidence(df_tail, prof_tail, q, analytics=snap_tail))
        d_tail = pkt_tail["local_evidence"]["details"][0]
        self.assertEqual(d_tail["invalid_parse_count"], 1)
        self.assertEqual(d_tail["full_iqr_outlier_count"], snap_tail.numeric[0].iqr_method.count)

    def test_sentinel_privacy_across_local_cloud_repr_errors_and_logs(self) -> None:
        df = pd.DataFrame(
            {
                "id": ["001", "002", "003", "004", "005", "006"],
                "amount": [str(SENTINEL_EXTREMA_LOW), "10", "12", "14", "15", str(SENTINEL_EXTREMA_HIGH)],
                "category": [SENTINEL_CATEGORY, SENTINEL_CATEGORY, "grp_b", "grp_c", "grp_d", "grp_e"],
                "notes_raw": [SENTINEL_SAMPLE, SENTINEL_EMAIL, SENTINEL_PHONE, "hello", "world", "plain"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, SENTINEL_FILENAME, SENTINEL_SHEET)
        prof["columns"][1]["min_value"] = SENTINEL_EXTREMA_LOW
        prof["columns"][1]["max_value"] = SENTINEL_EXTREMA_HIGH
        snap = build_analytics_snapshot(df, prof["columns"])
        # Inject distinct outlier/mode sentinels in analytics (kept strictly local and out of packet)
        snap_dump = snap.model_dump()
        for item in snap_dump["numeric"]:
            if item["name"] == "amount":
                item["modes"] = [float(SENTINEL_ANALYTICS_MODE)]
                item["outliers"] = [{"value": float(SENTINEL_ANALYTICS_OUTLIER), "count": 1}]
        snap = AnalyticsSnapshot.model_validate(snap_dump)

        q = ContextQuestionnaire(
            business_domain="Operations",
            business_purpose="Audit safe context preservation.",
            primary_key_column="id",
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes="Safe explicit business note.",
        )

        sentinels = (
            SENTINEL_SAMPLE,
            SENTINEL_CATEGORY,
            SENTINEL_WARNING,
            str(SENTINEL_EXTREMA_LOW),
            str(SENTINEL_EXTREMA_HIGH),
            SENTINEL_FILENAME,
            SENTINEL_SHEET,
            str(SENTINEL_ANALYTICS_OUTLIER),
            str(SENTINEL_ANALYTICS_MODE),
            SENTINEL_EMAIL,
            SENTINEL_PHONE,
        )

        records: list[str] = []

        class _Cap(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(self.format(record))

        handler = _Cap()
        targets = [logging.getLogger("backend"), logging.getLogger("httpx"), logging.getLogger("httpcore"), logging.getLogger()]
        for logger in targets:
            logger.addHandler(handler)
        try:
            prepared = prepare_local_evidence(df, prof, q, analytics=snap)
            chats: list[dict[str, Any]] = []
            m35 = LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)
            OllamaProvider(
                m35,
                transport=_mock_transport(QWEN35_NAME, QWEN35_DIGEST, captured_chats=chats, default_cols=list(df.columns)),
            ).generate_with_evidence(prepared)

            local_req_text = json.dumps(chats[0], ensure_ascii=False)
            self.assertIn("Safe explicit business note.", local_req_text)
            for s in sentinels:
                self.assertNotIn(s, local_req_text)
                self.assertNotIn(s, repr(prepared))

            # Cloud payloads via BOTH GeminiProvider and GroqProvider mocked SDK clients
            cloud_payload = build_prompt_payload(prof, q)
            self.assertFalse(requires_local_planning(cloud_payload))
            dummy_bp = json.dumps(_make_valid_blueprint_dict(list(df.columns)))
            settings = Settings(GEMINI_API_KEY="test-key", GROQ_API_KEY="test-key")

            gemini_client = MagicMock()
            gemini_resp = MagicMock()
            gemini_resp.parsed = None
            gemini_resp.text = dummy_bp
            gemini_client.models.generate_content.return_value = gemini_resp

            groq_client = MagicMock()
            groq_choice = MagicMock()
            groq_choice.message.content = dummy_bp
            groq_client.chat.completions.create.return_value = MagicMock(choices=[groq_choice])

            with (
                patch("backend.llm_service.genai.Client", return_value=gemini_client),
                patch("backend.llm_service.Groq", return_value=groq_client),
            ):
                GeminiProvider(settings).generate(cloud_payload)
                GroqProvider(settings).generate(cloud_payload)

            gemini_sent = str(gemini_client.models.generate_content.call_args.kwargs["contents"])
            groq_sent = json.dumps(groq_client.chat.completions.create.call_args.kwargs["messages"])
            for s in sentinels:
                self.assertNotIn(s, gemini_sent)
                self.assertNotIn(s, groq_sent)
            self.assertNotIn("local_evidence", gemini_sent)
            self.assertNotIn("local_evidence", groq_sent)

            # Legacy cloud privacy guard still blocks suspicious metadata
            q_sus = q.model_copy(update={"critical_rules_notes": f"Contact {SENTINEL_EMAIL}"})
            self.assertTrue(requires_local_planning(build_prompt_payload(prof, q_sus)))

            # Warning error & logs exclude all sentinels
            prof_warn = copy.deepcopy(prof)
            prof_warn["warnings"] = [SENTINEL_WARNING]
            exc_w, tb_w = self._capture_evidence_error(
                lambda: prepare_local_evidence(df, prof_warn, q, analytics=snap),
                "structure_warning",
            )
            combined = "\n".join([str(exc_w), repr(exc_w), tb_w, *records])
            for s in sentinels:
                self.assertNotIn(s, combined)
        finally:
            for logger in targets:
                logger.removeHandler(handler)


if __name__ == "__main__":
    unittest.main()
