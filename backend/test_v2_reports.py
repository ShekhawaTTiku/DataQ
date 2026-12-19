"""Saved report content remains local and independent of the uploaded file."""
import io
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
from pypdf import PdfReader

from backend import test_cleaning as support
from backend.reports import HEADERS
from backend.verify_backend import isolated_client, resolve_sample_csv


class ReportTests(unittest.TestCase):
    def test_saved_reports(self):
        with isolated_client() as client:
            helper = support.CleaningTests()
            helper.client = client
            original = helper.score(resolve_sample_csv().read_bytes(), "sales_orders.csv",
                                    primary_key_column="order_id", critical_rules_notes="PRIVATE_NOTES")
            cleaned = helper.clean(*(support.rows(f["id"]) for f in support.fixes(original)))
            helper.path.unlink()
            for url, result in [(helper.run, original), (helper.copy_url, cleaned)]:
                with self.subTest(score=result["overall_score"]):
                    self.inspect(client, url, result)
            with patch("backend.reports.pdf", side_effect=RuntimeError("private error")):
                failed = client.get(helper.run+"/report?format=pdf")
                self.assertEqual(failed.status_code, 500)
                self.assertNotIn("private error", failed.text)
            self.assertEqual(client.get(helper.run).json(), original)

    def inspect(self, client, url, result):
        for fmt in ("pdf","xlsx","html"):
            file = client.get(url+"/report?format="+fmt).raise_for_status()
            self.assertIn(result["run_id"], file.headers["content-disposition"])
            self.assertEqual(file.headers["x-content-type-options"], "nosniff")
            self.assertEqual(file.headers["cache-control"], "no-store")
            if fmt=="xlsx":
                book = load_workbook(io.BytesIO(file.content),data_only=False)
                self.assertEqual(book.properties.creator, "DataQ")
                self.assertEqual(book.sheetnames,list(HEADERS))
                for sheet in book:
                    self.assertEqual(sheet.freeze_panes, "A2")
                    self.assertTrue(all(c.data_type!="f" for row in sheet for c in row))
                self.assertEqual(book["Summary"]["B2"].value,result["overall_score"])
                self.assertEqual(book["Dimensions"].max_row,7)
                self.assertEqual(book["Columns"].max_row,8)
                text = str([row for sheet in book for row in sheet.values])
                book.close()
            elif fmt=="pdf":
                reader = PdfReader(io.BytesIO(file.content))
                self.assertGreater(len(reader.pages),1)
                text = "\n".join(page.extract_text() for page in reader.pages)
                self.assertIn("DataQ", text)
            else:
                text = file.text
                self.assertNotIn("<script",text)
                self.assertIn("default-src 'none'", text)
            self.assertIn(result["run_id"], text)
            self.assertNotIn("PRIVATE_NOTES",text)
            self.assertNotIn("@example.invalid",text)
            self.capture(fmt, file.content, result)

    def capture(self, fmt, content, result):
        """Optional override for disposable visual inspection."""
