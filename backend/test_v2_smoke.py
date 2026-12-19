"""Fast, isolated v2 checks. No private files, network or browser."""
import io
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
from pypdf import PdfReader

from backend.analytics import summarize
from backend.llm_service import build_prompt_payload
from backend.schemas import ContextQuestionnaire
from backend.verify_backend import isolated_client


class Smoke(unittest.TestCase):
    def test_numeric(self):
        s = summarize("a",[1,2,3,4])
        self.assertEqual((s.mean,s.median,s.range,s.modes),(2.5,2.5,3,[]))
        self.assertAlmostEqual(s.variance,5/3)
        self.assertAlmostEqual(s.skewness,0)
        self.assertAlmostEqual(s.excess_kurtosis,-1.2)
        self.assertEqual([b.count for b in s.bins],[2,2])
        for v,expected in zip([s.p05,s.p25,s.p50,s.p75,s.p90,s.p95],[1.15,1.75,2.5,3.25,3.7,3.85]):
            self.assertAlmostEqual(v,expected)
        self.assertEqual(summarize("a",[1,1,2,2,9]).modes,[1,2])
        self.assertEqual(summarize("a",[0,0,1,2,5]).union_count,0)
        self.assertIsNone(summarize("a",[7]*4).z_score.count)
        self.assertIsNone(summarize("a",[]).mean)
        self.assertIsNone(summarize("a",[1]).union_count)
        self.assertIsNone(summarize("a",[-1e308,1e308]).variance)
        s = summarize("a",[0]*10+[11])
        self.assertTrue(s.zero_iqr)
        self.assertEqual((s.z_score.count,s.iqr_method.count,s.intersection_count,s.union_count),(1,1,1,1))

    def test_privacy(self):
        keys = "name inferred_type null_count null_percentage unique_count unique_percentage".split()
        private = dict.fromkeys("analytics bins rules templates outliers numeric missing_counts history".split(),"SENTINEL")
        profile = dict(private,row_count=2,col_count=1,columns=[dict(private,**dict.fromkeys(keys,1))])
        payload = build_prompt_payload(profile,ContextQuestionnaire(business_domain="Other",business_purpose="Test"))
        self.assertEqual(list(payload),["dataset_summary","columns","questionnaire"])
        self.assertEqual(list(payload["columns"][0]),keys)
        self.assertNotIn("SENTINEL",str(payload))

    def test_saved_workflow(self):
        with isolated_client() as client:
            self.client = client
            self.workflow()

    def ok(self,r):
        self.assertEqual(r.status_code,200,r.text[:600])
        return r.json()

    def workflow(self):
        c = self.client
        def upload(raw):
            return self.ok(c.post("/api/datasets/upload",files={"file":("test_%.csv",raw)}))
        data = upload(b"a,b,=name\n1,2,A\n2,3,A\n9,5,B\n4,6,\n")
        path = "/api/datasets/"+data["dataset_id"]
        token = data["profile_id"]
        page = self.ok(c.get(path+"/analytics",params=dict(profile_id=token,limit=1)))
        self.assertEqual(page["next_offset"],1)
        self.assertEqual(page["numeric"][0]["n"],4)
        self.assertEqual(c.get(path+"/analytics?profile_id=old").status_code,409)
        context = dict(business_domain="Other",business_purpose="Test",critical_rules_notes="SECRET")
        plan = self.ok(c.post(path+"/blueprint?use_cloud=false",json=context))
        custom = [dict(kind="validity",column="a",expected_format="positive",enabled=True),
                  dict(kind="consistency",left_col="a",operator="<",right_col="b",enabled=True),
                  dict(kind="accuracy",column="a",rule_type="range",max_val=5,enabled=True)]
        changes = dict(profile_id=token,questionnaire=context,weights=plan["weights"],custom=custom,
                       switches=[dict(id=o["id"],enabled=False) for o in plan["origins"]])
        url = path+"/blueprints/"+plan["blueprint_id"]+"/revisions"
        revised = self.ok(c.post(url,json=changes))
        self.assertEqual(revised,self.ok(c.post(url,json=changes)))
        self.assertEqual(c.post(url,json=dict(changes,custom=custom*2)).status_code,422)
        self.assertEqual(c.post(url,json=dict(changes,custom=[dict(custom[-1],max_val=True)])).status_code,422)

        def score(root,b):
            return self.ok(c.post(root+"/score",json=dict(questionnaire=context,weights=b["weights"],
                rules=b["suggested_rules"],blueprint_id=b["blueprint_id"])))
        r = score(path,revised)
        run = path+"/runs/"+r["run_id"]
        self.assertEqual(r,self.ok(c.get(run)))
        self.assertEqual(sum(self.ok(c.get(run+"/analytics"))["missing_counts"][2]),1)
        fix = next(i["fix"] for d in r["dimensions"] if d["dimension"]=="accuracy" for i in d["issues"])
        clean = self.ok(c.post(run+"/clean",json={"actions":[dict(id=fix["id"],action="remove_rows")]}))
        copy = path+"/runs/"+clean["run_id"]
        self.assertEqual(self.ok(c.get(copy+"/analytics"))["row_count"],3)
        self.assertEqual(c.get(copy+"/download").status_code,200)
        source = dict(dataset_id=data["dataset_id"],run_id=r["run_id"])
        t = self.ok(c.post("/api/templates",json=dict(source,name="Sample")))
        versions = "/api/templates/"+t["template_id"]+"/versions"
        self.assertEqual(self.ok(c.get(versions+"/1")),t)
        self.assertEqual(self.ok(c.post(versions,json=dict(source,expected_version=1)))["version"],2)
        self.assertEqual(c.post(versions,json=dict(source,expected_version=1)).status_code,409)
        self.assertEqual(self.ok(c.get("/api/templates"))["items"][0]["version"],2)
        with patch("backend.main.generate_blueprint",side_effect=AssertionError):
            other = upload(b"b,a,=name\n2,1,A\n3,2,A\n5,9,B\n6,4,\n")
            root = "/api/datasets/"+other["dataset_id"]
            sel = dict(profile_id=other["profile_id"],template_id=t["template_id"],version=1)
            self.assertTrue(self.ok(c.post(root+"/template-match",json=sel))["can_apply"])
            applied = self.ok(c.post(root+"/apply-template",json=dict(sel,questionnaire=context,acknowledge_type_changes=True)))
            self.assertEqual(score(root,applied)["run_summary"]["template"]["version"],1)
        self.assertEqual(c.delete("/api/templates/"+t["template_id"]+"?expected_version=2").status_code,409)
        unused = self.ok(c.post("/api/templates",json=dict(source,name="Temporary")))
        self.ok(c.delete("/api/templates/"+unused["template_id"]+"?expected_version=1"))
        history = self.ok(c.get("/api/runs",params=dict(q="_%",limit=1)))
        second = self.ok(c.get("/api/runs",params=dict(q="_%",limit=1,cursor=history["next_cursor"])))
        self.assertNotEqual(history["items"][0]["run_id"],second["items"][0]["run_id"])
        self.assertEqual(c.get("/api/runs?cursor=invalid").status_code,422)
        trends = self.ok(c.get("/api/trends",params=dict(group_by="source",group_key=r["run_summary"]["source_key"],limit=1)))
        self.assertTrue(trends["mixed_configuration"])
        self.assertEqual(trends["items"][0]["run_id"],r["run_id"])
        for fmt in ["pdf","html","xlsx"]:
            result = c.get(copy+"/report?format="+fmt)
            self.assertEqual(result.status_code,200,result.content[:150])
            self.assertEqual(result.headers["cache-control"],"no-store")
            if fmt=="pdf":
                self.assertTrue(result.content.startswith(b"%PDF"))
                self.assertIn("DataQ",PdfReader(io.BytesIO(result.content)).pages[0].extract_text())
            elif fmt=="html":
                self.assertIn("Content-Security-Policy",result.text)
                self.assertNotIn("SECRET",result.text)
                self.assertNotIn("<script",result.text)
            else:
                book = load_workbook(io.BytesIO(result.content))
                self.assertEqual(len(book.sheetnames),9)
                self.assertEqual(book["Columns"]["A4"].data_type,"s")
                self.assertEqual(book["Summary"]["B2"].value,clean["overall_score"])
                book.close()
