"""Additive migration, old-download parity and paired-write rollback."""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from backend import database, storage, test_cleaning as support
from backend.config import get_settings
from backend.main import create_blueprint, download_cleaned, get_quality_run
from backend.retention import review
from backend.test_v2_formats import equivalents
from backend.verify_backend import isolated_client
from backend.schemas import ContextQuestionnaire


class StorageTests(unittest.TestCase):
    def test_empty_and_pre_digest_upgrade_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = create_engine("sqlite:///" + (Path(folder) / "db.sqlite").as_posix())
            try:
                with patch.object(database, "engine", engine):
                    database.init_db(); database.init_db()
                with engine.begin() as conn:
                    self.assertEqual(conn.scalar(text("SELECT count(*) FROM run_details")), 0)
                    for table, column in (("datasets", "file_sha256"), ("datasets", "selected_sheet"),
                                          ("datasets", "available_sheets_json"), ("blueprints", "source_sheet"),
                                          ("quality_runs", "approved_config_json")):
                        conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
                    conn.execute(text("INSERT INTO datasets VALUES ('d','a.xlsx','missing.xlsx','Tab',2,1,'{}',CURRENT_TIMESTAMP)"))
                    conn.execute(text("INSERT INTO quality_runs VALUES ('r','d','missing-blueprint',80,'[]','[]',CURRENT_TIMESTAMP)"))
                with patch.object(database, "engine", engine):
                    database.init_db(); database.init_db()
                with Session(engine) as db:
                    report = get_quality_run("d", "r", db)
                    self.assertEqual(report.overall_score, 80)
                    self.assertIsNone(report.approved_config)
                    self.assertEqual(report.provider_used, "unknown")
                    self.assertEqual(report.run_summary.kind, "legacy")
                    self.assertIsNone(report.run_summary.sheet)
                    self.assertEqual(report.run_summary.filename, "a.xlsx")
                    self.assertEqual(len(report.run_summary.dimensions), 6)
                    self.assertTrue(all(d.status == "unknown" for d in report.run_summary.dimensions))
                    self.assertEqual(db.get(database.Dataset, "d").selected_sheet, "Tab")
            finally:
                engine.dispose()

    def _create_upgrade_fixture(self, folder: Path):
        """Reproduce a disposable v1-compatible fixture when the captured v1 DB is unavailable."""
        expected = []
        with isolated_client() as client:
            helper = support.CleaningTests(); helper.client = client
            for suffix in ("csv", "xlsx"):
                content = equivalents()[suffix]
                original = helper.score(content, "orders." + suffix, primary_key_column="id")
                cleaned = helper.clean(*(support.rows(f["id"]) for f in support.fixes(original)))
                filename = "expected." + suffix
                (folder / filename).write_bytes(client.get(helper.copy_url + "/download").content)
                for report in (original, cleaned):
                    report.pop("run_summary", None)
                    report["approved_config"].pop("evidence", None)
                expected.append(dict(original=original, cleaned=cleaned, download=filename))
            source = get_settings().get_upload_dir()
            database.engine.dispose()
            shutil.copy2(source / "qa.db", folder / "v1.db")
            for file in source.iterdir():
                if file.suffix in {".csv", ".xlsx"}:
                    shutil.copy2(file, folder / file.name)
        with closing(sqlite3.connect(folder / "v1.db")) as conn, conn:
            for name in ("run_details", "blueprint_details", "dataset_analysis", "blueprint_template_versions", "blueprint_templates"):
                conn.execute(f"DROP TABLE {name}")
            for item in expected:
                for report in (item["original"], item["cleaned"]):
                    conn.execute("UPDATE quality_runs SET approved_config_json=? WHERE id=?", (json.dumps(report["approved_config"]), report["run_id"]))
        (folder / "expected.json").write_text(json.dumps(expected), encoding="utf-8")

    def test_populated_v1_upgrade_and_interruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            captured = os.environ.get("DG_V1_FIXTURE_DIR")
            if captured:
                for source in Path(captured).iterdir():
                    if source.is_file():
                        shutil.copy2(source, folder / source.name)
            else:
                self._create_upgrade_fixture(folder)
            expected = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
            with closing(sqlite3.connect(folder / "v1.db")) as conn, conn:
                for dataset_id, path in conn.execute("SELECT id,file_path FROM datasets").fetchall():
                    conn.execute("UPDATE datasets SET file_path=? WHERE id=?", (str(folder / Path(path).name), dataset_id))
                counts = {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("datasets", "blueprints", "quality_runs")}
            engine = create_engine("sqlite:///" + (folder / "v1.db").as_posix())
            try:
                with patch.object(database, "engine", engine):
                    # A failed backfill transaction leaves a restartable empty batch.
                    with patch.object(storage, "run_details", side_effect=[original_stub(expected), RuntimeError("interrupt")]):
                        with self.assertRaises(RuntimeError):
                            database.init_db()
                    with Session(engine) as db:
                        self.assertEqual(db.scalar(select(func.count()).select_from(database.RunDetails)), 0)
                    database.init_db(); database.init_db()
                with Session(engine) as db:
                    self.assertEqual(db.scalar(select(func.count()).select_from(database.RunDetails)), counts["quality_runs"])
                    for table, count in counts.items():
                        self.assertEqual(db.scalar(text(f"SELECT count(*) FROM {table}")), count)
                    legacy = db.get(database.QualityRun, "legacy-null")
                    if legacy:
                        old_report = get_quality_run(legacy.dataset_id, legacy.id, db)
                        self.assertIsNone(old_report.approved_config)
                        self.assertEqual(old_report.overall_score, 96.89)
                        self.assertEqual(old_report.run_summary.kind, "legacy")
                    for item in expected:
                        for key in ("original", "cleaned"):
                            saved = item[key]
                            actual = get_quality_run(saved["dataset_id"], saved["run_id"], db).model_dump(mode="json")
                            actual.pop("run_summary")
                            actual["approved_config"].pop("evidence")
                            self.assertEqual(actual, saved)
                        saved = item["cleaned"]
                        actual = download_cleaned(saved["dataset_id"], saved["run_id"], db).body
                        baseline = (folder / item["download"]).read_bytes()
                        if saved["approved_config"]["selected_sheet"]:
                            with io.BytesIO(actual) as result, io.BytesIO(baseline) as reference:
                                a, b = load_workbook(result, read_only=True), load_workbook(reference, read_only=True)
                                self.assertEqual(a.sheetnames, b.sheetnames)
                                self.assertEqual(list(a.active.values), list(b.active.values))
                                a.close(); b.close()
                        else:
                            self.assertEqual(actual, baseline)
                    csv_item = expected[0]
                    original_report = csv_item["original"]
                    dataset_id = original_report["dataset_id"]
                    self.assertIsNone(db.get(database.DatasetAnalysis, dataset_id))
                    context = ContextQuestionnaire.model_validate(original_report["approved_config"]["questionnaire"])
                    proposal = create_blueprint(dataset_id, context, db, use_cloud=False)
                    self.assertEqual(db.get(database.DatasetAnalysis, dataset_id).profile_id, proposal.profile_id)
                    path = Path(db.get(database.Dataset, dataset_id).file_path)
                    path.unlink()
                    self.assertEqual(get_quality_run(dataset_id, original_report["run_id"], db).overall_score, original_report["overall_score"])
                    with self.assertRaises(HTTPException) as caught:
                        download_cleaned(dataset_id, csv_item["cleaned"]["run_id"], db)
                    self.assertEqual(caught.exception.status_code, 404)
            finally:
                engine.dispose()

    def test_atomic_upload_select_score_clean_and_template_retention(self):
        with isolated_client() as client:
            directory = get_settings().get_upload_dir()
            with patch.object(Session, "commit", side_effect=RuntimeError("simulated commit failure")):
                with self.assertRaises(RuntimeError):
                    client.post("/api/datasets/upload", files={"file": ("failed.csv", equivalents()["csv"])})
            self.assertEqual(list(directory.glob("*.csv")), [])
            helper = support.CleaningTests(); helper.client = client
            report = helper.score(equivalents()["xls"], "source.xls", sheet="Orders", primary_key_column="id")
            dataset_id, root = helper.dataset, helper.root
            with database.SessionLocal() as db:
                token = db.get(database.DatasetAnalysis, dataset_id).profile_id
                self.assertEqual(db.scalar(select(func.count()).select_from(database.QualityRun)), 1)
            config = report["approved_config"]
            request = {key: config[key] for key in ("blueprint_id", "weights", "rules", "questionnaire")}
            actions = [support.rows(f["id"]) for f in support.fixes(report)]
            with patch.object(Session, "commit", side_effect=RuntimeError("simulated commit failure")):
                for route, body in ((root + "/select-sheet", {"sheet_name": "Stock"}), (root + "/score", request),
                                    (helper.run + "/clean", {"actions": actions})):
                    with self.assertRaises(RuntimeError):
                        client.post(route, json=body)
            with database.SessionLocal() as db:
                self.assertEqual(db.get(database.Dataset, dataset_id).selected_sheet, "Orders")
                self.assertEqual(db.get(database.DatasetAnalysis, dataset_id).profile_id, token)
                self.assertEqual(db.scalar(select(func.count()).select_from(database.QualityRun)), 1)
                self.assertEqual(db.scalar(select(func.count()).select_from(database.RunDetails)), 1)
                db.add(database.BlueprintTemplate(id="template", name="Independent", name_key="independent"))
                db.commit()
                db.add(database.BlueprintTemplateVersion(template_id="template", version=1, context_json="{}", weights_json="{}",
                          rules_json="{}", origins_json="[]", columns_json="[]", schema_hash="hash", scoring_version="1.0.1", content_hash="hash"))
                db.commit()
                review(db, dataset_id, remove=True)
                self.assertIsNotNone(db.get(database.BlueprintTemplate, "template"))
                self.assertIsNotNone(db.get(database.BlueprintTemplateVersion, ("template", 1)))

    def test_blueprint_cannot_cross_a_to_b_to_a_switch(self):
        with isolated_client() as client:
            helper = support.CleaningTests(); helper.client = client
            report = helper.score(equivalents()["xls"], "source.xls", sheet="Orders", primary_key_column="id")
            request = {key: report["approved_config"][key] for key in ("blueprint_id", "weights", "rules", "questionnaire")}
            for sheet in ("Stock", "Orders"):
                self.assertEqual(client.post(helper.root + "/select-sheet", json={"sheet_name": sheet}).status_code, 200)
            self.assertEqual(client.post(helper.root + "/score", json=request).status_code, 409)
            self.assertEqual(client.get(helper.run).json(), report)

    def test_standard_and_demo_restart_use_separate_stores(self):
        script = """
import sys, os
from pathlib import Path
from backend import config
config.BASE_DIR = Path(sys.argv[1])
if sys.argv[2] == 'demo':
    from backend.demo import use_demo_storage
    use_demo_storage()
else:
    os.environ['DATABASE_URL'] = 'sqlite:///./data_quality.db'
    os.environ['UPLOAD_DIR'] = './backend/uploads'
from backend.main import app
from backend import database
from fastapi.testclient import TestClient
from sqlalchemy import select, func
with TestClient(app) as client:
    with database.SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(database.Dataset)) == int(sys.argv[3])
    if sys.argv[3] == '0':
        result = client.post('/api/datasets/upload', files={'file':('a.csv', b'id,n\\n001,10')})
        assert result.status_code == 200, result.text
database.engine.dispose()
"""
        with tempfile.TemporaryDirectory() as folder:
            env = {**os.environ, "GEMINI_API_KEY": "", "GROQ_API_KEY": ""}
            for expected in ("0", "1"):
                for mode in ("standard", "demo"):
                    subprocess.run([sys.executable, "-c", script, folder, mode, expected], check=True, env=env,
                                   capture_output=True, text=True)
            root = Path(folder)
            self.assertTrue((root / "data_quality.db").is_file())
            self.assertTrue((root / "data_quality_demo.db").is_file())
            self.assertEqual(len(list((root / "backend/uploads").glob("*.csv"))), 1)
            self.assertEqual(len(list((root / "backend/uploads/demo").glob("*.csv"))), 1)


def original_stub(expected):
    # First insertion is valid and must be rolled back with the interrupted batch.
    from datetime import datetime, timezone
    return dict(run_id=expected[0]["original"]["run_id"], created_at=datetime.now(timezone.utc), kind="legacy",
                health_status="Good", dimension_summary_json="[]")


if __name__ == "__main__":
    unittest.main()
