import unittest
from fastapi.testclient import TestClient
from app.main import app
from app.security import _RATE_BUCKETS


class SecurityHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _RATE_BUCKETS.clear()
        cls.client = TestClient(app)

    def test_security_headers_and_forged_token_rejected(self) -> None:
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")

        bad = self.client.get("/api/datasets", headers={"Authorization": "Bearer forged.token.123"})
        self.assertEqual(bad.status_code, 401)

    def test_sql_injection_upload_and_tenant_isolation(self) -> None:
        _RATE_BUCKETS.clear()
        ra = self.client.post("/api/auth/register", json={"username": "sec_a@co.com", "password": "Password123!", "full_name": "Sec A"})
        rb = self.client.post("/api/auth/register", json={"username": "sec_b@co.com", "password": "Password123!", "full_name": "Sec B"})
        self.assertEqual(ra.status_code, 200)
        self.assertEqual(rb.status_code, 200)
        hdr_a = {"Authorization": f"Bearer {ra.json()['token']}"}
        hdr_b = {"Authorization": f"Bearer {rb.json()['token']}"}

        # Upload CSV in User A
        up = self.client.post("/api/datasets/upload", files={"files": ("sales.csv", b"region,amount\nNorth,100\n", "text/csv")}, headers=hdr_a)
        self.assertEqual(up.status_code, 200)

        # User B cannot see or drop User A's table
        ds_b = self.client.get("/api/datasets", headers=hdr_b).json()
        self.assertEqual(len(ds_b["tables"]), 0)
        drop_b = self.client.delete("/api/datasets/table/sales", headers=hdr_b)
        self.assertEqual(drop_b.status_code, 404)

        # Block dangerous SQL queries
        for bad_sql in [
            "DROP TABLE sales;",
            "SELECT * FROM sales; DELETE FROM sales;",
            "SELECT * FROM sqlite_master",
            "PRAGMA table_info(sales)",
        ]:
            res = self.client.post("/api/sql/run", json={"sql": bad_sql}, headers=hdr_a)
            self.assertFalse(res.json().get("ok", True), f"SQL should be blocked: {bad_sql}")

        # Block path traversal and non-spreadsheet uploads
        bad_up = self.client.post("/api/datasets/upload", files={"files": ("../../evil.py", b"print(1)", "text/plain")}, headers=hdr_a)
        self.assertEqual(bad_up.status_code, 400)

    def test_login_bruteforce_rate_limit(self) -> None:
        _RATE_BUCKETS.clear()
        for _ in range(10):
            r = self.client.post("/api/auth/login", json={"username": "nobody@co.com", "password": "wrong"})
            self.assertEqual(r.status_code, 401)
        blocked = self.client.post("/api/auth/login", json={"username": "nobody@co.com", "password": "wrong"})
        self.assertEqual(blocked.status_code, 429)


if __name__ == "__main__":
    unittest.main()
