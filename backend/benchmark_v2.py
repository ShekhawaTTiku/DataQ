"""Disposable numeric and history workloads. Run with py -3.11 -m backend.benchmark_v2."""
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import insert, select

from backend import database as db
from backend.verify_backend import isolated_client


def checkpoint(name, start, **details):
    try:
        import psutil
        details["peak_working_set"] = getattr(psutil.Process().memory_info(), "peak_wset", None)
    except ImportError:
        pass
    print(json.dumps(dict(stage=name, seconds=round(perf_counter()-start,3), **details)),flush=True)


def measure(rows,columns):
    with isolated_client() as client:
        folder = Path(db.engine.url.database).parent
        source = folder/"numeric.parquet"
        table = pa.table({f"metric_{i}":np.arange(rows,dtype="int64")+i for i in range(columns)})
        pq.write_table(table,source,compression="zstd")
        start = perf_counter()
        with source.open("rb") as f:
            response = client.post("/api/datasets/upload",files={"file":(source.name,f)})
        response.raise_for_status()
        info = response.json()
        assert (info["row_count"],info["col_count"]) == (rows,columns)
        checkpoint("profile",start,rows=rows,columns=columns,bytes=source.stat().st_size)
        root = "/api/datasets/"+info["dataset_id"]
        context = {"business_domain":"Other","business_purpose":"Check numeric workload"}
        plan = client.post(root+"/blueprint?use_cloud=false",json=context).raise_for_status().json()
        start = perf_counter()
        result = client.post(root+"/score",json=dict(blueprint_id=plan["blueprint_id"],rules=plan["suggested_rules"],
                             weights=plan["weights"],questionnaire=context)).raise_for_status().json()
        assert result["overall_score"] == 100
        checkpoint("score",start,db_bytes=Path(db.engine.url.database).stat().st_size)
        run = root+"/runs/"+result["run_id"]
        start = perf_counter()
        page = client.get(run+"/analytics").raise_for_status()
        checkpoint("analytics",start,page_bytes=len(page.content))
        offset = 0
        while True:
            data = page.json()
            assert len(data["bands"])==64 and len(data["numeric"])<=16
            for s in data["numeric"]:
                assert s["n"]==rows and sum(b["count"] for b in s["bins"])==rows
                assert s["mean"]==(rows-1)/2+offset and s["union_count"]==0
                offset += 1
            if data["next_offset"] is None:
                break
            page = client.get(run+"/analytics", params={"offset":offset}).raise_for_status()
        assert offset==columns
        for fmt in ("pdf","xlsx","html"):
            start = perf_counter()
            report = client.get(run+"/report",params={"format":fmt}).raise_for_status()
            checkpoint(fmt,start,bytes=len(report.content))
        if columns!=2:
            return
        # Project 1,000 identical-time runs to stress the ID tiebreaker.
        with db.engine.begin() as conn:
            for model,key in ((db.QualityRun,"id"),(db.RunDetails,"run_id")):
                record = conn.execute(select(model.__table__)).mappings().one()
                conn.execute(insert(model.__table__),[dict(record,**{key:f"fixture-{i:04d}"}) for i in range(999)])
        start = perf_counter()
        page = client.get("/api/runs").raise_for_status()
        checkpoint("history",start,page_bytes=len(page.content),db_bytes=Path(db.engine.url.database).stat().st_size)
        seen = set()
        while True:
            data = page.json()
            for row in data["items"]:
                assert row["run_id"] not in seen and "analytics_json" not in row
                seen.add(row["run_id"])
            if not data["next_cursor"]:
                break
            page = client.get("/api/runs",params={"cursor":data["next_cursor"]}).raise_for_status()
        assert len(seen)==1000
        checkpoint("history_all",start,count=len(seen))


if __name__=="__main__":
    measure(750_000,2)
    measure(1_000,194)
