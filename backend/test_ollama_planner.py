"""End-to-end mocked tests for Wave 1D isolated offline planner and bounded correction."""

from __future__ import annotations

import copy
import json
import logging
import traceback
import unittest
from typing import Any, Callable
from unittest.mock import patch

import httpx
import pandas as pd

from backend.ollama_evidence import PreparedLocalEvidence, prepare_local_evidence
from backend.ollama_planner import (
    OfflinePlanDraft,
    OfflinePlanError,
    plan_offline,
)
from backend.ollama_prompt import (
    MAX_CORRECTION_CODES,
    MAX_CORRECTION_SYSTEM_BYTES,
    PROMPT_VERSION_1C,
    PROMPT_VERSION_1D_CORRECTION,
    build_offline_1c_system_prompt,
    build_offline_1d_correction_system_prompt,
)
from backend.ollama_provider import LocalModel, OllamaError, OllamaProvider
from backend.profiler import profile_dataframe
from backend.schemas import ContextQuestionnaire, FreshnessOptionEnum

QWEN35_NAME = "qwen3.5:4b-q4_K_M"
QWEN35_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
SENTINEL_SECRET = "SENTINEL_PRIVATE_PLANNER_9911"
SENTINEL_WARNING = "SENTINEL_WARNING_HDR_8822"


def _sales_fixture() -> tuple[pd.DataFrame, dict[str, Any], ContextQuestionnaire]:
    df = pd.DataFrame(
        {
            "order_id": ["001", "002", "003", "004", "005", "006"],
            "order_date": ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"],
            "ship_date": ["2026-12-02", "2026-12-01", "2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07"],
            "amount": ["10", "20", "30", "40", "50", "60"],
            "customer_email": ["a@b.com", "c@d.com", "e@f.com", "g@h.com", "i@j.com", "k@l.com"],
            "status": ["completed", "pending", "shipped", "cancelled", "completed", "pending"],
        },
        dtype=object,
    )
    prof = profile_dataframe(df, "sales_syn.csv", None)
    q = ContextQuestionnaire(
        business_domain="Sales / CRM",
        business_purpose="Audit sales orders.",
        primary_key_column="order_id",
        date_column="order_date",
        freshness=FreshnessOptionEnum.thirty_days,
        critical_rules_notes=(
            "Amount must be positive. Validate customer email and order date. "
            "Shipping must be on or after the order date. "
            "Status must be completed, pending, shipped or cancelled."
        ),
    )
    return df, prof, q


def _good_sales_bp_dict(*, timeliness: float = 15.0, include_status: bool = True) -> dict[str, Any]:
    acc = (
        [
            {
                "column": "status",
                "rule_type": "allowed_values",
                "min_val": None,
                "max_val": None,
                "allowed_values": ["completed", "pending", "shipped", "cancelled"],
                "description": "Allowed statuses.",
            }
        ]
        if include_status
        else []
    )
    rem = 100.0 - timeliness
    return {
        "weights": {
            "completeness": round(rem * 0.25, 2),
            "uniqueness": round(rem * 0.20, 2),
            "validity": round(rem * 0.20, 2),
            "consistency": round(rem * 0.20, 2),
            "accuracy": round(rem - round(rem * 0.25, 2) - round(rem * 0.20, 2) * 3, 2) if include_status else 0.0,
            "timeliness": timeliness,
        },
        "overall_strategy": "Audit explicit sales rules and freshness.",
        "dimension_rationales": {
            "completeness": "Checks all cells.",
            "uniqueness": "Checks order_id.",
            "validity": "Checks amount, email, order_date.",
            "consistency": "Checks ship_date >= order_date.",
            "accuracy": "Checks allowed status values." if include_status else "No accuracy rules.",
            "timeliness": "Checks 30-day order_date freshness.",
        },
        "suggested_rules": {
            "validity_checks": [
                {"column": "amount", "expected_format": "positive", "description": "Positive amount."},
                {"column": "customer_email", "expected_format": "email", "description": "Valid email."},
                {"column": "order_date", "expected_format": "datetime", "description": "Valid date."},
            ],
            "consistency_rules": [
                {"left_col": "ship_date", "operator": ">=", "right_col": "order_date", "description": "Ship after order."}
            ],
            "accuracy_rules": acc,
        },
    }


def _scripted_transport(
    model_name: str,
    digest: str,
    chat_steps: list[Callable[[dict[str, Any]], httpx.Response]],
    *,
    captured_chats: list[dict[str, Any]] | None = None,
    captured_paths: list[tuple[str, str]] | None = None,
    digest_on_tag_call: dict[int, str] | None = None,
    cloud_disabled: bool = True,
) -> httpx.MockTransport:
    chat_idx = 0
    tag_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal chat_idx, tag_idx
        if captured_paths is not None:
            captured_paths.append((request.method, request.url.path))
        if request.url.path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": cloud_disabled}})
        if request.url.path == "/api/tags":
            tag_idx += 1
            d = (digest_on_tag_call or {}).get(tag_idx, digest)
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": model_name,
                            "model": model_name,
                            "digest": d,
                            "size": 1000,
                            "details": {"format": "gguf", "family": "qwen35"},
                            "capabilities": ["completion"],
                        }
                    ]
                },
            )
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "details": {"format": "gguf", "family": "qwen35"},
                    "model_info": {"general.architecture": "qwen35", "general.parameter_count": 4000000000},
                    "capabilities": ["completion"],
                },
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            if captured_chats is not None:
                captured_chats.append(body)
            step = chat_steps[min(chat_idx, len(chat_steps) - 1)]
            chat_idx += 1
            return step(body)
        return httpx.Response(404, json={"error": "unexpected"})

    return httpx.MockTransport(handler)


def _chat_ok(model_name: str, content: str, *, done_reason: str = "stop", pec: int = 1100, ec: int = 400) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": model_name,
            "message": {"role": "assistant", "content": content},
            "done": True,
            "done_reason": done_reason,
            "prompt_eval_count": pec,
            "eval_count": ec,
        },
    )


class TestOllamaPlanner(unittest.TestCase):
    def setUp(self) -> None:
        self._net = patch("socket.create_connection", side_effect=AssertionError("socket blocked"))
        self._http = patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError("real HTTP blocked"))
        self._genai = patch("google.genai.Client", side_effect=AssertionError("genai blocked"))
        self._groq = patch("groq.Groq", side_effect=AssertionError("groq blocked"))
        self._score = patch("backend.scoring.run_deterministic_scoring", side_effect=AssertionError("must not score"))
        for p in (self._net, self._http, self._genai, self._groq, self._score):
            p.start()
            self.addCleanup(p.stop)
        self.model = LocalModel(name=QWEN35_NAME, digest=QWEN35_DIGEST)

    def test_correction_prompt_validation_and_budget(self) -> None:
        p = build_offline_1d_correction_system_prompt(["draft_rejected", "missing_accuracy_list", "draft_rejected"])
        self.assertIn(PROMPT_VERSION_1D_CORRECTION, p)
        self.assertIn("draft_rejected,missing_accuracy_list", p)
        self.assertLessEqual(len(p.encode("utf-8")), MAX_CORRECTION_SYSTEM_BYTES)

        for bad in ([], "draft_rejected", b"draft_rejected", ["free form text"], [SENTINEL_SECRET], [123], ["draft_rejected"] * 20):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    build_offline_1d_correction_system_prompt(bad)  # type: ignore[arg-type]

        # Direct provider call rejects invalid codes before lock or transport
        df, prof, q = _sales_fixture()
        prepared = prepare_local_evidence(df, prof, q)
        paths: list[tuple[str, str]] = []
        provider = OllamaProvider(self.model, transport=_scripted_transport(QWEN35_NAME, QWEN35_DIGEST, [], captured_paths=paths))
        with self.assertRaises(OllamaError) as ctx:
            provider.generate_correction_with_evidence(prepared, [SENTINEL_SECRET])
        self.assertEqual(ctx.exception.code, "invalid_response")
        self.assertIsNone(ctx.exception.reason)
        self.assertEqual(paths, [])
        self.assertNotIn(SENTINEL_SECRET, str(ctx.exception))

    def test_zero_calls_on_structural_warning_invalid_profile_over_budget_and_bad_provider(self) -> None:
        df, prof, q = _sales_fixture()
        paths: list[tuple[str, str]] = []
        provider = OllamaProvider(self.model, transport=_scripted_transport(QWEN35_NAME, QWEN35_DIGEST, [], captured_paths=paths))

        # Structural warning
        prof_w = copy.deepcopy(prof)
        prof_w["warnings"] = [f"Header shift {SENTINEL_WARNING}"]
        with self.assertRaises(OfflinePlanError) as ctx_w:
            plan_offline(df, prof_w, q, provider)
        self.assertEqual(ctx_w.exception.code, "structure_warning")
        self.assertTrue(ctx_w.exception.baseline_recommended)
        self.assertEqual(paths, [])
        self.assertNotIn(SENTINEL_WARNING, str(ctx_w.exception) + repr(ctx_w.exception))

        # Over-budget aligned wide sheet
        df_wide = pd.DataFrame({f"Very_Long_Aligned_Field_Name_{i:03d}": ["1", "2", "3", "4", "5"] for i in range(60)}, dtype=object)
        prof_wide = profile_dataframe(df_wide, "wide.csv", None)
        q_wide = ContextQuestionnaire(business_domain="Ops", business_purpose="Audit wide.")
        with self.assertRaises(OfflinePlanError) as ctx_b:
            plan_offline(df_wide, prof_wide, q_wide, provider)
        self.assertEqual(ctx_b.exception.code, "budget_exceeded")
        self.assertTrue(ctx_b.exception.baseline_recommended)
        self.assertEqual(paths, [])

        # Invalid provider
        with self.assertRaises(OfflinePlanError) as ctx_p:
            plan_offline(df, prof, q, object())  # type: ignore[arg-type]
        self.assertEqual(ctx_p.exception.code, "invalid_provider")
        self.assertEqual(paths, [])

    def test_clean_success_single_call_provenance_and_safe_repr(self) -> None:
        df, prof, q = _sales_fixture()
        chats: list[dict[str, Any]] = []
        transport = _scripted_transport(
            QWEN35_NAME,
            QWEN35_DIGEST,
            [lambda _b: _chat_ok(QWEN35_NAME, json.dumps(_good_sales_bp_dict()), pec=1150, ec=500)],
            captured_chats=chats,
        )
        draft = plan_offline(df, prof, q, OllamaProvider(self.model, transport=transport))
        self.assertIsInstance(draft, OfflinePlanDraft)
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["messages"][0]["content"], build_offline_1c_system_prompt())
        self.assertEqual(draft.attempts.retry_count, 0)
        self.assertEqual(draft.attempts.used_attempt, 1)
        self.assertEqual(draft.attempts.final_status, "accepted")
        self.assertEqual(draft.attempts.first_attempt.prompt_eval_count, 1150)
        self.assertEqual(draft.attempts.first_attempt.eval_count, 500)
        self.assertEqual(draft.attempts.first_attempt.done_reason, "stop")
        self.assertIsNone(draft.attempts.second_attempt)
        self.assertEqual(draft.provenance.model_name, QWEN35_NAME)
        self.assertEqual(draft.provenance.model_digest, QWEN35_DIGEST)
        self.assertEqual(draft.provenance.prompt_version, PROMPT_VERSION_1C)
        self.assertIsNone(draft.provenance.correction_prompt_version)
        self.assertEqual(draft.provenance.settings["num_ctx"], 4096)
        self.assertEqual(draft.provenance.settings["num_predict"], 1400)
        # Safe repr excludes untrusted text
        self.assertNotIn("a@b.com", repr(draft))
        self.assertNotIn("Audit explicit sales rules", repr(draft))

    def test_no_retry_on_transport_timeout_cloud_enabled_identity_change_or_envelope(self) -> None:
        df, prof, q = _sales_fixture()

        def fail_timeout(_b: dict[str, Any]) -> httpx.Response:
            raise httpx.ReadTimeout(f"timeout {SENTINEL_SECRET}")

        cases = [
            ("timeout", lambda cc: _scripted_transport(QWEN35_NAME, QWEN35_DIGEST, [fail_timeout], captured_chats=cc), "timeout"),
            ("cloud_enabled", lambda cc: _scripted_transport(QWEN35_NAME, QWEN35_DIGEST, [], captured_chats=cc, cloud_disabled=False), "unsafe_runtime"),
            ("model_changed_pre", lambda cc: _scripted_transport(QWEN35_NAME, QWEN35_DIGEST, [], captured_chats=cc, digest_on_tag_call={1: "a" * 64}), "model_changed"),
            ("envelope_bad_role", lambda cc: _scripted_transport(QWEN35_NAME, QWEN35_DIGEST, [lambda _b: httpx.Response(200, json={"model": QWEN35_NAME, "message": {"role": "user", "content": "{}"}, "done": True, "done_reason": "stop"})], captured_chats=cc), "invalid_response"),
        ]
        for label, tr_factory, expected_code in cases:
            with self.subTest(case=label):
                chats: list[dict[str, Any]] = []
                wrapped = tr_factory(chats)
                with self.assertRaises(OfflinePlanError) as ctx:
                    plan_offline(df, prof, q, OllamaProvider(self.model, transport=wrapped))
                self.assertEqual(ctx.exception.code, expected_code)
                self.assertEqual(ctx.exception.retry_count, 0)
                self.assertLessEqual(len(chats), 1)
                self.assertNotIn(SENTINEL_SECRET, str(ctx.exception) + repr(ctx.exception))

    def test_strict_malformed_json_rejected_and_successful_single_retry_preserves_first_failure(self) -> None:
        df, prof, q = _sales_fixture()
        # Attempt 1: duplicate JSON keys (contains sentinel that must NOT replay in Attempt 2!)
        bad_payloads = [
            ("dup_key", f'{{"overall_strategy":"{SENTINEL_SECRET}","overall_strategy":"dup"}}', "stop"),
            ("nonfinite", '{"weights":{"completeness":NaN}}', "stop"),
            ("truncated", '{"weights":{"completeness":20', "length"),
            ("bool_weight", json.dumps({**_good_sales_bp_dict(), "weights": {**_good_sales_bp_dict()["weights"], "completeness": True}}), "stop"),
            ("bad_enum", json.dumps({**_good_sales_bp_dict(), "suggested_rules": {"validity_checks": [{"column": "amount", "expected_format": "magic_fmt", "description": "x"}], "consistency_rules": [], "accuracy_rules": []}}), "stop"),
            ("unknown_col", json.dumps({**_good_sales_bp_dict(), "suggested_rules": {"validity_checks": [{"column": "missing_col", "expected_format": "positive", "description": "x"}], "consistency_rules": [], "accuracy_rules": []}}), "stop"),
            ("huge_weight", json.dumps({**_good_sales_bp_dict(), "weights": {**_good_sales_bp_dict()["weights"], "completeness": 10**400}}), "stop"),
        ]
        for label, bad_content, done_reason in bad_payloads:
            with self.subTest(bad=label):
                chats: list[dict[str, Any]] = []
                transport = _scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b, c=bad_content, dr=done_reason: _chat_ok(QWEN35_NAME, c, done_reason=dr, pec=1110, ec=200),
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(_good_sales_bp_dict()), pec=1250, ec=450),
                    ],
                    captured_chats=chats,
                )
                draft = plan_offline(df, prof, q, OllamaProvider(self.model, transport=transport))
                self.assertEqual(len(chats), 2)
                # Identical unchanged prepared user evidence on both attempts
                self.assertEqual(chats[0]["messages"][1]["content"], chats[1]["messages"][1]["content"])
                # No raw answer replay or sentinel leakage in correction prompt
                self.assertNotIn(SENTINEL_SECRET, chats[1]["messages"][0]["content"])
                self.assertIn(PROMPT_VERSION_1D_CORRECTION, chats[1]["messages"][0]["content"])
                # First failure preserved alongside accepted final status
                self.assertEqual(draft.attempts.retry_count, 1)
                self.assertEqual(draft.attempts.first_attempt.status, "draft_rejected")
                self.assertEqual(draft.attempts.first_attempt.error_reason, "draft_rejected")
                self.assertEqual(draft.attempts.used_attempt, 2)
                self.assertEqual(draft.attempts.final_status, "accepted_after_retry")
                self.assertEqual(draft.attempts.correction_codes_sent, ("draft_rejected",))
                self.assertEqual(draft.provenance.correction_prompt_version, PROMPT_VERSION_1D_CORRECTION)

    def test_repairable_omission_retry_and_usable_partial_draft_with_gaps(self) -> None:
        df, prof, q = _sales_fixture()
        # Attempt 1 omits status list and sets timeliness=0 (usable draft, repairable omissions)
        bp_partial = _good_sales_bp_dict(timeliness=0.0, include_status=False)
        chats_ok: list[dict[str, Any]] = []
        draft_fixed = plan_offline(
            df,
            prof,
            q,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_partial)),
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(_good_sales_bp_dict())),
                    ],
                    captured_chats=chats_ok,
                ),
            ),
        )
        self.assertEqual(len(chats_ok), 2)
        self.assertIn("missing_accuracy_list", draft_fixed.attempts.correction_codes_sent)
        self.assertIn("missing_freshness_priority", draft_fixed.attempts.correction_codes_sent)
        self.assertEqual(draft_fixed.attempts.final_status, "accepted_after_retry")
        self.assertEqual(draft_fixed.attempts.used_attempt, 2)

        # If Attempt 2 is rejected, retain Attempt 1's usable partial draft with explicit gaps
        draft_partial = plan_offline(
            df,
            prof,
            q,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_partial)),
                        lambda _b: _chat_ok(QWEN35_NAME, "not json"),
                    ],
                ),
            ),
        )
        self.assertEqual(draft_partial.attempts.retry_count, 1)
        self.assertEqual(draft_partial.attempts.used_attempt, 1)
        self.assertEqual(draft_partial.attempts.final_status, "accepted_with_gaps")
        self.assertEqual(draft_partial.attempts.second_attempt.status, "draft_rejected")  # type: ignore[union-attr]
        self.assertTrue(any(i.code == "uncovered_requirement" for i in draft_partial.unresolved_issues))

    def test_exhausted_invalid_attempts_offer_baseline_and_preserve_both_failures(self) -> None:
        df, prof, q = _sales_fixture()
        chats: list[dict[str, Any]] = []
        with self.assertRaises(OfflinePlanError) as ctx:
            plan_offline(
                df,
                prof,
                q,
                OllamaProvider(
                    self.model,
                    transport=_scripted_transport(
                        QWEN35_NAME,
                        QWEN35_DIGEST,
                        [
                            lambda _b: _chat_ok(QWEN35_NAME, "bad1"),
                            lambda _b: _chat_ok(QWEN35_NAME, "bad2"),
                        ],
                        captured_chats=chats,
                    ),
                ),
            )
        self.assertEqual(len(chats), 2)
        self.assertEqual(ctx.exception.code, "draft_exhausted")
        self.assertTrue(ctx.exception.baseline_recommended)
        self.assertEqual(ctx.exception.retry_count, 1)
        self.assertIsNotNone(ctx.exception.first_attempt)
        self.assertIsNotNone(ctx.exception.second_attempt)
        self.assertEqual(ctx.exception.first_attempt.status, "draft_rejected")  # type: ignore[union-attr]
        self.assertEqual(ctx.exception.second_attempt.status, "draft_rejected")  # type: ignore[union-attr]
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

    def test_model_changed_during_retry_fails_closed_even_when_attempt1_usable(self) -> None:
        df, prof, q = _sales_fixture()
        bp_partial = _good_sales_bp_dict(timeliness=0.0, include_status=False)
        # Attempt 1 uses tag calls 1 & 2 (ok); Attempt 2 pre-chat tag call 3 returns drifted digest
        transport = _scripted_transport(
            QWEN35_NAME,
            QWEN35_DIGEST,
            [
                lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_partial)),
                lambda _b: _chat_ok(QWEN35_NAME, json.dumps(_good_sales_bp_dict())),
            ],
            digest_on_tag_call={3: "f" * 64},
        )
        with self.assertRaises(OfflinePlanError) as ctx:
            plan_offline(df, prof, q, OllamaProvider(self.model, transport=transport))
        self.assertEqual(ctx.exception.code, "model_changed")
        self.assertTrue(ctx.exception.baseline_recommended)
        self.assertIsNotNone(ctx.exception.first_attempt)
        self.assertIsNotNone(ctx.exception.second_attempt)

    def test_sentinel_privacy_in_logs_and_errors(self) -> None:
        df, prof, q = _sales_fixture()
        records: list[str] = []

        class _Cap(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(self.format(record))

        handler = _Cap()
        targets = [logging.getLogger("backend"), logging.getLogger("httpx"), logging.getLogger("httpcore"), logging.getLogger()]
        for lg in targets:
            lg.addHandler(handler)
        try:
            def boom(_b: dict[str, Any]) -> httpx.Response:
                raise httpx.ConnectError(f"leak {SENTINEL_SECRET}")

            try:
                plan_offline(df, prof, q, OllamaProvider(self.model, transport=_scripted_transport(QWEN35_NAME, QWEN35_DIGEST, [boom])))
                self.fail("Expected OfflinePlanError")
            except OfflinePlanError as exc:
                tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
                combined = "\n".join([str(exc), repr(exc), tb, *records])
                self.assertNotIn(SENTINEL_SECRET, combined)
        finally:
            for lg in targets:
                lg.removeHandler(handler)


if __name__ == "__main__":
    unittest.main()
