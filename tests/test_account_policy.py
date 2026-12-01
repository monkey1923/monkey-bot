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
        self.client.put(f"/api/accounts/{self.account_id}/policy", json={"upgrade_enabled": True})

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def set_all_nests(self, queen_level):
        for slot in range(1, 49):
            response = self.client.put(
                f"/api/accounts/{self.account_id}/nest-progress/{slot}",
                json={"queen_level": queen_level}
            )
            self.assertEqual(response.status_code, 200, response.text)

    def advance(self, confirm_state_move=False):
        return self.client.post(
            f"/api/accounts/{self.account_id}/advance-upgrade-stage",
            json={"confirm_state_move": confirm_state_move}
        )

    def test_defaults_daily_tasks_on_upgrades_off(self):
        account = self.client.post("/api/accounts", json={"label": "daily-only"}).json()
        policy = self.client.get(f"/api/accounts/{account['id']}/policy").json()
        self.assertFalse(policy["configured"])
        self.assertTrue(policy["daily_enabled"])
        self.assertTrue(policy["collect_enabled"])
        self.assertTrue(policy["train_enabled"])
        self.assertFalse(policy["upgrade_enabled"])
        self.assertEqual(policy["target_nest_count"], 48)
        self.assertEqual(policy["target_queen_level"], 15)
        self.assertEqual(policy["upgrade_stage"], 15)
        self.assertEqual(policy["upgrade_stages"], [15, 24, 37, 40])
        self.assertFalse(policy["upgrades_should_run"])

    def test_48_nests_must_reach_q15_and_state_move_confirmed_before_q24(self):
        self.set_all_nests(15)
        progress = self.client.get(f"/api/accounts/{self.account_id}/nest-progress").json()
        self.assertTrue(progress["complete"])
        self.assertEqual(progress["completed_nests"], 48)
        self.assertFalse(self.client.post(
            f"/api/accounts/{self.account_id}/advance-upgrade-stage", json={}
        ).status_code == 200)
        self.assertEqual(self.advance().status_code, 409)
        moved = self.advance(confirm_state_move=True)
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(moved.json()["upgrade_stage"], 24)
        self.assertEqual(moved.json()["target_queen_level"], 24)
        self.assertEqual(moved.json()["progress"]["target_queen_level"], 24)
        self.assertTrue(moved.json()["state_move_confirmed"])
        self.assertTrue(moved.json()["upgrades_should_run"])

    def test_full_q15_q24_q37_q40_lifecycle_and_permanent_lock(self):
        self.set_all_nests(15)
        self.assertEqual(self.advance(confirm_state_move=True).json()["upgrade_stage"], 24)
        self.set_all_nests(24)
        q37 = self.advance().json()
        self.assertEqual(q37["upgrade_stage"], 37)
        self.assertEqual(q37["target_queen_level"], 37)
        self.set_all_nests(37)
        q40 = self.advance().json()
        self.assertEqual(q40["upgrade_stage"], 40)
        self.assertEqual(q40["target_queen_level"], 40)
        self.set_all_nests(40)
        final = self.client.get(f"/api/accounts/{self.account_id}/policy").json()
        self.assertTrue(final["upgrade_locked"])
        self.assertTrue(final["upgrade_complete"])
        self.assertFalse(final["upgrades_should_run"])
        # Even a later policy update cannot reactivate upgrades after Q40.
        changed = self.client.put(f"/api/accounts/{self.account_id}/policy", json={
            "daily_enabled": True, "collect_enabled": True, "train_enabled": True,
            "upgrade_enabled": True, "target_nest_count": 48,
            "target_queen_level": 15, "priority": 1
        }).json()
        self.assertFalse(changed["upgrade_enabled"])
        self.assertFalse(changed["upgrades_should_run"])
        rejected = self.client.put(
            f"/api/accounts/{self.account_id}/nest-progress/1", json={"queen_level": 39}
        )
        self.assertEqual(rejected.status_code, 409)

    def test_cannot_advance_until_all_48_reach_current_stage(self):
        for slot in range(1, 48):
            self.client.put(
                f"/api/accounts/{self.account_id}/nest-progress/{slot}",
                json={"queen_level": 15}
            )
        blocked = self.advance(confirm_state_move=True)
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("All 48 nests", blocked.json()["detail"])

    def test_invalid_target_slot_and_unknown_account(self):
        for payload in ({"target_nest_count": 47}, {"target_nest_count": 49}, {"target_queen_level": 14}):
            self.assertEqual(
                self.client.put(f"/api/accounts/{self.account_id}/policy", json=payload).status_code,
                422
            )
        self.assertEqual(self.client.put(
            f"/api/accounts/{self.account_id}/nest-progress/49", json={"queen_level": 15}
        ).status_code, 422)
        self.assertEqual(self.client.get("/api/accounts/missing/nest-progress").status_code, 404)


if __name__ == "__main__":
    unittest.main()
