"""Integration checks for simultaneous template writes and adversarial shapes."""
import io
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from backend import test_cleaning as support
from backend.config import get_settings
from backend.verify_backend import isolated_client


class LimitTests(unittest.TestCase):
    def test_concurrent_appends(self):
        with isolated_client() as client:
            helper = support.CleaningTests()
            helper.client = client
            result = helper.score("a,b\n1,2\n3,4\n")
            source = {k:result[k] for k in ("dataset_id","run_id")}
            template = client.post("/api/templates",json=dict(source,name="Team")).raise_for_status().json()
            url = "/api/templates/"+template["template_id"]+"/versions"
            start = Barrier(2)
            def submit():
                start.wait(timeout=10)
                return client.post(url,json=dict(source,expected_version=1)).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                attempts = [pool.submit(submit) for _ in range(2)]
                self.assertEqual(sorted(job.result() for job in attempts),[200,409])
            self.assertEqual([i["version"] for i in client.get(url).json()["items"]],[2,1])

    def test_sparse_and_compressed_budgets(self):
        with isolated_client() as client:
            def reject(name,raw):
                response = client.post("/api/datasets/upload",files={"file":(name,raw)})
                self.assertEqual(response.status_code,413)
                self.assertFalse(list(get_settings().get_upload_dir().glob("*."+name.split(".")[-1])))

            reject("sparse.json",json.dumps([{str(i):1} for i in range(4000)]).encode())
            xml = "<rows>" + "".join(f"<r><k{i}>1</k{i}></r>" for i in range(4000)) + "</rows>"
            reject("sparse.xml", xml.encode())
            for rows,columns in [(1,4097),(1_000_000,16)]:
                values = pa.array(np.zeros(rows,dtype="int32"))
                stream = io.BytesIO()
                pq.write_table(pa.table({str(i):values for i in range(columns)}),stream,compression="zstd")
                reject("budget.parquet",stream.getvalue())
