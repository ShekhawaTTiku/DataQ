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
                # First failure preserved alongside accepted final status AND observed metrics
                self.assertEqual(draft.attempts.retry_count, 1)
                self.assertEqual(draft.attempts.first_attempt.status, "draft_rejected")
                self.assertEqual(draft.attempts.first_attempt.error_reason, "draft_rejected")
                self.assertEqual(draft.attempts.first_attempt.prompt_eval_count, 1110)
                self.assertEqual(draft.attempts.first_attempt.eval_count, 200)
                self.assertIs(draft.attempts.first_attempt.done, True)
                self.assertEqual(draft.attempts.first_attempt.done_reason, done_reason)
                self.assertEqual(draft.attempts.second_attempt.prompt_eval_count, 1250)  # type: ignore[union-attr]
                self.assertEqual(draft.attempts.second_attempt.eval_count, 450)  # type: ignore[union-attr]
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

    def test_second_attempt_non_draft_errors_fail_closed_with_no_third_call(self) -> None:
        df, prof, q = _sales_fixture()
        bp_partial = _good_sales_bp_dict(timeliness=15.0, include_status=False)
        cases: list[tuple[str, Callable[[dict[str, Any]], httpx.Response], str]] = [
            (
                "mismatched_model",
                lambda _b: _chat_ok("other-model:latest", json.dumps(_good_sales_bp_dict()), pec=1300, ec=400),
                "invalid_response",
            ),
            (
                "remote_host",
                lambda _b: httpx.Response(
                    200,
                    json={
                        "model": QWEN35_NAME,
                        "remote_host": f"https://remote.example/{SENTINEL_SECRET}",
                        "message": {"role": "assistant", "content": json.dumps(_good_sales_bp_dict())},
                        "done": True,
                        "done_reason": "stop",
                        "prompt_eval_count": 1300,
                        "eval_count": 400,
                    },
                ),
                "invalid_response",
            ),
            (
                "http_500",
                lambda _b: httpx.Response(500, json={"error": f"boom {SENTINEL_SECRET}"}),
                "invalid_response",
            ),
        ]
        for label, bad_step, expected_code in cases:
            with self.subTest(case=label):
                chats: list[dict[str, Any]] = []
                transport = _scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_partial), pec=1111, ec=333),
                        bad_step,
                    ],
                    captured_chats=chats,
                )
                with self.assertRaises(OfflinePlanError) as ctx:
                    plan_offline(df, prof, q, OllamaProvider(self.model, transport=transport))
                self.assertEqual(len(chats), 2)
                self.assertEqual(ctx.exception.code, expected_code)
                self.assertTrue(ctx.exception.baseline_recommended)
                self.assertEqual(ctx.exception.retry_count, 1)
                self.assertIsNotNone(ctx.exception.first_attempt)
                self.assertEqual(ctx.exception.first_attempt.prompt_eval_count, 1111)  # type: ignore[union-attr]
                self.assertEqual(ctx.exception.first_attempt.eval_count, 333)  # type: ignore[union-attr]
                self.assertIsNotNone(ctx.exception.second_attempt)
                self.assertEqual(ctx.exception.second_attempt.status, "error")  # type: ignore[union-attr]
                # Unverified/error responses must NOT attribute counts to the model
                self.assertIsNone(ctx.exception.second_attempt.prompt_eval_count)  # type: ignore[union-attr]
                self.assertIsNone(ctx.exception.second_attempt.eval_count)  # type: ignore[union-attr]
                self.assertIsNone(ctx.exception.second_attempt.done)  # type: ignore[union-attr]
                self.assertIsNone(ctx.exception.second_attempt.done_reason)  # type: ignore[union-attr]
                self.assertNotIn(SENTINEL_SECRET, str(ctx.exception) + repr(ctx.exception))

    def test_empty_stripped_draft_rejected_while_implicit_builtin_and_partial_preserved(self) -> None:
        # 1. One-column customer_email with unauthorized positive on both replies -> draft_exhausted
        df_email = pd.DataFrame({"customer_email": ["a@b.com", "c@d.com", "e@f.com"]}, dtype=object)
        prof_email = profile_dataframe(df_email, "email_only.csv", None)
        q_email = ContextQuestionnaire(
            business_domain="CRM",
            business_purpose="Check emails.",
            critical_rules_notes="Validate customer email.",
        )
        bp_pos_only = {
            "weights": {"completeness": 40, "uniqueness": 30, "validity": 30, "consistency": 0, "accuracy": 0, "timeliness": 0},
            "overall_strategy": "Try positive.",
            "dimension_rationales": {k: "Check." for k in ("completeness", "uniqueness", "validity", "consistency", "accuracy", "timeliness")},
            "suggested_rules": {
                "validity_checks": [{"column": "customer_email", "expected_format": "positive", "description": "wrong"}],
                "consistency_rules": [],
                "accuracy_rules": [],
            },
        }
        bp_empty_rules = {
            **bp_pos_only,
            "suggested_rules": {"validity_checks": [], "consistency_rules": [], "accuracy_rules": []},
        }
        for label, reply_bp in [("stripped_positive", bp_pos_only), ("complete_omission", bp_empty_rules)]:
            with self.subTest(case=label):
                chats: list[dict[str, Any]] = []
                transport = _scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b, rb=reply_bp: _chat_ok(QWEN35_NAME, json.dumps(rb), pec=900, ec=120),
                        lambda _b, rb=reply_bp: _chat_ok(QWEN35_NAME, json.dumps(rb), pec=920, ec=130),
                    ],
                    captured_chats=chats,
                )
                with self.assertRaises(OfflinePlanError) as ctx:
                    plan_offline(df_email, prof_email, q_email, OllamaProvider(self.model, transport=transport))
                self.assertEqual(len(chats), 2)
                self.assertEqual(ctx.exception.code, "draft_exhausted")
                self.assertTrue(ctx.exception.baseline_recommended)
                self.assertEqual(ctx.exception.retry_count, 1)
                self.assertIsNotNone(ctx.exception.first_attempt)
                self.assertIsNotNone(ctx.exception.second_attempt)
                self.assertFalse(ctx.exception.first_attempt.usable_after_verification)  # type: ignore[union-attr]
                self.assertFalse(ctx.exception.second_attempt.usable_after_verification)  # type: ignore[union-attr]

        # 2. Genuinely applicable implicit numeric check remains usable as partial draft
        df_imp = pd.DataFrame({"customer_email": ["a@b.com", "c@d.com"], "amount": ["10", "20"]}, dtype=object)
        prof_imp = profile_dataframe(df_imp, "imp.csv", None)
        q_imp = ContextQuestionnaire(business_domain="CRM", business_purpose="Check.", critical_rules_notes="Validate customer email.")
        draft_imp = plan_offline(
            df_imp,
            prof_imp,
            q_imp,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_pos_only)),
                        lambda _b: _chat_ok(QWEN35_NAME, "not json"),
                    ],
                ),
            ),
        )
        self.assertTrue(draft_imp.implicit_validity_active)
        self.assertEqual(draft_imp.attempts.final_status, "accepted_with_gaps")

        # 3. Genuinely applicable built-in primary key plan remains usable
        q_pk = ContextQuestionnaire(
            business_domain="CRM",
            business_purpose="Key check.",
            primary_key_column="customer_email",
            critical_rules_notes="Validate customer email.",
        )
        draft_pk = plan_offline(
            df_email,
            prof_email,
            q_pk,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_pos_only)),
                        lambda _b: _chat_ok(QWEN35_NAME, "not json"),
                    ],
                ),
            ),
        )
        self.assertTrue(any(c.status == "covered_builtin" for c in draft_pk.coverage))
        self.assertEqual(draft_pk.attempts.final_status, "accepted_with_gaps")

    def test_verified_draft_rejection_metrics_both_directions_absent_and_post_chat_identity(self) -> None:
        df, prof, q = _sales_fixture()
        bp_partial = _good_sales_bp_dict(timeliness=15.0, include_status=False)

        # Direction 1: malformed Attempt 1 (1222/444) -> valid Attempt 2 (1333/555)
        draft1 = plan_offline(
            df,
            prof,
            q,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b: _chat_ok(QWEN35_NAME, f'{{"bad":"{SENTINEL_SECRET}"', done_reason="stop", pec=1222, ec=444),
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(_good_sales_bp_dict()), pec=1333, ec=555),
                    ],
                ),
            ),
        )
        self.assertEqual(draft1.attempts.first_attempt.prompt_eval_count, 1222)
        self.assertEqual(draft1.attempts.first_attempt.eval_count, 444)
        self.assertIs(draft1.attempts.first_attempt.done, True)
        self.assertEqual(draft1.attempts.first_attempt.done_reason, "stop")
        self.assertEqual(draft1.attempts.second_attempt.prompt_eval_count, 1333)  # type: ignore[union-attr]
        self.assertEqual(draft1.attempts.second_attempt.eval_count, 555)  # type: ignore[union-attr]

        # Direction 2: partial Attempt 1 -> length-truncated Attempt 2 (with sentinel & absent/bad edge)
        draft2 = plan_offline(
            df,
            prof,
            q,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_partial), pec=1010, ec=222),
                        lambda _b: _chat_ok(QWEN35_NAME, f"{SENTINEL_SECRET} trunc", done_reason="length", pec=1401, ec=1400),
                    ],
                ),
            ),
        )
        self.assertEqual(draft2.attempts.second_attempt.status, "draft_rejected")  # type: ignore[union-attr]
        self.assertEqual(draft2.attempts.second_attempt.prompt_eval_count, 1401)  # type: ignore[union-attr]
        self.assertEqual(draft2.attempts.second_attempt.eval_count, 1400)  # type: ignore[union-attr]
        self.assertIs(draft2.attempts.second_attempt.done, True)  # type: ignore[union-attr]
        self.assertEqual(draft2.attempts.second_attempt.done_reason, "length")  # type: ignore[union-attr]
        self.assertNotIn(SENTINEL_SECRET, repr(draft2) + repr(draft2.attempts))

        # Both attempts fail draft_rejected -> both preserve observed counts (incl. absent eval_count & bool rejected)
        with self.assertRaises(OfflinePlanError) as ctx_both:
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
                            lambda _b: httpx.Response(
                                200,
                                json={
                                    "model": QWEN35_NAME,
                                    "message": {"role": "assistant", "content": "bad1"},
                                    "done": True,
                                    "done_reason": "stop",
                                    "prompt_eval_count": 1100,
                                },
                            ),
                            lambda _b: httpx.Response(
                                200,
                                json={
                                    "model": QWEN35_NAME,
                                    "message": {"role": "assistant", "content": "bad2"},
                                    "done": True,
                                    "done_reason": "length",
                                    "prompt_eval_count": True,
                                    "eval_count": -5,
                                },
                            ),
                        ],
                    ),
                ),
            )
        self.assertEqual(ctx_both.exception.first_attempt.prompt_eval_count, 1100)  # type: ignore[union-attr]
        self.assertIsNone(ctx_both.exception.first_attempt.eval_count)  # type: ignore[union-attr]
        self.assertIsNone(ctx_both.exception.second_attempt.prompt_eval_count)  # type: ignore[union-attr]
        self.assertIsNone(ctx_both.exception.second_attempt.eval_count)  # type: ignore[union-attr]
        self.assertEqual(ctx_both.exception.second_attempt.done_reason, "length")  # type: ignore[union-attr]

        # Post-chat digest drift invalidates metrics even on malformed draft
        with self.assertRaises(OfflinePlanError) as ctx_drift:
            plan_offline(
                df,
                prof,
                q,
                OllamaProvider(
                    self.model,
                    transport=_scripted_transport(
                        QWEN35_NAME,
                        QWEN35_DIGEST,
                        [lambda _b: _chat_ok(QWEN35_NAME, "bad", done_reason="stop", pec=1222, ec=444)],
                        digest_on_tag_call={2: "e" * 64},
                    ),
                ),
            )
        self.assertEqual(ctx_drift.exception.code, "model_changed")
        self.assertIsNone(ctx_drift.exception.first_attempt.prompt_eval_count)  # type: ignore[union-attr]
        self.assertIsNone(ctx_drift.exception.first_attempt.eval_count)  # type: ignore[union-attr]

    def test_no_retry_for_questionnaire_contradictions_and_retry_for_rounding_lost_freshness(self) -> None:
        df, prof, q = _sales_fixture()
        # Questionnaire conflict: 1 call only, zero retry even when model supplies both sides
        q_conf = ContextQuestionnaire(
            business_domain="Sales",
            business_purpose="Audit.",
            primary_key_column="order_id",
            date_column="order_date",
            freshness=FreshnessOptionEnum.thirty_days,
            critical_rules_notes="amount between 1 and 5. amount between 10 and 20.",
        )
        bp_conf = _good_sales_bp_dict(timeliness=15.0, include_status=False)
        bp_conf["suggested_rules"] = {
            "validity_checks": [],
            "consistency_rules": [],
            "accuracy_rules": [
                {"column": "amount", "rule_type": "range", "min_val": 1, "max_val": 5, "allowed_values": None, "description": "r1"},
                {"column": "amount", "rule_type": "range", "min_val": 10, "max_val": 20, "allowed_values": None, "description": "r2"},
            ],
        }
        chats_conf: list[dict[str, Any]] = []
        draft_conf = plan_offline(
            df,
            prof,
            q_conf,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_conf))],
                    captured_chats=chats_conf,
                ),
            ),
        )
        self.assertEqual(len(chats_conf), 1)
        self.assertEqual(draft_conf.attempts.retry_count, 0)
        self.assertEqual(draft_conf.suggested_rules.accuracy_rules, [])

        # Rounding-edge timeliness 0.00001 -> 0.0 triggers one retry for missing_freshness_priority
        bp_tiny_fresh = _good_sales_bp_dict(timeliness=0.00001, include_status=True)
        chats_fresh: list[dict[str, Any]] = []
        draft_fresh = plan_offline(
            df,
            prof,
            q,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_tiny_fresh)),
                        lambda _b: _chat_ok(QWEN35_NAME, json.dumps(_good_sales_bp_dict(timeliness=15.0, include_status=True))),
                    ],
                    captured_chats=chats_fresh,
                ),
            ),
        )
        self.assertEqual(len(chats_fresh), 2)
        self.assertIn("missing_freshness_priority", draft_fresh.attempts.correction_codes_sent)
        self.assertEqual(draft_fresh.weights.timeliness, 15.0)

    def test_conflicting_status_lists_and_opt_out_never_retry_on_text_only_frame(self) -> None:
        df_txt = pd.DataFrame(
            {
                "status": ["open", "closed", "pending", "shipped"],
                "kind": ["a", "b", "a", "b"],
            },
            dtype=object,
        )
        prof_txt = profile_dataframe(df_txt, "status_only.csv", None)
        base_weights = {"completeness": 40, "uniqueness": 30, "validity": 0, "consistency": 0, "accuracy": 30, "timeliness": 0}
        base_rats = {k: "Check." for k in ("completeness", "uniqueness", "validity", "consistency", "accuracy", "timeliness")}

        q_conf = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit text status.",
            critical_rules_notes="status must be open or closed. status must be pending or shipped.",
        )
        bp_first_only = {
            "weights": base_weights,
            "overall_strategy": "Use first status list.",
            "dimension_rationales": base_rats,
            "suggested_rules": {
                "validity_checks": [],
                "consistency_rules": [],
                "accuracy_rules": [
                    {
                        "column": "status",
                        "rule_type": "allowed_values",
                        "min_val": None,
                        "max_val": None,
                        "allowed_values": ["open", "closed"],
                        "description": "First alternative.",
                    }
                ],
            },
        }
        bp_both = {
            **bp_first_only,
            "suggested_rules": {
                "validity_checks": [],
                "consistency_rules": [],
                "accuracy_rules": [
                    {
                        "column": "status",
                        "rule_type": "allowed_values",
                        "min_val": None,
                        "max_val": None,
                        "allowed_values": ["open", "closed"],
                        "description": "First alternative.",
                    },
                    {
                        "column": "status",
                        "rule_type": "allowed_values",
                        "min_val": None,
                        "max_val": None,
                        "allowed_values": ["pending", "shipped"],
                        "description": "Second alternative.",
                    },
                ],
            },
        }

        # 1. Exact Round 2 repro: single conflicting alternative -> 1 call only, zero retry, explicit baseline error
        for label, payload, expect_contra_code in [
            ("one_alternative", bp_first_only, False),
            ("both_alternatives", bp_both, True),
        ]:
            with self.subTest(case=label):
                chats: list[dict[str, Any]] = []
                with self.assertRaises(OfflinePlanError) as ctx:
                    plan_offline(
                        df_txt,
                        prof_txt,
                        q_conf,
                        OllamaProvider(
                            self.model,
                            transport=_scripted_transport(
                                QWEN35_NAME,
                                QWEN35_DIGEST,
                                [lambda _b, pl=payload: _chat_ok(QWEN35_NAME, json.dumps(pl), pec=950, ec=210)],
                                captured_chats=chats,
                            ),
                        ),
                    )
                self.assertEqual(len(chats), 1)
                self.assertEqual(ctx.exception.code, "draft_exhausted")
                self.assertTrue(ctx.exception.baseline_recommended)
                self.assertEqual(ctx.exception.retry_count, 0)
                self.assertIsNone(ctx.exception.second_attempt)
                self.assertEqual(ctx.exception.correction_codes_sent, ())
                rec1 = ctx.exception.first_attempt
                assert rec1 is not None
                self.assertEqual(rec1.status, "accepted_with_gaps")
                self.assertIsNone(rec1.error_code)
                self.assertIsNone(rec1.error_reason)
                self.assertEqual(rec1.prompt_eval_count, 950)
                self.assertEqual(rec1.eval_count, 210)
                self.assertIs(rec1.done, True)
                self.assertEqual(rec1.done_reason, "stop")
                self.assertFalse(rec1.usable_after_verification)
                self.assertEqual(rec1.executable_covered_count, 0)
                self.assertEqual(rec1.executable_total_count, 0)
                if expect_contra_code:
                    self.assertIn("contradictory_rules", rec1.repair_codes)
                else:
                    self.assertEqual(rec1.repair_codes, ())

        # 2. Text-only opt-out leaving zero executable checks -> 1 call only, zero retry
        q_optout = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit text status.",
            critical_rules_notes="Do not validate status.",
        )
        chats_opt: list[dict[str, Any]] = []
        with self.assertRaises(OfflinePlanError) as ctx_opt:
            plan_offline(
                df_txt,
                prof_txt,
                q_optout,
                OllamaProvider(
                    self.model,
                    transport=_scripted_transport(
                        QWEN35_NAME,
                        QWEN35_DIGEST,
                        [lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_first_only), pec=940, ec=190)],
                        captured_chats=chats_opt,
                    ),
                ),
            )
        self.assertEqual(len(chats_opt), 1)
        self.assertEqual(ctx_opt.exception.code, "draft_exhausted")
        self.assertTrue(ctx_opt.exception.baseline_recommended)
        self.assertEqual(ctx_opt.exception.retry_count, 0)
        self.assertIsNone(ctx_opt.exception.second_attempt)

        # 3. Unaffected control: independent useful rule survives in 1 call with visible gaps
        q_ctrl = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit text status and kind.",
            critical_rules_notes="status must be open or closed. status must be pending or shipped. kind must be a or b.",
        )
        bp_ctrl = {
            **bp_first_only,
            "suggested_rules": {
                "validity_checks": [],
                "consistency_rules": [],
                "accuracy_rules": [
                    *bp_first_only["suggested_rules"]["accuracy_rules"],
                    {
                        "column": "kind",
                        "rule_type": "allowed_values",
                        "min_val": None,
                        "max_val": None,
                        "allowed_values": ["a", "b"],
                        "description": "Independent kind check.",
                    },
                ],
            },
        }
        chats_ctrl: list[dict[str, Any]] = []
        draft_ctrl = plan_offline(
            df_txt,
            prof_txt,
            q_ctrl,
            OllamaProvider(
                self.model,
                transport=_scripted_transport(
                    QWEN35_NAME,
                    QWEN35_DIGEST,
                    [lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_ctrl), pec=960, ec=240)],
                    captured_chats=chats_ctrl,
                ),
            ),
        )
        self.assertEqual(len(chats_ctrl), 1)
        self.assertEqual(draft_ctrl.attempts.retry_count, 0)
        self.assertEqual(draft_ctrl.attempts.final_status, "accepted_with_gaps")
        self.assertEqual([r.column for r in draft_ctrl.suggested_rules.accuracy_rules], ["kind"])
        self.assertTrue(any(e.reason_code == "contradictory_constraint" for e in draft_ctrl.excluded_rules))

        # 4. Genuine bad unrequested stripped draft (no business conflict/opt-out) still retries once
        q_empty = ContextQuestionnaire(business_domain="Ops", business_purpose="Audit text.")
        bp_unreq = {
            **bp_first_only,
            "suggested_rules": {
                "validity_checks": [],
                "consistency_rules": [],
                "accuracy_rules": [
                    {
                        "column": "kind",
                        "rule_type": "allowed_values",
                        "min_val": None,
                        "max_val": None,
                        "allowed_values": ["x", "y"],
                        "description": "Unrequested list.",
                    }
                ],
            },
        }
        chats_unreq: list[dict[str, Any]] = []
        with self.assertRaises(OfflinePlanError) as ctx_unreq:
            plan_offline(
                df_txt,
                prof_txt,
                q_empty,
                OllamaProvider(
                    self.model,
                    transport=_scripted_transport(
                        QWEN35_NAME,
                        QWEN35_DIGEST,
                        [
                            lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_unreq), pec=910, ec=150),
                            lambda _b: _chat_ok(QWEN35_NAME, json.dumps(bp_unreq), pec=920, ec=160),
                        ],
                        captured_chats=chats_unreq,
                    ),
                ),
            )
        self.assertEqual(len(chats_unreq), 2)
        self.assertEqual(ctx_unreq.exception.retry_count, 1)
        self.assertEqual(ctx_unreq.exception.correction_codes_sent, ("draft_rejected",))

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
