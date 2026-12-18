"""Verified download, source binding and registry retention for every format."""
from __future__ import annotations

import csv
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from sqlalchemy import text

from backend import database, test_cleaning as support
from backend.retention import review
from backend.test_v2_formats import equivalents
from backend.verify_backend import isolated_client


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = isolated_client()
        self.client = self.sandbox.__enter__()
        self.addCleanup(self.sandbox.__exit__, None, None, None)
        self.helper = support.CleaningTests()
        self.helper.client = self.client

    def score_and_clean(self, suffix, content):
        helper = self.helper
        report = helper.score(content, f"source.{suffix.upper()}", sheet="Orders" if suffix in {"xls", "xlsx"} else None,
                              primary_key_column="id")
        cleaned = helper.clean(*(support.rows(f["id"]) for f in support.fixes(report)))
        return report, cleaned

    def test_every_format_replays_exact_rows_and_retention(self):
        baseline = None
        for suffix, data in equivalents().items():
            with self.subTest(suffix=suffix):
                original, cleaned = self.score_and_clean(suffix, data)
                helper = self.helper
                score_pair = (original["overall_score"], cleaned["overall_score"])
                baseline = score_pair if baseline is None else baseline
                self.assertEqual(score_pair, baseline)
                self.assertEqual(cleaned["overall_score"], 100.0)
                self.assertEqual(cleaned["approved_config"]["cleaning"]["remaining_rows"], 2)
                if suffix == "xls":
                    self.assertEqual(self.client.post(helper.root + "/select-sheet", json={"sheet_name": "Stock"}).status_code, 200)
                download = self.client.get(helper.copy_url + "/download")
                self.assertEqual(download.status_code, 200, download.text[:200])
                expected = [["id", "amount"], ["001", "10"], ["003", "20"]]
                if suffix in {"xls", "xlsx"}:
                    self.assertIn("spreadsheetml.sheet", download.headers["content-type"])
                    book = load_workbook(io.BytesIO(download.content), read_only=True)
                    self.assertEqual(book.sheetnames, ["Orders"])
                    self.assertEqual([list(r) for r in book.active.values], expected)
                    book.close()
                else:
                    self.assertTrue(download.content.startswith(b"\xef\xbb\xbf"))
                    self.assertEqual(list(csv.reader(io.StringIO(download.content.decode("utf-8-sig")))), expected)
                    self.assertIn("text/csv", download.headers["content-type"])
                ext = {"xls": "xlsx", "xlsx": "XLSX", "csv": "CSV"}.get(suffix, "csv")
                self.assertEqual(cleaned["approved_config"]["cleaning"]["filename"], "source_cleaned." + ext)
                self.assertIn("source_cleaned." + ext, download.headers["content-disposition"])
                self.assertEqual(helper.path.read_bytes(), data)
                self.assertEqual(self.client.get(helper.run).json(), original)
                with database.SessionLocal() as db:
                    db.execute(text("PRAGMA foreign_keys=ON"))
                    preview = review(db, helper.dataset)
                    self.assertEqual(preview["quality_runs"], 2)
                    with patch.object(db, "commit", side_effect=RuntimeError("simulated failure")):
                        with self.assertRaises(RuntimeError):
                            review(db, helper.dataset, remove=True)
                    self.assertTrue(helper.path.exists())
                    self.assertEqual(review(db, helper.dataset, remove=True), preview)
                    self.assertIsNone(db.get(database.DatasetAnalysis, helper.dataset))
                    self.assertIsNone(db.get(database.RunDetails, cleaned["run_id"]))
                    self.assertFalse(helper.path.exists())

    def test_independent_tampering_fails_closed(self):
        original, cleaned = self.score_and_clean("txt", equivalents()["txt"])
        helper = self.helper
        url = helper.copy_url + "/download"
        path = helper.path
        raw = path.read_bytes()
        path.write_bytes(raw + b"\n")
        self.assertEqual(self.client.get(url).status_code, 409)
        path.unlink()
        self.assertEqual(self.client.get(url).status_code, 404)
        path.write_bytes(raw)
        mutations = [
            (original["run_id"], lambda c: c["evidence"]["reader"].update(reader_version="2")),
            (original["run_id"], lambda c: c["evidence"]["reader"].pop("reader_version")),
            (original["run_id"], lambda c: c["evidence"]["reader"].update(delimiter=",")),
            (original["run_id"], lambda c: c.update(selected_sheet="Fake")),
            (cleaned["run_id"], lambda c: c["cleaning"].update(retained_rows_sha256="0" * 64)),
            (cleaned["run_id"], lambda c: c["cleaning"].update(filename="forged.csv")),
            (cleaned["run_id"], lambda c: c["evidence"].update(approval_hash="forged")),
        ]
        for run_id, mutate in mutations:
            with database.SessionLocal() as db:
                run = db.get(database.QualityRun, run_id)
                saved = run.approved_config_json
                value = json.loads(saved)
                mutate(value)
                run.approved_config_json = json.dumps(value)
                db.commit()
            self.assertEqual(self.client.get(url).status_code, 409)
            with database.SessionLocal() as db:
                db.get(database.QualityRun, run_id).approved_config_json = saved
                db.commit()
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_json_selective_removals_deduplicate_last_and_reject_conflicts(self):
        records = [dict(id="001", amount="", note="wrong"), dict(id="001", amount="10", note="wrong"),
                   dict(id="002", amount="20", note=""), dict(id="003", amount="30", note="")]
        rules = {"validity_checks": [{"id": "email", "column": "note", "expected_format": "email", "description": "Email format"}]}
        helper = self.helper
        report = helper.score(json.dumps(records), "source.json", rules=rules, primary_key_column="id")
        ids = {f["label"]: f["id"] for f in support.fixes(report)}
        note = next(f["id"] for f in support.fixes(report) if f["label"] == "Missing values in note")
        validity = next(f["id"] for f in support.fixes(report) if f["id"].startswith("validity:"))
        response = self.client.post(helper.run + "/clean", json={"actions": [support.column(note), support.rows(validity)]})
        self.assertEqual(response.status_code, 422)
        cleaned = helper.clean(support.rows("duplicates"), support.rows(ids["Missing values in amount"]))
        retained = helper.download_csv()
        self.assertEqual(retained, [["id", "amount", "note"], ["001", "10", "wrong"], ["002", "20", ""], ["003", "30", ""]])
        self.assertEqual(cleaned["approved_config"]["cleaning"]["changes"][-1]["rows_removed"], 0)

        report = helper.score('[{"id":"1","a":"","b":"yes"},{"id":"2","a":"yes","b":""}]', "empty.json", primary_key_column="id")
        actions = [support.rows(f["id"]) for f in support.fixes(report) if f["id"].startswith("missing:")]
        self.assertEqual(self.client.post(helper.run + "/clean", json={"actions": actions}).status_code, 422)

    def test_retention_refuses_path_and_symlink(self):
        self.score_and_clean("json", equivalents()["json"])
        helper = self.helper
        with database.SessionLocal() as db:
            dataset = db.get(database.Dataset, helper.dataset)
            dataset.file_path = str(helper.path.with_name("other.json"))
            with self.assertRaises(ValueError):
                review(db, helper.dataset, remove=True)
            db.rollback()
            target = helper.path.with_name("target.json")
            helper.path.rename(target)
            try:
                helper.path.symlink_to(target)
            except OSError:
                target.rename(helper.path)
                # The guard is still exercised on Windows without link privileges.
                with patch.object(Path, "is_symlink", return_value=True):
                    with self.assertRaises(ValueError):
                        review(db, helper.dataset, remove=True)
                self.assertTrue(helper.path.exists())
                return
            with self.assertRaises(ValueError):
                review(db, helper.dataset, remove=True)
            helper.path.unlink()
            target.rename(helper.path)


if __name__ == "__main__":
    unittest.main()
