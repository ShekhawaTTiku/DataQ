"""Synthetic unit and integration tests for Wave 1 Offline AI planning reliability.

Covers deterministic technical validity coverage, scorer resolve_validity_checks
interaction and 12-rule cap, conservative email pattern threshold, comparison
direction diagnostics, grounded numerical explanations and descriptions,
weight redistribution, coverage/unavailable/zero-eligible warnings, and
end-to-end isolated API, preview, revision, approval, replay, and export safety.
"""

from __future__ import annotations

import copy
import io
import json
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

import pandas as pd
from openpyxl import load_workbook
from pypdf import PdfReader

from backend.ollama_preview import preview_rule
from backend.ollama_requirements import extract_requirements
from backend.ollama_verification import (
    MAX_SUGGESTED_RULES,
    reverify_draft,
    verify_blueprint,
)
from backend.profiler import profile_dataframe
from backend.schemas import (
    AccuracyRule,
    AccuracyRuleLLM,
    AccuracyRuleTypeEnum,
    BlueprintLLMOutput,
    ComparisonOperatorEnum,
    ConsistencyRule,
    ConsistencyRuleLLM,
    ContextQuestionnaire,
    DimensionRationales,
    DimensionWeights,
    FreshnessOptionEnum,
    SuggestedRules,
    SuggestedRulesLLM,
    ValidityFormatEnum,
    ValidityRule,
    ValidityRuleLLM,
)
from backend.scoring import resolve_validity_checks, run_deterministic_scoring

PINNED_NAME = "qwen3.5:4b-q4_K_M"
PINNED_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
FROZEN_NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
SENTINEL_PROSE = "SENTINEL_MODEL_PROSE_9876"


def _helpers():
    from backend import test_ollama_demo_api as api_tests

    return api_tests


def _make_bp_dict(
    *,
    weights: dict[str, float] | None = None,
    validity: list[dict[str, Any]] | None = None,
    consistency: list[dict[str, Any]] | None = None,
    accuracy: list[dict[str, Any]] | None = None,
    strategy: str = f"Model claims 99.42% valid {SENTINEL_PROSE}",
    rationales: dict[str, str] | None = None,
) -> dict[str, Any]:
    w = weights or {
        "completeness": 35.0,
        "uniqueness": 25.0,
        "validity": 25.0,
        "timeliness": 0.0,
        "consistency": 10.0,
        "accuracy": 5.0,
    }
    r = rationales or {
        k: f"Fake model rationale 12.34% {SENTINEL_PROSE}"
        for k in ("completeness", "uniqueness", "validity", "timeliness", "consistency", "accuracy")
    }
    return {
        "weights": w,
        "overall_strategy": strategy,
        "dimension_rationales": r,
        "suggested_rules": {
            "validity_checks": validity or [],
            "consistency_rules": consistency or [],
            "accuracy_rules": accuracy or [],
        },
    }


def _sparse_frame_and_context() -> tuple[pd.DataFrame, dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Sparse 7-supported-column synthetic fixture (numeric, date, email-like, boolean)."""
    df = pd.DataFrame(
        {
            "rec_code": ["K1", "K2", "K3", "K4", "K5", "K6"],
            "metric_a": ["10", "20", "30", "40", "50", "60"],
            "metric_b": ["5", "10", "15", "20", "25", "30"],
            "metric_c": ["1", "2", "3", "4", "5", "6"],
            "opened_on": ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05", "2026-01-06"],
            "closed_on": ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09", "2026-01-10"],
            "kontakt_x9": [
                "u1@example.org",
                "u2@example.org",
                "u3@example.org",
                "u4@example.org",
                "u5@example.org",
                "u6@example.org",
            ],
            "is_active": ["true", "false", "true", "false", "true", "false"],
        },
        dtype=object,
    )
    prof = profile_dataframe(df, "sparse.csv", None)
    ctx = {
        "business_domain": "Operations",
        "business_purpose": "Audit sparse records.",
        "primary_key_column": "rec_code",
        "date_column": None,
        "freshness": "historical",
        "critical_rules_notes": None,
    }
    bp = _make_bp_dict(
        weights={
            "completeness": 35.0,
            "uniqueness": 25.0,
            "validity": 25.0,
            "timeliness": 0.0,
            "consistency": 10.0,
            "accuracy": 5.0,
        },
        validity=[
            {"column": "metric_a", "expected_format": "numeric", "description": f"Fake num {SENTINEL_PROSE}"},
            {"column": "metric_b", "expected_format": "numeric", "description": f"Fake num2 {SENTINEL_PROSE}"},
            {"column": "opened_on", "expected_format": "datetime", "description": f"Fake dt {SENTINEL_PROSE}"},
        ],
        consistency=[
            {
                "left_col": "closed_on",
                "operator": "<=",
                "right_col": "opened_on",
                "description": f"Inverted unrequested {SENTINEL_PROSE}",
            }
        ],
        accuracy=[],
    )
    return df, prof, ctx, bp


def _df_to_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8")


def _planner_provider_cls():
    """Return the exact provider class bound in ollama_planner (immune to sibling reload tests)."""
    from backend import ollama_planner

    provider_cls = ollama_planner.OllamaProvider
    model_cls = ollama_planner.OllamaProvider.__init__.__globals__["LocalModel"]
    return provider_cls, model_cls


def _run_api_offline(client, csv_bytes: bytes, ctx: dict[str, Any], bp_dict: dict[str, Any]):
    h = _helpers()
    from backend import ollama_demo

    provider_cls, model_cls = _planner_provider_cls()
    up = h._upload_csv(client, csv_bytes, name="syn.csv")
    transport, calls = h._make_transport([lambda _b: h._chat_ok(bp_dict)])
    provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
    with patch.object(ollama_demo, "build_provider", return_value=provider):
        resp = client.post(
            f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
            json=ctx,
        )
    return up, resp, calls


class TestWave1SparseProposalAPI(unittest.TestCase):
    def test_sparse_proposal_completion_weights_direction_and_sanitized_prose(self):
        h = _helpers()
        df, _prof, ctx, bp_dict = _sparse_frame_and_context()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, tmp):
            from backend import ollama_demo
            from backend.database import Blueprint
            from backend.scoring import run_deterministic_scoring as real_score

            up, resp, calls = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp_dict)
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 1, "No spurious retry on sparse proposal")

            body = resp.json()
            rev = body["offline_review"]

            # 1. Exact 7 distinct technical checks (3 proposed + 4 DataQ-derived), 0 consistency/accuracy
            val_checks = body["suggested_rules"]["validity_checks"]
            self.assertEqual(len(val_checks), 7)
            self.assertEqual(len({(r["column"], r["expected_format"]) for r in val_checks}), 7)
            self.assertEqual(
                {(r["column"], r["expected_format"]) for r in val_checks},
                {
                    ("metric_a", "numeric"),
                    ("metric_b", "numeric"),
                    ("metric_c", "numeric"),
                    ("opened_on", "datetime"),
                    ("closed_on", "datetime"),
                    ("kontakt_x9", "email"),
                    ("is_active", "boolean"),
                },
            )
            self.assertEqual(body["suggested_rules"]["consistency_rules"], [])
            self.assertEqual(body["suggested_rules"]["accuracy_rules"], [])
            self.assertEqual(rev["executable_covered_count"], 0)
            self.assertEqual(rev["executable_total_count"], 0)

            # 4 attributable DataQ-derived additions in initial_corrections tied to real rule IDs
            derived = [c for c in rev["initial_corrections"] if c["action"] == "derived_technical_check"]
            self.assertEqual(len(derived), 4)
            derived_ids = {c["rule_id"] for c in derived}
            self.assertTrue(derived_ids.issubset({r["id"] for r in val_checks}))
            self.assertEqual(
                {r["column"] for r in val_checks if r["id"] in derived_ids},
                {"metric_c", "closed_on", "kontakt_x9", "is_active"},
            )
            self.assertEqual(rev["attempts"]["final_status"], "accepted_with_corrections")
            self.assertEqual(rev["attempts"]["retry_count"], 0)

            # No duplicated weight adjustment records
            norm_corr = [c for c in rev["initial_corrections"] if c["action"] == "normalized_weight"]
            self.assertEqual(len({c["dimension"] for c in norm_corr}), len(norm_corr))

            # 2. Initial vs current weight reports
            iwr = rev["initial_weight_report"]
            self.assertIsNotNone(iwr)
            self.assertEqual(iwr["raw_total"], 100.0)
            self.assertEqual(iwr["na_raw_weight"], 15.0)
            self.assertEqual(iwr["na_weight_share_pct"], 15.0)
            self.assertEqual(iwr["usable_weight_sum"], 85.0)
            self.assertEqual(set(iwr["unavailable_dimensions"]), {"timeliness", "consistency", "accuracy"})
            self.assertEqual(
                iwr["normalized_weights"],
                {
                    "completeness": 41.18,
                    "uniqueness": 29.41,
                    "validity": 29.41,
                    "timeliness": 0.0,
                    "consistency": 0.0,
                    "accuracy": 0.0,
                },
            )
            self.assertEqual(body["weights"], iwr["normalized_weights"])
            cur_wr = rev["weight_report"]
            self.assertEqual(cur_wr["na_raw_weight"], 0.0)
            self.assertEqual(cur_wr["na_weight_share_pct"], 0.0)
            self.assertEqual(cur_wr["usable_weight_sum"], 100.0)

            # Weight correction messages use pt for raw values and % only for normalized values
            rem_corr = [c for c in rev["initial_corrections"] if c["action"] == "removed_unavailable_weight"]
            self.assertTrue(all("pt raw weight" in c["message"] and "%" not in c["message"] for c in rem_corr))
            self.assertTrue(all("pt raw to " in c["message"] and "% normalized" in c["message"] for c in norm_corr))

            # 3. Excluded unrequested inverted comparison retains reason, operator, and both direction counts
            self.assertEqual(len(rev["excluded_rules"]), 1)
            ex = rev["excluded_rules"][0]
            self.assertEqual(ex["reason_code"], "unrequested_consistency")
            self.assertIn("<=", ex["message"])
            self.assertIn(">=", ex["message"])
            self.assertIn("0/6", ex["message"])
            self.assertIn("6/6", ex["message"])
            self.assertIn("Direction warning:", ex["message"])

            # 4. Sentinel model prose completely absent from API response and saved DB row
            self.assertNotIn(SENTINEL_PROSE, json.dumps(body))
            self.assertNotIn("99.42%", json.dumps(body))
            self.assertNotIn("12.34%", json.dumps(body))
            with factory() as db:
                bp_row = db.get(Blueprint, body["blueprint_id"])
                self.assertNotIn(SENTINEL_PROSE, bp_row.rationale_json)
                self.assertNotIn(SENTINEL_PROSE, bp_row.rules_json)

            # 5. Grounded prose names actual counts and caveats
            self.assertIn("Initial draft", body["overall_strategy"])
            self.assertIn("6/6", body["dimension_rationales"]["uniqueness"])
            self.assertIn("conditional", body["dimension_rationales"]["completeness"].lower())

            # 6. Renamed and reordered columns produce semantically equivalent checks & weights
            renamed_df = df[
                ["is_active", "kontakt_x9", "closed_on", "metric_c", "opened_on", "metric_b", "metric_a", "rec_code"]
            ].rename(
                columns={
                    "rec_code": "col_pk",
                    "metric_a": "col_n1",
                    "metric_b": "col_n2",
                    "metric_c": "col_n3",
                    "opened_on": "col_d1",
                    "closed_on": "col_d2",
                    "kontakt_x9": "col_e1",
                    "is_active": "col_b1",
                }
            )
            ren_ctx = {**ctx, "primary_key_column": "col_pk"}
            ren_bp = copy.deepcopy(bp_dict)
            ren_bp["suggested_rules"]["validity_checks"] = [
                {"column": "col_n1", "expected_format": "numeric", "description": "x"},
                {"column": "col_n2", "expected_format": "numeric", "description": "y"},
                {"column": "col_d1", "expected_format": "datetime", "description": "z"},
            ]
            ren_bp["suggested_rules"]["consistency_rules"] = [
                {"left_col": "col_d2", "operator": "<=", "right_col": "col_d1", "description": "rev"}
            ]
            _up2, resp2, calls2 = _run_api_offline(client, _df_to_csv_bytes(renamed_df), ren_ctx, ren_bp)
            self.assertEqual(resp2.status_code, 200, resp2.text)
            self.assertEqual([p for _, p, _ in calls2].count("/api/chat"), 1)
            body2 = resp2.json()
            inv_map = {
                "col_pk": "rec_code",
                "col_n1": "metric_a",
                "col_n2": "metric_b",
                "col_n3": "metric_c",
                "col_d1": "opened_on",
                "col_d2": "closed_on",
                "col_e1": "kontakt_x9",
                "col_b1": "is_active",
            }
            self.assertEqual(
                {(inv_map[r["column"]], r["expected_format"]) for r in body2["suggested_rules"]["validity_checks"]},
                {(r["column"], r["expected_format"]) for r in val_checks},
            )
            self.assertEqual(body2["weights"], body["weights"])

            # 7. Preview, revision adding a range/comparison, approval, scoring parity, replay, and exports
            ds_id = up["dataset_id"]
            bp_id = body["blueprint_id"]
            rev_req = {
                "profile_id": up["profile_id"],
                "questionnaire": ctx,
                "weights": {
                    "completeness": 35.0,
                    "uniqueness": 25.0,
                    "validity": 20.0,
                    "timeliness": 0.0,
                    "consistency": 10.0,
                    "accuracy": 10.0,
                },
                "switches": [{"id": o["id"], "enabled": True} for o in body["origins"]],
                "custom": [
                    {
                        "kind": "consistency",
                        "left_col": "closed_on",
                        "operator": "<=",
                        "right_col": "opened_on",
                        "enabled": True,
                        "source_rule_id": None,
                    },
                    {
                        "kind": "accuracy",
                        "column": "metric_a",
                        "rule_type": "range",
                        "min_val": 0.0,
                        "max_val": 100.0,
                        "enabled": True,
                        "source_rule_id": None,
                    },
                ],
            }
            with patch.object(ollama_demo, "build_provider", side_effect=AssertionError("No Ollama on revision")):
                rev_resp = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=rev_req)
            self.assertEqual(rev_resp.status_code, 200, rev_resp.text)
            child = rev_resp.json()
            c_rev = child["offline_review"]
            # Original proposal remains immutable
            self.assertEqual(c_rev["initial_weight_report"], iwr)
            self.assertEqual(c_rev["initial_draft"], rev["initial_draft"])
            self.assertEqual(c_rev["initial_corrections"], rev["initial_corrections"])
            self.assertNotIn(SENTINEL_PROSE, child["overall_strategy"])
            # New comparison and range make consistency and accuracy available; reversed rule gets direction warning
            self.assertNotIn("consistency", c_rev["weight_report"]["unavailable_dimensions"])
            self.assertNotIn("accuracy", c_rev["weight_report"]["unavailable_dimensions"])
            self.assertTrue(any(i["code"] == "suspect_comparison_direction" for i in c_rev["unresolved_issues"]))
            # Zero runs created during preview/revision
            self.assertEqual(h._row_counts(factory)["runs"], 0)

            # Approve and score child once; verify parity and exports contain zero model sentinel prose
            child_score_body = {
                "blueprint_id": child["blueprint_id"],
                "weights": child["weights"],
                "rules": child["suggested_rules"],
                "questionnaire": ctx,
            }
            with patch("backend.main.datetime") as clock:
                clock.now.return_value = FROZEN_NOW
                sc_resp = client.post(
                    f"/api/datasets/{ds_id}/score",
                    json=child_score_body,
                    headers={ollama_demo.REVIEW_HEADER: c_rev["review_fingerprint"]},
                )
            self.assertEqual(sc_resp.status_code, 200, sc_resp.text)
            rep = sc_resp.json()
            run_id = rep["run_id"]
            ctrl = real_score(
                df=df,
                profile=profile_dataframe(df, "syn.csv", None),
                weights=DimensionWeights.model_validate(child["weights"]),
                rules=SuggestedRules.model_validate(child["suggested_rules"]),
                questionnaire=ContextQuestionnaire.model_validate(ctx),
                reference_now=FROZEN_NOW,
            )
            self.assertEqual(rep["overall_score"], ctrl["overall_score"])

            for fmt in ("html", "pdf", "xlsx"):
                ex_resp = client.get(f"/api/datasets/{ds_id}/runs/{run_id}/report?format={fmt}")
                self.assertEqual(ex_resp.status_code, 200, ex_resp.text)
                if fmt == "html":
                    self.assertNotIn(SENTINEL_PROSE, ex_resp.text)
                    self.assertIn(PINNED_DIGEST, ex_resp.text)
                elif fmt == "pdf":
                    txt = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(ex_resp.content)).pages)
                    self.assertNotIn(SENTINEL_PROSE, txt)
                    self.assertIn(PINNED_NAME, txt)
                else:
                    wb = load_workbook(io.BytesIO(ex_resp.content), data_only=False)
                    flat = " ".join(str(c.value) for sh in wb for row in sh for c in row if c.value is not None)
                    wb.close()
                    self.assertNotIn(SENTINEL_PROSE, flat)
                    self.assertIn(PINNED_DIGEST, flat)


class TestWave1CoverageAndCap(unittest.TestCase):
    def _enrich_via_demo(self, df: pd.DataFrame, ctx: dict[str, Any], bp_dict: dict[str, Any]):
        from backend import ollama_demo

        provider_cls, model_cls = _planner_provider_cls()
        prof = profile_dataframe(df, "domain.csv", None)
        q = ContextQuestionnaire.model_validate(ctx)
        h = _helpers()
        transport, calls = h._make_transport([lambda _b: h._chat_ok(bp_dict)])
        provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
        with patch.object(ollama_demo, "build_provider", return_value=provider):
            draft = ollama_demo.run_offline_planning(df, prof, q, analytics=None)
        return draft, prof, q, calls

    def test_email_threshold_boundaries_and_language_independent_headers(self):
        # 4/4 (100%, <5 samples) -> NOT derived
        # 4/5 (80%, >=5 samples) -> DERIVED
        # 3/5 (60%, >=5 samples) -> NOT derived
        # misleading header 'email_label' with 0/6 emails -> NOT derived
        # leading-zero mixed ids '00A1' -> NOT numeric
        # true/false + '0' -> NOT boolean (profile infers categorical)
        # signed numbers -> numeric allowed
        df = pd.DataFrame(
            {
                "id_key": ["00A1", "00A2", "00A3", "00A4", "00A5", "00A6"],
                "c_four_only": ["a@b.co", "c@d.co", "e@f.co", "g@h.co", "", ""],
                "c_exact_80": ["a@b.co", "c@d.co", "e@f.co", "g@h.co", "not_email", ""],
                "c_sixty": ["a@b.co", "c@d.co", "e@f.co", "bad1", "bad2", ""],
                "email_label": ["none1", "none2", "none3", "none4", "none5", "none6"],
                "mixed_flag": ["true", "false", "true", "false", "0", "true"],
                "signed_val": ["-10", "0", "15", "-3", "8", "2"],
                "lead_zero_num": ["001", "002", "003", "004", "005", "006"],
                "blank_col": ["", "", "", "", "", ""],
                "low_card_txt": ["red", "blue", "red", "blue", "red", "blue"],
            },
            dtype=object,
        )
        ctx = {
            "business_domain": "General",
            "business_purpose": "Audit edge columns.",
            "primary_key_column": "id_key",
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": "signed_val may be negative.",
        }
        bp = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": "signed_val", "expected_format": "numeric", "description": "x"}],
        )
        draft, _prof, _q, _calls = self._enrich_via_demo(df, ctx, bp)
        pairs = {(r.column, r.expected_format.value) for r in draft.suggested_rules.validity_checks}
        self.assertIn(("signed_val", "numeric"), pairs)
        self.assertIn(("lead_zero_num", "numeric"), pairs)
        self.assertIn(("c_exact_80", "email"), pairs)
        self.assertNotIn(("c_four_only", "email"), pairs)
        self.assertNotIn(("c_sixty", "email"), pairs)
        self.assertNotIn(("email_label", "email"), pairs)
        self.assertNotIn(("mixed_flag", "boolean"), pairs)
        self.assertNotIn(("blank_col", "numeric"), pairs)
        self.assertNotIn(("low_card_txt", "numeric"), pairs)
        self.assertNotIn(("id_key", "numeric"), pairs)

    def test_positive_and_non_negative_prevent_duplicate_numeric_check(self):
        df = pd.DataFrame(
            {
                "k": ["1", "2", "3", "4", "5"],
                "amt_pos": ["10", "20", "30", "40", "50"],
                "amt_nn": ["0", "5", "10", "15", "20"],
                "amt_raw": ["1", "-2", "3", "4", "5"],
            },
            dtype=object,
        )
        ctx = {
            "business_domain": "Finance",
            "business_purpose": "Check signs.",
            "primary_key_column": "k",
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": "amt_pos must be positive. amt_nn must be non-negative.",
        }
        bp = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[
                {"column": "amt_pos", "expected_format": "positive", "description": "x"},
                {"column": "amt_nn", "expected_format": "non_negative", "description": "y"},
            ],
        )
        draft, _prof, _q, _calls = self._enrich_via_demo(df, ctx, bp)
        pairs = [(r.column, r.expected_format.value) for r in draft.suggested_rules.validity_checks]
        self.assertIn(("amt_pos", "positive"), pairs)
        self.assertNotIn(("amt_pos", "numeric"), pairs)
        self.assertIn(("amt_nn", "non_negative"), pairs)
        self.assertNotIn(("amt_nn", "numeric"), pairs)
        self.assertIn(("amt_raw", "numeric"), pairs)
        self.assertIn(("k", "numeric"), pairs)

    def test_implicit_mode_preserved_when_sufficient_and_retained_on_wide_cap(self):
        # Case A: only numeric/datetime columns, 0 explicit validity rules -> keep implicit auto mode
        df_auto = pd.DataFrame(
            {
                "n1": ["1", "2", "3", "4", "5"],
                "n2": ["6", "7", "8", "9", "10"],
                "d1": ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05"],
            },
            dtype=object,
        )
        ctx = {
            "business_domain": "Ops",
            "business_purpose": "Auto mode check.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": None,
        }
        bp_empty_val = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[],
        )
        draft_auto, prof_auto, q_auto, _ = self._enrich_via_demo(df_auto, ctx, bp_empty_val)
        self.assertEqual(draft_auto.suggested_rules.validity_checks, [])
        self.assertTrue(draft_auto.implicit_validity_active)
        self.assertEqual(len(draft_auto.resolved_validity_checks), 3)
        self.assertEqual([c for c in draft_auto.corrections if c.action == "derived_technical_check"], [])

        # Opt-out tension flagged when implicit mode active, including after all switches turn off
        ctx_opt = {**ctx, "critical_rules_notes": "Do not validate n1."}
        q_opt = ContextQuestionnaire.model_validate(ctx_opt)
        res_opt = reverify_draft(
            df_auto,
            prof_auto,
            q_opt,
            SuggestedRules(validity_checks=[ValidityRule(id="v1", enabled=False, column="n1", expected_format=ValidityFormatEnum.numeric, description="off")]),
            DimensionWeights(completeness=40, uniqueness=30, validity=30, timeliness=0, consistency=0, accuracy=0),
        )
        self.assertTrue(res_opt.implicit_validity_active)
        self.assertTrue(any(i.code == "no_validate_implicit_active" and i.column == "n1" for i in res_opt.unresolved_issues))

        # Case B: Wide schema (13 numeric + 1 email), 0 explicit validity -> retain auto mode, omit email, surface gap
        wide_cols = {f"n{i:02d}": ["1", "2", "3", "4", "5"] for i in range(13)}
        wide_cols["em_01"] = ["a@b.co", "c@d.co", "e@f.co", "g@h.co", "i@j.co"]
        df_wide = pd.DataFrame(wide_cols, dtype=object)
        draft_wide, prof_wide, q_wide, _ = self._enrich_via_demo(df_wide, ctx, bp_empty_val)
        self.assertTrue(draft_wide.implicit_validity_active)
        self.assertEqual(draft_wide.suggested_rules.validity_checks, [])
        self.assertEqual(len(resolve_validity_checks(prof_wide, draft_wide.suggested_rules)), 13)
        self.assertTrue(any(o.reason_code == "capped_limit_12" and "em_01" in o.signature_label for o in draft_wide.omitted_rules))
        self.assertTrue(any(i.code == "technical_coverage_gap" and "em_01" in i.message for i in draft_wide.unresolved_issues))

        # Case C: 10 numeric + 3 email, 0 explicit validity -> all 10 numeric + 2 email (12 total), 1 email omitted
        mid_cols = {f"n{i:02d}": ["1", "2", "3", "4", "5"] for i in range(10)}
        mid_cols["em_1"] = ["a@b.co", "c@d.co", "e@f.co", "g@h.co", "i@j.co"]
        mid_cols["em_2"] = ["a@b.co", "c@d.co", "e@f.co", "g@h.co", "i@j.co"]
        mid_cols["em_3"] = ["a@b.co", "c@d.co", "e@f.co", "g@h.co", "i@j.co"]
        df_mid = pd.DataFrame(mid_cols, dtype=object)
        draft_mid, _prof_mid, _q_mid, _ = self._enrich_via_demo(df_mid, ctx, bp_empty_val)
        self.assertFalse(draft_mid.implicit_validity_active)
        self.assertEqual(len(draft_mid.suggested_rules.validity_checks), MAX_SUGGESTED_RULES)
        mid_pairs = {(r.column, r.expected_format.value) for r in draft_mid.suggested_rules.validity_checks}
        self.assertTrue(all((f"n{i:02d}", "numeric") in mid_pairs for i in range(10)))
        self.assertEqual(len(draft_mid.omitted_rules), 1)
        self.assertEqual(draft_mid.omitted_rules[0].signature_label, "validity:em_3:email")

        # Case D: explicit validity rule on 14-column schema -> explicit kept ahead of derived, cap 12, omissions recorded
        exp_cols = {f"f{i:02d}": ["1", "2", "3", "4", "5"] for i in range(14)}
        df_exp = pd.DataFrame(exp_cols, dtype=object)
        ctx_exp = {**ctx, "critical_rules_notes": "f13 must be positive."}
        bp_exp = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": "f13", "expected_format": "positive", "description": "req"}],
        )
        draft_exp, _prof_exp, _q_exp, _ = self._enrich_via_demo(df_exp, ctx_exp, bp_exp)
        self.assertEqual(len(draft_exp.suggested_rules.validity_checks), MAX_SUGGESTED_RULES)
        self.assertTrue(any(r.column == "f13" and r.expected_format == ValidityFormatEnum.positive for r in draft_exp.suggested_rules.validity_checks))
        self.assertEqual(len(draft_exp.omitted_rules), 2)
        self.assertTrue(any(i.code == "technical_coverage_gap" and "cap" in i.message.lower() for i in draft_exp.unresolved_issues))

        # Verify mixed dates parse cleanly as datetime format and non-English headers work identically
        df_mix_dt = pd.DataFrame(
            {
                "beleg_nr": ["B1", "B2", "B3", "B4", "B5", "B6"],
                "datum_mix": ["2026-01-01", "01/15/2026", "2026-02-01", "2026-03-01", "bad_date", "2026-04-01"],
                "postfach": ["x1@domain.example", "x2@domain.example", "x3@domain.example", "x4@domain.example", "x5@domain.example", "x6@domain.example"],
                "betrag": ["10", "20", "30", "40", "50", "60"],
            },
            dtype=object,
        )
        ctx_mix = {
            "business_domain": "Accounting",
            "business_purpose": "Mixed date audit.",
            "primary_key_column": "beleg_nr",
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": None,
        }
        bp_mix = _make_bp_dict(
            weights={"completeness": 30, "uniqueness": 30, "validity": 40, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": "betrag", "expected_format": "numeric", "description": "x"}],
        )
        draft_mix, _p_mix, _q_mix, _ = self._enrich_via_demo(df_mix_dt, ctx_mix, bp_mix)
        mix_pairs = {(r.column, r.expected_format.value) for r in draft_mix.suggested_rules.validity_checks}
        self.assertEqual(mix_pairs, {("betrag", "numeric"), ("datum_mix", "datetime"), ("postfach", "email")})

        # Disabling one check or all explicit checks on reverify respects scorer resolution without injecting replacements
        one_off_rules = draft_exp.suggested_rules.model_copy(
            update={
                "validity_checks": [
                    r.model_copy(update={"enabled": idx != 1})
                    for idx, r in enumerate(draft_exp.suggested_rules.validity_checks)
                ]
            }
        )
        rv_one_off = reverify_draft(
            df_exp,
            profile_dataframe(df_exp, "exp.csv", None),
            ContextQuestionnaire.model_validate(ctx_exp),
            one_off_rules,
            draft_exp.raw_weights,
            omitted_rules=draft_exp.omitted_rules,
        )
        self.assertFalse(rv_one_off.implicit_validity_active)
        self.assertEqual(len(rv_one_off.resolved_validity_checks), MAX_SUGGESTED_RULES - 1)
        self.assertTrue(any(i.code == "technical_coverage_gap" and "disabled" in i.message for i in rv_one_off.unresolved_issues))

        # Cap boundary below/at/above 12: 11 columns -> 11 checks, 0 omitted; 12 columns -> 12 checks, 0 omitted
        for col_n in (11, 12):
            c_df = pd.DataFrame({f"k{i:02d}": ["1", "2", "3", "4", "5"] for i in range(col_n)}, dtype=object)
            c_ctx = {**ctx, "critical_rules_notes": "k00 must be positive."}
            c_bp = _make_bp_dict(
                weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
                validity=[{"column": "k00", "expected_format": "positive", "description": "req"}],
            )
            c_draft, _, _, _ = self._enrich_via_demo(c_df, c_ctx, c_bp)
            self.assertEqual(len(c_draft.suggested_rules.validity_checks), col_n)
            self.assertEqual(len(c_draft.omitted_rules), 0)

        # Conflicting explicit validity requirement is NOT overridden by derived completion
        df_cf = pd.DataFrame({"n1": ["1", "2", "3", "4", "5"], "n2": ["1", "2", "3", "4", "5"]}, dtype=object)
        ctx_cf = {**ctx, "critical_rules_notes": "n1 must be positive. n2 must be numeric. Do not validate n2 as numeric."}
        bp_cf = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": "n1", "expected_format": "positive", "description": "req"}],
        )
        draft_cf, _, _, _ = self._enrich_via_demo(df_cf, ctx_cf, bp_cf)
        self.assertEqual([(r.column, r.expected_format.value) for r in draft_cf.suggested_rules.validity_checks], [("n1", "positive")])
        self.assertTrue(any(i.code == "technical_coverage_gap" and "opt-out" in i.message for i in draft_cf.unresolved_issues))

        # All-off switches re-activate implicit automatic validity without injecting replacements
        all_off = draft_exp.suggested_rules.model_copy(
            update={"validity_checks": [r.model_copy(update={"enabled": False}) for r in draft_exp.suggested_rules.validity_checks]}
        )
        rv_off = reverify_draft(
            df_exp,
            profile_dataframe(df_exp, "exp.csv", None),
            ContextQuestionnaire.model_validate(ctx_exp),
            all_off,
            draft_exp.raw_weights,
        )
        self.assertTrue(rv_off.implicit_validity_active)
        self.assertEqual(len(rv_off.resolved_validity_checks), 14)
        self.assertTrue(all(not r.enabled for r in rv_off.suggested_rules.validity_checks))

        # Opt-out prevents derived check while keeping unaffected checks
        df_oo = pd.DataFrame(
            {"n1": ["1", "2", "3", "4", "5"], "n2": ["1", "2", "3", "4", "5"], "b1": ["true", "false", "true", "false", "true"]},
            dtype=object,
        )
        ctx_oo = {**ctx, "critical_rules_notes": "n1 must be positive. Do not validate b1."}
        bp_oo = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": "n1", "expected_format": "positive", "description": "req"}],
        )
        draft_oo, _prof_oo, _q_oo, _ = self._enrich_via_demo(df_oo, ctx_oo, bp_oo)
        oo_pairs = {(r.column, r.expected_format.value) for r in draft_oo.suggested_rules.validity_checks}
        self.assertEqual(oo_pairs, {("n1", "positive"), ("n2", "numeric")})
        self.assertTrue(any(i.code == "technical_coverage_gap" and "b1" in i.message and "opt-out" in i.message for i in draft_oo.unresolved_issues))


class TestWave1DirectionAndExplanations(unittest.TestCase):
    def test_direction_diagnostics_matrix(self):
        # 1. Reversed date pair: >= passes 0/6, <= passes 6/6; requested high-failure rule stays in force with warning
        df_dt = pd.DataFrame(
            {
                "d_start": ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05", "2026-01-06"],
                "d_end": ["2026-01-10", "2026-01-11", "2026-01-12", "2026-01-13", "2026-01-14", "2026-01-15"],
            },
            dtype=object,
        )
        prof_dt = profile_dataframe(df_dt, "dt.csv", None)
        q_req = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Test reversed requested rule.",
            critical_rules_notes="d_start >= d_end.",
        )
        bp_req = BlueprintLLMOutput(
            weights=DimensionWeights(completeness=40, uniqueness=30, validity=0, timeliness=0, consistency=30, accuracy=0),
            overall_strategy="s",
            dimension_rationales=DimensionRationales(**{k: "r" for k in ("completeness", "uniqueness", "validity", "timeliness", "consistency", "accuracy")}),
            suggested_rules=SuggestedRulesLLM(
                consistency_rules=[ConsistencyRuleLLM(left_col="d_start", operator=ComparisonOperatorEnum.ge, right_col="d_end", description="d")]
            ),
        )
        res_req = verify_blueprint(df_dt, prof_dt, q_req, bp_req)
        self.assertEqual(len(res_req.suggested_rules.consistency_rules), 1)
        self.assertEqual(res_req.suggested_rules.consistency_rules[0].operator, ComparisonOperatorEnum.ge)
        c_prev = next(p for p in res_req.previews if p.rule_group == "consistency_rules")
        self.assertEqual((c_prev.checked, c_prev.failed), (6, 6))
        dir_warns = [i for i in res_req.unresolved_issues if i.code == "suspect_comparison_direction"]
        self.assertEqual(len(dir_warns), 1)
        self.assertIn("0/6", dir_warns[0].message)
        self.assertIn("6/6", dir_warns[0].message)
        self.assertIn("does not authorize", dir_warns[0].message.lower())

        # Swapped equivalent (d_end <= d_start) gives identical 0/6 vs 6/6 warning and keeps operand order clear
        bp_swap = bp_req.model_copy(
            update={
                "suggested_rules": SuggestedRulesLLM(
                    consistency_rules=[ConsistencyRuleLLM(left_col="d_end", operator=ComparisonOperatorEnum.le, right_col="d_start", description="d")]
                )
            }
        )
        res_swap = verify_blueprint(df_dt, prof_dt, q_req, bp_swap)
        self.assertEqual(len(res_swap.suggested_rules.consistency_rules), 1)
        swap_warn = next(i for i in res_swap.unresolved_issues if i.code == "suspect_comparison_direction")
        self.assertIn("d_end <= d_start", swap_warn.message)
        self.assertIn("d_end >= d_start", swap_warn.message)

        # Wrong explicit direction stays excluded with original reason_code and both counts
        q_ok = ContextQuestionnaire(business_domain="Ops", business_purpose="d", critical_rules_notes="d_start <= d_end.")
        res_wrong = verify_blueprint(df_dt, prof_dt, q_ok, bp_req)
        self.assertEqual(res_wrong.suggested_rules.consistency_rules, [])
        ex_wrong = next(e for e in res_wrong.excluded_rules if e.reason_code == "wrong_comparison_direction")
        self.assertIn("0/6", ex_wrong.message)
        self.assertIn("6/6", ex_wrong.message)

        # Correct explicit direction emits NO direction warning
        bp_good = bp_req.model_copy(
            update={
                "suggested_rules": SuggestedRulesLLM(
                    consistency_rules=[ConsistencyRuleLLM(left_col="d_start", operator=ComparisonOperatorEnum.le, right_col="d_end", description="d")]
                )
            }
        )
        res_good = verify_blueprint(df_dt, prof_dt, q_ok, bp_good)
        self.assertFalse(any(i.code == "suspect_comparison_direction" for i in res_good.unresolved_issues))

        # 2. All ties: < vs > both pass 0/5 -> NO direction warning; <= vs >= both pass 5/5 -> NO warning
        df_tie = pd.DataFrame({"a": ["10"] * 5, "b": ["10"] * 5}, dtype=object)
        prof_tie = profile_dataframe(df_tie, "tie.csv", None)
        q_tie = ContextQuestionnaire(business_domain="Ops", business_purpose="t", critical_rules_notes="a < b.")
        bp_tie = BlueprintLLMOutput(
            weights=bp_req.weights,
            overall_strategy="s",
            dimension_rationales=bp_req.dimension_rationales,
            suggested_rules=SuggestedRulesLLM(
                consistency_rules=[ConsistencyRuleLLM(left_col="a", operator=ComparisonOperatorEnum.lt, right_col="b", description="d")]
            ),
        )
        res_tie = verify_blueprint(df_tie, prof_tie, q_tie, bp_tie)
        self.assertFalse(any(i.code == "suspect_comparison_direction" for i in res_tie.unresolved_issues))

        # 3. Parse failures (20% unparseable -> still 80% numeric!): opposite is 8/10, NOT 10/10!
        df_pf = pd.DataFrame(
            {
                "x": ["1", "2", "3", "4", "5", "6", "7", "8", "bad1", "bad2"],
                "y": ["10", "20", "30", "40", "50", "60", "70", "80", "bad1", "bad2"],
            },
            dtype=object,
        )
        prof_pf = profile_dataframe(df_pf, "pf.csv", None)
        q_pf = ContextQuestionnaire(business_domain="Ops", business_purpose="p", critical_rules_notes="x > y.")
        bp_pf = BlueprintLLMOutput(
            weights=bp_req.weights,
            overall_strategy="s",
            dimension_rationales=bp_req.dimension_rationales,
            suggested_rules=SuggestedRulesLLM(
                consistency_rules=[ConsistencyRuleLLM(left_col="x", operator=ComparisonOperatorEnum.gt, right_col="y", description="d")]
            ),
        )
        res_pf = verify_blueprint(df_pf, prof_pf, q_pf, bp_pf)
        pf_warn = next(i for i in res_pf.unresolved_issues if i.code == "suspect_comparison_direction")
        self.assertIn("0/10 pass", pf_warn.message)
        self.assertIn("10/10 fail", pf_warn.message)
        self.assertIn("8/10 pass", pf_warn.message)
        self.assertIn("2/10 fail", pf_warn.message)
        self.assertNotIn("10/10 pass", pf_warn.message)
        self.assertIn("2 unparseable", pf_warn.message)

        # Verify agreement with independent scorer control on both directions
        r_gt = ConsistencyRule(id="r_gt", left_col="x", operator=ComparisonOperatorEnum.gt, right_col="y", description="d")
        r_lt = ConsistencyRule(id="r_lt", left_col="x", operator=ComparisonOperatorEnum.lt, right_col="y", description="d")
        for rule, exp_pass in ((r_gt, 0), (r_lt, 8)):
            sc = run_deterministic_scoring(df_pf, prof_pf, bp_req.weights, SuggestedRules(consistency_rules=[rule]), q_pf, reference_now=FROZEN_NOW)
            dim = next(d for d in sc["dimensions"] if d.dimension == "consistency")
            self.assertEqual(dim.checked_count - dim.failed_count, exp_pass)
            pv = preview_rule(df_pf, rule, prof_pf)
            self.assertEqual(pv.checked - pv.failed, exp_pass)

        # 4. Tiny denominator & mixed evidence flagged without claiming certainty
        df_mix = pd.DataFrame({"x": ["10", "2", "3", "4"], "y": ["5", "20", "30", "40"]}, dtype=object)
        prof_mix = profile_dataframe(df_mix, "mix.csv", None)
        q_mix = ContextQuestionnaire(business_domain="Ops", business_purpose="m", critical_rules_notes="x >= y.")
        bp_mix = BlueprintLLMOutput(
            weights=bp_req.weights,
            overall_strategy="s",
            dimension_rationales=bp_req.dimension_rationales,
            suggested_rules=SuggestedRulesLLM(
                consistency_rules=[ConsistencyRuleLLM(left_col="x", operator=ComparisonOperatorEnum.ge, right_col="y", description="d")]
            ),
        )
        res_mix = verify_blueprint(df_mix, prof_mix, q_mix, bp_mix)
        mix_warn = next(i for i in res_mix.unresolved_issues if i.code == "suspect_comparison_direction")
        self.assertIn("tiny sample", mix_warn.message.lower())
        self.assertIn("mixed evidence", mix_warn.message.lower())
        self.assertIn("1/4", mix_warn.message)
        self.assertIn("3/4", mix_warn.message)

        # 5. Equality, inequality, text fallback, incompatible units, forbidden pairs, zero pairs -> NO warning
        df_edge = pd.DataFrame(
            {
                "eq_a": ["1", "2", "3", "4", "5"],
                "eq_b": ["9", "8", "7", "6", "5"],
                "txt_a": ["b", "b", "bad1", "bad2", "bad3"],
                "txt_b": ["a", "a", "bad1", "bad2", "bad3"],
                "cost (USD)": ["10", "20", "30", "40", "50"],
                "price (EUR)": ["1", "2", "3", "4", "5"],
                "z_a": ["", "", "", "", ""],
                "z_b": ["", "", "", "", ""],
            },
            dtype=object,
        )
        prof_edge = profile_dataframe(df_edge, "edge.csv", None)
        q_edge = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="e",
            critical_rules_notes="eq_a == eq_b. eq_a != eq_b. z_a <= z_b. eq_a can be below or above eq_b.",
        )
        rv_edge = reverify_draft(
            df_edge,
            prof_edge,
            q_edge,
            SuggestedRules(
                consistency_rules=[
                    ConsistencyRule(id="c1", left_col="eq_a", operator=ComparisonOperatorEnum.eq, right_col="eq_b", description="e"),
                    ConsistencyRule(id="c2", left_col="eq_a", operator=ComparisonOperatorEnum.ne, right_col="eq_b", description="n"),
                    ConsistencyRule(id="c3", left_col="txt_a", operator=ComparisonOperatorEnum.lt, right_col="txt_b", description="t"),
                    ConsistencyRule(id="c4", left_col="cost (USD)", operator=ComparisonOperatorEnum.lt, right_col="price (EUR)", description="u"),
                    ConsistencyRule(id="c5", left_col="z_a", operator=ComparisonOperatorEnum.le, right_col="z_b", description="z"),
                    ConsistencyRule(id="c6", left_col="eq_a", operator=ComparisonOperatorEnum.lt, right_col="eq_b", description="f"),
                ]
            ),
            bp_req.weights,
        )
        self.assertFalse(any(i.code == "suspect_comparison_direction" for i in rv_edge.unresolved_issues))
        self.assertTrue(any(i.code == "zero_eligible_check" for i in rv_edge.unresolved_issues))

    def test_grounded_blanks_7_of_11_and_lifecycle_caveat_and_dynamic_update(self):
        from backend import ollama_demo

        provider_cls, model_cls = _planner_provider_cls()
        h = _helpers()
        for n_blanks, expected_pct in ((7, "63.64%"), (3, "27.27%")):
            with self.subTest(n_blanks=n_blanks):
                stage = ["open"] * n_blanks + ["closed"] * (11 - n_blanks)
                outcome_date = [""] * n_blanks + ["2026-01-10"] * (11 - n_blanks)
                df = pd.DataFrame(
                    {
                        "rec_id": [f"R{i:02d}" for i in range(11)],
                        "stage": stage,
                        "closed_dt": outcome_date,
                        "val_num": [str(i + 1) for i in range(11)],
                    },
                    dtype=object,
                )
                prof = profile_dataframe(df, "life.csv", None)
                ctx = ContextQuestionnaire(
                    business_domain="Ops",
                    business_purpose="Lifecycle test.",
                    primary_key_column="rec_id",
                    date_column=None,
                    freshness=FreshnessOptionEnum.historical,
                )
                bp_dict = _make_bp_dict(
                    weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
                    validity=[{"column": "val_num", "expected_format": "numeric", "description": f"88.88% fake {SENTINEL_PROSE}"}],
                )
                transport, _ = h._make_transport([lambda _b: h._chat_ok(bp_dict)])
                provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                with patch.object(ollama_demo, "build_provider", return_value=provider):
                    draft = ollama_demo.run_offline_planning(df, prof, ctx, analytics=None)

                comp_rat = draft.dimension_rationales.completeness
                self.assertIn(f"{n_blanks}/11", comp_rat)
                self.assertIn(expected_pct, comp_rat)
                self.assertIn("all-cell", comp_rat.lower())
                self.assertIn("lifecycle", comp_rat.lower())
                self.assertIn("conditional", comp_rat.lower())
                self.assertNotIn("88.88%", draft.overall_strategy + comp_rat)
                self.assertNotIn(SENTINEL_PROSE, draft.overall_strategy + comp_rat)
                for r in draft.suggested_rules.validity_checks:
                    self.assertNotIn(SENTINEL_PROSE, r.description)
                    self.assertNotIn("88.88%", r.description)

                # Control with genuine omission on closed rows gives the exact same all-cell total without inferring a condition
                ctrl_dates = ["2026-01-10"] * (11 - n_blanks) + [""] * n_blanks
                df_ctrl = df.copy()
                df_ctrl["closed_dt"] = ctrl_dates
                prof_ctrl = profile_dataframe(df_ctrl, "ctrl.csv", None)
                transport_c, _ = h._make_transport([lambda _b: h._chat_ok(bp_dict)])
                provider_c = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport_c)
                with patch.object(ollama_demo, "build_provider", return_value=provider_c):
                    draft_ctrl = ollama_demo.run_offline_planning(df_ctrl, prof_ctrl, ctx, analytics=None)
                self.assertIn(f"{n_blanks}/11", draft_ctrl.dimension_rationales.completeness)
                self.assertIn(expected_pct, draft_ctrl.dimension_rationales.completeness)
                self.assertIn("conditional completeness scoring is not implemented", draft_ctrl.dimension_rationales.completeness.lower())

    def test_non_100_raw_sum_rounding_residual_and_legacy_missing_initial_report(self):
        h = _helpers()
        df, _prof, ctx, bp_dict = _sparse_frame_and_context()
        # Raw sum = 110 (non-100), consistency=10 + accuracy=5 removed, usable=95
        bp_dict["weights"] = {
            "completeness": 40.0,
            "uniqueness": 30.0,
            "validity": 25.0,
            "timeliness": 0.0,
            "consistency": 10.0,
            "accuracy": 5.0,
        }
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend.database import Blueprint

            up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp_dict)
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            iwr = body["offline_review"]["initial_weight_report"]
            self.assertEqual(iwr["raw_total"], 110.0)
            self.assertFalse(iwr["raw_total_valid"])
            self.assertEqual(iwr["na_raw_weight"], 15.0)
            self.assertAlmostEqual(iwr["na_weight_share_pct"], (15.0 / 110.0) * 100.0, places=6)
            self.assertEqual(iwr["usable_weight_sum"], 95.0)
            self.assertAlmostEqual(sum(iwr["normalized_weights"].values()), 100.0, places=6)

            # Simulate legacy persisted blueprint with initial_weight_report = None
            with factory() as db:
                bp_row = db.get(Blueprint, body["blueprint_id"])
                rat = json.loads(bp_row.rationale_json)
                rat["offline_meta"]["initial_weight_report"] = None
                bp_row.rationale_json = json.dumps(rat)
                db.commit()
            prev = client.post(
                f"/api/datasets/{up['dataset_id']}/blueprints/{body['blueprint_id']}/preview",
                json={
                    "blueprint_id": body["blueprint_id"],
                    "weights": body["weights"],
                    "rules": body["suggested_rules"],
                    "questionnaire": ctx,
                },
            )
            self.assertEqual(prev.status_code, 200, prev.text)
            self.assertIsNone(prev.json()["initial_weight_report"])

    def test_completion_internal_exception_maps_to_safe_503(self):
        h = _helpers()
        df, _prof, ctx, bp_dict = _sparse_frame_and_context()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend import ollama_demo

            with patch.object(ollama_demo, "complete_and_explain_draft", side_effect=RuntimeError("SECRET_INTERNAL_8812")):
                _up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp_dict)
            self.assertEqual(resp.status_code, 503)
            self.assertEqual(resp.json()["code"], "service_failure")
            self.assertNotIn("SECRET_INTERNAL_8812", resp.text)
            self.assertEqual(h._row_counts(factory)["blueprints"], 0)


class TestWave1Round2CodexFixes(unittest.TestCase):
    """Regressions reproducing and verifying all six Round 1 Codex review findings."""

    def test_r2_finding1_conditional_validation_not_derived_unconditionally(self):
        h = _helpers()
        for label, notes_template in (
            ("leading", "If {flag} is true, validate {contact} as email. Validate {other} as email."),
            ("trailing", "Validate {contact} as email only when {flag} is true. Validate {other} as email."),
        ):
            with self.subTest(placement=label):
                df = pd.DataFrame(
                    {
                        "rec_k": ["1", "2", "3", "4", "5", "6"],
                        "f_active_x": ["true", "true", "true", "true", "true", "false"],
                        "c_contact_x": [
                            "u1@example.org",
                            "u2@example.org",
                            "u3@example.org",
                            "u4@example.org",
                            "u5@example.org",
                            "NOT_AN_EMAIL_INACTIVE",
                        ],
                        "c_other_x": [
                            "o1@example.org",
                            "o2@example.org",
                            "o3@example.org",
                            "o4@example.org",
                            "o5@example.org",
                            "o6@example.org",
                        ],
                    },
                    dtype=object,
                )
                ctx = {
                    "business_domain": "Operations",
                    "business_purpose": "Audit conditional validation.",
                    "primary_key_column": "rec_k",
                    "date_column": None,
                    "freshness": "historical",
                    "critical_rules_notes": notes_template.format(
                        flag="f_active_x",
                        contact="c_contact_x",
                        other="c_other_x",
                    ),
                }
                bp_dict = _make_bp_dict(
                    weights={
                        "completeness": 35.0,
                        "uniqueness": 25.0,
                        "validity": 40.0,
                        "timeliness": 0.0,
                        "consistency": 0.0,
                        "accuracy": 0.0,
                    },
                    validity=[{"column": "c_other_x", "expected_format": "email", "description": "other"}],
                )
                with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
                    from backend import ollama_demo
                    from backend.scoring import run_deterministic_scoring as real_score

                    up, resp, calls = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp_dict)
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 1)
                    body = resp.json()
                    rev = body["offline_review"]
                    val_pairs = {(r["column"], r["expected_format"]) for r in body["suggested_rules"]["validity_checks"]}
                    # Unconditional control and predicate boolean flag kept; conditional target NOT enabled unconditionally
                    self.assertIn(("c_other_x", "email"), val_pairs)
                    self.assertIn(("f_active_x", "boolean"), val_pairs)
                    self.assertNotIn(("c_contact_x", "email"), val_pairs)
                    # Conditional requirement stays visible as unresolved_unsupported
                    self.assertTrue(any(c["kind"] == "conditional" and c["status"] == "unresolved_unsupported" for c in rev["coverage"]))
                    self.assertTrue(any(i["code"] == "technical_coverage_gap" and "c_contact_x" in i["message"] and "conditional" in i["message"] for i in rev["unresolved_issues"]))
                    # Preview and approval parity: no false 1/6 failure on c_contact_x
                    score_body = {
                        "blueprint_id": body["blueprint_id"],
                        "weights": body["weights"],
                        "rules": body["suggested_rules"],
                        "questionnaire": ctx,
                    }
                    sc_resp = client.post(
                        f"/api/datasets/{up['dataset_id']}/score",
                        json=score_body,
                        headers={ollama_demo.REVIEW_HEADER: rev["review_fingerprint"]},
                    )
                    self.assertEqual(sc_resp.status_code, 200, sc_resp.text)
                    ctrl = real_score(
                        df=df,
                        profile=profile_dataframe(df, "syn.csv", None),
                        weights=DimensionWeights.model_validate(body["weights"]),
                        rules=SuggestedRules.model_validate(body["suggested_rules"]),
                        questionnaire=ContextQuestionnaire.model_validate(ctx),
                        reference_now=FROZEN_NOW,
                    )
                    self.assertEqual(sc_resp.json()["overall_score"], ctrl["overall_score"])
                    val_dim = next(d for d in sc_resp.json()["dimensions"] if d["dimension"] == "validity")
                    self.assertEqual(val_dim["failed_count"], 0)

        # Conditional numeric target with implicit automatic mode active discloses tension explicitly
        df_num = pd.DataFrame(
            {
                "f_go": ["true", "true", "false", "false", "true", "false"],
                "m_val": ["10", "20", "PENDING", "30", "40", "50"],
            },
            dtype=object,
        )
        prof_num = profile_dataframe(df_num, "cond_num.csv", None)
        q_num = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Conditional numeric check.",
            critical_rules_notes="When f_go is true, m_val must be numeric.",
        )
        rv_num = reverify_draft(
            df_num,
            prof_num,
            q_num,
            SuggestedRules(),
            DimensionWeights(completeness=50, uniqueness=20, validity=30, timeliness=0, consistency=0, accuracy=0),
        )
        self.assertTrue(rv_num.implicit_validity_active)
        self.assertTrue(any(i.code == "conditional_implicit_active" and i.column == "m_val" for i in rv_num.unresolved_issues))

    def test_r2_finding2_portable_descriptions_on_template_apply_to_second_file(self):
        h = _helpers()
        df6, _prof6, ctx, bp_dict = _sparse_frame_and_context()
        df12 = pd.DataFrame(
            {
                "rec_code": [f"K{i:02d}" for i in range(1, 13)],
                "metric_a": ["10", "20", "BAD_NUM", "40", "50", "60", "70", "80", "90", "100", "110", "120"],
                "metric_b": [str(i * 5) for i in range(1, 13)],
                "metric_c": [str(i) for i in range(1, 13)],
                "opened_on": [f"2026-01-{i:02d}" for i in range(1, 13)],
                "closed_on": [f"2026-02-{i:02d}" for i in range(1, 13)],
                "kontakt_x9": [f"u{i}@example.org" for i in range(1, 13)],
                "is_active": ["true" if i % 2 else "false" for i in range(1, 13)],
            },
            dtype=object,
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            from backend import ollama_demo

            up1, resp1, _ = _run_api_offline(client, _df_to_csv_bytes(df6), ctx, bp_dict)
            self.assertEqual(resp1.status_code, 200, resp1.text)
            bp1 = resp1.json()
            for grp in ("validity_checks", "consistency_rules", "accuracy_rules"):
                for rule in bp1["suggested_rules"][grp]:
                    self.assertNotIn("checked", rule["description"].lower())
                    self.assertNotIn("failed", rule["description"].lower())
                    self.assertNotIn("preview:", rule["description"].lower())
                    self.assertNotIn("6/6", rule["description"])
                    self.assertNotIn("0/6", rule["description"])
                    self.assertNotIn("Direction warning", rule["description"])
                    self.assertNotIn(SENTINEL_PROSE, rule["description"])

            # Approve and score first 6-row file
            sc1 = client.post(
                f"/api/datasets/{up1['dataset_id']}/score",
                json={
                    "blueprint_id": bp1["blueprint_id"],
                    "weights": bp1["weights"],
                    "rules": bp1["suggested_rules"],
                    "questionnaire": ctx,
                },
                headers={ollama_demo.REVIEW_HEADER: bp1["offline_review"]["review_fingerprint"]},
            )
            self.assertEqual(sc1.status_code, 200, sc1.text)
            tpl_resp = client.post(
                "/api/templates",
                json={"dataset_id": up1["dataset_id"], "run_id": sc1.json()["run_id"], "name": "Portable Tpl"},
            )
            self.assertEqual(tpl_resp.status_code, 200, tpl_resp.text)
            tpl = tpl_resp.json()

            # Upload 12-row file with a new invalid numeric value in metric_a and apply template
            up2 = h._upload_csv(client, _df_to_csv_bytes(df12), name="second_12.csv")
            applied = client.post(
                f"/api/datasets/{up2['dataset_id']}/apply-template",
                json={
                    "profile_id": up2["profile_id"],
                    "template_id": tpl["template_id"],
                    "version": tpl["version"],
                    "questionnaire": ctx,
                    "acknowledge_type_changes": True,
                },
            )
            self.assertEqual(applied.status_code, 200, applied.text)
            bp2 = applied.json()
            for rule in bp2["suggested_rules"]["validity_checks"]:
                self.assertNotIn("checked", rule["description"].lower())
                self.assertNotIn("failed", rule["description"].lower())
                self.assertNotIn("6/6", rule["description"])
                self.assertNotIn("0/6", rule["description"])
            sc2 = client.post(
                f"/api/datasets/{up2['dataset_id']}/score",
                json={
                    "blueprint_id": bp2["blueprint_id"],
                    "weights": bp2["weights"],
                    "rules": bp2["suggested_rules"],
                    "questionnaire": ctx,
                },
            )
            self.assertEqual(sc2.status_code, 200, sc2.text)
            val_dim2 = next(d for d in sc2.json()["dimensions"] if d["dimension"] == "validity")
            self.assertEqual(val_dim2["checked_count"], 12 * 7)
            self.assertEqual(val_dim2["failed_count"], 1)

    def test_r2_finding3_cap_prioritizes_explicit_req_and_deduplicates_omissions(self):
        h = _helpers()
        cols = [f"n{i:02d}" for i in range(14)]
        for order_label, ordered_cols in (("forward", cols), ("reversed", list(reversed(cols)))):
            with self.subTest(order=order_label):
                df = pd.DataFrame({c: ["1", "2", "3", "4", "5"] for c in ordered_cols}, dtype=object)
                ctx = {
                    "business_domain": "Ops",
                    "business_purpose": "Cap priority test.",
                    "primary_key_column": None,
                    "date_column": None,
                    "freshness": "historical",
                    "critical_rules_notes": "n13 must be numeric.",
                }
                bp_omit_last = _make_bp_dict(
                    weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
                    validity=[{"column": "n00", "expected_format": "numeric", "description": "first only"}],
                )
                with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
                    from backend import ollama_demo

                    provider_cls, model_cls = _planner_provider_cls()
                    up = h._upload_csv(client, _df_to_csv_bytes(df), name=f"cap_{order_label}.csv")
                    transport, calls = h._make_transport([lambda _b: h._chat_ok(bp_omit_last), lambda _b: h._chat_ok(bp_omit_last)])
                    provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                    with patch.object(ollama_demo, "build_provider", return_value=provider):
                        resp = client.post(
                            f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                            json=ctx,
                        )
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 2)
                    body = resp.json()
                    rev = body["offline_review"]
                    kept_cols = [r["column"] for r in body["suggested_rules"]["validity_checks"]]
                    self.assertEqual(len(kept_cols), MAX_SUGGESTED_RULES)
                    self.assertIn("n00", kept_cols)
                    self.assertIn("n13", kept_cols)
                    self.assertEqual(rev["executable_covered_count"], 1)
                    self.assertEqual(rev["executable_total_count"], 1)
                    om_labels = [o["signature_label"] for o in rev["omitted_rules"]]
                    self.assertEqual(len(om_labels), 2)
                    self.assertEqual(len(set(om_labels)), 2)

        # Case 2: model returns 14 numeric checks -> only 2 unique omission records, not 4; consistent counts
        df14 = pd.DataFrame({c: ["1", "2", "3", "4", "5"] for c in cols}, dtype=object)
        ctx14 = {
            "business_domain": "Ops",
            "business_purpose": "Dedup omission test.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": None,
        }
        bp14 = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": c, "expected_format": "numeric", "description": "num"} for c in cols],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            from backend import ollama_demo

            up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df14), ctx14, bp14)
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            rev = body["offline_review"]
            om_labels = [o["signature_label"] for o in rev["omitted_rules"]]
            self.assertEqual(om_labels, ["validity:n12:numeric", "validity:n13:numeric"])
            self.assertEqual(len(om_labels), len(set(om_labels)))
            cap_corrs = [c for c in rev["initial_corrections"] if c["code"] == "rule_cap_exceeded"]
            self.assertEqual(len(cap_corrs), 1)
            sc = client.post(
                f"/api/datasets/{up['dataset_id']}/score",
                json={
                    "blueprint_id": body["blueprint_id"],
                    "weights": body["weights"],
                    "rules": body["suggested_rules"],
                    "questionnaire": ctx14,
                },
                headers={ollama_demo.REVIEW_HEADER: rev["review_fingerprint"]},
            )
            self.assertEqual(sc.status_code, 200, sc.text)
            self.assertEqual(sc.json()["approved_config"]["evidence"]["offline_provenance"]["omitted_count"], 2)

    def test_r2_finding4_email_evidence_gate_on_model_rules_reconciliation_and_fail_closed(self):
        h = _helpers()
        # 1. Misleading header 'email_status' (0/6 emails) proposed by model alongside numeric col -> removed
        df = pd.DataFrame(
            {
                "rec_id": ["1", "2", "3", "4", "5", "6"],
                "email_status": ["open", "closed", "open", "closed", "pending", "open"],
                "kontakt_x9": [
                    "a@example.org",
                    "b@example.org",
                    "c@example.org",
                    "d@example.org",
                    "e@example.org",
                    "f@example.org",
                ],
                "small_mail": ["a@b.co", "c@d.co", "e@f.co", "g@h.co", "", ""],
                "amt": ["10", "20", "30", "40", "50", "60"],
            },
            dtype=object,
        )
        ctx = {
            "business_domain": "CRM",
            "business_purpose": "Email gate check.",
            "primary_key_column": "rec_id",
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": None,
        }
        bp = _make_bp_dict(
            weights={"completeness": 30, "uniqueness": 20, "validity": 50, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[
                {"column": "email_status", "expected_format": "email", "description": "bad misleading"},
                {"column": "kontakt_x9", "expected_format": "email", "description": "opaque good"},
                {"column": "small_mail", "expected_format": "email", "description": "too few"},
                {"column": "amt", "expected_format": "numeric", "description": "num"},
            ],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            _up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp)
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            rev = body["offline_review"]
            val_pairs = {(r["column"], r["expected_format"]) for r in body["suggested_rules"]["validity_checks"]}
            self.assertNotIn(("email_status", "email"), val_pairs)
            self.assertNotIn(("small_mail", "email"), val_pairs)
            self.assertIn(("kontakt_x9", "email"), val_pairs)
            self.assertIn(("amt", "numeric"), val_pairs)
            # No contradictory exclusion for enabled kontakt_x9:email!
            excl_labels = [e["signature_label"] for e in rev["excluded_rules"]]
            self.assertIn("validity:email_status:email", excl_labels)
            self.assertNotIn("validity:kontakt_x9:email", excl_labels)
            self.assertTrue(any(e["reason_code"] == "insufficient_email_evidence" and e["signature_label"] == "validity:email_status:email" for e in rev["excluded_rules"]))
            self.assertTrue(any(c["action"] == "reconciled_exclusion" and "kontakt_x9" in c["message"] for c in rev["initial_corrections"]))
            self.assertNotIn(SENTINEL_PROSE, json.dumps(body))

        # 2. Explicit email requirement on 0/6 field MUST stay enabled (explicit authorization first)
        ctx_exp = {**ctx, "critical_rules_notes": "email_status must be valid email."}
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            _up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx_exp, bp)
            self.assertEqual(resp.status_code, 200, resp.text)
            val_pairs = {(r["column"], r["expected_format"]) for r in resp.json()["suggested_rules"]["validity_checks"]}
            self.assertIn(("email_status", "email"), val_pairs)
            self.assertIn(("kontakt_x9", "email"), val_pairs)

        # 3. Opt-out blocks opaque email even with 6/6 pattern
        ctx_opt = {**ctx, "critical_rules_notes": "Do not validate kontakt_x9."}
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            _up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx_opt, bp)
            self.assertEqual(resp.status_code, 200, resp.text)
            val_pairs = {(r["column"], r["expected_format"]) for r in resp.json()["suggested_rules"]["validity_checks"]}
            self.assertNotIn(("kontakt_x9", "email"), val_pairs)
            self.assertNotIn(("email_status", "email"), val_pairs)

        # 4. If removing unrequested email check leaves NO usable weight (only validity weighted, no other check), fail safely with 502 (never ungrounded prose!)
        df_only = pd.DataFrame({"email_status": ["open", "closed", "open", "closed", "pending", "open"]}, dtype=object)
        ctx_only = {
            "business_domain": "CRM",
            "business_purpose": "Only misleading email column.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": None,
        }
        bp_only = _make_bp_dict(
            weights={"completeness": 0, "uniqueness": 0, "validity": 100, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": "email_status", "expected_format": "email", "description": f"bad {SENTINEL_PROSE}"}],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _tmp):
            _up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df_only), ctx_only, bp_only)
            self.assertEqual(resp.status_code, 502, resp.text)
            self.assertIn(resp.json()["code"], ("no_usable_weight", "draft_exhausted"))
            self.assertNotIn(SENTINEL_PROSE, resp.text)
            self.assertEqual(h._row_counts(factory)["blueprints"], 0)

    def test_r2_finding5_weight_units_pt_and_unusable_redistribution_wording(self):
        h = _helpers()
        df, _prof, ctx, bp_dict = _sparse_frame_and_context()
        bp_dict["weights"] = {
            "completeness": 40.0,
            "uniqueness": 30.0,
            "validity": 25.0,
            "timeliness": 0.0,
            "consistency": 10.0,
            "accuracy": 5.0,
        }
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            _up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp_dict)
            self.assertEqual(resp.status_code, 200, resp.text)
            rev = resp.json()["offline_review"]
            iwr = rev["initial_weight_report"]
            self.assertEqual(iwr["raw_total"], 110.0)
            self.assertEqual(iwr["na_raw_weight"], 15.0)
            self.assertAlmostEqual(iwr["na_weight_share_pct"], 13.6363636, places=4)
            self.assertEqual(iwr["usable_weight_sum"], 95.0)
            self.assertEqual(
                iwr["normalized_weights"],
                {
                    "completeness": 42.10,
                    "uniqueness": 31.58,
                    "validity": 26.32,
                    "timeliness": 0.0,
                    "consistency": 0.0,
                    "accuracy": 0.0,
                },
            )
            for corr in rev["initial_corrections"]:
                if corr["action"] == "removed_unavailable_weight":
                    self.assertIn("pt raw weight", corr["message"])
                    self.assertNotIn("%", corr["message"])
                elif corr["action"] == "normalized_weight":
                    self.assertIn("pt raw to ", corr["message"])
                    self.assertIn("% normalized", corr["message"])
                elif corr["code"] == "weights_not_100":
                    self.assertIn("110", corr["message"])
                    self.assertIn("pt", corr["message"])

        # Unusable selection (all positive weight on unavailable dimensions) never claims redistribution succeeded
        prof = profile_dataframe(df, "unusable.csv", None)
        q = ContextQuestionnaire.model_validate(ctx)
        rv_unusable = reverify_draft(
            df,
            prof,
            q,
            SuggestedRules(),
            DimensionWeights(completeness=0, uniqueness=0, validity=0, timeliness=0, consistency=60, accuracy=40),
        )
        self.assertFalse(rv_unusable.weight_report.is_usable)
        unavail_msgs = [i.message for i in rv_unusable.unresolved_issues if i.code == "weighted_unavailable_dimension"]
        self.assertEqual(len(unavail_msgs), 2)
        for msg in unavail_msgs:
            self.assertNotIn("is redistributed across", msg.lower())
            self.assertIn("cannot be redistributed", msg.lower())


class TestWave1Round3CodexFixes(unittest.TestCase):
    """Regressions reproducing and verifying all four Round 2 Codex review findings."""

    def test_r3_finding1_conditional_multiword_and_hyphenated_headers(self):
        from backend import ollama_demo
        from backend.ollama_review_quality import extract_conditional_validation_targets

        h = _helpers()
        cases = (
            (
                "multi_word_model",
                "Primary Contact",
                "Check the email format of Primary Contact only when is_active is true.",
                True,
            ),
            (
                "multi_word_derived",
                "Primary Contact",
                "Check the email format of Primary Contact only when is_active is true.",
                False,
            ),
            (
                "hyphen_model",
                "Primary-Contact",
                "When is_active is true, Primary-Contact should have email format.",
                True,
            ),
            (
                "hyphen_derived",
                "Primary-Contact",
                "When is_active is true, Primary-Contact should have email format.",
                False,
            ),
        )
        for label, col_name, note, model_suggests in cases:
            with self.subTest(case=label):
                df = pd.DataFrame(
                    {
                        "rec_k": ["1", "2", "3", "4", "5", "6"],
                        "is_active": ["true", "true", "true", "true", "true", "false"],
                        col_name: [
                            "u1@example.org",
                            "u2@example.org",
                            "u3@example.org",
                            "u4@example.org",
                            "u5@example.org",
                            "INACTIVE_NOT_EMAIL",
                        ],
                        "secondary_email": [f"s{i}@example.org" for i in range(1, 7)],
                    },
                    dtype=object,
                )
                ctx = {
                    "business_domain": "Operations",
                    "business_purpose": "Audit conditional header matching.",
                    "primary_key_column": "rec_k",
                    "date_column": None,
                    "freshness": "historical",
                    "critical_rules_notes": note,
                }
                validity = [{"column": "secondary_email", "expected_format": "email", "description": "secondary"}]
                if model_suggests:
                    validity.append({"column": col_name, "expected_format": "email", "description": "cond target"})
                bp_dict = _make_bp_dict(
                    weights={
                        "completeness": 35.0,
                        "uniqueness": 25.0,
                        "validity": 40.0,
                        "timeliness": 0.0,
                        "consistency": 0.0,
                        "accuracy": 0.0,
                    },
                    validity=validity,
                )
                with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
                    up, resp, _calls = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp_dict)
                    self.assertEqual(resp.status_code, 200, resp.text)
                    body = resp.json()
                    rev = body["offline_review"]
                    val_pairs = {(r["column"], r["expected_format"]) for r in body["suggested_rules"]["validity_checks"]}
                    self.assertNotIn((col_name, "email"), val_pairs)
                    self.assertIn(("secondary_email", "email"), val_pairs)
                    self.assertIn(("is_active", "boolean"), val_pairs)
                    self.assertTrue(
                        any(c["kind"] == "conditional" and c["status"] == "unresolved_unsupported" for c in rev["coverage"])
                    )
                    self.assertTrue(
                        any(
                            i["code"] == "technical_coverage_gap" and col_name in i["message"] and "conditional" in i["message"]
                            for i in rev["unresolved_issues"]
                        )
                    )
                    # Preview and approved score have zero out-of-scope failures
                    self.assertTrue(all(p["failed"] == 0 for p in rev["previews"] if p["status"] == "evaluated"))
                    sc = client.post(
                        f"/api/datasets/{up['dataset_id']}/score",
                        json={
                            "blueprint_id": body["blueprint_id"],
                            "weights": body["weights"],
                            "rules": body["suggested_rules"],
                            "questionnaire": ctx,
                        },
                        headers={ollama_demo.REVIEW_HEADER: rev["review_fingerprint"]},
                    )
                    self.assertEqual(sc.status_code, 200, sc.text)
                    val_dim = next(d for d in sc.json()["dimensions"] if d["dimension"] == "validity")
                    self.assertEqual(val_dim["failed_count"], 0)

        # Independent unconditional authorization overrides conditional guard
        df_ind = pd.DataFrame(
            {
                "rec_k": ["1", "2", "3", "4", "5", "6"],
                "is_active": ["true", "true", "true", "true", "true", "false"],
                "Primary Contact": [
                    "u1@example.org",
                    "u2@example.org",
                    "u3@example.org",
                    "u4@example.org",
                    "u5@example.org",
                    "INACTIVE_NOT_EMAIL",
                ],
            },
            dtype=object,
        )
        ctx_ind = {
            "business_domain": "Operations",
            "business_purpose": "Independent unconditional authorization.",
            "primary_key_column": "rec_k",
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": (
                "Check the email format of Primary Contact only when is_active is true. "
                "Primary Contact must be valid email."
            ),
        }
        bp_ind = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": "is_active", "expected_format": "boolean", "description": "flag"}],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            provider_cls, model_cls = _planner_provider_cls()
            up = h._upload_csv(client, _df_to_csv_bytes(df_ind), name="ind_uncond.csv")
            transport, calls = h._make_transport([lambda _b: h._chat_ok(bp_ind), lambda _b: h._chat_ok(bp_ind)])
            provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp = client.post(
                    f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                    json=ctx_ind,
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 2)
            body = resp.json()
            val_pairs = {(r["column"], r["expected_format"]) for r in body["suggested_rules"]["validity_checks"]}
            self.assertIn(("Primary Contact", "email"), val_pairs)
            self.assertEqual(body["offline_review"]["executable_covered_count"], 1)
            self.assertEqual(body["offline_review"]["executable_total_count"], 1)
            pc_rule = next(r for r in body["suggested_rules"]["validity_checks"] if r["column"] == "Primary Contact")
            pc_prev = next(p for p in body["offline_review"]["previews"] if p["rule_id"] == pc_rule["id"])
            self.assertEqual(pc_prev["checked"], 6)
            self.assertEqual(pc_prev["failed"], 1)

        # Literal header punctuation preserved and longer exact match does not guard shorter sibling
        punct_profile = {
            "columns": [
                {"name": "Primary Contact (Work)", "inferred_type": "text"},
                {"name": "Primary Contact", "inferred_type": "text"},
                {"name": "email.addr", "inferred_type": "text"},
                {"name": "emailXaddr", "inferred_type": "text"},
                {"name": "is_active", "inferred_type": "boolean"},
            ]
        }
        q_punct = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Punctuation test.",
            critical_rules_notes=(
                "Check the email format of Primary Contact (Work) only when is_active is true. "
                "When is_active is true, email.addr should have email format."
            ),
        )
        targets = extract_conditional_validation_targets(punct_profile, q_punct)
        self.assertIn("Primary Contact (Work)", targets)
        self.assertNotIn("Primary Contact", targets)
        self.assertIn("email.addr", targets)
        self.assertNotIn("emailXaddr", targets)

        # Exact hyphenated match wins over separator-equivalent sibling; ambiguous pair guards both
        sep_profile = {
            "columns": [
                {"name": "Primary_Contact", "inferred_type": "text"},
                {"name": "Primary-Contact", "inferred_type": "text"},
                {"name": "is_active", "inferred_type": "boolean"},
            ]
        }
        targets_exact = extract_conditional_validation_targets(
            sep_profile,
            ContextQuestionnaire(
                business_domain="Ops",
                business_purpose="Exact sep.",
                critical_rules_notes="When is_active is true, Primary-Contact should have email format.",
            ),
        )
        self.assertIn("Primary-Contact", targets_exact)
        self.assertNotIn("Primary_Contact", targets_exact)

        targets_ambig = extract_conditional_validation_targets(
            sep_profile,
            ContextQuestionnaire(
                business_domain="Ops",
                business_purpose="Ambig sep.",
                critical_rules_notes="Check the email format of Primary Contact only when is_active is true.",
            ),
        )
        self.assertIn("Primary_Contact", targets_ambig)
        self.assertIn("Primary-Contact", targets_ambig)

        # Format keyword "email" inside "Check the email format of Primary Contact" does not guard literal "email" column
        kw_profile = {
            "columns": [
                {"name": "Primary Contact", "inferred_type": "text"},
                {"name": "email", "inferred_type": "text"},
                {"name": "is_active", "inferred_type": "boolean"},
            ]
        }
        targets_kw = extract_conditional_validation_targets(
            kw_profile,
            ContextQuestionnaire(
                business_domain="Ops",
                business_purpose="Format keyword collision.",
                critical_rules_notes="Check the email format of Primary Contact only when is_active is true.",
            ),
        )
        self.assertIn("Primary Contact", targets_kw)
        self.assertNotIn("email", targets_kw)

    def test_r3_finding2_omission_reconciliation_after_filtering_frees_cap_slot(self):
        from backend import ollama_demo

        h = _helpers()
        num_cols = [f"n{i:02d}" for i in range(12)]
        data = {"email_status": ["open", "closed", "open", "closed", "pending", "open"]}
        for c in num_cols:
            data[c] = ["1", "2", "3", "4", "5", "6"]
        df = pd.DataFrame(data, dtype=object)
        ctx = {
            "business_domain": "Ops",
            "business_purpose": "Omission reconciliation test.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": None,
        }
        bp_dict = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[
                {"column": "email_status", "expected_format": "email", "description": "bad status email"},
                *[{"column": c, "expected_format": "numeric", "description": f"num {c}"} for c in num_cols],
            ],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp_dict)
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            rev = body["offline_review"]
            enabled_val = [r for r in body["suggested_rules"]["validity_checks"] if r["enabled"]]
            enabled_labels = {f"validity:{r['column']}:{r['expected_format']}" for r in enabled_val}
            self.assertEqual(len(enabled_val), MAX_SUGGESTED_RULES)
            self.assertNotIn("validity:email_status:email", enabled_labels)
            self.assertIn("validity:n11:numeric", enabled_labels)
            om_labels = {o["signature_label"] for o in rev["omitted_rules"]}
            self.assertEqual(om_labels, set())
            self.assertEqual(enabled_labels & om_labels, set())
            self.assertEqual([c for c in rev["initial_corrections"] if c["code"] == "rule_cap_exceeded"], [])
            self.assertTrue(
                any(c["action"] == "restored_omitted_check" and "validity:n11:numeric" in c["message"] for c in rev["initial_corrections"])
            )
            self.assertIn("0 omitted", body["overall_strategy"])
            self.assertTrue(any(e["signature_label"] == "validity:email_status:email" for e in rev["excluded_rules"]))

            # Preview keeps omitted_rules empty
            prev = client.post(
                f"/api/datasets/{up['dataset_id']}/blueprints/{body['blueprint_id']}/preview",
                json={
                    "blueprint_id": body["blueprint_id"],
                    "weights": body["weights"],
                    "rules": body["suggested_rules"],
                    "questionnaire": ctx,
                },
            )
            self.assertEqual(prev.status_code, 200, prev.text)
            self.assertEqual(prev.json()["omitted_rules"], [])

            # Revision keeps omitted_rules empty (including when analyst disables a restored rule)
            restored_rule = next(r for r in enabled_val if r["column"] == "n11")
            rev_resp = client.post(
                f"/api/datasets/{up['dataset_id']}/blueprints/{body['blueprint_id']}/revisions",
                json={
                    "profile_id": up["profile_id"],
                    "questionnaire": ctx,
                    "weights": body["weights"],
                    "switches": [{"id": r["id"], "enabled": r["id"] != restored_rule["id"]} for r in enabled_val],
                    "custom": [],
                },
            )
            self.assertEqual(rev_resp.status_code, 200, rev_resp.text)
            rev_body = rev_resp.json()
            self.assertEqual(rev_body["offline_review"]["omitted_rules"], [])
            self.assertTrue(
                any(
                    i["code"] == "technical_coverage_gap" and "n11" in i["message"] and "disabled" in i["message"]
                    for i in rev_body["offline_review"]["unresolved_issues"]
                )
            )

            # Approved provenance persists omitted_count == 0
            sc = client.post(
                f"/api/datasets/{up['dataset_id']}/score",
                json={
                    "blueprint_id": rev_body["blueprint_id"],
                    "weights": rev_body["weights"],
                    "rules": rev_body["suggested_rules"],
                    "questionnaire": ctx,
                },
                headers={ollama_demo.REVIEW_HEADER: rev_body["offline_review"]["review_fingerprint"]},
            )
            self.assertEqual(sc.status_code, 200, sc.text)
            self.assertEqual(sc.json()["approved_config"]["evidence"]["offline_provenance"]["omitted_count"], 0)

        # Contrast case: 1 bad email + 13 valid numeric fields -> 12 enabled, 1 genuine omission (n12), omitted_count == 1
        num_cols_13 = [f"n{i:02d}" for i in range(13)]
        data_13 = {"email_status": ["open", "closed", "open", "closed", "pending", "open"]}
        for c in num_cols_13:
            data_13[c] = ["1", "2", "3", "4", "5", "6"]
        df_13 = pd.DataFrame(data_13, dtype=object)
        bp_13 = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[
                {"column": "email_status", "expected_format": "email", "description": "bad status email"},
                *[{"column": c, "expected_format": "numeric", "description": f"num {c}"} for c in num_cols_13],
            ],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            up13, resp13, _ = _run_api_offline(client, _df_to_csv_bytes(df_13), ctx, bp_13)
            self.assertEqual(resp13.status_code, 200, resp13.text)
            body13 = resp13.json()
            rev13 = body13["offline_review"]
            enabled_13 = {f"validity:{r['column']}:{r['expected_format']}" for r in body13["suggested_rules"]["validity_checks"] if r["enabled"]}
            om_13 = [o["signature_label"] for o in rev13["omitted_rules"]]
            self.assertEqual(len(enabled_13), MAX_SUGGESTED_RULES)
            self.assertEqual(om_13, ["validity:n12:numeric"])
            self.assertEqual(enabled_13 & set(om_13), set())
            cap_corrs = [c for c in rev13["initial_corrections"] if c["code"] == "rule_cap_exceeded"]
            self.assertEqual(len(cap_corrs), 1)
            self.assertIn("1 ", cap_corrs[0]["message"])
            self.assertIn("1 omitted", body13["overall_strategy"])
            sc13 = client.post(
                f"/api/datasets/{up13['dataset_id']}/score",
                json={
                    "blueprint_id": body13["blueprint_id"],
                    "weights": body13["weights"],
                    "rules": body13["suggested_rules"],
                    "questionnaire": ctx,
                },
                headers={ollama_demo.REVIEW_HEADER: rev13["review_fingerprint"]},
            )
            self.assertEqual(sc13.status_code, 200, sc13.text)
            self.assertEqual(sc13.json()["approved_config"]["evidence"]["offline_provenance"]["omitted_count"], 1)

        # Edge case: unrequested weak email pushed past cap at position 13 -> excluded, not falsely counted as omitted
        bp_tail_email = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[
                *[{"column": c, "expected_format": "numeric", "description": f"num {c}"} for c in num_cols],
                {"column": "email_status", "expected_format": "email", "description": "tail weak email"},
            ],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            _up_t, resp_t, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx, bp_tail_email)
            self.assertEqual(resp_t.status_code, 200, resp_t.text)
            rev_t = resp_t.json()["offline_review"]
            self.assertEqual(rev_t["omitted_rules"], [])
            self.assertEqual([c for c in rev_t["initial_corrections"] if c["code"] == "rule_cap_exceeded"], [])
            self.assertTrue(
                any(
                    e["signature_label"] == "validity:email_status:email" and e["reason_code"] == "insufficient_email_evidence"
                    for e in rev_t["excluded_rules"]
                )
            )

    def test_r3_finding3_explicit_requirements_independent_of_email_floor_and_full_cap(self):
        from backend import ollama_demo

        h = _helpers()
        # Part A: explicit vs inferred email on small (4/4) and weak (3/6) samples
        email_samples = (
            ("small_4_of_4", ["a@example.org", "b@example.org", "c@example.org", "d@example.org", "", ""], 4, 0),
            ("weak_3_of_6", ["a@example.org", "b@example.org", "c@example.org", "bad1", "bad2", "bad3"], 6, 3),
        )
        for sample_label, vals, expected_checked, expected_failed in email_samples:
            df = pd.DataFrame(
                {
                    "rec_k": ["1", "2", "3", "4", "5", "6"],
                    "contact": vals,
                    "amt": ["10", "20", "30", "40", "50", "60"],
                },
                dtype=object,
            )
            bp_omit = _make_bp_dict(
                weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
                validity=[{"column": "amt", "expected_format": "numeric", "description": "amt only"}],
            )
            with self.subTest(sample=sample_label, explicit=True):
                ctx_exp = {
                    "business_domain": "CRM",
                    "business_purpose": "Explicit email test.",
                    "primary_key_column": "rec_k",
                    "date_column": None,
                    "freshness": "historical",
                    "critical_rules_notes": "contact must be valid email.",
                }
                with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
                    provider_cls, model_cls = _planner_provider_cls()
                    up = h._upload_csv(client, _df_to_csv_bytes(df), name=f"{sample_label}_exp.csv")
                    transport, calls = h._make_transport([lambda _b: h._chat_ok(bp_omit), lambda _b: h._chat_ok(bp_omit)])
                    provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                    with patch.object(ollama_demo, "build_provider", return_value=provider):
                        resp = client.post(
                            f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                            json=ctx_exp,
                        )
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 2)
                    body = resp.json()
                    rev = body["offline_review"]
                    self.assertEqual(rev["executable_covered_count"], 1)
                    self.assertEqual(rev["executable_total_count"], 1)
                    rule = next(r for r in body["suggested_rules"]["validity_checks"] if r["column"] == "contact" and r["expected_format"] == "email")
                    self.assertNotIn(">=5", rule["description"])
                    self.assertNotIn("80%", rule["description"])
                    prev = next(p for p in rev["previews"] if p["rule_id"] == rule["id"])
                    self.assertEqual(prev["status"], "evaluated")
                    self.assertEqual(prev["checked"], expected_checked)
                    self.assertEqual(prev["failed"], expected_failed)

            with self.subTest(sample=sample_label, explicit=False):
                ctx_inf = {
                    "business_domain": "CRM",
                    "business_purpose": "Inferred email test.",
                    "primary_key_column": "rec_k",
                    "date_column": None,
                    "freshness": "historical",
                    "critical_rules_notes": None,
                }
                with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
                    _up, resp, _ = _run_api_offline(client, _df_to_csv_bytes(df), ctx_inf, bp_omit)
                    self.assertEqual(resp.status_code, 200, resp.text)
                    val_pairs = {(r["column"], r["expected_format"]) for r in resp.json()["suggested_rules"]["validity_checks"]}
                    self.assertNotIn(("contact", "email"), val_pairs)

        # Part B: Full optional cap (12 optional numeric checks on 13 numeric fields) + explicit req on 13th field, both profile orders
        cols13 = [f"n{i:02d}" for i in range(13)]
        for order_label, ordered_cols in (("forward", cols13), ("reversed", list(reversed(cols13)))):
            with self.subTest(full_cap_order=order_label):
                df13 = pd.DataFrame({c: ["1", "2", "3", "4", "5", "6"] for c in ordered_cols}, dtype=object)
                ctx13 = {
                    "business_domain": "Ops",
                    "business_purpose": "Full optional cap priority.",
                    "primary_key_column": None,
                    "date_column": None,
                    "freshness": "historical",
                    "critical_rules_notes": "n12 must be numeric.",
                }
                bp12_opt = _make_bp_dict(
                    weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
                    validity=[{"column": f"n{i:02d}", "expected_format": "numeric", "description": "opt"} for i in range(12)],
                )
                with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
                    provider_cls, model_cls = _planner_provider_cls()
                    up = h._upload_csv(client, _df_to_csv_bytes(df13), name=f"fullcap_{order_label}.csv")
                    transport, calls = h._make_transport([lambda _b: h._chat_ok(bp12_opt), lambda _b: h._chat_ok(bp12_opt)])
                    provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                    with patch.object(ollama_demo, "build_provider", return_value=provider):
                        resp = client.post(
                            f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                            json=ctx13,
                        )
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 2)
                    body = resp.json()
                    rev = body["offline_review"]
                    enabled_labels = {
                        f"validity:{r['column']}:{r['expected_format']}"
                        for r in body["suggested_rules"]["validity_checks"]
                        if r["enabled"]
                    }
                    self.assertEqual(len(enabled_labels), MAX_SUGGESTED_RULES)
                    self.assertIn("validity:n12:numeric", enabled_labels)
                    self.assertEqual(rev["executable_covered_count"], 1)
                    self.assertEqual(rev["executable_total_count"], 1)
                    om_labels = [o["signature_label"] for o in rev["omitted_rules"]]
                    self.assertEqual(om_labels, ["validity:n11:numeric"])
                    self.assertEqual(enabled_labels & set(om_labels), set())
                    self.assertEqual(rev["attempts"]["retry_count"], 1)
                    self.assertEqual(rev["attempts"]["used_attempt"], 1)
                    self.assertIsNotNone(rev["attempts"]["second_attempt"])
                    sc = client.post(
                        f"/api/datasets/{up['dataset_id']}/score",
                        json={
                            "blueprint_id": body["blueprint_id"],
                            "weights": body["weights"],
                            "rules": body["suggested_rules"],
                            "questionnaire": ctx13,
                        },
                        headers={ollama_demo.REVIEW_HEADER: rev["review_fingerprint"]},
                    )
                    self.assertEqual(sc.status_code, 200, sc.text)
                    self.assertEqual(sc.json()["approved_config"]["evidence"]["offline_provenance"]["omitted_count"], 1)

        # Edge case: explicit email + 12 auto numeric cols when model leaves validity_checks empty -> retain auto mode
        auto_data = {f"n{i:02d}": ["1", "2", "3", "4", "5", "6"] for i in range(12)}
        auto_data["contact"] = ["a@example.org", "b@example.org", "c@example.org", "bad1", "bad2", "bad3"]
        df_auto_exp = pd.DataFrame(auto_data, dtype=object)
        ctx_auto_exp = {
            "business_domain": "Ops",
            "business_purpose": "Auto mode explicit email preservation.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": "contact must be valid email.",
        }
        bp_empty = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            provider_cls, model_cls = _planner_provider_cls()
            up = h._upload_csv(client, _df_to_csv_bytes(df_auto_exp), name="auto_exp_email.csv")
            transport, calls = h._make_transport([lambda _b: h._chat_ok(bp_empty), lambda _b: h._chat_ok(bp_empty)])
            provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp = client.post(
                    f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                    json=ctx_auto_exp,
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            rev = body["offline_review"]
            self.assertTrue(rev["implicit_validity_active"])
            self.assertEqual(body["suggested_rules"]["validity_checks"], [])
            self.assertEqual(len(rev["resolved_validity_checks"]), 12)
            self.assertEqual(rev["executable_covered_count"], 0)
            self.assertEqual(rev["executable_total_count"], 1)
            self.assertEqual([o["signature_label"] for o in rev["omitted_rules"]], ["validity:contact:email"])
            self.assertTrue(
                any(c["action"] == "retained_implicit_validity" and c["code"] == "rule_cap_exceeded" for c in rev["initial_corrections"])
            )

        # Edge case: 11 optional numeric + 1 explicit consistency + 1 explicit missing numeric -> consistency kept!
        df_mix = pd.DataFrame(
            {
                **{f"n{i:02d}": ["1", "2", "3", "4", "5", "6"] for i in range(12)},
                "start_d": [f"2026-01-0{i}" for i in range(1, 7)],
                "end_d": [f"2026-02-0{i}" for i in range(1, 7)],
            },
            dtype=object,
        )
        ctx_mix = {
            "business_domain": "Ops",
            "business_purpose": "Protect explicit consistency.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": "end_d must be on or after start_d. n11 must be numeric.",
        }
        bp_mix = _make_bp_dict(
            weights={"completeness": 30, "uniqueness": 20, "validity": 25, "timeliness": 0, "consistency": 25, "accuracy": 0},
            validity=[{"column": f"n{i:02d}", "expected_format": "numeric", "description": "opt"} for i in range(11)],
            consistency=[{"left_col": "end_d", "operator": ">=", "right_col": "start_d", "description": "dates"}],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            provider_cls, model_cls = _planner_provider_cls()
            up = h._upload_csv(client, _df_to_csv_bytes(df_mix), name="mix_cap.csv")
            transport, _ = h._make_transport([lambda _b: h._chat_ok(bp_mix), lambda _b: h._chat_ok(bp_mix)])
            provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp = client.post(
                    f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                    json=ctx_mix,
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertEqual(len(body["suggested_rules"]["consistency_rules"]), 1)
            self.assertEqual(len(body["suggested_rules"]["validity_checks"]), 11)
            self.assertIn("n11", {r["column"] for r in body["suggested_rules"]["validity_checks"]})
            enabled_mix = {
                f"validity:{r['column']}:{r['expected_format']}"
                for r in body["suggested_rules"]["validity_checks"]
                if r["enabled"]
            } | {
                f"consistency:{r['left_col']}{r['operator']}{r['right_col']}"
                for r in body["suggested_rules"]["consistency_rules"]
                if r["enabled"]
            }
            om_mix = [o["signature_label"] for o in body["offline_review"]["omitted_rules"]]
            self.assertEqual(om_mix, ["validity:n10:numeric", "validity:start_d:datetime", "validity:end_d:datetime"])
            self.assertEqual(enabled_mix & set(om_mix), set())
            self.assertEqual(body["offline_review"]["executable_covered_count"], 2)
            self.assertEqual(body["offline_review"]["executable_total_count"], 2)

        # Edge case: 12 accepted explicit numeric checks + 13th explicit -> NEVER evict accepted explicit
        ctx_all_exp = {
            "business_domain": "Ops",
            "business_purpose": "Never evict accepted explicit.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": " ".join(f"{c} must be numeric." for c in cols13),
        }
        df13_fwd = pd.DataFrame({c: ["1", "2", "3", "4", "5", "6"] for c in cols13}, dtype=object)
        bp12_exp = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": f"n{i:02d}", "expected_format": "numeric", "description": "exp"} for i in range(12)],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            provider_cls, model_cls = _planner_provider_cls()
            up = h._upload_csv(client, _df_to_csv_bytes(df13_fwd), name="all_exp_cap.csv")
            transport, _ = h._make_transport([lambda _b: h._chat_ok(bp12_exp), lambda _b: h._chat_ok(bp12_exp)])
            provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp = client.post(
                    f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                    json=ctx_all_exp,
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            kept = {r["column"] for r in body["suggested_rules"]["validity_checks"]}
            self.assertEqual(kept, {f"n{i:02d}" for i in range(12)})
            self.assertEqual([o["signature_label"] for o in body["offline_review"]["omitted_rules"]], ["validity:n12:numeric"])
            self.assertEqual(body["offline_review"]["executable_covered_count"], 12)
            self.assertEqual(body["offline_review"]["executable_total_count"], 13)

        # Edge case: opt-out and type conflict still block explicit email completion
        df_guard = pd.DataFrame(
            {"contact": ["a@example.org", "b@example.org", "bad", "bad", "bad", "bad"], "num_col": ["1", "2", "3", "4", "5", "6"]},
            dtype=object,
        )
        ctx_guard = {
            "business_domain": "CRM",
            "business_purpose": "Opt-out and type safety.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": "contact must be valid email. Do not validate contact. num_col must be valid email.",
        }
        bp_guard = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[{"column": "num_col", "expected_format": "numeric", "description": "num"}],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            provider_cls, model_cls = _planner_provider_cls()
            up_g = h._upload_csv(client, _df_to_csv_bytes(df_guard), name="guard_cap.csv")
            transport, _ = h._make_transport([lambda _b: h._chat_ok(bp_guard), lambda _b: h._chat_ok(bp_guard)])
            provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp_g = client.post(
                    f"/api/datasets/{up_g['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up_g['profile_id']}",
                    json=ctx_guard,
                )
            self.assertEqual(resp_g.status_code, 200, resp_g.text)
            pairs_g = {(r["column"], r["expected_format"]) for r in resp_g.json()["suggested_rules"]["validity_checks"]}
            self.assertNotIn(("contact", "email"), pairs_g)
            self.assertNotIn(("num_col", "email"), pairs_g)


class TestWave1Round4CodexFixes(unittest.TestCase):
    """Regressions reproducing and verifying Round 3 Codex findings 1 and 2."""

    def test_r4_finding1_mixed_type_explicit_numeric_and_date_without_extra_bool(self):
        from backend import ollama_demo
        from backend.scoring import run_deterministic_scoring as real_score

        h = _helpers()
        cases = (
            (
                "mixed_numeric_no_bool",
                ["10", "20", "30", "40", "BAD_A", "BAD_B"],
                "measure must be numeric.",
                "numeric",
                False,
            ),
            (
                "mixed_numeric_with_bool",
                ["10", "20", "30", "40", "BAD_A", "BAD_B"],
                "measure must be numeric.",
                "numeric",
                True,
            ),
            (
                "mixed_date_no_bool",
                ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "NOT_DATE_1", "NOT_DATE_2"],
                "measure must be a valid date.",
                "datetime",
                False,
            ),
            (
                "mixed_date_with_bool",
                ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "NOT_DATE_1", "NOT_DATE_2"],
                "measure must be a valid date.",
                "datetime",
                True,
            ),
        )
        for label, measure_vals, note, expected_fmt, include_bool in cases:
            with self.subTest(case=label):
                data: dict[str, list[str]] = {
                    "ref_num": ["1", "2", "3", "4", "5", "6"],
                    "measure": measure_vals,
                }
                if include_bool:
                    data["flag_x"] = ["true", "false", "true", "false", "true", "false"]
                df = pd.DataFrame(data, dtype=object)
                prof = profile_dataframe(df, f"{label}.csv", None)
                col_types = {c["name"]: c["inferred_type"] for c in prof["columns"]}
                self.assertEqual(col_types["ref_num"], "numeric")
                self.assertEqual(col_types["measure"], "text")
                if include_bool:
                    self.assertEqual(col_types["flag_x"], "boolean")

                ctx = {
                    "business_domain": "Operations",
                    "business_purpose": "Mixed column explicit technical check.",
                    "primary_key_column": None,
                    "date_column": None,
                    "freshness": "historical",
                    "critical_rules_notes": note,
                }
                bp_empty = _make_bp_dict(
                    weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
                    validity=[],
                )
                with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
                    provider_cls, model_cls = _planner_provider_cls()
                    up = h._upload_csv(client, _df_to_csv_bytes(df), name=f"{label}.csv")
                    transport, calls = h._make_transport([lambda _b: h._chat_ok(bp_empty), lambda _b: h._chat_ok(bp_empty)])
                    provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                    with patch.object(ollama_demo, "build_provider", return_value=provider):
                        resp = client.post(
                            f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                            json=ctx,
                        )
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 2)
                    body = resp.json()
                    rev = body["offline_review"]
                    self.assertEqual(rev["executable_covered_count"], 1)
                    self.assertEqual(rev["executable_total_count"], 1)
                    val_rules = body["suggested_rules"]["validity_checks"]
                    val_pairs = {(r["column"], r["expected_format"]) for r in val_rules if r["enabled"]}
                    self.assertIn(("measure", expected_fmt), val_pairs)
                    self.assertIn(("ref_num", "numeric"), val_pairs)
                    if include_bool:
                        self.assertIn(("flag_x", "boolean"), val_pairs)
                    m_rule = next(r for r in val_rules if r["column"] == "measure" and r["expected_format"] == expected_fmt)
                    m_prev = next(p for p in rev["previews"] if p["rule_id"] == m_rule["id"])
                    self.assertEqual(m_prev["status"], "evaluated")
                    self.assertEqual(m_prev["checked"], 6)
                    self.assertEqual(m_prev["failed"], 2)
                    r_rule = next(r for r in val_rules if r["column"] == "ref_num" and r["expected_format"] == "numeric")
                    r_prev = next(p for p in rev["previews"] if p["rule_id"] == r_rule["id"])
                    self.assertEqual(r_prev["checked"], 6)
                    self.assertEqual(r_prev["failed"], 0)
                    # Preview endpoint and approved score agree with independent scorer control
                    sc = client.post(
                        f"/api/datasets/{up['dataset_id']}/score",
                        json={
                            "blueprint_id": body["blueprint_id"],
                            "weights": body["weights"],
                            "rules": body["suggested_rules"],
                            "questionnaire": ctx,
                        },
                        headers={ollama_demo.REVIEW_HEADER: rev["review_fingerprint"]},
                    )
                    self.assertEqual(sc.status_code, 200, sc.text)
                    ctrl = real_score(
                        df=df,
                        profile=prof,
                        weights=DimensionWeights.model_validate(body["weights"]),
                        rules=SuggestedRules.model_validate(body["suggested_rules"]),
                        questionnaire=ContextQuestionnaire.model_validate(ctx),
                        reference_now=FROZEN_NOW,
                    )
                    self.assertEqual(sc.json()["overall_score"], ctrl["overall_score"])
                    val_dim = next(d for d in sc.json()["dimensions"] if d["dimension"] == "validity")
                    self.assertEqual(val_dim["failed_count"], 2)

    def test_r4_finding2_preserve_wide_automatic_coverage_on_11_12_and_16_columns(self):
        from backend import ollama_demo
        from backend.scoring import run_deterministic_scoring as real_score

        h = _helpers()
        rows_per_col = 20
        for n_num, expect_retained in ((11, False), (12, True), (16, True)):
            with self.subTest(num_cols=n_num):
                data: dict[str, list[str]] = {
                    f"n{i:02d}": [str(r + 1) for r in range(rows_per_col)] for i in range(n_num)
                }
                # Put one malformed numeric value in the trailing column while keeping profiler type == numeric (19/20 = 95%).
                last_col = f"n{n_num - 1:02d}"
                data[last_col][-1] = "BAD_NUM"
                # Weak explicit email (3/20 matches) plus blank padding so optional inference would not add it.
                data["contact"] = ["a@example.org", "b@example.org", "c@example.org", "bad1", "bad2", "bad3"] + [""] * (rows_per_col - 6)
                df = pd.DataFrame(data, dtype=object)
                prof = profile_dataframe(df, f"wide_{n_num}.csv", None)
                last_type = next(c["inferred_type"] for c in prof["columns"] if c["name"] == last_col)
                self.assertEqual(last_type, "numeric")

                ctx = {
                    "business_domain": "Ops",
                    "business_purpose": "Wide automatic preservation test.",
                    "primary_key_column": None,
                    "date_column": None,
                    "freshness": "historical",
                    "critical_rules_notes": "contact must be valid email.",
                }
                bp_empty = _make_bp_dict(
                    weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
                    validity=[],
                )
                with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
                    provider_cls, model_cls = _planner_provider_cls()
                    up = h._upload_csv(client, _df_to_csv_bytes(df), name=f"wide_{n_num}.csv")
                    transport, calls = h._make_transport([lambda _b: h._chat_ok(bp_empty), lambda _b: h._chat_ok(bp_empty)])
                    provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
                    with patch.object(ollama_demo, "build_provider", return_value=provider):
                        resp = client.post(
                            f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                            json=ctx,
                        )
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertEqual([p for _, p, _ in calls].count("/api/chat"), 2)
                    body = resp.json()
                    rev = body["offline_review"]

                    if not expect_retained:
                        # 11 auto + 1 requested email == 12: all fit!
                        self.assertFalse(rev["implicit_validity_active"])
                        enabled_val = [r for r in body["suggested_rules"]["validity_checks"] if r["enabled"]]
                        self.assertEqual(len(enabled_val), MAX_SUGGESTED_RULES)
                        self.assertTrue(any(r["column"] == "contact" and r["expected_format"] == "email" for r in enabled_val))
                        self.assertEqual(rev["executable_covered_count"], 1)
                        self.assertEqual(rev["executable_total_count"], 1)
                        self.assertEqual(rev["omitted_rules"], [])
                        expected_val_fails = 4  # 1 trailing numeric + 3 invalid emails
                    else:
                        # 12 or 16 auto + 1 requested email > 12: retain automatic mode, omit ONLY the unmet requested field.
                        self.assertTrue(rev["implicit_validity_active"])
                        self.assertEqual(body["suggested_rules"]["validity_checks"], [])
                        self.assertEqual(len(rev["resolved_validity_checks"]), n_num)
                        resolved_cols = {r["column"] for r in rev["resolved_validity_checks"]}
                        self.assertEqual(resolved_cols, {f"n{i:02d}" for i in range(n_num)})
                        self.assertEqual(rev["executable_covered_count"], 0)
                        self.assertEqual(rev["executable_total_count"], 1)
                        om_labels = [o["signature_label"] for o in rev["omitted_rules"]]
                        self.assertEqual(om_labels, ["validity:contact:email"])
                        self.assertTrue(any(i["code"] == "uncovered_requirement" for i in rev["unresolved_issues"]))
                        self.assertTrue(
                            any(c["action"] == "retained_implicit_validity" and c["code"] == "rule_cap_exceeded" for c in rev["initial_corrections"])
                        )
                        self.assertEqual(rev["attempts"]["retry_count"], 1)
                        self.assertEqual(rev["attempts"]["used_attempt"], 1)
                        self.assertIsNotNone(rev["attempts"]["second_attempt"])
                        self.assertEqual(rev["attempts"]["final_status"], "accepted_with_gaps")
                        self.assertEqual(rev["weight_report"]["is_usable"], True)
                        self.assertNotIn("validity", rev["weight_report"]["unavailable_dimensions"])
                        expected_val_fails = 1  # trailing numeric column failure MUST still be detected!

                    sc = client.post(
                        f"/api/datasets/{up['dataset_id']}/score",
                        json={
                            "blueprint_id": body["blueprint_id"],
                            "weights": body["weights"],
                            "rules": body["suggested_rules"],
                            "questionnaire": ctx,
                        },
                        headers={ollama_demo.REVIEW_HEADER: rev["review_fingerprint"]},
                    )
                    self.assertEqual(sc.status_code, 200, sc.text)
                    ctrl = real_score(
                        df=df,
                        profile=prof,
                        weights=DimensionWeights.model_validate(body["weights"]),
                        rules=SuggestedRules.model_validate(body["suggested_rules"]),
                        questionnaire=ContextQuestionnaire.model_validate(ctx),
                        reference_now=FROZEN_NOW,
                    )
                    self.assertEqual(sc.json()["overall_score"], ctrl["overall_score"])
                    val_dim = next(d for d in sc.json()["dimensions"] if d["dimension"] == "validity")
                    self.assertEqual(val_dim["failed_count"], expected_val_fails)
                    expected_om = 0 if not expect_retained else 1
                    self.assertEqual(sc.json()["approved_config"]["evidence"]["offline_provenance"]["omitted_count"], expected_om)

        # Adjacent edge case: 12 auto numeric cols + mixed text-inferred explicit numeric req -> retain auto mode cleanly!
        mixed_wide = {f"n{i:02d}": [str(r + 1) for r in range(rows_per_col)] for i in range(12)}
        mixed_wide["measure"] = ["10", "20", "30", "40", "BAD_A", "BAD_B"] + [""] * (rows_per_col - 6)
        df_mw = pd.DataFrame(mixed_wide, dtype=object)
        ctx_mw = {
            "business_domain": "Ops",
            "business_purpose": "Wide auto plus mixed explicit numeric.",
            "primary_key_column": None,
            "date_column": None,
            "freshness": "historical",
            "critical_rules_notes": "measure must be numeric.",
        }
        bp_empty = _make_bp_dict(
            weights={"completeness": 40, "uniqueness": 30, "validity": 30, "timeliness": 0, "consistency": 0, "accuracy": 0},
            validity=[],
        )
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _factory, _tmp):
            provider_cls, model_cls = _planner_provider_cls()
            up = h._upload_csv(client, _df_to_csv_bytes(df_mw), name="wide_mixed_num.csv")
            transport, _ = h._make_transport([lambda _b: h._chat_ok(bp_empty), lambda _b: h._chat_ok(bp_empty)])
            provider = provider_cls(model_cls(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
            with patch.object(ollama_demo, "build_provider", return_value=provider):
                resp = client.post(
                    f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
                    json=ctx_mw,
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            rev = resp.json()["offline_review"]
            self.assertTrue(rev["implicit_validity_active"])
            self.assertEqual(len(rev["resolved_validity_checks"]), 12)
            self.assertEqual([o["signature_label"] for o in rev["omitted_rules"]], ["validity:measure:numeric"])
            self.assertEqual(rev["executable_covered_count"], 0)
            self.assertEqual(rev["executable_total_count"], 1)


if __name__ == "__main__":
    unittest.main()
