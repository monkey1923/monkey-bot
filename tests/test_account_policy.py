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
        self.account_id = self.client.post("/api/accounts", json={"label": "THC nest"}).json()["id"]

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def test_defaults_daily_tasks_on_upgrades_off_and_queen_15_target(self):
        policy = self.client.get(f"/api/accounts/{self.account_id}/policy").json()
        self.assertFalse(policy["configured"])
        self.assertTrue(policy["daily_enabled"])
        self.assertTrue(policy["collect_enabled"])
        self.assertTrue(policy["train_enabled"])
        self.assertFalse(policy["upgrade_enabled"])
        self.assertEqual(policy["target_nest_count"], 48)
        self.assertEqual(policy["target_queen_level"], 15)
        self.assertFalse(policy["upgrade_complete"])
        self.assertFalse(policy["upgrades_should_run"])

    def test_48_slots_stop_upgrade_planning_when_all_reach_queen_15(self):
        response = self.client.put(f"/api/accounts/{self.account_id}/policy", json={
            "daily_enabled": True, "collect_enabled": True, "train_enabled": True,
            "upgrade_enabled": True, "target_nest_count": 48,
            "target_queen_level": 15, "priority": 1
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["progress"]["tracked_nests"], 48)
        self.assertTrue(response.json()["upgrades_should_run"])
        for slot in range(1, 49):
            result = self.client.put(
                f"/api/accounts/{self.account_id}/nest-progress/{slot}",
                json={"queen_level": 15}
            )
            self.assertEqual(result.status_code, 200)
        final = result.json()
        self.assertTrue(final["upgrade_complete"])
        self.assertFalse(final["upgrades_should_run"])
        self.assertEqual(final["completed_nests"], 48)
        self.assertEqual(final["remaining_nests"], 0)

    def test_one_nest_below_15_means_not_complete(self):
        self.client.put(f"/api/accounts/{self.account_id}/policy", json={"upgrade_enabled": True})
        for slot in range(1, 48):
            self.client.put(f"/api/accounts/{self.account_id}/nest-progress/{slot}", json={"queen_level": 15})
        self.client.put(f"/api/accounts/{self.account_id}/nest-progress/48", json={"queen_level": 14})
        progress = self.client.get(f"/api/accounts/{self.account_id}/nest-progress").json()
        self.assertFalse(progress["complete"])
        self.assertEqual(progress["remaining_nests"], 1)

    def test_policy_rejects_wrong_nest_count_or_queen_target(self):
        for payload in ({"target_nest_count": 47}, {"target_nest_count": 49}, {"target_queen_level": 14}):
            self.assertEqual(self.client.put(f"/api/accounts/{self.account_id}/policy", json=payload).status_code, 422)

    def test_invalid_slot_and_unknown_account(self):
        self.client.put(f"/api/accounts/{self.account_id}/policy", json={})
        self.assertEqual(self.client.put(
            f"/api/accounts/{self.account_id}/nest-progress/49", json={"queen_level": 15}
        ).status_code, 422)
        self.assertEqual(self.client.get("/api/accounts/missing/nest-progress").status_code, 404)


if __name__ == "__main__":
    unittest.main()
