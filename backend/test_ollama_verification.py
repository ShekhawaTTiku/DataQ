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
from backend.ollama_requirements import extract_column_unit, extract_requirements, match_column_reference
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

    def test_conflict_sets_exclude_any_subset_and_keep_independent_checks(self) -> None:
        df = pd.DataFrame(
            {
                "amt": ["1", "2", "3", "4"],
                "cost": ["1", "2", "3", "4"],
                "qty": ["5", "6", "7", "8"],
                "tag": ["Open", "Closed", "Open", "Closed"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "conf.csv", None)

        # 1. Disjoint ranges: model supplies first range ONLY -> excluded, zero credit, no retry
        q_rng = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit.",
            critical_rules_notes="amt between 1 and 5. amt between 10 and 20. qty must be positive.",
        )
        bp_one_rng = _bp(
            validity=[ValidityRuleLLM(column="qty", expected_format=ValidityFormatEnum.positive, description="ok")],
            accuracy=[AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=1, max_val=5, description="first only")],
        )
        res_one_rng = verify_blueprint(df, prof, q_rng, bp_one_rng)
        self.assertEqual(res_one_rng.suggested_rules.accuracy_rules, [])
        self.assertEqual([r.column for r in res_one_rng.suggested_rules.validity_checks], ["qty"])
        self.assertEqual(res_one_rng.executable_covered_count, 1)
        self.assertEqual(res_one_rng.executable_total_count, 1)
        self.assertEqual(res_one_rng.retryable_repair_codes, ())
        self.assertNotIn("contradictory_rules", res_one_rng.repair_codes)
        self.assertTrue(any(e.reason_code == "contradictory_constraint" for e in res_one_rng.excluded_rules))
        self.assertEqual(sum(1 for c in res_one_rng.coverage if c.status == "unresolved_contradiction"), 2)

        # Second range ONLY -> also excluded; independent qty check stays usable
        bp_second_rng = _bp(
            validity=[ValidityRuleLLM(column="qty", expected_format=ValidityFormatEnum.positive, description="ok")],
            accuracy=[AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=10, max_val=20, description="second only")],
        )
        res_second_rng = verify_blueprint(df, prof, q_rng, bp_second_rng)
        self.assertEqual(res_second_rng.suggested_rules.accuracy_rules, [])
        self.assertEqual([r.column for r in res_second_rng.suggested_rules.validity_checks], ["qty"])
        self.assertEqual(res_second_rng.retryable_repair_codes, ())

        # Multiple alternatives (3 ranges) -> all 3 excluded, contradictory_rules recorded but not retryable
        q_multi = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit.",
            critical_rules_notes="amt between 1 and 5. amt between 10 and 20. amt between 30 and 40.",
        )
        bp_multi = _bp(
            accuracy=[
                AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=1, max_val=5, description="r1"),
                AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=10, max_val=20, description="r2"),
                AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=30, max_val=40, description="r3"),
            ]
        )
        res_multi = verify_blueprint(df, prof, q_multi, bp_multi)
        self.assertEqual(res_multi.suggested_rules.accuracy_rules, [])
        self.assertIn("contradictory_rules", res_multi.repair_codes)
        self.assertEqual(res_multi.retryable_repair_codes, ())

        # 2. Contradictory comparisons including inverse operands -> one side alone excluded
        q_cmp = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit.",
            critical_rules_notes="amt >= cost. cost > amt. qty must be positive.",
        )
        bp_one_cmp = _bp(
            validity=[ValidityRuleLLM(column="qty", expected_format=ValidityFormatEnum.positive, description="ok")],
            consistency=[ConsistencyRuleLLM(left_col="amt", operator=ComparisonOperatorEnum.ge, right_col="cost", description="one side")],
        )
        res_one_cmp = verify_blueprint(df, prof, q_cmp, bp_one_cmp)
        self.assertEqual(res_one_cmp.suggested_rules.consistency_rules, [])
        self.assertEqual([r.column for r in res_one_cmp.suggested_rules.validity_checks], ["qty"])
        self.assertEqual(res_one_cmp.retryable_repair_codes, ())
        self.assertEqual(res_one_cmp.executable_covered_count, 1)
        self.assertEqual(res_one_cmp.executable_total_count, 1)

        # 3-way comparison contradiction: <=, >=, !=
        q_cmp3 = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit.",
            critical_rules_notes="amt <= cost. amt >= cost. amt != cost.",
        )
        res_cmp3 = verify_blueprint(
            df,
            prof,
            q_cmp3,
            _bp(consistency=[ConsistencyRuleLLM(left_col="amt", operator=ComparisonOperatorEnum.le, right_col="cost", description="one of three")]),
        )
        self.assertEqual(res_cmp3.suggested_rules.consistency_rules, [])
        self.assertEqual(res_cmp3.retryable_repair_codes, ())
        self.assertEqual(sum(1 for c in res_cmp3.coverage if c.status == "unresolved_contradiction"), 3)

        # 3. Sign vs bound: "amt must be positive. amt <= 0." -> positive alone, bound alone, and both excluded
        q_sign = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit.",
            critical_rules_notes="amt must be positive. amt <= 0. qty must be positive.",
        )
        for label, val_rules, acc_rules in [
            ("positive_only", [ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.positive, description="pos")], []),
            ("bound_only", [], [AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, max_val=0.0, description="le0")]),
            (
                "both",
                [ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.positive, description="pos")],
                [AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, max_val=0.0, description="le0")],
            ),
        ]:
            with self.subTest(case=label):
                res_s = verify_blueprint(
                    df,
                    prof,
                    q_sign,
                    _bp(
                        validity=[*val_rules, ValidityRuleLLM(column="qty", expected_format=ValidityFormatEnum.positive, description="ok")],
                        accuracy=acc_rules,
                    ),
                )
                self.assertEqual([r.column for r in res_s.suggested_rules.validity_checks], ["qty"])
                self.assertEqual(res_s.suggested_rules.accuracy_rules, [])
                self.assertEqual(res_s.retryable_repair_codes, ())
                self.assertEqual(res_s.executable_covered_count, 1)
                self.assertEqual(res_s.executable_total_count, 1)
                if label == "both":
                    self.assertIn("contradictory_rules", res_s.repair_codes)

        # 4. Incompatible lists -> one list alone excluded; independent check kept
        q_lst = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit.",
            critical_rules_notes="tag must be Open or Closed. tag must be Active or Archived. qty must be positive.",
        )
        res_lst = verify_blueprint(
            df,
            prof,
            q_lst,
            _bp(
                validity=[ValidityRuleLLM(column="qty", expected_format=ValidityFormatEnum.positive, description="ok")],
                accuracy=[AccuracyRuleLLM(column="tag", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["Open", "Closed"], description="one list")],
            ),
        )
        self.assertEqual(res_lst.suggested_rules.accuracy_rules, [])
        self.assertEqual([r.column for r in res_lst.suggested_rules.validity_checks], ["qty"])
        self.assertEqual(res_lst.retryable_repair_codes, ())

    def test_trailing_conditions_negated_validation_and_scoped_compound_clauses(self) -> None:
        df = pd.DataFrame(
            {
                "status": ["Open", "Closed", "Open", "Closed"],
                "amt": ["10", "20", "30", "40"],
                "cost": ["-5", "0", "10", "20"],
                "customer_email": ["a@b.com", "bad", "c@d.com", "e@f.com"],
                "billing_email": ["x@y.com", "z@w.com", "p@q.com", "r@s.com"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "guard.csv", None)

        # Notes: trailing condition, negated validation, scoped compound clause
        q_notes = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit records.",
            critical_rules_notes=(
                "status must be Open or Closed if amt is positive. "
                "Do not validate customer email. "
                "amt must be positive and cost may be negative."
            ),
        )
        rep = extract_requirements(prof, q_notes)
        self.assertTrue(any(r.kind == "conditional" for r in rep.requirements))
        self.assertFalse(any(r.kind == "accuracy_list" for r in rep.requirements))
        self.assertIn("customer_email", rep.no_validate_columns)
        self.assertNotIn("billing_email", rep.no_validate_columns)
        self.assertIn("cost", rep.allow_negative_columns)
        self.assertNotIn("amt", rep.allow_negative_columns)
        self.assertFalse(rep.allow_negative_global)
        self.assertTrue(
            any(r.kind == "validity" and r.column == "amt" and r.expected_format == ValidityFormatEnum.positive for r in rep.requirements)
        )
        self.assertEqual(rep.contradictions, ())

        bp = _bp(
            validity=[
                ValidityRuleLLM(column="customer_email", expected_format=ValidityFormatEnum.email, description="opted out"),
                ValidityRuleLLM(column="billing_email", expected_format=ValidityFormatEnum.email, description="allowed"),
                ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.positive, description="ok"),
                ValidityRuleLLM(column="cost", expected_format=ValidityFormatEnum.positive, description="blocked"),
            ],
            accuracy=[
                AccuracyRuleLLM(column="status", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["Open", "Closed if amt is positive"], description="bad"),
                AccuracyRuleLLM(column="status", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["Open", "Closed"], description="unconditional bad"),
            ],
        )
        res = verify_blueprint(df, prof, q_notes, bp)
        self.assertEqual(
            {(r.column, r.expected_format) for r in res.suggested_rules.validity_checks},
            {("amt", ValidityFormatEnum.positive), ("billing_email", ValidityFormatEnum.email)},
        )
        self.assertEqual(res.suggested_rules.accuracy_rules, [])
        self.assertTrue(any(e.reason_code == "contradicts_no_validate" for e in res.excluded_rules))
        self.assertTrue(any(e.reason_code == "contradicts_allow_negative" for e in res.excluded_rules))
        self.assertEqual(res.executable_covered_count, 1)
        self.assertEqual(res.executable_total_count, 1)

        # Purpose field carries the same guards
        q_purpose = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose=(
                "status must be Open or Closed if amt is positive. "
                "Do not validate customer email. "
                "amt must be positive and cost may be negative."
            ),
        )
        res_p = verify_blueprint(df, prof, q_purpose, bp)
        self.assertEqual(
            {(r.column, r.expected_format) for r in res_p.suggested_rules.validity_checks},
            {("amt", ValidityFormatEnum.positive), ("billing_email", ValidityFormatEnum.email)},
        )
        self.assertEqual(res_p.suggested_rules.accuracy_rules, [])

        # Mixed requirements with renamed fields (positive control + trailing when/unless)
        df_ren = pd.DataFrame(
            {
                "x_val": ["1", "2", "3", "4"],
                "y_val": ["-1", "0", "2", "3"],
                "contact_mail": ["a@b.com"] * 4,
                "state_cd": ["Alpha", "Beta", "Alpha", "Beta"],
            },
            dtype=object,
        )
        prof_ren = profile_dataframe(df_ren, "ren.csv", None)
        q_ren = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit renamed.",
            critical_rules_notes=(
                "x_val must be positive and y_val may be negative. "
                "Do not validate contact_mail. "
                "state_cd must be Alpha or Beta when x_val is positive."
            ),
        )
        res_ren = verify_blueprint(
            df_ren,
            prof_ren,
            q_ren,
            _bp(
                validity=[
                    ValidityRuleLLM(column="x_val", expected_format=ValidityFormatEnum.positive, description="ok"),
                    ValidityRuleLLM(column="y_val", expected_format=ValidityFormatEnum.non_negative, description="blocked"),
                    ValidityRuleLLM(column="contact_mail", expected_format=ValidityFormatEnum.email, description="blocked"),
                ],
                accuracy=[
                    AccuracyRuleLLM(column="state_cd", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["Alpha", "Beta"], description="cond blocked"),
                ],
            ),
        )
        self.assertEqual([(r.column, r.expected_format) for r in res_ren.suggested_rules.validity_checks], [("x_val", ValidityFormatEnum.positive)])
        self.assertEqual(res_ren.suggested_rules.accuracy_rules, [])

    def test_unit_and_currency_compatibility_checks(self) -> None:
        df = pd.DataFrame(
            {
                "cost (USD)": ["10", "20", "30"],
                "price (EUR)": ["15", "25", "35"],
                "list_price (USD)": ["12", "22", "32"],
                "weight_kg": ["1", "2", "3"],
                "weight_lbs": ["2", "4", "6"],
                "amt_a": ["10", "20", "30"],
                "amt_b": ["15", "25", "35"],
                "order_date": ["2026-12-01", "2026-12-02", "2026-12-03"],
                "ship_date": ["2026-12-02", "2026-12-03", "2026-12-04"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "units.csv", None)
        q = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit units.",
            critical_rules_notes=(
                "cost (USD) >= price (EUR). "
                "list_price (USD) >= cost (USD). "
                "weight_kg <= weight_lbs. "
                "amt_a is in USD. amt_b is in EUR. amt_a <= amt_b. "
                "ship_date >= order_date."
            ),
        )
        bp = _bp(
            consistency=[
                ConsistencyRuleLLM(left_col="cost (USD)", operator=ComparisonOperatorEnum.ge, right_col="price (EUR)", description="bad fx"),
                ConsistencyRuleLLM(left_col="list_price (USD)", operator=ComparisonOperatorEnum.ge, right_col="cost (USD)", description="same usd"),
                ConsistencyRuleLLM(left_col="weight_kg", operator=ComparisonOperatorEnum.le, right_col="weight_lbs", description="bad unit"),
                ConsistencyRuleLLM(left_col="amt_a", operator=ComparisonOperatorEnum.le, right_col="amt_b", description="bad note fx"),
                ConsistencyRuleLLM(left_col="ship_date", operator=ComparisonOperatorEnum.ge, right_col="order_date", description="chronology ok"),
            ]
        )
        res = verify_blueprint(df, prof, q, bp)
        kept_pairs = {(r.left_col, r.right_col) for r in res.suggested_rules.consistency_rules}
        self.assertEqual(kept_pairs, {("list_price (USD)", "cost (USD)"), ("ship_date", "order_date")})
        excl_units = [e for e in res.excluded_rules if e.reason_code == "incompatible_units"]
        self.assertEqual(len(excl_units), 3)
        unit_issues = [i for i in res.unresolved_issues if i.code == "incompatible_units"]
        self.assertTrue(any("cost (USD)" in i.message and "price (EUR)" in i.message for i in unit_issues))
        self.assertTrue(any("weight_kg" in i.message and "weight_lbs" in i.message for i in unit_issues))
        self.assertTrue(any("amt_a" in i.message and "amt_b" in i.message for i in unit_issues))
        self.assertEqual(res.retryable_repair_codes, ())
        self.assertEqual(res.executable_covered_count, 2)
        self.assertEqual(res.executable_total_count, 2)

    def test_freshness_priority_lost_during_normalization_is_flagged(self) -> None:
        df = pd.DataFrame(
            {
                "order_date": ["2026-12-01", "2026-12-02", "2026-12-03"],
                "amount": ["10", "20", "30"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "fresh.csv", None)
        q = ContextQuestionnaire(
            business_domain="Sales",
            business_purpose="Audit freshness rounding.",
            date_column="order_date",
            freshness=FreshnessOptionEnum.thirty_days,
        )
        bp = _bp(
            weights={
                "completeness": 30.0,
                "uniqueness": 30.0,
                "validity": 39.99999,
                "consistency": 0.0,
                "accuracy": 0.0,
                "timeliness": 0.00001,
            }
        )
        res = verify_blueprint(df, prof, q, bp)
        self.assertTrue(res.weight_report.is_usable)
        assert res.weight_report.normalized_weights is not None
        self.assertEqual(res.weight_report.normalized_weights.timeliness, 0.0)
        self.assertLessEqual(abs(sum(res.weight_report.normalized_weights.model_dump().values()) - 100.0), WEIGHT_SUM_TOLERANCE)
        self.assertTrue(res.weight_report.missing_freshness_priority)
        self.assertIn("missing_freshness_priority", res.repair_codes)
        self.assertIn("missing_freshness_priority", res.retryable_repair_codes)
        self.assertTrue(any("rounded to 0.0" in i.message for i in res.unresolved_issues if i.code == "missing_freshness_priority"))

        # Historical date control: 0.00001 -> 0.0 does NOT trigger missing_freshness_priority
        q_hist = ContextQuestionnaire(
            business_domain="Sales",
            business_purpose="Historical.",
            date_column="order_date",
            freshness=FreshnessOptionEnum.historical,
        )
        res_hist = verify_blueprint(df, prof, q_hist, bp)
        self.assertFalse(res_hist.weight_report.missing_freshness_priority)
        self.assertNotIn("missing_freshness_priority", res_hist.repair_codes)

        # Active all-blank date with rounding-to-zero timeliness retains timeliness applicability & flags priority loss
        df_blank = pd.DataFrame({"order_date": ["", "", ""], "amount": ["1", "2", "3"]}, dtype=object)
        q_blank = ContextQuestionnaire(
            business_domain="Sales",
            business_purpose="All blank date.",
            date_column="order_date",
            freshness=FreshnessOptionEnum.thirty_days,
        )
        res_blank = verify_blueprint(df_blank, profile_dataframe(df_blank, "blank.csv", None), q_blank, bp)
        self.assertTrue(res_blank.availability.timeliness)
        self.assertTrue(res_blank.availability.timeliness_all_blank)
        self.assertTrue(res_blank.weight_report.missing_freshness_priority)

    def test_round3_opt_outs_no_lower_sign_conflicts_and_implicit_warnings(self) -> None:
        df = pd.DataFrame(
            {
                "amt": ["10", "20", "30", "40"],
                "qty": ["1", "2", "3", "4"],
                "customer_email": ["a@b.com", "c@d.com", "e@f.com", "g@h.com"],
                "supplier_email": ["s1@b.com", "s2@d.com", "s3@f.com", "s4@h.com"],
                "tag": ["Open", "Closed", "Open", "Closed"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "r3_optout.csv", None)

        def _q(text: str, *, in_purpose: bool) -> ContextQuestionnaire:
            if in_purpose:
                return ContextQuestionnaire(business_domain="Ops", business_purpose=text)
            return ContextQuestionnaire(business_domain="Ops", business_purpose="Audit.", critical_rules_notes=text)

        # 1. No lower bound vs positive; independent qty positive control kept
        for in_purpose in (False, True):
            with self.subTest(case="no_lower_vs_positive", in_purpose=in_purpose):
                q = _q("amt must be positive. No lower bound on amt. qty must be positive.", in_purpose=in_purpose)
                bp = _bp(
                    validity=[
                        ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.positive, description="blocked"),
                        ValidityRuleLLM(column="qty", expected_format=ValidityFormatEnum.positive, description="ok"),
                    ]
                )
                res = verify_blueprint(df, prof, q, bp)
                self.assertEqual([(r.column, r.expected_format) for r in res.suggested_rules.validity_checks], [("qty", ValidityFormatEnum.positive)])
                self.assertTrue(any(e.reason_code == "contradicts_no_lower_bound" for e in res.excluded_rules))
                self.assertTrue(any(c.status == "unresolved_contradiction" and c.kind == "validity" for c in res.coverage))
                self.assertEqual(res.executable_covered_count, 1)
                self.assertEqual(res.executable_total_count, 1)
                self.assertEqual(res.retryable_repair_codes, ())

        # 2. Subject-first and format-first positivity opt-out; narrow scope keeps amt:numeric & qty:positive
        for text in (
            "amt must be positive. Do not check amt for positivity. amt must be numeric. qty must be positive.",
            "amt must be positive. Do not check positivity on amt. amt must be numeric. qty must be positive.",
        ):
            for in_purpose in (False, True):
                with self.subTest(case=text[:40], in_purpose=in_purpose):
                    q = _q(text, in_purpose=in_purpose)
                    bp = _bp(
                        validity=[
                            ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.positive, description="blocked"),
                            ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.numeric, description="narrow_ok"),
                            ValidityRuleLLM(column="qty", expected_format=ValidityFormatEnum.positive, description="ok"),
                        ]
                    )
                    res = verify_blueprint(df, prof, q, bp)
                    self.assertEqual(
                        {(r.column, r.expected_format) for r in res.suggested_rules.validity_checks},
                        {("amt", ValidityFormatEnum.numeric), ("qty", ValidityFormatEnum.positive)},
                    )
                    self.assertTrue(any(e.reason_code == "contradicts_no_validate" for e in res.excluded_rules))
                    self.assertTrue(any(c.status == "unresolved_contradiction" and c.kind == "validity" for c in res.coverage))
                    self.assertEqual(res.executable_covered_count, 2)
                    self.assertEqual(res.executable_total_count, 2)
                    self.assertEqual(res.retryable_repair_codes, ())

        # 3. Direct sign conflict: "amt must be positive. amt must not be positive." (+ range > 0, non_negative)
        for in_purpose in (False, True):
            with self.subTest(case="must_not_be_positive", in_purpose=in_purpose):
                q = _q("amt must be positive. amt must not be positive. amt between 1 and 5. qty must be positive.", in_purpose=in_purpose)
                bp = _bp(
                    validity=[
                        ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.positive, description="blocked"),
                        ValidityRuleLLM(column="qty", expected_format=ValidityFormatEnum.positive, description="ok"),
                    ],
                    accuracy=[
                        AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=1, max_val=5, description="blocked_pos_range"),
                    ],
                )
                res = verify_blueprint(df, prof, q, bp)
                self.assertEqual([(r.column, r.expected_format) for r in res.suggested_rules.validity_checks], [("qty", ValidityFormatEnum.positive)])
                self.assertEqual(res.suggested_rules.accuracy_rules, [])
                self.assertTrue(any(e.reason_code == "contradicts_sign_exception" for e in res.excluded_rules))
                self.assertEqual(sum(1 for c in res.coverage if c.status == "unresolved_contradiction"), 2)
                self.assertEqual(res.executable_covered_count, 1)
                self.assertEqual(res.executable_total_count, 1)
                self.assertEqual(res.retryable_repair_codes, ())

        q_nnon = _q("amt must be non-negative. amt must not be non-negative.", in_purpose=False)
        res_nnon = verify_blueprint(
            df,
            prof,
            q_nnon,
            _bp(
                validity=[ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.non_negative, description="blocked")],
                accuracy=[AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=0, description="blocked")],
            ),
        )
        self.assertEqual(res_nnon.suggested_rules.validity_checks, [])
        self.assertEqual(res_nnon.suggested_rules.accuracy_rules, [])
        self.assertEqual(res_nnon.retryable_repair_codes, ())

        # 4. Subject-first email format opt-out scopes strictly to customer_email, keeping supplier_email
        for in_purpose in (False, True):
            with self.subTest(case="customer_email_for_format", in_purpose=in_purpose):
                q = _q("Do not check customer email for format.", in_purpose=in_purpose)
                bp = _bp(
                    validity=[
                        ValidityRuleLLM(column="customer_email", expected_format=ValidityFormatEnum.email, description="blocked"),
                        ValidityRuleLLM(column="supplier_email", expected_format=ValidityFormatEnum.email, description="kept"),
                    ]
                )
                res = verify_blueprint(df, prof, q, bp)
                self.assertEqual(
                    [(r.column, r.expected_format) for r in res.suggested_rules.validity_checks],
                    [("supplier_email", ValidityFormatEnum.email)],
                )
                self.assertTrue(any(e.reason_code == "contradicts_no_validate" for e in res.excluded_rules))
                self.assertEqual(res.retryable_repair_codes, ())

        # 5. Whole-column opt-out excludes bounds, lists, comparisons, and validity; keeps unrelated qty; warns on implicit amt:numeric
        for in_purpose in (False, True):
            with self.subTest(case="whole_column_exclude_amt", in_purpose=in_purpose):
                q = _q(
                    "amt between 1 and 5. amt in [10, 20]. amt >= qty. Do not validate amt. qty between 1 and 10.",
                    in_purpose=in_purpose,
                )
                bp = _bp(
                    validity=[
                        ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.numeric, description="blocked"),
                    ],
                    consistency=[
                        ConsistencyRuleLLM(left_col="amt", operator=ComparisonOperatorEnum.ge, right_col="qty", description="blocked"),
                    ],
                    accuracy=[
                        AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.range, min_val=1, max_val=5, description="blocked"),
                        AccuracyRuleLLM(column="amt", rule_type=AccuracyRuleTypeEnum.allowed_values, allowed_values=["10", "20"], description="blocked"),
                        AccuracyRuleLLM(column="qty", rule_type=AccuracyRuleTypeEnum.range, min_val=1, max_val=10, description="ok"),
                    ],
                )
                res = verify_blueprint(df, prof, q, bp)
                self.assertEqual(res.suggested_rules.validity_checks, [])
                self.assertEqual(res.suggested_rules.consistency_rules, [])
                self.assertEqual([r.column for r in res.suggested_rules.accuracy_rules], ["qty"])
                self.assertEqual(sum(1 for e in res.excluded_rules if e.reason_code == "contradicts_no_validate"), 4)
                self.assertEqual(sum(1 for c in res.coverage if c.status == "unresolved_contradiction"), 3)
                self.assertEqual(res.executable_covered_count, 1)
                self.assertEqual(res.executable_total_count, 1)
                self.assertEqual(res.retryable_repair_codes, ())
                self.assertTrue(res.implicit_validity_active)
                imp_warns = [i for i in res.unresolved_issues if i.code == "no_validate_implicit_active"]
                self.assertEqual({i.column for i in imp_warns}, {"amt"})

        # 6. Format-only global opt-out ("Do not validate numeric format.") truthfully warns on active implicit numeric checks
        q_fmt = _q("Do not validate numeric format.", in_purpose=False)
        res_fmt_empty = verify_blueprint(df, prof, q_fmt, _bp(validity=[]))
        self.assertTrue(res_fmt_empty.implicit_validity_active)
        fmt_warns = [i for i in res_fmt_empty.unresolved_issues if i.code == "no_validate_implicit_active"]
        self.assertEqual({i.column for i in fmt_warns}, {"amt", "qty"})

        # Even if model proposed explicit amt:numeric, it is excluded -> implicit_active becomes True -> warning reported truthfully
        res_fmt_prop = verify_blueprint(
            df,
            prof,
            q_fmt,
            _bp(validity=[ValidityRuleLLM(column="amt", expected_format=ValidityFormatEnum.numeric, description="blocked")]),
        )
        self.assertEqual(res_fmt_prop.suggested_rules.validity_checks, [])
        self.assertTrue(res_fmt_prop.implicit_validity_active)
        self.assertTrue(any(e.reason_code == "contradicts_no_validate" for e in res_fmt_prop.excluded_rules))
        self.assertEqual(
            {i.column for i in res_fmt_prop.unresolved_issues if i.code == "no_validate_implicit_active"},
            {"amt", "qty"},
        )

    def test_round3_delimited_short_units_and_unrelated_identifiers(self) -> None:
        # Context-guarded short units resolve cleanly while arbitrary trailing letters stay None
        self.assertEqual(extract_column_unit("volume_l"), ("volume", "l"))
        self.assertEqual(extract_column_unit("volume-l"), ("volume", "l"))
        self.assertEqual(extract_column_unit("volume/l"), ("volume", "l"))
        self.assertEqual(extract_column_unit("volume (l)"), ("volume", "l"))
        self.assertEqual(extract_column_unit("volume_l_max"), ("volume", "l"))
        self.assertEqual(extract_column_unit("weight_g"), ("mass", "g"))
        self.assertEqual(extract_column_unit("distance_m"), ("length", "m"))
        self.assertEqual(extract_column_unit("length_in"), ("length", "in"))
        self.assertEqual(extract_column_unit("temp_c"), ("temperature", "c"))
        self.assertEqual(extract_column_unit("duration_s"), ("duration", "s"))
        for non_unit_col in ("item_l", "size_l", "size_m", "amt_a", "amt_b", "code_g", "tier_c", "serial", "final", "program"):
            with self.subTest(col=non_unit_col):
                self.assertIsNone(extract_column_unit(non_unit_col))

        df = pd.DataFrame(
            {
                "volume_ml": ["500", "600", "700"],
                "volume_l": ["1", "2", "3"],
                "target_volume_l": ["2", "3", "4"],
                "box_ml": ["100", "200", "300"],
                "box_l": ["1", "2", "3"],
                "weight_kg": ["1", "2", "3"],
                "weight_g": ["500", "600", "700"],
                "tare_g": ["100", "100", "100"],
                "distance_km": ["1", "2", "3"],
                "distance_m": ["500", "600", "700"],
                "limit_m": ["1000", "1000", "1000"],
                "size_mb": ["10", "20", "30"],
                "size_b": ["100", "200", "300"],
                "item_l": ["1", "2", "3"],
                "item_r": ["1", "2", "3"],
                "size_l": ["1", "2", "3"],
                "size_m": ["1", "2", "3"],
                "amt_a": ["10", "20", "30"],
                "amt_b": ["15", "25", "35"],
                "order_date": ["2026-12-01", "2026-12-02", "2026-12-03"],
                "ship_date": ["2026-12-02", "2026-12-03", "2026-12-04"],
            },
            dtype=object,
        )
        prof = profile_dataframe(df, "r3_units.csv", None)
        q = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Audit short units.",
            critical_rules_notes=(
                "volume_ml >= volume_l. "
                "box_ml <= box_l. "
                "weight_kg >= weight_g. "
                "distance_km >= distance_m. "
                "size_mb >= size_b. "
                "target_volume_l >= volume_l. "
                "weight_g >= tare_g. "
                "distance_m <= limit_m. "
                "item_l <= item_r. "
                "size_l >= size_m. "
                "amt_a <= amt_b. "
                "ship_date >= order_date."
            ),
        )
        bp = _bp(
            consistency=[
                ConsistencyRuleLLM(left_col="volume_ml", operator=ComparisonOperatorEnum.ge, right_col="volume_l", description="bad"),
                ConsistencyRuleLLM(left_col="box_ml", operator=ComparisonOperatorEnum.le, right_col="box_l", description="bad peer"),
                ConsistencyRuleLLM(left_col="weight_kg", operator=ComparisonOperatorEnum.ge, right_col="weight_g", description="bad"),
                ConsistencyRuleLLM(left_col="distance_km", operator=ComparisonOperatorEnum.ge, right_col="distance_m", description="bad"),
                ConsistencyRuleLLM(left_col="size_mb", operator=ComparisonOperatorEnum.ge, right_col="size_b", description="bad peer"),
                ConsistencyRuleLLM(left_col="target_volume_l", operator=ComparisonOperatorEnum.ge, right_col="volume_l", description="same l"),
                ConsistencyRuleLLM(left_col="weight_g", operator=ComparisonOperatorEnum.ge, right_col="tare_g", description="same g"),
                ConsistencyRuleLLM(left_col="distance_m", operator=ComparisonOperatorEnum.le, right_col="limit_m", description="same m"),
                ConsistencyRuleLLM(left_col="item_l", operator=ComparisonOperatorEnum.le, right_col="item_r", description="arbitrary"),
                ConsistencyRuleLLM(left_col="size_l", operator=ComparisonOperatorEnum.ge, right_col="size_m", description="apparel"),
                ConsistencyRuleLLM(left_col="amt_a", operator=ComparisonOperatorEnum.le, right_col="amt_b", description="arbitrary"),
                ConsistencyRuleLLM(left_col="ship_date", operator=ComparisonOperatorEnum.ge, right_col="order_date", description="dates"),
            ]
        )
        res = verify_blueprint(df, prof, q, bp)
        kept = {(r.left_col, r.right_col) for r in res.suggested_rules.consistency_rules}
        self.assertEqual(
            kept,
            {
                ("target_volume_l", "volume_l"),
                ("weight_g", "tare_g"),
                ("distance_m", "limit_m"),
                ("item_l", "item_r"),
                ("size_l", "size_m"),
                ("amt_a", "amt_b"),
                ("ship_date", "order_date"),
            },
        )
        excl_units = [e for e in res.excluded_rules if e.reason_code == "incompatible_units"]
        self.assertEqual(len(excl_units), 5)
        self.assertEqual(res.executable_covered_count, 7)
        self.assertEqual(res.executable_total_count, 7)
        self.assertEqual(res.retryable_repair_codes, ())

        # Header vs note unit conflict withheld without assuming conversion
        q_conflict = ContextQuestionnaire(
            business_domain="Ops",
            business_purpose="Conflict.",
            critical_rules_notes="volume_l is in ml. target_volume_l >= volume_l.",
        )
        res_conf = verify_blueprint(
            df,
            prof,
            q_conflict,
            _bp(consistency=[ConsistencyRuleLLM(left_col="target_volume_l", operator=ComparisonOperatorEnum.ge, right_col="volume_l", description="bad")]),
        )
        self.assertEqual(res_conf.suggested_rules.consistency_rules, [])
        self.assertTrue(any(e.reason_code == "incompatible_units" for e in res_conf.excluded_rules))
        self.assertEqual(res_conf.retryable_repair_codes, ())


if __name__ == "__main__":
    unittest.main()
