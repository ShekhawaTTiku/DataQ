"""Hermetic Stage 2 tests for offline review preview, Rule Studio, approval binding, parity, replay, and exports."""

from __future__ import annotations

import copy
import io
import json
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

FROZEN_NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
MARKUP_DESC = "<script>alert(1)</script>"
FORMULA_DESC = "=CMD|' /C calc'!A0"
PINNED_NAME = "qwen3.5:4b-q4_K_M"
PINNED_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
OTHER_DIGEST = "0" * 64
SENTINEL_ROW = "ROW_SECRET_SENTINEL_4421"


def _helpers():
    from backend import test_ollama_demo_api as api_tests

    return api_tests


def _nonclean_inventory_csv() -> bytes:
    """Non-clean synthetic fixture exercising blanks, duplicates, negative stock, zero/bad price, and extreme failure."""
    rows = [
        "sku,product,category,units_in_stock,reorder_level,price",
        "DG-001,Item A,Paper,10,5,8.00",
        "DG-002,Item B,Paper,-5,4,0.00",
        "DG-002,Item B dup,Paper,-2,3,-1.50",
        "DG-003,,Writing,,2,not_a_price",
        "DG-004,Item D,Storage,0,0,5.25",
        "DG-005,Item E,Storage,-9,-1,2.00",
    ]
    return ("\n".join(rows) + "\n").encode("utf-8")


def _zero_eligible_bp() -> dict[str, Any]:
    h = _helpers()
    bp = copy.deepcopy(h.GOOD_INVENTORY_BP)
    bp["weights"] = {
        "completeness": 25.0,
        "uniqueness": 25.0,
        "validity": 25.0,
        "consistency": 0.0,
        "accuracy": 25.0,
        "timeliness": 0.0,
    }
    bp["suggested_rules"]["validity_checks"][0]["description"] = MARKUP_DESC
    bp["suggested_rules"]["validity_checks"][1]["description"] = FORMULA_DESC
    return bp


def _create_offline_draft(client, data: bytes, bp_dict: dict[str, Any] | None = None, ctx: dict[str, Any] | None = None):
    h = _helpers()
    from backend import ollama_demo
    from backend.ollama_provider import LocalModel, OllamaProvider

    use_bp = h.GOOD_INVENTORY_BP if bp_dict is None else bp_dict
    use_ctx = h.INVENTORY_CONTEXT if ctx is None else ctx
    up = h._upload_csv(client, data)
    transport, _ = h._make_transport([lambda _b: h._chat_ok(use_bp)])
    provider = OllamaProvider(LocalModel(name=PINNED_NAME, digest=PINNED_DIGEST), transport=transport)
    with patch.object(ollama_demo, "build_provider", return_value=provider):
        bp_resp = client.post(
            f"/api/datasets/{up['dataset_id']}/blueprint?mode=offline&use_cloud=false&expected_profile_id={up['profile_id']}",
            json=use_ctx,
        )
    assert bp_resp.status_code == 200, bp_resp.text
    return up, bp_resp.json()


def _mutate_analytics_json(raw: str) -> str:
    snap = json.loads(raw)
    for col in snap.get("columns", []):
        for key in ("missing_count", "null_count", "missing"):
            if key in col and isinstance(col[key], int):
                col[key] = col[key] + 1
                return json.dumps(snap)
    snap["row_count"] = int(snap.get("row_count", 0)) + 1
    return json.dumps(snap)


class TestOllamaDemoApproval(unittest.TestCase):
    def test_preview_reverify_zero_writes_no_model_and_rejections(self):
        h = _helpers()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, tmp):
            from backend import ollama_demo

            up, bp = _create_offline_draft(client, _nonclean_inventory_csv(), bp_dict=_zero_eligible_bp())
            ds_id, bp_id = up["dataset_id"], bp["blueprint_id"]
            preview_url = f"/api/datasets/{ds_id}/blueprints/{bp_id}/preview"

            edited_rules = copy.deepcopy(bp["suggested_rules"])
            for r in edited_rules["validity_checks"]:
                r["enabled"] = False
            edited_weights = {
                "completeness": 10.0,
                "uniqueness": 10.0,
                "validity": 40.0,
                "consistency": 15.0,
                "accuracy": 20.0,
                "timeliness": 5.0,
            }
            payload = {
                "blueprint_id": bp_id,
                "weights": edited_weights,
                "rules": edited_rules,
                "questionnaire": h.INVENTORY_CONTEXT,
            }
            with patch.object(ollama_demo, "build_provider", side_effect=AssertionError("Preview must never call Ollama")):
                prev_resp = client.post(preview_url, json=payload)
            self.assertEqual(prev_resp.status_code, 200, prev_resp.text)
            rev = prev_resp.json()
            self.assertEqual(rev["current_weights"], edited_weights)
            self.assertNotEqual(rev["current_weights"], rev["weight_report"]["normalized_weights"])
            self.assertEqual(rev["initial_draft"]["weights"], bp["weights"])
            self.assertTrue(rev["implicit_validity_active"])
            self.assertEqual(rev["displaced_implicit_checks"], [])
            self.assertIn("consistency", rev["weight_report"]["unavailable_dimensions"])
            self.assertIn("timeliness", rev["weight_report"]["unavailable_dimensions"])
            self.assertTrue(
                any(i["code"] == "weighted_unavailable_dimension" and "consistency" in i["message"] for i in rev["unresolved_issues"])
            )
            self.assertTrue(
                any(i["code"] == "weighted_unavailable_dimension" and "timeliness" in i["message"] for i in rev["unresolved_issues"])
            )
            self.assertEqual(rev["initial_weight_report"], bp["offline_review"]["initial_weight_report"])
            self.assertNotEqual(rev["review_fingerprint"], bp["offline_review"]["review_fingerprint"])
            self.assertNotIn("overall_score", rev)
            prev_by_id = {p["rule_id"]: p for p in rev["previews"]}
            stock_acc = next(r["id"] for r in edited_rules["accuracy_rules"] if r["column"] == "units_in_stock")
            self.assertEqual(prev_by_id[stock_acc]["status"], "evaluated")
            self.assertTrue(prev_by_id[stock_acc]["extreme_impact"])
            self.assertEqual(h._row_counts(factory)["runs"], 0)
            self.assertEqual(h._row_counts(factory)["blueprints"], 1)

            bad_id = copy.deepcopy(payload)
            bad_id["blueprint_id"] = "other-bp"
            self.assertEqual(client.post(preview_url, json=bad_id).status_code, 422)

            bad_ctx = copy.deepcopy(payload)
            bad_ctx["questionnaire"]["business_purpose"] = "Different purpose."
            self.assertEqual(client.post(preview_url, json=bad_ctx).status_code, 409)

            bad_rule = copy.deepcopy(payload)
            bad_rule["rules"]["accuracy_rules"][0]["min_val"] = 99.0
            self.assertEqual(client.post(preview_url, json=bad_rule).status_code, 422)

            bad_switch = copy.deepcopy(payload)
            bad_switch["rules"]["accuracy_rules"][0]["enabled"] = "yes"
            r_sw = client.post(preview_url, json=bad_switch)
            self.assertEqual(r_sw.status_code, 422)
            self.assertEqual(r_sw.json()["code"], "invalid_request")
            self.assertNotIn("yes", r_sw.text)

            bad_extra = copy.deepcopy(payload)
            bad_extra["extra"] = SENTINEL_ROW
            r_ex = client.post(preview_url, json=bad_extra)
            self.assertEqual(r_ex.status_code, 422)
            self.assertNotIn(SENTINEL_ROW, r_ex.text)

            self.assertEqual(client.post(preview_url + "?foo=bar", json=payload).status_code, 422)

            local_bp = client.post(f"/api/datasets/{ds_id}/blueprint?use_cloud=false", json=h.INVENTORY_CONTEXT).json()
            local_prev = client.post(
                f"/api/datasets/{ds_id}/blueprints/{local_bp['blueprint_id']}/preview",
                json={
                    "blueprint_id": local_bp["blueprint_id"],
                    "weights": local_bp["weights"],
                    "rules": local_bp["suggested_rules"],
                    "questionnaire": h.INVENTORY_CONTEXT,
                },
            )
            self.assertEqual(local_prev.status_code, 409)

            blank_csv = (
                "sku,product,category,units_in_stock,reorder_level,price\n"
                "A1,X,C,,1,5.0\n"
                "A2,Y,C,,2,6.0\n"
            ).encode("utf-8")
            _, bp_b = _create_offline_draft(client, blank_csv)
            p_map = {p["rule_id"]: p for p in bp_b["offline_review"]["previews"]}
            stock_val = next(r["id"] for r in bp_b["suggested_rules"]["validity_checks"] if r["column"] == "units_in_stock")
            price_val = next(r["id"] for r in bp_b["suggested_rules"]["validity_checks"] if r["column"] == "price")
            self.assertEqual(p_map[stock_val]["status"], "zero_eligible")
            self.assertIsNone(p_map[stock_val]["failure_percent"])
            self.assertEqual(p_map[price_val]["status"], "evaluated")
            self.assertEqual(p_map[price_val]["failed"], 0)
            self.assertEqual(p_map[price_val]["failure_percent"], 0.0)

            (tmp / f"{ds_id}.csv").write_bytes(b"sku,product,category,units_in_stock,reorder_level,price\nZ,1,2,3,4,5\n")
            self.assertEqual(client.post(preview_url, json=payload).status_code, 409)
            self.assertEqual(h._row_counts(factory)["runs"], 0)

    def test_source_binding_drift_rejected_on_preview_revision_and_score(self):
        h = _helpers()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend import ollama_demo
            from backend.database import Dataset, DatasetAnalysis

            def mutate_encoding(_ds, ana):
                reader = json.loads(ana.reader_json)
                reader["encoding"] = "latin-1"
                ana.reader_json = json.dumps(reader)

            cases = [
                ("reader_encoding", mutate_encoding, {"stale_source", "stale_profile"}),
                (
                    "analytics_missing",
                    lambda _ds, ana: setattr(ana, "analytics_json", _mutate_analytics_json(ana.analytics_json)),
                    {"stale_profile", "stale_source"},
                ),
                (
                    "warnings",
                    lambda ds, _ana: setattr(
                        ds,
                        "profile_json",
                        json.dumps({**json.loads(ds.profile_json), "warnings": ["tampered warning"]}),
                    ),
                    {"stale_profile", "stale_source"},
                ),
                (
                    "missing_column_name",
                    lambda ds, _ana: setattr(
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
                    {"stale_profile"},
                ),
                (
                    "list_inferred_type",
                    lambda ds, _ana: setattr(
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
                    {"stale_profile"},
                ),
            ]
            for label, mutator, expected_codes in cases:
                with self.subTest(drift=label):
                    up, bp = _create_offline_draft(client, _nonclean_inventory_csv())
                    ds_id, bp_id, pid = up["dataset_id"], bp["blueprint_id"], up["profile_id"]
                    fp = bp["offline_review"]["review_fingerprint"]
                    before = h._row_counts(factory)

                    with factory() as db:
                        ds = db.get(Dataset, ds_id)
                        ana = db.get(DatasetAnalysis, ds_id)
                        mutator(ds, ana)
                        db.commit()

                    score_body = {
                        "blueprint_id": bp_id,
                        "weights": bp["weights"],
                        "rules": bp["suggested_rules"],
                        "questionnaire": h.INVENTORY_CONTEXT,
                    }
                    rev_req = {
                        "profile_id": pid,
                        "questionnaire": h.INVENTORY_CONTEXT,
                        "weights": bp["weights"],
                        "switches": [{"id": o["id"], "enabled": True} for o in bp["origins"]],
                        "custom": [],
                    }
                    with patch.object(ollama_demo, "build_provider", side_effect=AssertionError("Must not call Ollama")):
                        r_prev = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/preview", json=score_body)
                        r_rev = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=rev_req)
                        r_score = client.post(
                            f"/api/datasets/{ds_id}/score",
                            json=score_body,
                            headers={ollama_demo.REVIEW_HEADER: fp},
                        )
                    for name, resp in (("preview", r_prev), ("revision", r_rev), ("score", r_score)):
                        self.assertEqual(resp.status_code, 409, f"{label}/{name}: {resp.status_code} {resp.text}")
                        self.assertIn(resp.json()["code"], expected_codes)
                    self.assertEqual(h._row_counts(factory), before)

    def test_rule_studio_revision_preserves_provenance_atomicity_and_errors(self):
        h = _helpers()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, tmp):
            from backend import ollama_demo
            from backend.database import Blueprint, Dataset

            up, bp = _create_offline_draft(client, _nonclean_inventory_csv())
            ds_id, bp_id, pid = up["dataset_id"], bp["blueprint_id"], up["profile_id"]
            fixed_ids = [o["id"] for o in bp["origins"]]
            switches = [{"id": rid, "enabled": True} for rid in fixed_ids]
            rev_req = {
                "profile_id": pid,
                "questionnaire": h.INVENTORY_CONTEXT,
                "weights": bp["weights"],
                "switches": switches,
                "custom": [
                    {
                        "kind": "accuracy",
                        "column": "price",
                        "rule_type": "range",
                        "min_val": 1.0,
                        "max_val": 20.0,
                        "enabled": True,
                        "source_rule_id": None,
                    }
                ],
            }
            before = h._row_counts(factory)

            # 1. Malformed revision switch echoes zero request marker and has code=invalid_request.
            bad_rev = copy.deepcopy(rev_req)
            bad_rev["switches"][0]["enabled"] = SENTINEL_ROW
            r_bad = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=bad_rev)
            self.assertEqual(r_bad.status_code, 422)
            self.assertEqual(r_bad.json()["code"], "invalid_request")
            self.assertNotIn(SENTINEL_ROW, r_bad.text)

            # 2. Storage lock during revision -> 503 storage_busy, zero added rows, zero marker echo.
            with patch.object(
                Session,
                "flush",
                side_effect=OperationalError("stmt", {}, Exception(f"database is locked {SENTINEL_ROW}")),
            ):
                r_lock = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=rev_req)
            self.assertEqual(r_lock.status_code, 503)
            self.assertEqual(r_lock.json()["code"], "storage_busy")
            self.assertNotIn(SENTINEL_ROW, r_lock.text)
            self.assertEqual(h._row_counts(factory), before)

            # 3. Forced review construction failure rolls back child Blueprint + BlueprintDetails completely.
            with patch.object(ollama_demo, "build_review_from_meta", side_effect=RuntimeError(SENTINEL_ROW)):
                r_fail = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=rev_req)
            self.assertEqual(r_fail.status_code, 500)
            self.assertEqual(r_fail.json()["code"], "storage_error")
            self.assertNotIn(SENTINEL_ROW, r_fail.text)
            self.assertEqual(h._row_counts(factory), before)

            # 4. Source file mutation during revision (after initial read, before commit) -> 409 stale_source, zero rows.
            csv_path = tmp / f"{ds_id}.csv"
            orig_bytes = csv_path.read_bytes()
            real_build = ollama_demo.build_review_from_meta

            def mutate_during_review(*args, **kwargs):
                res = real_build(*args, **kwargs)
                csv_path.write_bytes(b"sku,product,category,units_in_stock,reorder_level,price\nMUT,A,B,1,1,1\n")
                return res

            with patch.object(ollama_demo, "build_review_from_meta", side_effect=mutate_during_review):
                r_mut = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=rev_req)
            self.assertEqual(r_mut.status_code, 409)
            self.assertEqual(r_mut.json()["code"], "stale_source")
            self.assertEqual(h._row_counts(factory), before)
            csv_path.write_bytes(orig_bytes)

            # 5. Normal custom-rule revision succeeds cleanly.
            with patch.object(ollama_demo, "build_provider", side_effect=AssertionError("Revision must not call Ollama")):
                rev_resp = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=rev_req)
            self.assertEqual(rev_resp.status_code, 200, rev_resp.text)
            child = rev_resp.json()
            self.assertEqual(child["provider_used"], "ollama")
            self.assertEqual(child["model_used"], PINNED_NAME)
            self.assertEqual(child["parent_blueprint_id"], bp_id)
            self.assertIsNotNone(child["offline_review"])
            self.assertNotEqual(
                child["offline_review"]["review_fingerprint"],
                bp["offline_review"]["review_fingerprint"],
            )
            custom_origins = [o for o in child["origins"] if o["origin"] == "custom"]
            self.assertEqual(len(custom_origins), 1)
            self.assertTrue(custom_origins[0]["editable"])

            # 6. Idempotent retry returns the same child with valid offline_review.
            retry_resp = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=rev_req)
            self.assertEqual(retry_resp.status_code, 200)
            self.assertEqual(retry_resp.json()["blueprint_id"], child["blueprint_id"])
            self.assertEqual(
                retry_resp.json()["offline_review"]["review_fingerprint"],
                child["offline_review"]["review_fingerprint"],
            )

            # 7. Custom-rule preview works and parent fingerprint cannot approve child.
            child_score_body = {
                "blueprint_id": child["blueprint_id"],
                "weights": child["weights"],
                "rules": child["suggested_rules"],
                "questionnaire": h.INVENTORY_CONTEXT,
            }
            child_prev = client.post(
                f"/api/datasets/{ds_id}/blueprints/{child['blueprint_id']}/preview",
                json=child_score_body,
            )
            self.assertEqual(child_prev.status_code, 200, child_prev.text)
            self.assertEqual(
                child_prev.json()["review_fingerprint"],
                child["offline_review"]["review_fingerprint"],
            )
            stale_score = client.post(
                f"/api/datasets/{ds_id}/score",
                json=child_score_body,
                headers={ollama_demo.REVIEW_HEADER: bp["offline_review"]["review_fingerprint"]},
            )
            self.assertEqual(stale_score.status_code, 409)
            self.assertEqual(stale_score.json()["code"], "stale_review")

            # 8. Mutated child offline_meta vs parent rejected with 409 pin_mismatch.
            with factory() as db:
                c_row = db.get(Blueprint, child["blueprint_id"])
                saved_child_rat = c_row.rationale_json
                rat = json.loads(saved_child_rat)
                rat["offline_meta"]["initial_corrections"].append(
                    {"action": "adjusted", "code": "tamper", "message": "tamper", "rule_id": None, "dimension": None}
                )
                c_row.rationale_json = json.dumps(rat)
                db.commit()
            mismatch_prev = client.post(
                f"/api/datasets/{ds_id}/blueprints/{child['blueprint_id']}/preview",
                json=child_score_body,
            )
            self.assertEqual(mismatch_prev.status_code, 409)
            self.assertEqual(mismatch_prev.json()["code"], "pin_mismatch")
            mismatch_score = client.post(
                f"/api/datasets/{ds_id}/score",
                json=child_score_body,
                headers={ollama_demo.REVIEW_HEADER: child["offline_review"]["review_fingerprint"]},
            )
            self.assertEqual(mismatch_score.status_code, 409)
            self.assertEqual(mismatch_score.json()["code"], "pin_mismatch")
            with factory() as db:
                c_row = db.get(Blueprint, child["blueprint_id"])
                c_row.rationale_json = saved_child_rat
                db.commit()

            # 9. Child fingerprint approves the child blueprint cleanly.
            ok_score = client.post(
                f"/api/datasets/{ds_id}/score",
                json=child_score_body,
                headers={ollama_demo.REVIEW_HEADER: child["offline_review"]["review_fingerprint"]},
            )
            self.assertEqual(ok_score.status_code, 200, ok_score.text)
            self.assertEqual(ok_score.json()["provider_used"], "ollama")
            self.assertEqual(h._row_counts(factory)["runs"], 1)
            # Touch Dataset import unused check avoidance not needed
            self.assertTrue(csv_path.exists() and Dataset.__tablename__)

    def test_large_custom_rules_compatibility_and_explicit_bool_switches(self):
        h = _helpers()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend import ollama_demo

            up, bp = _create_offline_draft(client, _nonclean_inventory_csv())
            ds_id, bp_id, pid = up["dataset_id"], bp["blueprint_id"], up["profile_id"]
            custom_rules = [
                {
                    "kind": "accuracy",
                    "column": "category",
                    "rule_type": "allowed_values",
                    "allowed_values": [f"val_{idx:03d}_" + ("x" * 190) for idx in range(200)],
                    "enabled": True,
                    "source_rule_id": None,
                }
                for _ in range(4)
            ]
            # Wait: make distinct columns or descriptions? Unique rule checks allow 4 identical? Use 4 distinct columns.
            for i, col in enumerate(("sku", "product", "category", "price")):
                custom_rules[i]["column"] = col
                custom_rules[i]["allowed_values"] = [f"v{i}_{idx:03d}_" + ("a" * 190) for idx in range(200)]

            rev_req = {
                "profile_id": pid,
                "questionnaire": h.INVENTORY_CONTEXT,
                "weights": bp["weights"],
                "switches": [{"id": o["id"], "enabled": True} for o in bp["origins"]],
                "custom": custom_rules,
            }
            rev_resp = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/revisions", json=rev_req)
            self.assertEqual(rev_resp.status_code, 200, rev_resp.text)
            child = rev_resp.json()
            score_body = {
                "blueprint_id": child["blueprint_id"],
                "weights": child["weights"],
                "rules": child["suggested_rules"],
                "questionnaire": h.INVENTORY_CONTEXT,
            }
            raw_score_bytes = json.dumps(score_body).encode("utf-8")
            self.assertGreater(len(raw_score_bytes), 256 * 1024, "Test body must exceed old 256 KiB cap")

            prev = client.post(
                f"/api/datasets/{ds_id}/blueprints/{child['blueprint_id']}/preview",
                content=raw_score_bytes,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(prev.status_code, 200, prev.text)
            off_sc = client.post(
                f"/api/datasets/{ds_id}/score",
                content=raw_score_bytes,
                headers={
                    "Content-Type": "application/json",
                    ollama_demo.REVIEW_HEADER: prev.json()["review_fingerprint"],
                },
            )
            self.assertEqual(off_sc.status_code, 200, off_sc.text)

            # Same >256 KiB custom rules succeed on local baseline too.
            local_bp = client.post(f"/api/datasets/{ds_id}/blueprint?use_cloud=false", json=h.INVENTORY_CONTEXT).json()
            local_rev = client.post(
                f"/api/datasets/{ds_id}/blueprints/{local_bp['blueprint_id']}/revisions",
                json={
                    "profile_id": pid,
                    "questionnaire": h.INVENTORY_CONTEXT,
                    "weights": local_bp["weights"],
                    "switches": [{"id": o["id"], "enabled": True} for o in local_bp["origins"]],
                    "custom": custom_rules,
                },
            )
            self.assertEqual(local_rev.status_code, 200, local_rev.text)
            lchild = local_rev.json()
            local_bytes = json.dumps(
                {
                    "blueprint_id": lchild["blueprint_id"],
                    "weights": lchild["weights"],
                    "rules": lchild["suggested_rules"],
                    "questionnaire": h.INVENTORY_CONTEXT,
                }
            ).encode("utf-8")
            self.assertGreater(len(local_bytes), 256 * 1024)
            loc_sc = client.post(
                f"/api/datasets/{ds_id}/score",
                content=local_bytes,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(loc_sc.status_code, 200, loc_sc.text)

            # Omitting 'enabled' on any rule in offline /preview or /score is rejected with 422 invalid_request.
            omitted = copy.deepcopy(score_body)
            del omitted["rules"]["validity_checks"][0]["enabled"]
            r_om_prev = client.post(f"/api/datasets/{ds_id}/blueprints/{child['blueprint_id']}/preview", json=omitted)
            self.assertEqual(r_om_prev.status_code, 422)
            self.assertEqual(r_om_prev.json()["code"], "invalid_request")
            r_om_sc = client.post(
                f"/api/datasets/{ds_id}/score",
                json=omitted,
                headers={ollama_demo.REVIEW_HEADER: prev.json()["review_fingerprint"]},
            )
            self.assertEqual(r_om_sc.status_code, 422)
            self.assertEqual(r_om_sc.json()["code"], "invalid_request")
            self.assertEqual(h._row_counts(factory)["runs"], 2)

    def test_approval_guards_scoring_parity_history_replay_templates_and_exports(self):
        h = _helpers()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, tmp):
            from backend import ollama_demo
            from backend.database import Blueprint, QualityRun
            from backend.main import _approval_hash
            from backend.profiler import load_dataframe, profile_file
            from backend.reports import ReportData, xlsx
            from backend.schemas import ContextQuestionnaire, DimensionWeights, QualityReportResponse, SuggestedRules
            from backend.scoring import run_deterministic_scoring

            data = _nonclean_inventory_csv()
            up, bp = _create_offline_draft(client, data, bp_dict=_zero_eligible_bp())
            ds_id, bp_id = up["dataset_id"], bp["blueprint_id"]
            initial_fp = bp["offline_review"]["review_fingerprint"]
            score_url = f"/api/datasets/{ds_id}/score"
            score_body = {
                "blueprint_id": bp_id,
                "weights": bp["weights"],
                "rules": bp["suggested_rules"],
                "questionnaire": h.INVENTORY_CONTEXT,
            }

            for headers in ({}, {ollama_demo.REVIEW_HEADER: "bad"}, {ollama_demo.REVIEW_HEADER: "a" * 64}):
                resp = client.post(score_url, json=score_body, headers=headers)
                self.assertEqual(resp.status_code, 409)
                self.assertEqual(resp.json()["code"], "stale_review")

            changed = copy.deepcopy(score_body)
            changed["weights"]["completeness"] = 20.0
            changed["weights"]["uniqueness"] = 30.0
            self.assertEqual(
                client.post(score_url, json=changed, headers={ollama_demo.REVIEW_HEADER: initial_fp}).status_code,
                409,
            )

            unavail = copy.deepcopy(score_body)
            unavail["weights"] = {
                "completeness": 0.0,
                "uniqueness": 0.0,
                "validity": 0.0,
                "consistency": 50.0,
                "accuracy": 0.0,
                "timeliness": 50.0,
            }
            unavail_prev = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/preview", json=unavail)
            self.assertEqual(unavail_prev.status_code, 200)
            self.assertFalse(unavail_prev.json()["weight_report"]["is_usable"])
            unavail_score = client.post(
                score_url,
                json=unavail,
                headers={ollama_demo.REVIEW_HEADER: unavail_prev.json()["review_fingerprint"]},
            )
            self.assertEqual(unavail_score.status_code, 422)
            self.assertEqual(unavail_score.json()["code"], "no_usable_weight")

            local_bp = client.post(f"/api/datasets/{ds_id}/blueprint?use_cloud=false", json=h.INVENTORY_CONTEXT).json()
            self.assertEqual(
                client.post(
                    score_url,
                    json={
                        "blueprint_id": local_bp["blueprint_id"],
                        "weights": local_bp["weights"],
                        "rules": local_bp["suggested_rules"],
                        "questionnaire": h.INVENTORY_CONTEXT,
                    },
                    headers={ollama_demo.REVIEW_HEADER: initial_fp},
                ).status_code,
                422,
            )
            self.assertEqual(h._row_counts(factory)["runs"], 0)

            with patch("backend.main.datetime") as clock:
                clock.now.return_value = FROZEN_NOW
                with patch.object(ollama_demo, "build_provider", side_effect=AssertionError("Score must not call Ollama")):
                    scored_resp = client.post(
                        score_url,
                        json=score_body,
                        headers={ollama_demo.REVIEW_HEADER: initial_fp},
                    )
            self.assertEqual(scored_resp.status_code, 200, scored_resp.text)
            report = scored_resp.json()
            run_id = report["run_id"]
            self.assertEqual(report["provider_used"], "ollama")
            self.assertEqual(report["model_used"], PINNED_NAME)
            ev = report["approved_config"]["evidence"]
            op = ev["offline_provenance"]
            self.assertEqual(op["model_digest"], PINNED_DIGEST)
            self.assertEqual(op["review_fingerprint"], initial_fp)
            self.assertEqual(report["approved_config"]["reference_utc"], FROZEN_NOW.isoformat())

            csv_path = tmp / f"{ds_id}.csv"
            df, _ = load_dataframe(csv_path)
            profile = profile_file(csv_path, "inventory.csv")
            control = run_deterministic_scoring(
                df=df,
                profile=profile,
                weights=DimensionWeights.model_validate(bp["weights"]),
                rules=SuggestedRules.model_validate(bp["suggested_rules"]),
                questionnaire=ContextQuestionnaire.model_validate(h.INVENTORY_CONTEXT),
                reference_now=FROZEN_NOW,
            )
            self.assertEqual(report["overall_score"], control["overall_score"])
            self.assertEqual(report["health_status"], control["health_status"])
            self.assertEqual(
                [
                    (d["dimension"], d["status"], d["score"], d["configured_weight"], d["effective_weight"], d["checked_count"], d["failed_count"])
                    for d in report["dimensions"]
                ],
                [
                    (d.dimension, d.status, d.score, d.configured_weight, d.effective_weight, d.checked_count, d.failed_count)
                    for d in control["dimensions"]
                ],
            )

            runs_page = client.get("/api/runs").json()
            self.assertEqual(runs_page["items"][0]["run_id"], run_id)
            self.assertEqual(runs_page["items"][0]["provider_used"], "ollama")

            fixes = [i["fix"] for d in report["dimensions"] for i in d["issues"] if i.get("fix")]
            self.assertTrue(fixes)
            first_fix = fixes[0]
            clean_resp = client.post(
                f"/api/datasets/{ds_id}/runs/{run_id}/clean",
                json={"actions": [{"id": first_fix["id"], "action": "remove_rows"}]},
            )
            self.assertEqual(clean_resp.status_code, 200, clean_resp.text)
            cleaned = clean_resp.json()
            cleaned_id = cleaned["run_id"]
            self.assertEqual(cleaned["approved_config"]["evidence"]["offline_provenance"]["model_digest"], PINNED_DIGEST)
            dl = client.get(f"/api/datasets/{ds_id}/runs/{cleaned_id}/download")
            self.assertEqual(dl.status_code, 200)

            tpl_resp = client.post("/api/templates", json={"dataset_id": ds_id, "run_id": run_id, "name": "Inv Tpl"})
            self.assertEqual(tpl_resp.status_code, 200, tpl_resp.text)
            tpl = tpl_resp.json()
            applied = client.post(
                f"/api/datasets/{ds_id}/apply-template",
                json={
                    "profile_id": up["profile_id"],
                    "template_id": tpl["template_id"],
                    "version": tpl["version"],
                    "questionnaire": h.INVENTORY_CONTEXT,
                    "acknowledge_type_changes": False,
                },
            )
            self.assertEqual(applied.status_code, 200, applied.text)
            self.assertEqual(applied.json()["provider_used"], "template")
            self.assertIsNone(applied.json()["offline_review"])

            csv_path.unlink()
            for fmt in ("pdf", "html", "xlsx"):
                rep = client.get(f"/api/datasets/{ds_id}/runs/{run_id}/report?format={fmt}")
                self.assertEqual(rep.status_code, 200, rep.text)
                if fmt == "html":
                    text = rep.text
                    self.assertNotIn("<script>alert(1)</script>", text)
                    self.assertIn("default-src 'none'", text)
                    self.assertIn(PINNED_DIGEST, text)
                    self.assertIn(initial_fp, text)
                elif fmt == "pdf":
                    pdf_text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(rep.content)).pages)
                    self.assertIn(PINNED_NAME, pdf_text)
                    self.assertIn("offline", pdf_text)
                else:
                    wb = load_workbook(io.BytesIO(rep.content), data_only=False)
                    self.assertTrue(all(c.data_type != "f" for sh in wb for row in sh for c in row))
                    summary_vals = [c.value for row in wb["Summary"] for c in row]
                    self.assertIn(PINNED_DIGEST, summary_vals)
                    wb.close()

            # Direct formula-injection test and verified saved identity projection test.
            qrep = QualityReportResponse.model_validate(report)
            qrep.provider_used = "tampered_provider"
            qrep.model_used = "tampered_model"
            qrep.dimensions[0].issues[0].message = FORMULA_DESC
            proj = ReportData.project(qrep, None)
            summary_map = dict(proj.sections["Summary"])
            self.assertEqual(summary_map["Provider"], "ollama")
            self.assertEqual(summary_map["Model"], PINNED_NAME)
            buf = io.BytesIO()
            xlsx(proj, buf)
            buf.seek(0)
            wb2 = load_workbook(buf, data_only=False)
            finding_vals = [c.value for row in wb2["Findings"] for c in row]
            self.assertIn("'" + FORMULA_DESC, finding_vals)
            self.assertNotIn(FORMULA_DESC, finding_vals)
            wb2.close()

            # Approval integrity checks on retrieval AND all 3 exports (pdf, html, xlsx).
            with factory() as db:
                bp_row = db.get(Blueprint, bp_id)
                qr_row = db.get(QualityRun, run_id)
                cl_row = db.get(QualityRun, cleaned_id)
                orig_bp_model = bp_row.model_used
                orig_qr_cfg = qr_row.approved_config_json
                orig_cl_cfg = cl_row.approved_config_json

            def assert_blocked(target_run_id: str, expected_code: str) -> None:
                g = client.get(f"/api/datasets/{ds_id}/runs/{target_run_id}")
                self.assertEqual(g.status_code, 409, f"GET {target_run_id}: {g.status_code} {g.text}")
                self.assertEqual(g.json()["code"], expected_code)
                for fmt in ("pdf", "html", "xlsx"):
                    ex = client.get(f"/api/datasets/{ds_id}/runs/{target_run_id}/report?format={fmt}")
                    self.assertEqual(ex.status_code, 409, f"{fmt} {target_run_id}: {ex.status_code} {ex.text}")
                    self.assertEqual(ex.json()["code"], expected_code)

            # (a) Mutate Blueprint.model_used after scoring
            with factory() as db:
                db.get(Blueprint, bp_id).model_used = "tampered-model"
                db.commit()
            assert_blocked(run_id, "pin_mismatch")
            with factory() as db:
                db.get(Blueprint, bp_id).model_used = orig_bp_model
                db.commit()

            # (b) Tamper approval_hash digest inside approved_config_json
            with factory() as db:
                qr = db.get(QualityRun, run_id)
                cfg = json.loads(orig_qr_cfg)
                cfg["evidence"]["approval_hash"] = "b" * 64
                qr.approved_config_json = json.dumps(cfg)
                db.commit()
            assert_blocked(run_id, "invalid_approval")
            with factory() as db:
                db.get(QualityRun, run_id).approved_config_json = orig_qr_cfg
                db.commit()

            # (c) Delete offline_provenance from saved offline run
            with factory() as db:
                qr = db.get(QualityRun, run_id)
                cfg = json.loads(orig_qr_cfg)
                cfg["evidence"].pop("offline_provenance", None)
                qr.approved_config_json = json.dumps(cfg)
                db.commit()
            assert_blocked(run_id, "invalid_approval")
            with factory() as db:
                db.get(QualityRun, run_id).approved_config_json = orig_qr_cfg
                db.commit()

            # (d) Tamper cleaned run's offline_provenance (or mismatch vs original run)
            with factory() as db:
                cl = db.get(QualityRun, cleaned_id)
                cfg = json.loads(orig_cl_cfg)
                cfg["evidence"]["offline_provenance"]["model_digest"] = OTHER_DIGEST
                from backend.schemas import ApprovedConfiguration

                cfg["evidence"]["approval_hash"] = _approval_hash(ApprovedConfiguration.model_validate(cfg))
                cl.approved_config_json = json.dumps(cfg)
                db.commit()
            assert_blocked(cleaned_id, "pin_mismatch")
            with factory() as db:
                db.get(QualityRun, cleaned_id).approved_config_json = orig_cl_cfg
                db.commit()

            # (e) Tampering offline_provenance on original run blocks retrieval, exports, cleaning, and template save.
            with factory() as db:
                qr = db.get(QualityRun, run_id)
                cfg = json.loads(orig_qr_cfg)
                cfg["evidence"]["offline_provenance"]["model_digest"] = OTHER_DIGEST
                qr.approved_config_json = json.dumps(cfg)
                db.commit()
            assert_blocked(run_id, "invalid_approval")
            assert_blocked(cleaned_id, "invalid_approval")
            self.assertEqual(
                client.post(
                    f"/api/datasets/{ds_id}/runs/{run_id}/clean",
                    json={"actions": [{"id": first_fix["id"], "action": "remove_rows"}]},
                ).status_code,
                409,
            )
            self.assertEqual(
                client.post("/api/templates", json={"dataset_id": ds_id, "run_id": run_id, "name": "Tampered"}).status_code,
                409,
            )

    def test_historical_approval_hash_compatibility_and_pin_tamper_rejection(self):
        h = _helpers()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, factory, _):
            from backend import ollama_demo
            from backend.database import Blueprint
            from backend.main import _approval_hash
            from backend.schemas import ApprovedConfiguration
            from backend.storage import canonical_hash

            up = h._upload_csv(client, _nonclean_inventory_csv())
            ds_id = up["dataset_id"]
            local_bp = client.post(f"/api/datasets/{ds_id}/blueprint?use_cloud=false", json=h.INVENTORY_CONTEXT).json()
            scored = client.post(
                f"/api/datasets/{ds_id}/score",
                json={
                    "blueprint_id": local_bp["blueprint_id"],
                    "weights": local_bp["weights"],
                    "rules": local_bp["suggested_rules"],
                    "questionnaire": h.INVENTORY_CONTEXT,
                },
            )
            self.assertEqual(scored.status_code, 200, scored.text)
            cfg_dict = scored.json()["approved_config"]
            cfg_dict["evidence"].pop("offline_provenance", None)
            expected_legacy_hash = canonical_hash(
                "approval:1",
                {
                    k: (
                        {ek: ev for ek, ev in v.items() if ek != "approval_hash"}
                        if k == "evidence"
                        else v
                    )
                    for k, v in cfg_dict.items()
                    if k not in ("cleaning", "warnings")
                },
            )
            cfg_obj = ApprovedConfiguration.model_validate(cfg_dict)
            self.assertEqual(_approval_hash(cfg_obj), expected_legacy_hash)

            # (a) Tampered blueprint rationale_json pin digest rejected on /preview and /score.
            up2, bp2 = _create_offline_draft(client, _nonclean_inventory_csv())
            body2 = {
                "blueprint_id": bp2["blueprint_id"],
                "weights": bp2["weights"],
                "rules": bp2["suggested_rules"],
                "questionnaire": h.INVENTORY_CONTEXT,
            }
            with factory() as db:
                b_row = db.get(Blueprint, bp2["blueprint_id"])
                orig_rat = b_row.rationale_json
                rat = json.loads(orig_rat)
                rat["offline_meta"]["provenance"]["model_digest"] = OTHER_DIGEST
                b_row.rationale_json = json.dumps(rat)
                db.commit()
            p_bad = client.post(
                f"/api/datasets/{up2['dataset_id']}/blueprints/{bp2['blueprint_id']}/preview",
                json=body2,
            )
            self.assertEqual(p_bad.status_code, 409)
            self.assertEqual(p_bad.json()["code"], "pin_mismatch")
            s_bad = client.post(
                f"/api/datasets/{up2['dataset_id']}/score",
                json=body2,
                headers={ollama_demo.REVIEW_HEADER: bp2["offline_review"]["review_fingerprint"]},
            )
            self.assertEqual(s_bad.status_code, 409)
            self.assertEqual(s_bad.json()["code"], "pin_mismatch")

            # (b) Tampered stored num_ctx=9999 rejected on /preview and /score with old fingerprint.
            with factory() as db:
                b_row = db.get(Blueprint, bp2["blueprint_id"])
                rat = json.loads(orig_rat)
                rat["offline_meta"]["provenance"]["settings"]["num_ctx"] = 9999
                b_row.rationale_json = json.dumps(rat)
                db.commit()
            p_ctx = client.post(
                f"/api/datasets/{up2['dataset_id']}/blueprints/{bp2['blueprint_id']}/preview",
                json=body2,
            )
            self.assertEqual(p_ctx.status_code, 409)
            self.assertEqual(p_ctx.json()["code"], "pin_mismatch")
            s_ctx = client.post(
                f"/api/datasets/{up2['dataset_id']}/score",
                json=body2,
                headers={ollama_demo.REVIEW_HEADER: bp2["offline_review"]["review_fingerprint"]},
            )
            self.assertEqual(s_ctx.status_code, 409)
            self.assertEqual(s_ctx.json()["code"], "pin_mismatch")

            # (c) Hybrid blueprint with provider_used='default_fallback' while retaining offline_meta rejected without header.
            with factory() as db:
                b_row = db.get(Blueprint, bp2["blueprint_id"])
                b_row.rationale_json = orig_rat
                b_row.provider_used = "default_fallback"
                db.commit()
            s_hybrid = client.post(f"/api/datasets/{up2['dataset_id']}/score", json=body2)
            self.assertEqual(s_hybrid.status_code, 409)
            self.assertEqual(s_hybrid.json()["code"], "pin_mismatch")
            p_hybrid = client.post(
                f"/api/datasets/{up2['dataset_id']}/blueprints/{bp2['blueprint_id']}/preview",
                json=body2,
            )
            self.assertEqual(p_hybrid.status_code, 409)
            self.assertEqual(p_hybrid.json()["code"], "pin_mismatch")

    def test_scoring_works_when_feature_flag_disabled_later(self):
        h = _helpers()
        with h._isolated_env(OFFLINE_AI_ENABLED="true") as (client, _, _, _):
            from backend import ollama_demo
            from backend.config import get_settings

            up, bp = _create_offline_draft(client, _nonclean_inventory_csv())
            ds_id, bp_id = up["dataset_id"], bp["blueprint_id"]
            fp = bp["offline_review"]["review_fingerprint"]
            with patch.dict("os.environ", {"OFFLINE_AI_ENABLED": "false"}):
                get_settings.cache_clear()
                try:
                    body = {
                        "blueprint_id": bp_id,
                        "weights": bp["weights"],
                        "rules": bp["suggested_rules"],
                        "questionnaire": h.INVENTORY_CONTEXT,
                    }
                    with patch.object(ollama_demo, "build_provider", side_effect=AssertionError("Must not call Ollama")):
                        prev = client.post(f"/api/datasets/{ds_id}/blueprints/{bp_id}/preview", json=body)
                        self.assertEqual(prev.status_code, 200)
                        sc = client.post(
                            f"/api/datasets/{ds_id}/score",
                            json=body,
                            headers={ollama_demo.REVIEW_HEADER: fp},
                        )
                        self.assertEqual(sc.status_code, 200, sc.text)
                finally:
                    get_settings.cache_clear()


if __name__ == "__main__":
    unittest.main()
