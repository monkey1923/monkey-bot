import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from app.main import app


class AccountPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "policy.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        self.context = TestClient(app, headers={"Authorization": "Bearer test-only-token"})
        self.client = self.context.__enter__()
        created = self.client.post("/api/accounts", json={"label": "THC nest"})
        self.account_id = created.json()["id"]

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def test_default_policy_is_daily_collect_train_but_no_upgrades(self):
        response = self.client.get(f"/api/accounts/{self.account_id}/policy")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["configured"])
        self.assertTrue(response.json()["daily_enabled"])
        self.assertTrue(response.json()["collect_enabled"])
        self.assertTrue(response.json()["train_enabled"])
        self.assertFalse(response.json()["upgrade_enabled"])
        self.assertEqual(response.json()["target_nest_count"], 48)

    def test_selected_account_can_enable_upgrades_and_set_priority(self):
        response = self.client.put(f"/api/accounts/{self.account_id}/policy", json={
            "daily_enabled": True, "collect_enabled": True, "train_enabled": True,
            "upgrade_enabled": True, "target_nest_count": 48, "priority": 1
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["upgrade_enabled"])
        self.assertEqual(response.json()["priority"], 1)
        self.assertTrue(self.client.get(f"/api/accounts/{self.account_id}/policy").json()["configured"])

    def test_policy_rejects_target_above_48_and_invalid_priority(self):
        for payload in (
            {"target_nest_count": 49},
            {"priority": 6},
            {"target_nest_count": 0},
            {"priority": 0},
        ):
            response = self.client.put(f"/api/accounts/{self.account_id}/policy", json=payload)
            self.assertEqual(response.status_code, 422)

    def test_unknown_account_returns_404(self):
        self.assertEqual(self.client.get("/api/accounts/missing/policy").status_code, 404)
        self.assertEqual(self.client.put("/api/accounts/missing/policy", json={}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
