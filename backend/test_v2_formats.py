"""Synthetic flat-table contracts for all seven local readers."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
from openpyxl import Workbook

from backend import formats
from backend.profiler import _check_workbook_size, load_dataframe, profile_file
from backend.verify_backend import isolated_client

FIXTURE = Path(__file__).parent / "fixtures" / "orders_biff8.xls"
ROWS = [["id", "amount"], ["001", "10"], ["002", ""], ["003", "20"], ["003", "20"]]


def equivalents():
    records = [dict(zip(ROWS[0], row)) for row in ROWS[1:]]
    book = Workbook()
    book.active.title = "Orders"
    for row in ROWS:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    parquet = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(records), parquet, compression="zstd", row_group_size=2)
    return {
        "csv": "\n".join(",".join(row) for row in ROWS).encode(),
        "xlsx": buffer.getvalue(), "xls": FIXTURE.read_bytes(),
        "txt": "\n".join("|".join(row) for row in ROWS).encode(),
        "json": json.dumps(records).encode(),
        "xml": ("<rows>" + "".join("<row>" + "".join(f"<{key}>{value}</{key}>" for key, value in row.items())
                                  + "</row>" for row in records) + "</rows>").encode(),
        "parquet": parquet.getvalue(),
    }


class FormatsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def profile(self, suffix, content, **kwargs):
        path = self.base / ("source." + suffix)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return profile_file(path, path.name, **kwargs)

    def rejects(self, suffix, content, status=400):
        with self.assertRaises(formats.ProfileError) as caught:
            self.profile(suffix, content)
        self.assertEqual(caught.exception.status_code, status, caught.exception.detail)

    def test_equivalent_profiles_and_biff_sheets(self):
        baseline = None
        for suffix, content in equivalents().items():
            with self.subTest(suffix=suffix):
                p = self.profile(suffix, content, sheet_name="Orders" if suffix in {"xls", "xlsx"} else None)
                comparable = (p["row_count"], p["col_count"], p["columns"], p["overall_null_percentage"], p["preview_rows"])
                baseline = comparable if baseline is None else baseline
                self.assertEqual(comparable, baseline)
        p = self.profile("xls", FIXTURE.read_bytes())
        self.assertEqual(p["selected_sheet"], "Stock")
        self.assertTrue(p["available_sheets"][0]["is_empty"])
        self.assertTrue(self.profile("xls", FIXTURE.read_bytes(), sheet_name="Shifted")["warnings"])
        self.rejects("xls", b"<html>not a BIFF workbook</html>")

    def test_txt_dialects_quoting_and_encoding(self):
        for delimiter in ("\t", "|", ";", ","):
            content = f'id{delimiter}label\n001{delimiter}"café{delimiter}\nsecond"\n\n002{delimiter}"a""b"\n'.encode("latin-1")
            p = self.profile("txt", content)
            self.assertEqual(p["reader"].delimiter, delimiter)
            self.assertEqual(p["reader"].encoding, "latin-1")
            self.assertEqual(p["preview_rows"], [{"id": "001", "label": f"café{delimiter}\nsecond"}, {"id": "002", "label": 'a"b'}])
        for content in ("a,b|c\nx,y|z", "a,b\n1,2,3", "a,b\n1,\"bad", 'a,b\n1,ab"cd', "words only", "  \n  ", "a,b\n1,\x00"):
            with self.subTest(content=content):
                self.rejects("txt", content)

    def test_json_sparse_order_precision_and_rejections(self):
        p = self.profile("json", '[{}, {"id":"001","n":9007199254740993,"yes":false,"miss":"\u200b"}, {"yes":true,"z":0,"id":"002","miss":"\u00a0"}]')
        self.assertEqual([c["name"] for c in p["columns"]], ["id", "n", "yes", "miss", "z"])
        self.assertEqual(p["preview_rows"][1], {"id": "001", "n": "9007199254740993", "yes": False, "miss": None, "z": None})
        self.assertEqual(p["preview_rows"][2]["z"], "0")
        for content in ('{}', '[]', '[{}]', '[{"a":1,"a":2}]', '[{"a": {}}]', '[{"a":[]}]', '[{"a":NaN}]', '[{"a":Infinity}]',
                        '[{"a":"\\ud800"}]', '[{"a":1}] false', '[{"a":1},]', '[{"a":1," a "":2}]', '[{" ":1}]', '[{"a":1," a ":2}]'):
            with self.subTest(content=content):
                self.rejects("json", content)

    def test_xml_flat_scalar_shape_and_security(self):
        p = self.profile("xml", '<root><r/><r><id>001</id><v>  </v></r><r><v>0</v><id>002</id><new>yes</new></r></root>')
        self.assertEqual([c["name"] for c in p["columns"]], ["id", "v", "new"])
        self.assertEqual(p["preview_rows"][0], {"id": None, "v": None, "new": None})
        self.assertEqual(p["preview_rows"][2], {"id": "002", "v": "0", "new": "yes"})
        for content in ('<r/>', '<r><x/></r>', '<r><x><a/><a/></x></r>', '<r><x><a><b/></a></x></r>',
                        '<r xmlns="urn:a"><x><a/></x></r>', '<r xmlns:z="urn:a"><x><a/></x></r>',
                        '<r><x a="1"><a/></x></r>', '<r><x><a/>oops</x></r>', '<r><x><a/></x><y><a/></y></r>',
                        '<!DOCTYPE r [<!ENTITY x SYSTEM "file:///missing">]><r><x><a>&x;</a></x></r>'):
            with self.subTest(content=content):
                self.rejects("xml", content)

    def test_parquet_logical_values_compressed_and_unsupported_types(self):
        def encoded(table):
            stream = io.BytesIO()
            pq.write_table(table, stream, row_group_size=1, compression="snappy")
            return stream.getvalue()

        table = pa.table({"id": pa.array([9007199254740993, None], type=pa.int64()),
                          "amount": pa.array([Decimal("1234567890.12"), Decimal("0.00")]),
                          "stamp": pa.array([datetime(2026, 1, 1, tzinfo=timezone.utc), None]),
                          "dictionary": pa.array(["001", "002"]).dictionary_encode(),
                          "flag": [False, True], "number": [float("nan"), 0.0]})
        p = self.profile("parquet", encoded(table))
        row = p["preview_rows"][0]
        self.assertEqual(row["id"], "9007199254740993")
        self.assertEqual(row["amount"], "1234567890.12")
        self.assertTrue(row["stamp"].endswith("+00:00"))
        self.assertEqual(row["dictionary"], "001")
        self.assertIs(row["flag"], False)
        self.assertIsNone(row["number"])
        for table in (pa.table({"a": [[1]]}), pa.table({"a": [b"a"]}), pa.table({"a": [float("inf")]}),
                      pa.table({"a": pa.array(["{}"], type=pa.json_())})):
            self.rejects("parquet", encoded(table))
        self.rejects("parquet", b"PAR1invalid")
        metadata = pq.read_metadata(io.BytesIO(encoded(pa.table({"a": [1]}))))
        metadata.set_file_path("external.parquet")
        out = io.BytesIO(); metadata.write_metadata_file(out)
        self.rejects("parquet", out.getvalue())

    def test_budget_boundaries_and_sparse_union(self):
        with patch.multiple(formats, MAX_ROWS=2, MAX_COLUMNS=2, MAX_CELLS=4, MAX_FIELD=4, MAX_DECODED=20):
            self.profile("json", '[{"a":"1234"},{"b":"5678"}]')
            self.rejects("json", '[{"a":"12345"}]', 413)
            self.rejects("json", '[{}, {}, {"a":1}]', 413)
            self.rejects("json", '[{"a":1,"b":1},{"c":1}]', 413)
            self.profile("txt", "a|b\n1|2\n3|4")
            self.rejects("txt", "a|b\n1|2\n3|4\n5|6", 413)
            self.rejects("xml", "<r><x/><x/><x><a>1</a></x></r>", 413)
            self.rejects("parquet", equivalents()["parquet"], 413)
        with patch.multiple(formats, MAX_ROWS=3, MAX_COLUMNS=3, MAX_CELLS=4, MAX_FIELD=4, MAX_DECODED=9):
            self.profile("json", '[{"a":"1234"},{"a":"5678"}]')
            self.rejects("json", '[{"a":"1234"},{"b":"5678"}]', 413)
            self.rejects("json", '[{}, {"a":1}, {"b":2}]', 413)

    def test_v1_file_size_and_zip_expansion_boundaries(self):
        limit = 50 * 1024 * 1024
        path = self.base / "boundary.csv"
        header = b"id,value\n"
        record = b"001," + b"a" * 8192 + b"\n"
        repeat, remainder = divmod(limit - len(header), len(record))
        with path.open("wb") as stream:
            stream.write(header)
            for _ in range(repeat):
                stream.write(record)
            stream.write(b"002," + b"b" * (remainder - 4))
        self.assertEqual(path.stat().st_size, limit)
        self.assertEqual(len(load_dataframe(path)[0]), repeat + 1)
        with path.open("ab") as stream:
            stream.write(b"b")
        with self.assertRaises(formats.ProfileError) as caught:
            load_dataframe(path)
        self.assertEqual(caught.exception.status_code, 413)
        with patch("backend.profiler.ZipFile") as archive:
            entries = archive.return_value.__enter__.return_value.infolist
            entries.return_value = [SimpleNamespace(file_size=512 * 1024 * 1024)]
            _check_workbook_size(path)
            entries.return_value.append(SimpleNamespace(file_size=1))
            with self.assertRaises(formats.ProfileError) as caught:
                _check_workbook_size(path)
            self.assertEqual(caught.exception.status_code, 413)

    def test_api_rejects_bad_upload_and_preserves_active_sheet(self):
        with isolated_client() as client:
            for name, value in (("bad.bin", b"x"), ("x.txt", b"free text"), ("bad.json", b"[{}]")):
                self.assertEqual(client.post("/api/datasets/upload", files={"file": (name, value)}).status_code, 400)
            p = client.post("/api/datasets/upload", files={"file": ("orders.XLS", FIXTURE.read_bytes())}).json()
            base = f"/api/datasets/{p['dataset_id']}"
            self.assertEqual(client.post(base + "/select-sheet", json={"sheet_name": "Empty"}).status_code, 400)
            selected = client.post(base + "/select-sheet", json={"sheet_name": "Orders"}, params={"expected_profile_id": p["profile_id"]})
            self.assertEqual(selected.status_code, 200, selected.text)
            self.assertNotEqual(selected.json()["profile_id"], p["profile_id"])
            self.assertEqual(client.post(base + "/select-sheet", json={"sheet_name": "Stock"}, params={"expected_profile_id": p["profile_id"]}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
