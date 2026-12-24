"""Focused unit tests for Wave 1D requirements, preview parity, verification, and weights."""

from __future__ import annotations

import copy
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import pandas as pd

from backend.ollama_preview import (
    EXTREME_IMPACT_THRESHOLD_PCT,
    preview_rule,
    preview_suggested_rules,
)
from backend.ollama_requirements import extract_requirements, match_column_reference
from backend.ollama_verification import (
    MAX_SUGGESTED_RULES,
    WEIGHT_SUM_TOLERANCE,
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
from backend.scoring import run_deterministic_scoring

REF_UTC = datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc)


def _bp(
    *,
    weights: dict[str, float] | None = None,
    validity: list[ValidityRuleLLM] | None = None,
    consistency: list[ConsistencyRuleLLM] | None = None,
    accuracy: list[AccuracyRuleLLM] | None = None,
    strategy: str = "Verify explicit requirements.",
    rationales: dict[str, str] | None = None,
) -> BlueprintLLMOutput:
    w = weights or {
        "completeness": 20.0,
        "uniqueness": 15.0,
        "validity": 20.0,
        "consistency": 15.0,
        "accuracy": 15.0,
        "timeliness": 15.0,
    }
    r = rationales or {
        "completeness": "Checks all cells.",
        "uniqueness": "Checks key uniqueness.",
        "validity": "Checks required formats.",
        "consistency": "Checks stated comparisons.",
        "accuracy": "Checks stated bounds and lists.",
        "timeliness": "Checks configured freshness.",
    }
    return BlueprintLLMOutput(
        weights=DimensionWeights(**w),
        overall_strategy=strategy,
        dimension_rationales=DimensionRationales(**r),
        suggested_rules=SuggestedRulesLLM(
            validity_checks=validity or [],
            consistency_rules=consistency or [],
            accuracy_rules=accuracy or [],
        ),
    )


class TestOllamaRequirements(unittest.TestCase):
    def test_sales_wording_and_renamed_columns(self) -> None:
        df = pd.DataFrame(
            {
                "order_id": ["1", "2", "3", "4", "5"],
                "order_date": ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"],
                "ship_date": ["2026-12-02", "2026-12-01", "2026-12-03", "2026-12-05", "2026-12-04"],
                "amount": ["10", "20", "30", "40", "50"],
                "customer_email": ["a@b.com", "c@d.com", "e@f.com", "g@h.com", "i@j.com"],
                "status": ["completed", "pending", "shipped", "cancelled", "completed"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "sales_syn.csv", None)
        q = ContextQuestionnaire(
            business_domain="Sales / CRM",
            business_purpose="Audit order quality.",
            primary_key_column="order_id",
            date_column="order_date",
            freshness=FreshnessOptionEnum.thirty_days,
            critical_rules_notes=(
                "Amount must be positive. Validate customer email and order date. "
                "Shipping must be on or after the order date. "
                "Status must be completed, pending, shipped or cancelled."
            ),
        )
        rep = extract_requirements(prof, q)
        exec_reqs = [r for r in rep.requirements if r.executable]
        self.assertEqual(len(exec_reqs), 5)
        self.assertTrue(any(r.kind == "validity" and r.column == "amount" and r.expected_format == ValidityFormatEnum.positive for r in exec_reqs))
        self.assertTrue(any(r.kind == "validity" and r.column == "customer_email" and r.expected_format == ValidityFormatEnum.email for r in exec_reqs))
        self.assertTrue(any(r.kind == "validity" and r.column == "order_date" and r.expected_format == ValidityFormatEnum.datetime for r in exec_reqs))
        self.assertTrue(
            any(
                r.kind == "consistency"
                and r.left_col == "ship_date"
                and r.operator == ComparisonOperatorEnum.ge
                and r.right_col == "order_date"
                for r in exec_reqs
            )
        )
        status_req = next(r for r in exec_reqs if r.kind == "accuracy_list" and r.column == "status")
        self.assertEqual({v.lower() for v in (status_req.allowed_values or ())}, {"completed", "pending", "shipped", "cancelled"})
        self.assertEqual(rep.contradictions, ())

        # Synthetic renamed columns using symbolic forms
        df_r = pd.DataFrame(
            {
                "rec_ref": ["1", "2", "3", "4", "5"],
                "dt_a": ["2026-12-01"] * 5,
                "dt_b": ["2026-12-02"] * 5,
                "val_usd": ["10", "20", "30", "40", "50"],
                "tier_cd": ["gold", "silver", "bronze", "gold", "silver"],
                "score_n": ["1", "2", "3", "4", "5"],
            },
            dtype=object,
        )
        prof_r = profile_dataframe(df_r, "renamed.csv", None)
        q_r = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Renamed check.",
            primary_key_column="rec_ref",
            critical_rules_notes=(
                "val_usd > 0; dt_b >= dt_a; 1 <= score_n <= 5; "
                "tier_cd in [gold, silver, bronze]."
            ),
        )
        rep_r = extract_requirements(prof_r, q_r)
        exec_r = [r for r in rep_r.requirements if r.executable]
        self.assertEqual(len(exec_r), 4)
        self.assertTrue(any(r.kind == "validity" and r.column == "val_usd" and r.expected_format == ValidityFormatEnum.positive for r in exec_r))
        self.assertTrue(any(r.kind == "consistency" and r.left_col == "dt_b" and r.right_col == "dt_a" and r.operator == ComparisonOperatorEnum.ge for r in exec_r))
        self.assertTrue(any(r.kind == "accuracy_range" and r.column == "score_n" and r.min_val == 1.0 and r.max_val == 5.0 for r in exec_r))
        self.assertTrue(any(r.kind == "accuracy_list" and r.column == "tier_cd" for r in exec_r))

    def test_inventory_tickets_power_energy_and_ledger_wordings(self) -> None:
        # Inventory
        df_inv = pd.DataFrame(
            {"sku": ["A", "B", "C"], "units_in_stock": ["10", "20", "30"], "reorder_level": ["5", "10", "15"], "price": ["1", "2", "3"]},
            dtype=object,
        )
        q_inv = ContextQuestionnaire(
            business_domain="Inventory",
            business_purpose="Audit stock.",
            primary_key_column="sku",
            critical_rules_notes="Units in stock and reorder level must each be non-negative. Price must be positive. Stock can be below or above the reorder level.",
        )
        rep_inv = extract_requirements(profile_dataframe(df_inv, "inv.csv", None), q_inv)
        self.assertIn(("reorder_level", "units_in_stock"), rep_inv.forbidden_pairs)
        self.assertEqual(len([r for r in rep_inv.requirements if r.executable]), 3)

        # Tickets
        df_tk = pd.DataFrame(
            {
                "Ticket ID": ["1", "2", "3"],
                "Customer Email": ["a@b.com"] * 3,
                "Date of Purchase": ["2026-10-01"] * 3,
                "First Response Time": ["2026-10-02"] * 3,
                "Time to Resolution": ["2026-10-03"] * 3,
                "Customer Satisfaction Rating": ["4", "5", ""],
                "Ticket Status": ["Open", "Closed", "Pending Customer Response"],
            },
            dtype=object,
        )
        q_tk = ContextQuestionnaire(
            business_domain="Support",
            business_purpose="Audit tickets.",
            primary_key_column="Ticket ID",
            critical_rules_notes=(
                "Validate customer email and date of purchase. Resolution must be on or after first response. "
                "Ratings are 1 to 5 inclusive. Status must be Open, Closed or Pending Customer Response. "
                "Unresolved tickets may lack resolution or rating."
            ),
        )
        rep_tk = extract_requirements(profile_dataframe(df_tk, "tk.csv", None), q_tk)
        self.assertEqual(len([r for r in rep_tk.requirements if r.executable]), 5)
        self.assertIn("Time to Resolution", rep_tk.optional_blank_columns)
        self.assertIn("Customer Satisfaction Rating", rep_tk.optional_blank_columns)

        # Power
        df_pw = pd.DataFrame(
            {
                "Receipt No": ["1", "2", "3"],
                "Application Date": ["2026-10-01"] * 3,
                "Application Verification Date": ["2026-10-02"] * 3,
                "Survey Date": ["2026-10-03"] * 3,
                "Survey Approval": ["2026-10-04"] * 3,
                "Load (KW)": ["5", "10", "15"],
                "Total Cycle Time (Days)": ["0", "2", "4"],
            },
            dtype=object,
        )
        q_pw = ContextQuestionnaire(
            business_domain="Utility",
            business_purpose="Audit power.",
            primary_key_column="Receipt No",
            critical_rules_notes=(
                "Validate application date. Application verification must be on or after application. "
                "Survey approval must be on or after survey date. Load must be positive and total cycle time "
                "non-negative. Later stages may be blank."
            ),
        )
        rep_pw = extract_requirements(profile_dataframe(df_pw, "pw.csv", None), q_pw)
        self.assertEqual(len([r for r in rep_pw.requirements if r.executable]), 5)
        self.assertTrue(rep_pw.has_optional_blank_global)

        # Energy
        df_en = pd.DataFrame({"Datetime": ["2026-10-01 00:00:00"] * 3, "AEP_MW": ["100", "200", "300"]}, dtype=object)
        q_en = ContextQuestionnaire(
            business_domain="Energy",
            business_purpose="Audit energy.",
            primary_key_column="Datetime",
            critical_rules_notes="Validate the timestamp. AEP_MW must be non-negative. There is no approved upper limit.",
        )
        rep_en = extract_requirements(profile_dataframe(df_en, "en.csv", None), q_en)
        self.assertTrue(rep_en.no_upper_bound_global)
        self.assertEqual(len([r for r in rep_en.requirements if r.executable]), 2)

        # Signed ledger
        df_lg = pd.DataFrame({"doc": ["1", "2", "3"], "posting_amt": ["-10", "0", "20"]}, dtype=object)
        q_lg = ContextQuestionnaire(
            business_domain="Finance",
            business_purpose="Audit ledger.",
            critical_rules_notes="Signed entries may be legitimate.",
        )
        rep_lg = extract_requirements(profile_dataframe(df_lg, "lg.csv", None), q_lg)
        self.assertTrue(rep_lg.allow_negative_global)

    def test_ambiguous_conditional_negation_signed_and_uncovered_clauses(self) -> None:
        df = pd.DataFrame(
            {
                "amount_a": ["1", "2", "3"],
                "amount_b": ["4", "5", "6"],
                "temp_c": ["-10", "0", "25"],
                "code": ["A", "B", "C"],
                "flag": ["true", "false", "true"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "amb.csv", None)
        self.assertEqual(match_column_reference("amount", prof["columns"]).status, "ambiguous")

        q = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Check edge instructions.",
            critical_rules_notes=(
                "amount must be positive. "
                "If flag is true, code must be A. "
                "temp_c between -20 and 50. "
                "code must not be zero. "
                "Custom mystery business policy applies across regions."
            ),
        )
        rep = extract_requirements(prof, q)
        kinds = [r.kind for r in rep.requirements]
        self.assertIn("ambiguous", kinds)
        self.assertIn("conditional", kinds)
        self.assertIn("negation", kinds)
        self.assertIn("uncovered_clause", kinds)
        # Conditional MUST NOT become executable
        exec_reqs = [r for r in rep.requirements if r.executable]
        self.assertEqual(len(exec_reqs), 1)
        self.assertEqual(exec_reqs[0].column, "temp_c")
        self.assertEqual(exec_reqs[0].min_val, -20.0)
        self.assertEqual(exec_reqs[0].max_val, 50.0)

    def test_contradictions_in_questionnaire(self) -> None:
        df = pd.DataFrame({"amt": ["1", "2", "3"], "a": ["1", "2", "3"], "b": ["2", "3", "4"]}, dtype=object)
        prof = profile_dataframe(df, "contra.csv", None)
        q = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Conflicts.",
            critical_rules_notes=(
                "amt must be positive. Signed entries may be legitimate. "
                "amt between 10 and 20. amt between 30 and 40. "
                "a >= b. a < b."
            ),
        )
        rep = extract_requirements(prof, q)
        self.assertTrue(any("contradiction_sign" in c for c in rep.contradictions))
        self.assertTrue(any("contradiction_disjoint_range" in c for c in rep.contradictions))
        self.assertTrue(any("contradiction_comparison" in c for c in rep.contradictions))


class TestOllamaPreviewParity(unittest.TestCase):
    def test_parity_all_families_missing_sentinels_80pct_and_zero_eligible(self) -> None:
        df = pd.DataFrame(
            {
                "num": ["$1,000.50", "0", "-5", "bad", "", "N/A", "null", "none", "nan", "-"],
                "dt": ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "bad", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"],
                "dt_end": ["2026-12-02", "2026-12-01", "2026-12-03", "2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"],
                "bool_c": ["true", "false", "YES", "no", "y", "n", "1", "0", "maybe", "\u00a0"],
                "email_c": ["a@b.com", "bad", "x@y.org", "c@d.io", " ", "na", "ok@test.com", "nope", "z@w.net", ""],
                "cat_c": ["Open", " open ", "CLOSED", "pending", "other", "OPEN", "closed", "x", "", "nan"],
                "score": ["1", "5", "0", "6", "3", "bad", "2", "4", "1", "5"],
                "txt_a": ["10", "2", "bad1", "bad2", "bad3", "10", "20", "30", "40", "50"],
                "txt_b": ["2", "10", "bad1", "bad2", "bad3", "10", "20", "30", "40", "50"],
                "all_miss": ["", "N/A", "na", "null", "none", "nan", "-", "\u200b", "  ", ""],
                "pair_miss_a": ["1", "", "3", "", "5", "", "7", "", "9", ""],
                "pair_miss_b": ["", "2", "", "4", "", "6", "", "8", "", "10"],
            },
            dtype=object,
        )
        df_before = df.copy(deep=True)
        prof = profile_dataframe(df, "parity.csv", None)
        q = ContextQuestionnaire(business_domain="Ops", business_purpose="Parity check")

        rules = SuggestedRules(
            validity_checks=[
                ValidityRule(id="v_num", column="num", expected_format=ValidityFormatEnum.numeric, description="num"),
                ValidityRule(id="v_pos", column="num", expected_format=ValidityFormatEnum.positive, description="pos"),
                ValidityRule(id="v_nneg", column="num", expected_format=ValidityFormatEnum.non_negative, description="nneg"),
                ValidityRule(id="v_dt", column="dt", expected_format=ValidityFormatEnum.datetime, description="dt"),
                ValidityRule(id="v_bool", column="bool_c", expected_format=ValidityFormatEnum.boolean, description="bool"),
                ValidityRule(id="v_email", column="email_c", expected_format=ValidityFormatEnum.email, description="email"),
                ValidityRule(id="v_ne", column="all_miss", expected_format=ValidityFormatEnum.non_empty_string, description="ne"),
            ],
            consistency_rules=[
                ConsistencyRule(id="c_dt", left_col="dt_end", operator=ComparisonOperatorEnum.ge, right_col="dt", description="dt order"),
                ConsistencyRule(id="c_txt", left_col="txt_a", operator=ComparisonOperatorEnum.ge, right_col="txt_b", description="text order"),
                ConsistencyRule(id="c_zero", left_col="pair_miss_a", operator=ComparisonOperatorEnum.eq, right_col="pair_miss_b", description="no pairs"),
            ],
            accuracy_rules=[
                AccuracyRule(id="a_rng", column="score", rule_type=AccuracyRuleTypeEnum.range, min_val=1.0, max_val=5.0, description="1-5"),
                AccuracyRule(id="a_lst", column="cat_c", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["open", "closed"], description="list"),
                AccuracyRule(id="a_miss", column="all_miss", rule_type=AccuracyRuleTypeEnum.range, min_val=0.0, description="empty"),
            ],
        )

        # Ensure preview NEVER invokes run_deterministic_scoring
        with patch("backend.scoring.run_deterministic_scoring", side_effect=AssertionError("must not score during preview")):
            summary = preview_suggested_rules(df, prof, q, rules)

        by_id = {p.rule_id: p for p in summary.rule_previews}
        # Compare each single rule directly against a separate run_deterministic_scoring control
        weights = DimensionWeights(completeness=20, uniqueness=20, validity=20, consistency=20, accuracy=10, timeliness=10)
        for rule in (*rules.validity_checks, *rules.consistency_rules, *rules.accuracy_rules):
            if isinstance(rule, ValidityRule):
                sr = SuggestedRules(validity_checks=[rule])
                dim_name = "validity"
            elif isinstance(rule, ConsistencyRule):
                sr = SuggestedRules(consistency_rules=[rule])
                dim_name = "consistency"
            else:
                sr = SuggestedRules(accuracy_rules=[rule])
                dim_name = "accuracy"
            report = run_deterministic_scoring(df, prof, weights, sr, q, reference_now=REF_UTC)
            dim = next(d for d in report["dimensions"] if d.dimension == dim_name)
            p = by_id[rule.id]
            self.assertEqual(p.checked, dim.checked_count, msg=rule.id)
            self.assertEqual(p.failed, dim.failed_count, msg=rule.id)

        # Zero eligible vs zero failures distinction
        self.assertEqual(by_id["v_ne"].status, "zero_eligible")
        self.assertIsNone(by_id["v_ne"].failure_percent)
        self.assertEqual(by_id["c_zero"].status, "zero_eligible")
        self.assertIsNone(by_id["c_zero"].failure_percent)
        self.assertEqual(by_id["a_miss"].status, "zero_eligible")
        # Text fallback (<80% parse rate) flagged
        self.assertEqual(by_id["c_txt"].comparison_mode, "text")
        self.assertTrue(by_id["c_txt"].unintended_text_ordering)
        # Datetime mode detected on >=80% parse rate
        self.assertEqual(by_id["c_dt"].comparison_mode, "datetime")
        self.assertFalse(by_id["c_dt"].unintended_text_ordering)
        # Extreme impact (>=50%) flagged
        self.assertTrue(by_id["v_pos"].extreme_impact)
        self.assertGreaterEqual(by_id["v_pos"].failure_percent or 0.0, EXTREME_IMPACT_THRESHOLD_PCT)
        # Unmutated df
        pd.testing.assert_frame_equal(df, df_before)

    def test_zero_failures_distinct_from_zero_eligible(self) -> None:
        df = pd.DataFrame({"x": ["1", "2", "3", "4", "5"]}, dtype=object)
        r = ValidityRule(id="v1", column="x", expected_format=ValidityFormatEnum.positive, description="pos")
        p = preview_rule(df, r, profile_dataframe(df, "z.csv", None))
        self.assertEqual(p.status, "evaluated")
        self.assertEqual(p.checked, 5)
        self.assertEqual(p.failed, 0)
        self.assertEqual(p.failure_percent, 0.0)
        self.assertFalse(p.extreme_impact)


class TestOllamaVerification(unittest.TestCase):
    def test_invented_inventory_comparison_and_sales_reversed_dates_excluded(self) -> None:
        # Inventory: invented units_in_stock <= reorder_level excluded
        df_inv = pd.DataFrame(
            {"sku": ["A", "B", "C"], "units_in_stock": ["20", "30", "40"], "reorder_level": ["5", "10", "15"], "price": ["1", "2", "3"]},
            dtype=object,
        )
        prof_inv = profile_dataframe(df_inv, "inv.csv", None)
        q_inv = ContextQuestionnaire(
            business_domain="Inventory",
            business_purpose="Audit stock.",
            primary_key_column="sku",
            critical_rules_notes="Units in stock and reorder level must each be non-negative. Price must be positive. Stock can be below or above the reorder level.",
        )
        bp_inv = _bp(
            validity=[
                ValidityRuleLLM(column="units_in_stock", expected_format=ValidityFormatEnum.non_negative, description="nn"),
                ValidityRuleLLM(column="reorder_level", expected_format=ValidityFormatEnum.non_negative, description="nn"),
                ValidityRuleLLM(column="price", expected_format=ValidityFormatEnum.positive, description="pos"),
            ],
            consistency=[
                ConsistencyRuleLLM(left_col="units_in_stock", operator=ComparisonOperatorEnum.le, right_col="reorder_level", description="bad"),
            ],
        )
        res_inv = verify_blueprint(df_inv, prof_inv, q_inv, bp_inv)
        self.assertEqual(res_inv.suggested_rules.consistency_rules, [])
        self.assertEqual(len(res_inv.excluded_rules), 1)
        self.assertEqual(res_inv.excluded_rules[0].reason_code, "contradicts_explicit_exception")
        self.assertEqual(res_inv.executable_covered_count, 3)
        self.assertEqual(res_inv.executable_total_count, 3)

        # Sales reversed dates excluded & repair code raised
        df_s = pd.DataFrame(
            {"order_id": ["1", "2", "3"], "order_date": ["2026-12-01", "2026-12-02", "2026-12-03"], "ship_date": ["2026-12-05", "2026-12-01", "2026-12-04"]},
            dtype=object,
        )
        prof_s = profile_dataframe(df_s, "s.csv", None)
        q_s = ContextQuestionnaire(
            business_domain="Sales",
            business_purpose="Check dates.",
            primary_key_column="order_id",
            date_column="order_date",
            freshness=FreshnessOptionEnum.thirty_days,
            critical_rules_notes="Shipping must be on or after the order date.",
        )
        bp_s = _bp(
            consistency=[
                ConsistencyRuleLLM(left_col="ship_date", operator=ComparisonOperatorEnum.lt, right_col="order_date", description="reversed"),
            ]
        )
        res_s = verify_blueprint(df_s, prof_s, q_s, bp_s)
        self.assertEqual(res_s.suggested_rules.consistency_rules, [])
        self.assertIn("wrong_comparison_direction", res_s.repair_codes)
        self.assertIn("missing_consistency_rule", res_s.repair_codes)

    def test_tickets_rating_status_optional_blanks_and_energy_no_upper_bound_and_signed_ledger(self) -> None:
        # Tickets: positive does NOT cover rating 1-5; incomplete status list rejected; non_empty on optional blocked
        df_tk = pd.DataFrame(
            {
                "Ticket ID": ["1", "2", "3", "4", "5"],
                "First Response Time": ["2026-10-01"] * 5,
                "Time to Resolution": ["2026-10-02", "2026-09-30", "", "2026-10-03", "2026-10-01"],
                "Customer Satisfaction Rating": ["1", "5", "6", "", "3"],
                "Ticket Status": ["Open", "Closed", "Pending Customer Response", "Open", "Closed"],
            },
            dtype=object,
        )
        prof_tk = profile_dataframe(df_tk, "tk.csv", None)
        q_tk = ContextQuestionnaire(
            business_domain="Support",
            business_purpose="Audit.",
            primary_key_column="Ticket ID",
            critical_rules_notes=(
                "Resolution must be on or after first response. "
                "Ratings are 1 to 5 inclusive. "
                "Status must be Open, Closed or Pending Customer Response. "
                "Unresolved tickets may lack resolution or rating."
            ),
        )
        bp_tk = _bp(
            validity=[
                ValidityRuleLLM(column="Customer Satisfaction Rating", expected_format=ValidityFormatEnum.positive, description="wrong"),
                ValidityRuleLLM(column="Time to Resolution", expected_format=ValidityFormatEnum.non_empty_string, description="blocked"),
            ],
            consistency=[
                ConsistencyRuleLLM(left_col="Time to Resolution", operator=ComparisonOperatorEnum.ge, right_col="First Response Time", description="ok"),
            ],
            accuracy=[
                AccuracyRuleLLM(column="Ticket Status", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["Open", "Closed"], description="incomplete"),
            ],
        )
        res_tk = verify_blueprint(df_tk, prof_tk, q_tk, bp_tk)
        self.assertEqual(res_tk.executable_covered_count, 1)  # only resolution >= first response
        self.assertEqual(res_tk.executable_total_count, 3)
        self.assertIn("missing_accuracy_range", res_tk.repair_codes)
        self.assertIn("incomplete_allowed_values", res_tk.repair_codes)
        self.assertIn("missing_accuracy_list", res_tk.repair_codes)
        # Genuine finding on resolution >= first response retained (1/4 failed)
        c_prev = next(p for p in res_tk.previews if p.rule_group == "consistency_rules")
        self.assertEqual(c_prev.checked, 4)
        self.assertEqual(c_prev.failed, 1)

        # Energy: invented upper bound blocked
        df_en = pd.DataFrame({"Datetime": ["2026-10-01 00:00:00"] * 3, "AEP_MW": ["100", "200", "300"]}, dtype=object)
        q_en = ContextQuestionnaire(
            business_domain="Energy",
            business_purpose="Audit.",
            primary_key_column="Datetime",
            critical_rules_notes="Validate the timestamp. AEP_MW must be non-negative. There is no approved upper limit.",
        )
        bp_en = _bp(
            validity=[
                ValidityRuleLLM(column="Datetime", expected_format=ValidityFormatEnum.datetime, description="dt"),
                ValidityRuleLLM(column="AEP_MW", expected_format=ValidityFormatEnum.non_negative, description="nn"),
            ],
            accuracy=[
                AccuracyRuleLLM(column="AEP_MW", rule_type=AccuracyRuleTypeEnum.range, min_val=0.0, max_val=50000.0, description="invented"),
            ],
        )
        res_en = verify_blueprint(df_en, profile_dataframe(df_en, "en.csv", None), q_en, bp_en)
        self.assertEqual(res_en.suggested_rules.accuracy_rules, [])
        self.assertTrue(any(e.reason_code == "contradicts_no_upper_bound" for e in res_en.excluded_rules))

        # Signed ledger: positive and non_negative and min_val>=0 all blocked
        df_lg = pd.DataFrame({"amt": ["-10", "0", "20"]}, dtype=object)
        q_lg = ContextQuestionnaire(
            business_domain="Finance",
            business_purpose="Audit.",
            critical_rules_notes="Signed entries may be legitimate.",
        )
        bp_lg = _bp(
            validity=[
                ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.positive, description="bad"),
                ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.non_negative, description="bad"),
            ],
            accuracy=[
                AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=0.0, description="bad"),
            ],
        )
        res_lg = verify_blueprint(df_lg, profile_dataframe(df_lg, "lg.csv", None), q_lg, bp_lg)
        self.assertEqual(res_lg.suggested_rules.validity_checks, [])
        self.assertEqual(res_lg.suggested_rules.accuracy_rules, [])
        self.assertEqual(len(res_lg.excluded_rules), 3)

    def test_positive_vs_non_negative_duplicates_cap_12_and_implicit_displacement(self) -> None:
        cols = {f"c{i}": ["1", "2", "3", "4", "5"] for i in range(15)}
        cols["dt_col"] = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]
        cols["st"] = ["a", "b", "c", "a", "b"]
        df = pd.DataFrame(cols, dtype=object)
        prof = profile_dataframe(df, "many.csv", None)
        notes = "; ".join(f"c{i} > 0" for i in range(14)) + "; c0 >= c1; st in [a, b, c]"
        q = ContextQuestionnaire(business_domain="Ops", business_purpose="Many rules", critical_rules_notes=notes)

        bp = _bp(
            validity=[
                ValidityRuleLLM(column="c0", expected_format=ValidityFormatEnum.non_negative, description="wrong sign"),
                *[ValidityRuleLLM(column=f"c{i}", expected_format=ValidityFormatEnum.positive, description="pos") for i in range(1, 14)],
                ValidityRuleLLM(column="c1", expected_format=ValidityFormatEnum.positive, description="dup"),
            ],
            consistency=[
                ConsistencyRuleLLM(left_col="c0", operator=ComparisonOperatorEnum.ge, right_col="c1", description="c0>=c1"),
                ConsistencyRuleLLM(left_col="c1", operator=ComparisonOperatorEnum.le, right_col="c0", description="equiv dup"),
            ],
            accuracy=[
                AccuracyRuleLLM(column="st", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["A", " B ", "c"], description="list1"),
                AccuracyRuleLLM(column="st", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["c", "a", "b"], description="equiv list"),
            ],
        )
        res = verify_blueprint(df, prof, q, bp)
        total_kept = (
            len(res.suggested_rules.validity_checks)
            + len(res.suggested_rules.consistency_rules)
            + len(res.suggested_rules.accuracy_rules)
        )
        self.assertEqual(total_kept, MAX_SUGGESTED_RULES)
        self.assertGreaterEqual(len(res.omitted_rules), 1)
        # Reversed consistency and equivalent normalized list collapsed
        self.assertEqual(len(res.suggested_rules.consistency_rules), 1)
        self.assertEqual(len(res.suggested_rules.accuracy_rules), 1)
        # c0 non_negative does NOT cover c0 > 0
        self.assertIn("missing_positive_strictness", res.repair_codes)
        # Implicit dt_col datetime check displaced because explicit validity rules are enabled
        self.assertFalse(res.implicit_validity_active)
        self.assertIn(("dt_col", "datetime"), res.displaced_implicit_checks)
        # Re-verify when all explicit validity rules are disabled -> implicit checks become active again
        toggled = res.suggested_rules.model_copy(
            update={
                "validity_checks": [r.model_copy(update={"enabled": False}) for r in res.suggested_rules.validity_checks]
            }
        )
        re_res = reverify_draft(df, prof, q, toggled, bp.weights)
        self.assertTrue(re_res.implicit_validity_active)
        self.assertEqual(re_res.displaced_implicit_checks, ())
        self.assertTrue(any(r.column == "dt_col" and r.expected_format == ValidityFormatEnum.datetime for r in re_res.resolved_validity_checks))

    def test_contradictory_rules_disjoint_ranges_and_weight_edge_cases(self) -> None:
        df = pd.DataFrame(
            {
                "a": ["1", "2", "3"],
                "b": ["2", "3", "4"],
                "empty_dt": ["", "", ""],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "wt.csv", None)
        q_hist = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Test",
            date_column=None,
            freshness=FreshnessOptionEnum.historical,
            critical_rules_notes="a between 1 and 5. a between 10 and 20. b >= a. b < a.",
        )
        # Zero total weights -> not usable, never invent distribution
        res_zero = verify_blueprint(
            df,
            prof,
            q_hist,
            _bp(
                weights={"completeness": 0, "uniqueness": 0, "validity": 0, "consistency": 0, "accuracy": 0, "timeliness": 0},
                accuracy=[
                    AccuracyRuleLLM(column="a", rule_type=AccuracyRuleTypeEnum.range, min_val=1, max_val=5, description="r1"),
                    AccuracyRuleLLM(column="a", rule_type=AccuracyRuleTypeEnum.range, min_val=10, max_val=20, description="r2"),
                ],
                consistency=[
                    ConsistencyRuleLLM(left_col="b", operator=ComparisonOperatorEnum.ge, right_col="a", description="c1"),
                    ConsistencyRuleLLM(left_col="b", operator=ComparisonOperatorEnum.lt, right_col="a", description="c2"),
                ],
            ),
        )
        self.assertTrue(res_zero.weight_report.zero_total)
        self.assertFalse(res_zero.weight_report.is_usable)
        self.assertIsNone(res_zero.weight_report.normalized_weights)
        self.assertIn("weights_zero_total", res_zero.repair_codes)
        # Both disjoint ranges and contradictory consistency pairs excluded
        self.assertEqual(res_zero.suggested_rules.accuracy_rules, [])
        self.assertEqual(res_zero.suggested_rules.consistency_rules, [])
        self.assertIn("contradictory_rules", res_zero.repair_codes)

        # Raw sum 105 and 348 normalize proportionally to 100 within 1e-6
        for bad_w in (
            {"completeness": 25, "uniqueness": 20, "validity": 20, "consistency": 15, "accuracy": 15, "timeliness": 10},  # 105
            {"completeness": 100, "uniqueness": 100, "validity": 100, "consistency": 0, "accuracy": 0, "timeliness": 48},  # 348
        ):
            r_wt = verify_blueprint(df, prof, q_hist, _bp(weights=bad_w))
            self.assertTrue(r_wt.weight_report.is_usable)
            self.assertFalse(r_wt.weight_report.raw_total_valid)
            norm = r_wt.weight_report.normalized_weights
            assert norm is not None
            self.assertEqual(norm.timeliness, 0.0)
            self.assertLessEqual(abs(sum(norm.model_dump().values()) - 100.0), WEIGHT_SUM_TOLERANCE)

        # Only unavailable weight -> not usable, no invented distribution
        r_unavail = verify_blueprint(
            df,
            prof,
            q_hist,
            _bp(weights={"completeness": 0, "uniqueness": 0, "validity": 0, "consistency": 50, "accuracy": 0, "timeliness": 50}),
        )
        self.assertFalse(r_unavail.weight_report.is_usable)
        self.assertIsNone(r_unavail.weight_report.normalized_weights)

        # Active all-blank date remains applicable (scores 0) and missing freshness priority flagged
        q_blank_dt = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Active blank date",
            date_column="empty_dt",
            freshness=FreshnessOptionEnum.seven_days,
        )
        r_blank = verify_blueprint(
            df,
            prof,
            q_blank_dt,
            _bp(weights={"completeness": 40, "uniqueness": 30, "validity": 30, "consistency": 0, "accuracy": 0, "timeliness": 0}),
        )
        self.assertTrue(r_blank.availability.timeliness)
        self.assertTrue(r_blank.availability.timeliness_all_blank)
        self.assertTrue(r_blank.weight_report.missing_freshness_priority)
        self.assertIn("missing_freshness_priority", r_blank.repair_codes)

    def test_explanations_earn_zero_coverage(self) -> None:
        df = pd.DataFrame({"amount": ["1", "2", "3"]}, dtype=object)
        q = ContextQuestionnaire(
            business_domain="Sales",
            business_purpose="Check",
            critical_rules_notes="amount must be positive.",
        )
        bp = _bp(
            rationales={
                "completeness": "All good.",
                "uniqueness": "All good.",
                "validity": "Amount is definitely positive and checked!",
                "consistency": "All good.",
                "accuracy": "All good.",
                "timeliness": "N/A.",
            },
            validity=[],
        )
        res = verify_blueprint(df, profile_dataframe(df, "exp.csv", None), q, bp)
        self.assertEqual(res.executable_covered_count, 0)
        self.assertEqual(res.executable_total_count, 1)
        self.assertIn("missing_positive_strictness", res.repair_codes)


if __name__ == "__main__":
    unittest.main()
