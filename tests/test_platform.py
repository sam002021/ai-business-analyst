import os
import sys
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sample_data.generate_samples import generate as generate_samples
from app.main import app


class TestAIBusinessAnalystPlatform(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generate_samples()
        cls.client = TestClient(app)
        # Sign in with seeded analyst account
        resp = cls.client.post("/api/auth/login", json={"username": "analyst@company.com", "password": "Analyst@2026"})
        assert resp.status_code == 200, resp.text
        cls.token = resp.json()["token"]
        cls.headers = {"Authorization": f"Bearer {cls.token}"}

    def test_01_health_and_spa(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")
        r_html = self.client.get("/")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn("AI Business Analyst", r_html.text)

    def test_02_upload_multisheet_excel_and_profiling(self):
        xlsx_path = ROOT / "sample_data" / "enterprise_business_data.xlsx"
        with open(xlsx_path, "rb") as f:
            r = self.client.post(
                "/api/datasets/upload",
                headers=self.headers,
                files={"files": ("enterprise_business_data.xlsx", f, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()["uploaded"][0]
        self.assertEqual(len(data["sheets"]), 3)
        self.assertGreater(data["quality_score"], 50.0)
        # Verify cross-sheet relationships detected (customer_id)
        rels = data["relationships"]
        self.assertTrue(any(rel["join_column"] == "customer_id" for rel in rels), f"Expected customer_id join, got {rels}")

        # Verify preview & search
        tbl_name = data["sheets"][0]["table_name"]
        prev = self.client.get(f"/api/datasets/table/{tbl_name}/preview?limit=10", headers=self.headers)
        self.assertEqual(prev.status_code, 200)
        self.assertEqual(len(prev.json()["rows"]), 10)

    def test_03_kpis_dashboard_filters_and_custom_kpi(self):
        r = self.client.get("/api/dashboard", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        kpi_names = [k["name"] for k in body["kpis"]]
        self.assertIn("Total Revenue", kpi_names)
        self.assertIn("Net / Gross Profit", kpi_names)
        self.assertIn("Total Orders", kpi_names)
        self.assertIn("time_series", body["charts"])
        self.assertIn("heatmap", body["charts"])

        # Filtered dashboard
        r_west = self.client.get("/api/dashboard?region=West", headers=self.headers)
        self.assertEqual(r_west.status_code, 200)
        west_rev = next(k["actual_value"] for k in r_west.json()["kpis"] if k["name"] == "Total Revenue")
        all_rev = next(k["actual_value"] for k in body["kpis"] if k["name"] == "Total Revenue")
        self.assertLess(west_rev, all_rev)

        # Custom KPI creation
        sales_tbl = next(t for t in body["tables"] if "sales_orders" in t)
        ck = self.client.post(
            "/api/kpis/custom",
            headers=self.headers,
            json={
                "name": "Revenue Per Unit",
                "definition": "Total revenue divided by total quantity",
                "table_name": sales_tbl,
                "formula_expression": "SUM(revenue) / SUM(quantity)",
                "unit": "currency",
            },
        )
        self.assertEqual(ck.status_code, 200, ck.text)
        self.assertGreater(ck.json()["actual_value"], 0)

    def test_04_sql_engine_and_security(self):
        # Blocked destructive SQL
        for bad_sql in [
            "DROP TABLE enterprise_business_data_sales_orders",
            "DELETE FROM enterprise_business_data_sales_orders",
            "SELECT * FROM sqlite_master; DROP TABLE users;",
            "PRAGMA table_info(users)",
        ]:
            res = self.client.post("/api/sql/execute", headers=self.headers, json={"sql": bad_sql})
            self.assertEqual(res.status_code, 200)
            self.assertFalse(res.json()["ok"], f"Destructive SQL should be blocked: {bad_sql}")

        # NL-to-SQL and execution
        nl = self.client.post("/api/sql/nl-to-sql", headers=self.headers, json={"question": "Which region has the highest revenue?"})
        self.assertEqual(nl.status_code, 200)
        self.assertTrue(nl.json()["ok"])
        run = self.client.post("/api/sql/execute", headers=self.headers, json={"sql": nl.json()["sql"]})
        self.assertTrue(run.json()["ok"])
        self.assertGreater(run.json()["row_count"], 0)

    def test_05_ai_analyst_chat(self):
        for q in [
            "Why did revenue decline this month?",
            "Which region is underperforming?",
            "What is likely to happen next month?",
            "What actions should management take?",
        ]:
            r = self.client.post("/api/analyst/chat", headers=self.headers, json={"question": q})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()["ok"])
            self.assertTrue(len(r.json()["answer"]) > 20)

    def test_06_trends_anomalies_root_cause_forecast(self):
        ta = self.client.get("/api/analytics/trends-anomalies", headers=self.headers)
        self.assertEqual(ta.status_code, 200)
        self.assertGreater(len(ta.json()["trends"]), 0)

        rca = self.client.get("/api/analytics/root-cause", headers=self.headers)
        self.assertEqual(rca.status_code, 200)
        self.assertTrue(rca.json()["ok"])
        self.assertGreater(len(rca.json()["observed_contributors"]), 0)
        self.assertIsNotNone(rca.json()["volume_aov_decomposition"])

        fc = self.client.get("/api/analytics/forecast?horizon=3", headers=self.headers)
        self.assertEqual(fc.status_code, 200)
        self.assertTrue(fc.json()["ok"])
        self.assertEqual(len(fc.json()["forecast"]), 3)
        self.assertGreaterEqual(len(fc.json()["model_comparison"]), 3)

    def test_07_recommendations_and_action_tracker(self):
        rec = self.client.get("/api/recommendations", headers=self.headers)
        self.assertEqual(rec.status_code, 200)
        recs = rec.json()["recommendations"]
        self.assertGreater(len(recs), 0)

        created = self.client.post("/api/actions", headers=self.headers, json={**recs[0], "status": "Accepted"})
        self.assertEqual(created.status_code, 200)
        aid = created.json()["id"]

        updated = self.client.patch(
            f"/api/actions/{aid}",
            headers=self.headers,
            json={"status": "In Progress", "owner": "VP Sales", "outcome_notes": "Audit started"},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["status"], "In Progress")

    def test_08_automated_reports_all_formats(self):
        for fmt in ("pdf", "xlsx", "pptx", "csv"):
            r = self.client.post(
                "/api/reports/generate",
                headers=self.headers,
                json={"report_type": "Executive Summary", "export_format": fmt},
            )
            self.assertEqual(r.status_code, 200, r.text)
            dl = self.client.get(r.json()["download_url"])
            self.assertEqual(dl.status_code, 200)
            self.assertGreater(len(dl.content), 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
