"""Offline unit tests for backend.benchmark_ollama using synthetic datasets only."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import traceback
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import openpyxl
import pandas as pd

import backend.benchmark_ollama as bm
from backend.ollama_provider import LocalModel, OllamaError
from backend.schemas import BlueprintLLMOutput

SENTINEL_RAW = "SENTINEL_RAW_VALUE_9911"
SENTINEL_TICKET_PATH = "SENTINEL_PRIVATE_TICKETS_PATH"


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows, columns=header)
    df.to_csv(path, index=False)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_xlsx(path: Path, sheet_name: str, header: list[str], rows: list[list[Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(header)
    for row in rows:
        ws.append(row)
    wb.save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_energy_zip(path: Path, rows: list[list[Any]]) -> tuple[str, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    pd.DataFrame(rows, columns=["Datetime", "AEP_MW"]).to_csv(buf, index=False)
    member_bytes = buf.getvalue().encode("utf-8")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("AEP_hourly.csv", member_bytes)
    return hashlib.sha256(path.read_bytes()).hexdigest(), hashlib.sha256(member_bytes).hexdigest()


def _make_blueprint(
    *,
    weights: dict[str, float] | None = None,
    validity: list[dict[str, Any]] | None = None,
    consistency: list[dict[str, Any]] | None = None,
    accuracy: list[dict[str, Any]] | None = None,
) -> BlueprintLLMOutput:
    return BlueprintLLMOutput.model_validate(
        {
            "weights": weights
            if weights is not None
            else {
                "completeness": 25.0,
                "uniqueness": 20.0,
                "validity": 20.0,
                "consistency": 15.0,
                "accuracy": 10.0,
                "timeliness": 10.0,
            },
            "overall_strategy": f"Synthetic strategy {SENTINEL_RAW}.",
            "dimension_rationales": {
                "completeness": f"c {SENTINEL_RAW}",
                "uniqueness": "u",
                "validity": "v",
                "consistency": "co",
                "accuracy": "a",
                "timeliness": "t",
            },
            "suggested_rules": {
                "validity_checks": validity if validity is not None else [],
                "consistency_rules": consistency if consistency is not None else [],
                "accuracy_rules": accuracy if accuracy is not None else [],
            },
        }
    )


class TestOllamaBenchmark(unittest.TestCase):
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

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

        sales_rows = [
            ["1", f"a{SENTINEL_RAW}@example.invalid", "2026-12-01", "2026-12-02", "10", "completed", "true"],
            ["2", "b@example.invalid", "2026-12-05", "2026-12-04", "20", "pending", "false"],
        ]
        self.sales_sha = _write_csv(
            self.root / "frontend/src/sales_orders.csv",
            ["order_id", "customer_email", "order_date", "ship_date", "amount", "status", "is_priority"],
            sales_rows,
        )
        inv_rows = [
            [f"SKU{SENTINEL_RAW}", "Item", "Cat", "10", "5", "12.5"],
            ["SKU2", "Item2", "Cat", "8", "3", "9.0"],
        ]
        self.inv_sha = _write_csv(
            self.root / "frontend/src/inventory.csv",
            ["sku", "product", "category", "units_in_stock", "reorder_level", "price"],
            inv_rows,
        )
        tickets_rows = [
            [
                "101",
                f"user{SENTINEL_RAW}@example.invalid",
                "2026-11-01",
                "2026-11-02 10:00:00",
                "2026-11-02 09:00:00",
                "4",
                "Open",
            ],
            [
                "102",
                "user2@example.invalid",
                "2026-11-03",
                "2026-11-03 10:00:00",
                "2026-11-03 11:00:00",
                "5",
                "Closed",
            ],
        ]
        self.tickets_path = self.root / SENTINEL_TICKET_PATH / "tickets.csv"
        self.tickets_sha = _write_csv(
            self.tickets_path,
            [
                "Ticket ID",
                "Customer Email",
                "Date of Purchase",
                "First Response Time",
                "Time to Resolution",
                "Customer Satisfaction Rating",
                "Ticket Status",
            ],
            tickets_rows,
        )
        power_rows = [
            ["R1", "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "5", "10"],
            ["R2", "2026-10-05", "2026-10-05", "2026-10-06", "2026-10-06", "2", "0"],
        ]
        self.power_sha = _write_xlsx(
            self.root / "datasets/Data Sample.xlsx",
            "Power Connection",
            [
                "Receipt No",
                "Application Date",
                "Application Verification Date",
                "Survey Date",
                "Survey Approval",
                "Load (KW)",
                "Total Cycle Time (Days)",
            ],
            power_rows,
        )
        self.zip_sha, self.member_sha = _write_energy_zip(
            self.root / "datasets/hourly-energy-consumption-v3.zip",
            [["2026-01-01 00:00:00", "100"], ["2026-01-01 01:00:00", "150"]],
        )

        self.patched_specs = (
            bm._BenchmarkCaseSpec(
                case_id="sales",
                label="Sales",
                relative_path="frontend/src/sales_orders.csv",
                expected_sha256=self.sales_sha,
                zip_member=None,
                expected_member_sha256=None,
                sheet_name=None,
                expected_shape=(2, 7),
                projection="full",
                questionnaire=bm._CASE_SPECS[0].questionnaire,
                expected_checks=bm._CASE_SPECS[0].expected_checks,
                reference_controls=(
                    {
                        "control_id": "sales_ship_ge_order",
                        "kind": "consistency",
                        "left_col": "ship_date",
                        "operator": ">=",
                        "right_col": "order_date",
                        "expected_checked": 2,
                        "expected_failed": 1,
                    },
                ),
            ),
            bm._BenchmarkCaseSpec(
                case_id="inventory",
                label="Inventory",
                relative_path="frontend/src/inventory.csv",
                expected_sha256=self.inv_sha,
                zip_member=None,
                expected_member_sha256=None,
                sheet_name=None,
                expected_shape=(2, 6),
                projection="full",
                questionnaire=bm._CASE_SPECS[1].questionnaire,
                expected_checks=bm._CASE_SPECS[1].expected_checks,
                reference_controls=(
                    {
                        "control_id": "inventory_unsupported_stock_le_reorder",
                        "kind": "consistency",
                        "left_col": "units_in_stock",
                        "operator": "<=",
                        "right_col": "reorder_level",
                        "expected_checked": 2,
                        "expected_failed": 2,
                    },
                ),
            ),
            bm._BenchmarkCaseSpec(
                case_id="tickets",
                label="Tickets",
                relative_path=None,
                expected_sha256=None,
                zip_member=None,
                expected_member_sha256=None,
                sheet_name=None,
                expected_shape=(2, 7),
                projection="compact",
                questionnaire=bm._CASE_SPECS[2].questionnaire,
                expected_checks=bm._CASE_SPECS[2].expected_checks,
                reference_controls=(
                    {
                        "control_id": "tickets_resolution_ge_first_response",
                        "kind": "consistency",
                        "left_col": "Time to Resolution",
                        "operator": ">=",
                        "right_col": "First Response Time",
                        "expected_checked": 2,
                        "expected_failed": 1,
                    },
                ),
            ),
            bm._BenchmarkCaseSpec(
                case_id="power",
                label="Power",
                relative_path="datasets/Data Sample.xlsx",
                expected_sha256=self.power_sha,
                zip_member=None,
                expected_member_sha256=None,
                sheet_name="Power Connection",
                expected_shape=(2, 7),
                projection="compact",
                questionnaire=bm._CASE_SPECS[3].questionnaire,
                expected_checks=bm._CASE_SPECS[3].expected_checks,
                reference_controls=(
                    {
                        "control_id": "power_verification_ge_application",
                        "kind": "consistency",
                        "left_col": "Application Verification Date",
                        "operator": ">=",
                        "right_col": "Application Date",
                        "expected_checked": 2,
                        "expected_failed": 0,
                    },
                    {
                        "control_id": "power_survey_approval_ge_survey",
                        "kind": "consistency",
                        "left_col": "Survey Approval",
                        "operator": ">=",
                        "right_col": "Survey Date",
                        "expected_checked": 2,
                        "expected_failed": 0,
                    },
                ),
            ),
            bm._BenchmarkCaseSpec(
                case_id="energy",
                label="Energy",
                relative_path="datasets/hourly-energy-consumption-v3.zip",
                expected_sha256=self.zip_sha,
                zip_member="AEP_hourly.csv",
                expected_member_sha256=self.member_sha,
                sheet_name=None,
                expected_shape=(2, 2),
                projection="full",
                questionnaire=bm._CASE_SPECS[4].questionnaire,
                expected_checks=bm._CASE_SPECS[4].expected_checks,
                reference_controls=(),
            ),
        )

    def _run_patched(self, *, live: bool = False, tickets_path: Path | None = None, tickets_sha256: str | None = None):
        with (
            patch.object(bm, "_project_root", return_value=self.root),
            patch.object(bm, "_CASE_SPECS", self.patched_specs),
        ):
            return bm.run_comparison(
                tickets_path=tickets_path if tickets_path is not None else self.tickets_path,
                tickets_sha256=tickets_sha256 if tickets_sha256 is not None else self.tickets_sha,
                live=live,
            )

    def test_live_false_validates_inputs_and_schedule_without_provider_calls(self) -> None:
        with (
            patch.object(bm, "discover_models", side_effect=AssertionError("discover must not run")),
            patch.object(bm, "OllamaProvider", side_effect=AssertionError("provider must not run")),
        ):
            summary = self._run_patched(live=False)

        self.assertIs(summary["live"], False)
        self.assertEqual(len(summary["schedule"]), 20)
        self.assertEqual(summary["results"], [])
        self.assertEqual(summary["rollups"], [])

        expected_order = [
            ("qwen3.5:4b-q4_K_M", "sales", "1a_control"),
            ("qwen3.5:4b-q4_K_M", "sales", "1b"),
            ("qwen3.5:4b-q4_K_M", "inventory", "1b"),
            ("qwen3.5:4b-q4_K_M", "inventory", "1a_control"),
            ("qwen3.5:4b-q4_K_M", "tickets", "1a_control"),
            ("qwen3.5:4b-q4_K_M", "tickets", "1b"),
            ("qwen3.5:4b-q4_K_M", "power", "1b"),
            ("qwen3.5:4b-q4_K_M", "power", "1a_control"),
            ("qwen3.5:4b-q4_K_M", "energy", "1a_control"),
            ("qwen3.5:4b-q4_K_M", "energy", "1b"),
            ("qwen3:4b-instruct", "energy", "1b"),
            ("qwen3:4b-instruct", "energy", "1a_control"),
            ("qwen3:4b-instruct", "power", "1a_control"),
            ("qwen3:4b-instruct", "power", "1b"),
            ("qwen3:4b-instruct", "tickets", "1b"),
            ("qwen3:4b-instruct", "tickets", "1a_control"),
            ("qwen3:4b-instruct", "inventory", "1a_control"),
            ("qwen3:4b-instruct", "inventory", "1b"),
            ("qwen3:4b-instruct", "sales", "1b"),
            ("qwen3:4b-instruct", "sales", "1a_control"),
        ]
        actual_order = [(s["model_name"], s["case_id"], s["variant"]) for s in summary["schedule"]]
        self.assertEqual(actual_order, expected_order)

        serialized = json.dumps(summary)
        self.assertNotIn(SENTINEL_RAW, serialized)
        self.assertNotIn(SENTINEL_TICKET_PATH, serialized)
        self.assertNotIn(self.tickets_sha, serialized)

    def test_preflight_failures_and_structural_warnings_send_zero_chats(self) -> None:
        with (
            patch.object(bm, "discover_models", side_effect=AssertionError("must not discover")),
            patch.object(bm, "OllamaProvider", side_effect=AssertionError("must not call provider")),
        ):
            # Missing tickets file
            with self.assertRaises(RuntimeError) as ctx_miss:
                self._run_patched(live=True, tickets_path=self.root / SENTINEL_TICKET_PATH / "missing.csv")
            self.assertNotIn(SENTINEL_TICKET_PATH, str(ctx_miss.exception))

            # Bad hash format / mismatch
            with self.assertRaises(RuntimeError) as ctx_hash:
                self._run_patched(live=True, tickets_sha256="0" * 64)
            self.assertNotIn("0" * 64, str(ctx_hash.exception))
            self.assertNotIn(self.tickets_sha, str(ctx_hash.exception))

            # Structural warning (possible shifted header)
            with patch.object(
                bm,
                "profile_dataframe",
                return_value={"warnings": ["Possible shifted header"], "columns": []},
            ):
                with self.assertRaises(RuntimeError):
                    self._run_patched(live=True)

        # Wrong model digest aborts before any chat
        wrong_models = [
            LocalModel(name=bm.PINNED_MODELS[0][0], digest="f" * 64),
            LocalModel(name=bm.PINNED_MODELS[1][0], digest=bm.PINNED_MODELS[1][1]),
        ]
        with (
            patch.object(bm, "discover_models", return_value=wrong_models),
            patch.object(bm, "OllamaProvider", side_effect=AssertionError("must not call provider")),
        ):
            with self.assertRaises(RuntimeError):
                self._run_patched(live=True)

    def test_paired_execution_coverage_arithmetic_and_redaction(self) -> None:
        discovered = [LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]
        observed_calls: list[tuple[str, str, str, bytes]] = []

        class FakeProvider:
            def __init__(self, model: LocalModel, *, variant: str) -> None:
                self.model = model
                self.variant = variant

            def generate(self, payload: dict[str, Any]) -> BlueprintLLMOutput:
                raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                # Ensure no raw rows, bounds, or expected answers in request payload
                raw_text = raw.decode("utf-8")
                assert SENTINEL_RAW not in raw_text
                assert "preview_rows" not in raw_text
                assert "min_value" not in raw_text
                assert "expected_checks" not in raw_text

                # Determine case by unique domain
                domain = payload["questionnaire"]["business_domain"]
                case_map = {
                    "Sales / CRM": "sales",
                    "Inventory": "inventory",
                    "Customer Support": "tickets",
                    "Utility operations": "power",
                    "Energy": "energy",
                }
                case_id = case_map[domain]
                if case_id in ("tickets", "power"):
                    assert all(
                        set(c.keys()) == {"name", "inferred_type", "null_count", "unique_count"}
                        for c in payload["columns"]
                    )
                else:
                    assert all(
                        set(c.keys())
                        == {"name", "inferred_type", "null_count", "null_percentage", "unique_count", "unique_percentage"}
                        for c in payload["columns"]
                    )

                observed_calls.append((self.model.name, case_id, self.variant, raw))

                if self.model.name == bm.PINNED_MODELS[0][0] and self.variant == "1b":
                    if case_id == "sales":
                        # 0 explicit validity -> auto order_date datetime counts in effective_hits only!
                        # Inverted comparison order_date <= ship_date earns credit!
                        # Incomplete status list earns 0! Positive timeliness tracked separately!
                        return _make_blueprint(
                            weights={"completeness": 30, "uniqueness": 20, "validity": 10, "consistency": 20, "accuracy": 10, "timeliness": 10},
                            consistency=[
                                {"left_col": "order_date", "operator": "<=", "right_col": "ship_date", "description": "inv"},
                                {"left_col": "order_date", "operator": ">", "right_col": "ship_date", "description": "contra"},
                            ],
                            accuracy=[
                                {"column": "status", "rule_type": "allowed_values", "min_val": None, "max_val": None, "allowed_values": ["completed", "pending"], "description": "incomplete"},
                            ],
                        )
                    if case_id == "inventory":
                        # Inclusive min_val=0 counts for units_in_stock; min_val=0.01 does NOT count for price positive;
                        # unsupported stock <= reorder flagged; zero-total weights excluded from N/A mean!
                        return _make_blueprint(
                            weights={"completeness": 0, "uniqueness": 0, "validity": 0, "consistency": 0, "accuracy": 0, "timeliness": 0},
                            validity=[
                                {"column": "price", "expected_format": "non_negative", "description": "wrong"},
                            ],
                            consistency=[
                                {"left_col": "units_in_stock", "operator": "<=", "right_col": "reorder_level", "description": "unsupported"},
                            ],
                            accuracy=[
                                {"column": "units_in_stock", "rule_type": "range", "min_val": 0, "max_val": None, "allowed_values": None, "description": "ok"},
                                {"column": "price", "rule_type": "range", "min_val": 0.01, "max_val": None, "allowed_values": None, "description": "epsilon"},
                            ],
                        )
                    if case_id == "tickets":
                        # Rejected first response (machine-readable draft_rejected) earns 0 coverage and no retry
                        raise OllamaError("invalid_response", "bad draft", reason="draft_rejected")
                    if case_id == "power":
                        # Known raw N/A share: timeliness=10, consistency=0, accuracy=0 -> 10/100 = 10%
                        return _make_blueprint(
                            weights={"completeness": 30, "uniqueness": 20, "validity": 40, "consistency": 0, "accuracy": 0, "timeliness": 10},
                            validity=[{"column": "Load (KW)", "expected_format": "positive", "description": "ok"}],
                        )
                    if case_id == "energy":
                        # Known raw N/A share: timeliness=20, consistency=20 -> 40/200? total=100 -> 40%
                        # Upper bound on AEP_MW flagged!
                        return _make_blueprint(
                            weights={"completeness": 20, "uniqueness": 20, "validity": 20, "consistency": 20, "accuracy": 0, "timeliness": 20},
                            validity=[{"column": "AEP_MW", "expected_format": "non_negative", "description": "ok"}],
                            accuracy=[{"column": "AEP_MW", "rule_type": "range", "min_val": 0, "max_val": 50000, "allowed_values": None, "description": "upper"}],
                        )

                # Default control / model 2 drafts: one-sided rating range on tickets earns 0
                if case_id == "tickets":
                    return _make_blueprint(
                        weights={"completeness": 20, "uniqueness": 20, "validity": 20, "consistency": 20, "accuracy": 20, "timeliness": 0},
                        validity=[{"column": "Customer Email", "expected_format": "email", "description": "ok"}],
                        accuracy=[{"column": "Customer Satisfaction Rating", "rule_type": "range", "min_val": 1, "max_val": None, "allowed_values": None, "description": "one-sided"}],
                    )
                return _make_blueprint(
                    weights={"completeness": 40, "uniqueness": 20, "validity": 20, "consistency": 0, "accuracy": 20, "timeliness": 0},
                    validity=[{"column": "order_id", "expected_format": "numeric", "description": "dummy"}] if case_id == "sales" else [],
                )

        with (
            patch.object(bm, "discover_models", return_value=discovered),
            patch.object(bm, "OllamaProvider", FakeProvider),
        ):
            summary = self._run_patched(live=True)

        self.assertEqual(len(observed_calls), 20)
        self.assertEqual(len(summary["results"]), 20)
        self.assertEqual(len(summary["rollups"]), 4)
        self.assertEqual(len(summary["paired_diffs"]), 10)

        # Verify identical bytes inside every pair (5 pairs per model)
        by_key = {(m, c, v): raw for m, c, v, raw in observed_calls}
        for model_name, _ in bm.PINNED_MODELS:
            for spec in self.patched_specs:
                self.assertEqual(by_key[(model_name, spec.case_id, "1a_control")], by_key[(model_name, spec.case_id, "1b")])

        # Inspect Qwen3.5 1B rollup and per-case falsifiable assertions
        q35_1b_rollup = next(
            r for r in summary["rollups"] if r["model_name"] == bm.PINNED_MODELS[0][0] and r["variant"] == "1b"
        )
        self.assertEqual(q35_1b_rollup["accepted_count"], 4)
        self.assertEqual(q35_1b_rollup["rejected_count"], 1)
        self.assertEqual(q35_1b_rollup["expected_checks_total"], 20)
        # Sales: explicit 1 (inv consistency), effective 2 (+auto order_date);
        # Inventory: explicit 1 (units_in_stock range min=0), effective 1;
        # Tickets: rejected -> 0 / 0;
        # Power: explicit 1 (Load positive), effective 1;
        # Energy: explicit 1 (AEP_MW non_negative), effective 1.
        self.assertEqual(q35_1b_rollup["explicit_hits_total"], 4)
        self.assertEqual(q35_1b_rollup["effective_hits_total"], 5)
        self.assertEqual(q35_1b_rollup["sales_timeliness_positive"], 1)
        self.assertEqual(q35_1b_rollup["historical_timeliness_zero"], 1)  # Inventory only (0)
        self.assertEqual(q35_1b_rollup["invalid_or_zero_total_count"], 1)  # Inventory zero total
        self.assertEqual(q35_1b_rollup["unobservable_weight_count"], 2)  # Inventory (zero) + Tickets (rejected)
        # Raw N/A shares across the 3 positive-total accepted cases: Sales 0.0%, Power 10.0%, Energy 40.0% -> mean 16.67%
        self.assertEqual(q35_1b_rollup["na_weight_sample_size"], 3)
        self.assertEqual(q35_1b_rollup["mean_na_weight_share_pct"], 16.67)
        self.assertEqual(q35_1b_rollup["unsupported_flag_cases"], 2)  # Inventory + Energy
        self.assertEqual(q35_1b_rollup["contradiction_flag_cases"], 1)  # Sales

        tickets_res = next(
            r for r in summary["results"] if r["model_name"] == bm.PINNED_MODELS[0][0] and r["variant"] == "1b" and r["case_id"] == "tickets"
        )
        self.assertEqual(tickets_res["error_reason"], "draft_rejected")
        self.assertIsNone(tickets_res["raw_weight_total"])
        self.assertIsNone(tickets_res["raw_total_within_1e6_of_100"])
        self.assertIsNone(tickets_res["raw_weight_zero"])
        self.assertIsNone(tickets_res["na_weight_share_pct"])
        self.assertIsNone(tickets_res["sales_timeliness_positive"])
        self.assertIsNone(tickets_res["historical_timeliness_zero"])

        sales_res = next(
            r for r in summary["results"] if r["model_name"] == bm.PINNED_MODELS[0][0] and r["variant"] == "1b" and r["case_id"] == "sales"
        )
        self.assertTrue(sales_res["implicit_validity_used"])
        self.assertIn("order_date_datetime", sales_res["effective_matched_ids"])
        self.assertNotIn("order_date_datetime", sales_res["explicit_matched_ids"])
        self.assertIn("conflicting_consistency_operators", sales_res["contradiction_flags"])

        inv_res = next(
            r for r in summary["results"] if r["model_name"] == bm.PINNED_MODELS[0][0] and r["variant"] == "1b" and r["case_id"] == "inventory"
        )
        self.assertIn("inventory_stock_reorder_comparison", inv_res["unsupported_flags"])
        self.assertEqual(inv_res["rule_attributions"][0]["failed_count"], 2)
        self.assertIsNone(inv_res["na_weight_share_pct"])

        # Summary must not contain private raw strings, rationales, paths, or ticket hash
        summary_json = json.dumps(summary)
        self.assertNotIn(SENTINEL_RAW, summary_json)
        self.assertNotIn(SENTINEL_TICKET_PATH, summary_json)
        self.assertNotIn(self.tickets_sha, summary_json)

    def test_infrastructure_error_aborts_immediately(self) -> None:
        discovered = [LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]
        call_count = 0

        class FailingProvider:
            def __init__(self, model: LocalModel, *, variant: str) -> None:
                pass

            def generate(self, payload: dict[str, Any]) -> BlueprintLLMOutput:
                nonlocal call_count
                call_count += 1
                raise OllamaError("timeout", f"timed out {SENTINEL_RAW}")

        with (
            patch.object(bm, "discover_models", return_value=discovered),
            patch.object(bm, "OllamaProvider", FailingProvider),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self._run_patched(live=True)
        self.assertEqual(call_count, 1)
        self.assertNotIn(SENTINEL_RAW, str(ctx.exception))

    def test_live_requires_strict_boolean(self) -> None:
        for bad_live in ("false", "true", 1, 0, None, []):
            with self.subTest(live=bad_live):
                with (
                    patch.object(bm, "discover_models", side_effect=AssertionError("must not discover")),
                    patch.object(bm, "OllamaProvider", side_effect=AssertionError("must not construct")),
                ):
                    with self.assertRaises(ValueError):
                        with (
                            patch.object(bm, "_project_root", return_value=self.root),
                            patch.object(bm, "_CASE_SPECS", self.patched_specs),
                        ):
                            bm.run_comparison(
                                tickets_path=self.tickets_path,
                                tickets_sha256=self.tickets_sha,
                                live=bad_live,  # type: ignore[arg-type]
                            )

        # Omitted live defaults to False and makes zero calls
        with (
            patch.object(bm, "discover_models", side_effect=AssertionError("must not discover")),
            patch.object(bm, "OllamaProvider", side_effect=AssertionError("must not construct")),
            patch.object(bm, "_project_root", return_value=self.root),
            patch.object(bm, "_CASE_SPECS", self.patched_specs),
        ):
            summary = bm.run_comparison(tickets_path=self.tickets_path, tickets_sha256=self.tickets_sha)
        self.assertIs(summary["live"], False)
        self.assertEqual(summary["results"], [])

    def test_real_provider_http_failures_abort_and_verified_bad_draft_records_once(self) -> None:
        from backend.ollama_provider import OllamaProvider as RealProvider

        def make_transport(
            *,
            bad_tags: bool = False,
            chat_status: int = 200,
            chat_model_override: str | None = None,
            chat_remote_marker: bool = False,
            chat_content: str | None = None,
            drift_post_tags: bool = False,
        ) -> tuple[httpx.MockTransport, list[str]]:
            events: list[str] = []
            tags_seen = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal tags_seen
                events.append(f"{request.method} {request.url.path}")
                if request.url.path == "/api/status":
                    return httpx.Response(200, json={"cloud": {"disabled": True}})
                if request.url.path == "/api/tags":
                    tags_seen += 1
                    if bad_tags:
                        return httpx.Response(200, json={"wrong": True})
                    models = []
                    for name, dig in bm.PINNED_MODELS:
                        out_dig = ("9" * 64) if (drift_post_tags and tags_seen >= 3 and name == bm.PINNED_MODELS[0][0]) else dig
                        models.append(
                            {
                                "name": name,
                                "model": name,
                                "digest": out_dig,
                                "size": 1000,
                                "details": {"format": "gguf", "family": "qwen3"},
                                "capabilities": ["completion"],
                            }
                        )
                    return httpx.Response(200, json={"models": models})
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
                    req_body = json.loads(request.content.decode("utf-8"))
                    if chat_status != 200:
                        return httpx.Response(chat_status, json={"error": SENTINEL_RAW})
                    model_out = chat_model_override if chat_model_override is not None else req_body["model"]
                    content = chat_content
                    if content is None:
                        user_payload = json.loads(req_body["messages"][1]["content"])
                        pk = user_payload["questionnaire"]["primary_key_column"]
                        content = json.dumps(
                            {
                                "weights": {"completeness": 20, "uniqueness": 20, "validity": 20, "consistency": 0, "accuracy": 20, "timeliness": 20},
                                "overall_strategy": "ok",
                                "dimension_rationales": {k: "ok" for k in ("completeness", "uniqueness", "validity", "consistency", "accuracy", "timeliness")},
                                "suggested_rules": {
                                    "validity_checks": [{"column": pk, "expected_format": "non_empty_string", "description": "ok"}],
                                    "consistency_rules": [],
                                    "accuracy_rules": [],
                                },
                            }
                        )
                    body: dict[str, Any] = {
                        "model": model_out,
                        "message": {"role": "assistant", "content": content},
                        "done": True,
                        "done_reason": "stop",
                    }
                    if chat_remote_marker:
                        body["remote_host"] = "https://ollama.com"
                    return httpx.Response(200, json=body)
                return httpx.Response(404, json={"error": "unexpected"})

            return httpx.MockTransport(handler), events

        def make_provider_factory(transport: httpx.MockTransport):
            return lambda model, *, variant: RealProvider(model, transport=transport, variant=variant)

        # 1. Malformed pre-chat tags -> immediate abort, zero chats
        t_tags, ev_tags = make_transport(bad_tags=True)
        with (
            patch.object(bm, "discover_models", return_value=[LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]),
            patch.object(bm, "OllamaProvider", side_effect=make_provider_factory(t_tags)),
        ):
            with self.assertRaises(RuntimeError):
                self._run_patched(live=True)
        self.assertEqual(ev_tags.count("POST /api/chat"), 0)

        # 2. HTTP 500, wrong chat model, remote marker, digest drift after bad draft,
        # missing/null/object message.content (stop or length), and internal validator RuntimeError -> immediate abort after 1 chat
        for label, kwargs in (
            ("http_500", {"chat_status": 500}),
            ("wrong_model", {"chat_model_override": bm.PINNED_MODELS[1][0]}),
            ("remote_marker", {"chat_remote_marker": True}),
            ("post_chat_drift", {"chat_content": "{malformed", "drift_post_tags": True}),
        ):
            with self.subTest(abort_case=label):
                t_err, ev_err = make_transport(**kwargs)
                with (
                    patch.object(bm, "discover_models", return_value=[LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]),
                    patch.object(bm, "OllamaProvider", side_effect=make_provider_factory(t_err)),
                ):
                    with self.assertRaises(RuntimeError):
                        self._run_patched(live=True)
                self.assertEqual(ev_err.count("POST /api/chat"), 1)

        # Missing, null, and object message.content (stop and length) must abort after 1 chat (no false rejection rows)
        def make_bad_msg_transport(message_obj: dict[str, Any], done_reason: str) -> tuple[httpx.MockTransport, list[str]]:
            events: list[str] = []

            def handler(request: httpx.Request) -> httpx.Response:
                events.append(f"{request.method} {request.url.path}")
                if request.url.path == "/api/status":
                    return httpx.Response(200, json={"cloud": {"disabled": True}})
                if request.url.path == "/api/tags":
                    return httpx.Response(
                        200,
                        json={
                            "models": [
                                {
                                    "name": n,
                                    "model": n,
                                    "digest": d,
                                    "size": 1000,
                                    "details": {"format": "gguf", "family": "qwen3"},
                                    "capabilities": ["completion"],
                                }
                                for n, d in bm.PINNED_MODELS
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
                    req_body = json.loads(request.content.decode("utf-8"))
                    return httpx.Response(
                        200,
                        json={
                            "model": req_body["model"],
                            "message": message_obj,
                            "done": True,
                            "done_reason": done_reason,
                        },
                    )
                return httpx.Response(404, json={"error": "unexpected"})

            return httpx.MockTransport(handler), events

        for label, msg_obj, done_reason in (
            ("missing_stop", {"role": "assistant"}, "stop"),
            ("null_stop", {"role": "assistant", "content": None}, "stop"),
            ("obj_stop", {"role": "assistant", "content": {"x": SENTINEL_RAW}}, "stop"),
            ("missing_length", {"role": "assistant"}, "length"),
            ("null_length", {"role": "assistant", "content": None}, "length"),
            ("obj_length", {"role": "assistant", "content": {"x": SENTINEL_RAW}}, "length"),
        ):
            with self.subTest(bad_envelope=label):
                t_bm, ev_bm = make_bad_msg_transport(msg_obj, done_reason)
                with (
                    patch.object(bm, "discover_models", return_value=[LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]),
                    patch.object(bm, "OllamaProvider", side_effect=make_provider_factory(t_bm)),
                ):
                    with self.assertRaises(RuntimeError) as ctx_bm:
                        self._run_patched(live=True)
                self.assertEqual(ev_bm.count("POST /api/chat"), 1)
                self.assertNotIn(SENTINEL_RAW, str(ctx_bm.exception))

        # Internal RuntimeError inside validate_strict_blueprint_json on valid content -> abort after 1 chat, no sentinel
        t_int, ev_int = make_transport()
        with (
            patch.object(bm, "discover_models", return_value=[LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]),
            patch.object(bm, "OllamaProvider", side_effect=make_provider_factory(t_int)),
            patch(
                "backend.ollama_provider.validate_strict_blueprint_json",
                side_effect=RuntimeError(f"internal {SENTINEL_RAW}"),
            ),
        ):
            with self.assertRaises(RuntimeError) as ctx_int:
                self._run_patched(live=True)
        self.assertEqual(ev_int.count("POST /api/chat"), 1)
        self.assertNotIn(SENTINEL_RAW, str(ctx_int.exception))

        # 3. Unclassified Exception aborts immediately
        class BoomProvider:
            def __init__(self, model: LocalModel, *, variant: str) -> None:
                pass

            def generate(self, payload: dict[str, Any]) -> BlueprintLLMOutput:
                raise KeyError(SENTINEL_RAW)

        with (
            patch.object(bm, "discover_models", return_value=[LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]),
            patch.object(bm, "OllamaProvider", BoomProvider),
        ):
            with self.assertRaises(RuntimeError) as ctx_boom:
                self._run_patched(live=True)
        self.assertNotIn(SENTINEL_RAW, str(ctx_boom.exception))

        # 4. Two verified malformed drafts (slot 1: 1a_control, slot 2: 1b) each count once (no retry), rest succeed
        bad_chat_indices = {1, 2}
        chat_calls = 0

        def two_bad_handler(request: httpx.Request) -> httpx.Response:
            nonlocal chat_calls
            if request.url.path == "/api/status":
                return httpx.Response(200, json={"cloud": {"disabled": True}})
            if request.url.path == "/api/tags":
                return httpx.Response(
                    200,
                    json={
                        "models": [
                            {
                                "name": n,
                                "model": n,
                                "digest": d,
                                "size": 1000,
                                "details": {"format": "gguf", "family": "qwen3"},
                                "capabilities": ["completion"],
                            }
                            for n, d in bm.PINNED_MODELS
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
                chat_calls += 1
                req_body = json.loads(request.content.decode("utf-8"))
                if chat_calls in bad_chat_indices:
                    content = "{not-json"
                else:
                    user_payload = json.loads(req_body["messages"][1]["content"])
                    pk = user_payload["questionnaire"]["primary_key_column"]
                    content = json.dumps(
                        {
                            "weights": {"completeness": 20, "uniqueness": 20, "validity": 20, "consistency": 0, "accuracy": 20, "timeliness": 20},
                            "overall_strategy": "ok",
                            "dimension_rationales": {k: "ok" for k in ("completeness", "uniqueness", "validity", "consistency", "accuracy", "timeliness")},
                            "suggested_rules": {
                                "validity_checks": [{"column": pk, "expected_format": "non_empty_string", "description": "ok"}],
                                "consistency_rules": [],
                                "accuracy_rules": [],
                            },
                        }
                    )
                return httpx.Response(
                    200,
                    json={"model": req_body["model"], "message": {"role": "assistant", "content": content}, "done": True, "done_reason": "stop"},
                )
            return httpx.Response(404, json={"error": "unexpected"})

        t_two_bad = httpx.MockTransport(two_bad_handler)
        with (
            patch.object(bm, "discover_models", return_value=[LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]),
            patch.object(bm, "OllamaProvider", side_effect=make_provider_factory(t_two_bad)),
        ):
            summary = self._run_patched(live=True)
        self.assertEqual(chat_calls, 20)
        for idx, expected_variant in ((0, "1a_control"), (1, "1b")):
            row = summary["results"][idx]
            self.assertEqual(row["variant"], expected_variant)
            self.assertEqual(row["status"], "rejected")
            self.assertEqual(row["error_reason"], "draft_rejected")
            self.assertIsNone(row["raw_total_within_1e6_of_100"])
            self.assertIsNone(row["sales_timeliness_positive"])
        q35_ctrl = next(r for r in summary["rollups"] if r["model_name"] == bm.PINNED_MODELS[0][0] and r["variant"] == "1a_control")
        q35_1b = next(r for r in summary["rollups"] if r["model_name"] == bm.PINNED_MODELS[0][0] and r["variant"] == "1b")
        self.assertEqual(q35_ctrl["rejected_count"], 1)
        self.assertEqual(q35_ctrl["sales_accepted_count"], 0)
        self.assertIsNone(q35_ctrl["sales_timeliness_positive"])
        self.assertEqual(q35_1b["rejected_count"], 1)
        self.assertEqual(q35_1b["sales_accepted_count"], 0)
        self.assertIsNone(q35_1b["sales_timeliness_positive"])

    def test_slot_payload_drift_aborts_before_chat(self) -> None:
        discovered = [LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]
        real_prep = bm._prepare_slot_payload
        calls = 0
        chats = 0

        def drifting_prep(prepared: bm._PreparedCase):
            nonlocal calls
            calls += 1
            payload_copy, dispatched_bytes, dispatched_sha = real_prep(prepared)
            if calls == 2:
                payload_copy["questionnaire"]["business_purpose"] = "drifted"
                dispatched_bytes = bm._serialize_compact_payload(payload_copy)
                dispatched_sha = hashlib.sha256(dispatched_bytes).hexdigest()
            return payload_copy, dispatched_bytes, dispatched_sha

        class CountingProvider:
            def __init__(self, model: LocalModel, *, variant: str) -> None:
                pass

            def generate(self, payload: dict[str, Any]) -> BlueprintLLMOutput:
                nonlocal chats
                chats += 1
                return _make_blueprint()

        with (
            patch.object(bm, "discover_models", return_value=discovered),
            patch.object(bm, "OllamaProvider", CountingProvider),
            patch.object(bm, "_prepare_slot_payload", side_effect=drifting_prep),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self._run_patched(live=True)
        self.assertIn("hash mismatch", str(ctx.exception))
        self.assertEqual(chats, 1)

        # Paired diff check also rejects mismatched recorded per-slot payload hashes
        with patch.object(bm, "_CASE_SPECS", self.patched_specs):
            fake_rows = []
            for model_name, _ in bm.PINNED_MODELS:
                for spec in self.patched_specs:
                    for variant in ("1a_control", "1b"):
                        fake_rows.append(
                            {
                                "model_name": model_name,
                                "case_id": spec.case_id,
                                "variant": variant,
                                "payload_sha256": "a" * 64 if variant == "1a_control" else "b" * 64,
                                "explicit_hits": 0,
                                "effective_hits": 0,
                                "elapsed_seconds": 1.0,
                                "status": "accepted",
                            }
                        )
            with self.assertRaises(RuntimeError):
                bm._compute_paired_diffs(fake_rows)

    def test_source_failures_are_redacted_without_chains(self) -> None:
        for live_mode in (False, True):
            for label, patch_target, exc_obj in (
                ("permission_denied", "pathlib.Path.open", PermissionError(SENTINEL_TICKET_PATH)),
                (
                    "chained_parser",
                    "backend.benchmark_ollama.load_dataframe",
                    None,
                ),
            ):
                with self.subTest(live=live_mode, case=label):
                    def raise_chained(*args: Any, **kwargs: Any) -> Any:
                        try:
                            raise OSError(SENTINEL_TICKET_PATH)
                        except OSError as inner:
                            raise ValueError(SENTINEL_RAW) from inner

                    side_effect = raise_chained if exc_obj is None else exc_obj
                    with (
                        patch.object(bm, "discover_models", side_effect=AssertionError("must not discover")),
                        patch.object(bm, "OllamaProvider", side_effect=AssertionError("must not call provider")),
                        patch(patch_target, side_effect=side_effect),
                    ):
                        try:
                            self._run_patched(live=live_mode)
                        except RuntimeError as exc:
                            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
                            combined = "\n".join([str(exc), repr(exc), repr(exc.args), tb])
                            self.assertIsNone(exc.__cause__)
                            self.assertIsNone(exc.__context__)
                            self.assertNotIn(SENTINEL_TICKET_PATH, combined)
                            self.assertNotIn(SENTINEL_RAW, combined)
                        else:
                            self.fail("Expected sanitized RuntimeError.")

    def test_na_share_unrounded_mean_and_tiny_positive_total(self) -> None:
        # Three accepted cases on historical data with N/A shares of 1/3, 1/3, and 1/4:
        # Unrounded mean = (100/3 + 100/3 + 25) / 3 = 30.5555... -> 30.56 (not 30.55!)
        with (
            patch.object(bm, "_project_root", return_value=self.root),
            patch.object(bm, "_CASE_SPECS", self.patched_specs),
        ):
            prepared = {c.spec.case_id: c for c in bm._prepare_cases(self.tickets_path, self.tickets_sha)}

        def slot(case_id: str) -> dict[str, Any]:
            return {
                "slot": 1,
                "model_name": bm.PINNED_MODELS[0][0],
                "model_digest_prefix": bm.PINNED_MODELS[0][1][:12],
                "case_id": case_id,
                "variant": "1b",
            }

        # inventory: completeness/uniqueness/validity evaluated, timeliness/consistency/accuracy N/A -> 1/3 N/A
        r1 = bm._score_slot_result(
            slot("inventory"),
            prepared["inventory"],
            _make_blueprint(weights={"completeness": 1, "uniqueness": 1, "validity": 0, "consistency": 0, "accuracy": 0, "timeliness": 1}),
            1.0,
            None,
        )
        # tickets: same -> 1/3 N/A
        r2 = bm._score_slot_result(
            slot("tickets"),
            prepared["tickets"],
            _make_blueprint(weights={"completeness": 1, "uniqueness": 1, "validity": 0, "consistency": 0, "accuracy": 0, "timeliness": 1}),
            1.0,
            None,
        )
        # power: 1/4 N/A
        r3 = bm._score_slot_result(
            slot("power"),
            prepared["power"],
            _make_blueprint(weights={"completeness": 2, "uniqueness": 1, "validity": 0, "consistency": 0, "accuracy": 0, "timeliness": 1}),
            1.0,
            None,
        )
        # energy: tiny positive total 1e-7 stays nonzero!
        r4 = bm._score_slot_result(
            slot("energy"),
            prepared["energy"],
            _make_blueprint(weights={"completeness": 1e-7, "uniqueness": 0, "validity": 0, "consistency": 0, "accuracy": 0, "timeliness": 0}),
            1.0,
            None,
        )
        # sales: rejected -> None weight checks, zero coverage
        r5 = bm._score_slot_result(slot("sales"), prepared["sales"], None, 1.0, "invalid_response", error_reason="draft_rejected")

        self.assertEqual(r4["raw_weight_total"], 1e-7)
        self.assertIs(r4["raw_weight_zero"], False)
        self.assertIs(r4["raw_total_within_1e6_of_100"], False)

        # Verify mean of r1, r2, r3 alone is 30.56 (not 30.55)
        rollup_3 = next(
            r for r in bm._compute_rollups([r1, r2, r3]) if r["model_name"] == bm.PINNED_MODELS[0][0] and r["variant"] == "1b"
        )
        self.assertEqual(rollup_3["na_weight_sample_size"], 3)
        self.assertEqual(rollup_3["mean_na_weight_share_pct"], 30.56)

        rollup_5 = next(
            r for r in bm._compute_rollups([r1, r2, r3, r4, r5]) if r["model_name"] == bm.PINNED_MODELS[0][0] and r["variant"] == "1b"
        )
        self.assertEqual(rollup_5["accepted_count"], 4)
        self.assertEqual(rollup_5["rejected_count"], 1)
        self.assertEqual(rollup_5["unobservable_weight_count"], 1)
        self.assertEqual(rollup_5["sales_accepted_count"], 0)
        self.assertIsNone(rollup_5["sales_timeliness_positive"])
        self.assertEqual(rollup_5["invalid_or_zero_total_count"], 4)

    def test_numeric_boundary_draft_rejections_and_none_validator_return_abort(self) -> None:
        from backend.ollama_provider import OllamaProvider as RealProvider
        from backend.ollama_prompt import validate_strict_blueprint_json as real_validate

        huge = 10**310
        schedule = bm._build_schedule()
        # Inject five invalid drafts across both models and both strict variants, plus one valid equal large-int pair.
        injected_overrides: dict[int, dict[str, Any]] = {
            1: {"kind": "range", "min_val": 9007199254740993, "max_val": 9007199254740992},
            2: {"kind": "range", "min_val": 9007199254740993, "max_val": 9007199254740992.0},
            3: {"kind": "weight", "weight": huge},
            4: {"kind": "range", "min_val": 9007199254740992, "max_val": 9007199254740992.0},
            11: {"kind": "range", "min_val": huge, "max_val": None},
            12: {"kind": "range", "min_val": None, "max_val": huge},
        }
        expected_rejected = {1, 2, 3, 11, 12}

        def make_provider_factory(transport: httpx.MockTransport):
            return lambda model, *, variant: RealProvider(model, transport=transport, variant=variant)

        chat_calls = 0
        tags_calls = 0

        def boundary_handler(request: httpx.Request) -> httpx.Response:
            nonlocal chat_calls, tags_calls
            if request.url.path == "/api/status":
                return httpx.Response(200, json={"cloud": {"disabled": True}})
            if request.url.path == "/api/tags":
                tags_calls += 1
                return httpx.Response(
                    200,
                    json={
                        "models": [
                            {
                                "name": n,
                                "model": n,
                                "digest": d,
                                "size": 1000,
                                "details": {"format": "gguf", "family": "qwen3"},
                                "capabilities": ["completion"],
                            }
                            for n, d in bm.PINNED_MODELS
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
                chat_calls += 1
                req_body = json.loads(request.content.decode("utf-8"))
                user_payload = json.loads(req_body["messages"][1]["content"])
                pk = user_payload["questionnaire"]["primary_key_column"]
                numeric_col = next(
                    (c["name"] for c in user_payload["columns"] if c["inferred_type"] == "numeric"),
                    pk,
                )
                spec = injected_overrides.get(chat_calls)
                weights = {"completeness": 20, "uniqueness": 20, "validity": 20, "consistency": 0, "accuracy": 20, "timeliness": 20}
                accuracy_rules: list[dict[str, Any]] = []
                if spec is not None:
                    if spec["kind"] == "weight":
                        weights["completeness"] = spec["weight"]
                    else:
                        accuracy_rules.append(
                            {
                                "column": numeric_col,
                                "rule_type": "range",
                                "min_val": spec["min_val"],
                                "max_val": spec["max_val"],
                                "allowed_values": None,
                                "description": f"boundary {SENTINEL_RAW}",
                            }
                        )
                content = json.dumps(
                    {
                        "weights": weights,
                        "overall_strategy": "ok",
                        "dimension_rationales": {k: "ok" for k in ("completeness", "uniqueness", "validity", "consistency", "accuracy", "timeliness")},
                        "suggested_rules": {
                            "validity_checks": [{"column": pk, "expected_format": "non_empty_string", "description": "ok"}],
                            "consistency_rules": [],
                            "accuracy_rules": accuracy_rules,
                        },
                    }
                )
                return httpx.Response(
                    200,
                    json={"model": req_body["model"], "message": {"role": "assistant", "content": content}, "done": True, "done_reason": "stop"},
                )
            return httpx.Response(404, json={"error": "unexpected"})

        with (
            patch.object(bm, "discover_models", return_value=[LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]),
            patch.object(bm, "OllamaProvider", side_effect=make_provider_factory(httpx.MockTransport(boundary_handler))),
        ):
            summary = self._run_patched(live=True)

        self.assertEqual(chat_calls, 20)
        self.assertEqual(tags_calls, 40)
        self.assertEqual(len(summary["results"]), 20)
        for slot_num in range(1, 21):
            row = summary["results"][slot_num - 1]
            self.assertEqual(row["slot"], slot_num)
            self.assertEqual(row["variant"], schedule[slot_num - 1]["variant"])
            self.assertEqual(row["model_name"], schedule[slot_num - 1]["model_name"])
            if slot_num in expected_rejected:
                self.assertEqual(row["status"], "rejected")
                self.assertEqual(row["error_code"], "invalid_response")
                self.assertEqual(row["error_reason"], "draft_rejected")
                self.assertIsNone(row["raw_total_within_1e6_of_100"])
                self.assertIsNone(row["sales_timeliness_positive"])
            else:
                self.assertEqual(row["status"], "accepted")
                self.assertIsNone(row["error_reason"])

        # Returning None from validate_strict_blueprint_json on valid content must abort immediately
        # on both strict variants ("1a_control" at slot 1 and "1b" at slot 2) with zero false rejections.
        for target_slot, expected_variant in ((1, "1a_control"), (2, "1b")):
            with self.subTest(none_validator_return_slot=target_slot, variant=expected_variant):
                self.assertEqual(schedule[target_slot - 1]["variant"], expected_variant)
                chats_seen = 0
                val_calls = 0

                def valid_handler(request: httpx.Request) -> httpx.Response:
                    nonlocal chats_seen
                    if request.url.path == "/api/status":
                        return httpx.Response(200, json={"cloud": {"disabled": True}})
                    if request.url.path == "/api/tags":
                        return httpx.Response(
                            200,
                            json={
                                "models": [
                                    {
                                        "name": n,
                                        "model": n,
                                        "digest": d,
                                        "size": 1000,
                                        "details": {"format": "gguf", "family": "qwen3"},
                                        "capabilities": ["completion"],
                                    }
                                    for n, d in bm.PINNED_MODELS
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
                        chats_seen += 1
                        req_body = json.loads(request.content.decode("utf-8"))
                        user_payload = json.loads(req_body["messages"][1]["content"])
                        pk = user_payload["questionnaire"]["primary_key_column"]
                        content = json.dumps(
                            {
                                "weights": {"completeness": 20, "uniqueness": 20, "validity": 20, "consistency": 0, "accuracy": 20, "timeliness": 20},
                                "overall_strategy": f"ok {SENTINEL_RAW}",
                                "dimension_rationales": {k: "ok" for k in ("completeness", "uniqueness", "validity", "consistency", "accuracy", "timeliness")},
                                "suggested_rules": {
                                    "validity_checks": [{"column": pk, "expected_format": "non_empty_string", "description": "ok"}],
                                    "consistency_rules": [],
                                    "accuracy_rules": [],
                                },
                            }
                        )
                        return httpx.Response(
                            200,
                            json={"model": req_body["model"], "message": {"role": "assistant", "content": content}, "done": True, "done_reason": "stop"},
                        )
                    return httpx.Response(404, json={"error": "unexpected"})

                def maybe_none_validate(raw_obj: Any, valid_cols: set[str]):
                    nonlocal val_calls
                    val_calls += 1
                    if val_calls == target_slot:
                        return None
                    return real_validate(raw_obj, valid_cols)

                with (
                    patch.object(bm, "discover_models", return_value=[LocalModel(name=n, digest=d) for n, d in bm.PINNED_MODELS]),
                    patch.object(bm, "OllamaProvider", side_effect=make_provider_factory(httpx.MockTransport(valid_handler))),
                    patch("backend.ollama_provider.validate_strict_blueprint_json", side_effect=maybe_none_validate),
                ):
                    try:
                        self._run_patched(live=True)
                    except RuntimeError as exc:
                        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
                        combined = "\n".join([str(exc), repr(exc), repr(exc.args), tb])
                        self.assertEqual(chats_seen, target_slot)
                        self.assertEqual(val_calls, target_slot)
                        self.assertIsNone(exc.__cause__)
                        self.assertIsNone(exc.__context__)
                        self.assertNotIn(SENTINEL_RAW, combined)
                    else:
                        self.fail("Expected abort when validate_strict_blueprint_json returns None.")


if __name__ == "__main__":
    unittest.main()
