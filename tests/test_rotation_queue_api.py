import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app


class RotationQueueApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "rotation-test.sqlite3")
        os.environ["MONKEY_BOT_DB"] = self.db_path
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-token"
        self.client_context = TestClient(app)
        self.client = self.client_context.__enter__()
        self.headers = {"Authorization": "Bearer test-token"}

    def tearDown(self):
        self.client_context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp_dir.cleanup()

    def create_queue_items(self, count):
        for number in range(count):
            account = self.client.post(
                "/api/accounts", json={"label": f"Account {number}"},
                headers=self.headers,
            )
            instance = self.client.post(
                "/api/instances", json={"name": f"Instance {number}"},
                headers=self.headers,
            )
            self.assertEqual(account.status_code, 201)
            self.assertEqual(instance.status_code, 201)
            online = self.client.patch(
                f"/api/instances/{instance.json()['id']}/status",
                json={"status": "online"}, headers=self.headers,
            )
            self.assertEqual(online.status_code, 200)
            assigned = self.client.post(
                "/api/assignments",
                json={"account_id": account.json()["id"],
                      "instance_id": instance.json()["id"]},
                headers=self.headers,
            )
            self.assertEqual(assigned.status_code, 201)
            queued = self.client.post(
                "/api/rotation/queue",
                json={"account_id": account.json()["id"],
                      "instance_id": instance.json()["id"],
                      "priority": (number % 10) + 1},
                headers=self.headers,
            )
            self.assertEqual(queued.status_code, 201)

    def test_showdown_tracks_2400_points_per_nest_and_keeps_rewards_manual(self):
        starts = "2026-12-02T18:00:00+00:00"
        ends = "2026-12-09T18:00:00+00:00"
        created = self.client.post(
            "/api/showdown/events",
            json={"name": "December Showdown", "starts_at": starts, "ends_at": ends},
            headers=self.headers,
        )
        self.assertEqual(created.status_code, 201)
        event_id = created.json()["id"]
        self.assertEqual(created.json()["target_points"], 2400)
        self.assertEqual(created.json()["board_managed_by_r4"], 1)

        below = self.client.put(
            f"/api/showdown/events/{event_id}/nests/nest-001",
            json={"points": 1850, "last_quest": "Gather resources"},
            headers=self.headers,
        )
        self.assertEqual(below.status_code, 200)
        self.assertEqual(below.json()["target_met"], 0)
        self.assertEqual(below.json()["points_remaining"], 550)

        complete = self.client.put(
            f"/api/showdown/events/{event_id}/nests/nest-002",
            json={"points": 2400, "last_quest": "Complete quest"},
            headers=self.headers,
        )
        self.assertEqual(complete.status_code, 200)
        self.assertEqual(complete.json()["target_met"], 1)
        progress = self.client.get(
            f"/api/showdown/events/{event_id}/progress", headers=self.headers
        )
        self.assertEqual(progress.status_code, 200)
        self.assertEqual(progress.json()["summary"]["tracked_nests"], 2)
        self.assertEqual(progress.json()["summary"]["completed_nests"], 1)
        self.assertIn("does not claim", progress.json()["board_control"])
        self.assertIn("does not", progress.json()["board_control"])

    def test_showdown_batch_progress_updates_multiple_nests_atomically(self):
        created = self.client.post(
            "/api/showdown/events",
            json={
                "name": "Batch Showdown",
                "starts_at": "2026-12-02T18:00:00+00:00",
                "ends_at": "2026-12-09T18:00:00+00:00",
            },
            headers=self.headers,
        )
        event_id = created.json()["id"]
        response = self.client.put(
            f"/api/showdown/events/{event_id}/progress/batch",
            json={"nests": [
                {"nest_id": f"nest-{number:03d}", "points": points}
                for number, points in enumerate([2400, 2100, 900], start=1)
            ]},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["updated_nests"], 3)
        self.assertEqual(response.json()["summary"]["tracked_nests"], 3)
        self.assertEqual(response.json()["summary"]["completed_nests"], 1)
        self.assertEqual(response.json()["summary"]["below_target_nests"], 2)
        self.assertIn("no quests were accepted", response.json()["note"])

    def test_showdown_batch_rejects_duplicate_nest_ids(self):
        created = self.client.post(
            "/api/showdown/events",
            json={
                "name": "Duplicate test",
                "starts_at": "2026-12-02T18:00:00+00:00",
                "ends_at": "2026-12-09T18:00:00+00:00",
            },
            headers=self.headers,
        )
        response = self.client.put(
            f"/api/showdown/events/{created.json()['id']}/progress/batch",
            json={"nests": [
                {"nest_id": "same", "points": 100},
                {"nest_id": "same", "points": 200},
            ]},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 422)

    def test_showdown_event_requires_exact_seven_day_window(self):
        response = self.client.post(
            "/api/showdown/events",
            json={
                "name": "Invalid duration",
                "starts_at": "2026-12-02T18:00:00+00:00",
                "ends_at": "2026-12-08T18:00:00+00:00",
            },
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 422)

    def test_plan_generation_queues_daily_for_all_and_upgrade_only_for_selected_accounts(self):
        accounts = []
        for number in range(2):
            account = self.client.post(
                "/api/accounts", json={"label": f"Planned account {number}"},
                headers=self.headers,
            ).json()
            instance = self.client.post(
                "/api/instances", json={"name": f"Planned instance {number}"},
                headers=self.headers,
            ).json()
            self.client.patch(
                f"/api/instances/{instance['id']}/status",
                json={"status": "online"}, headers=self.headers,
            )
            assigned = self.client.post(
                "/api/assignments",
                json={"account_id": account["id"], "instance_id": instance["id"]},
                headers=self.headers,
            )
            self.assertEqual(assigned.status_code, 201)
            accounts.append(account)
        plan = self.client.patch(
            f"/api/accounts/{accounts[1]['id']}/plan",
            json={"nest_goal_enabled": True, "queen_level": 15, "queen_target": 24},
            headers=self.headers,
        )
        self.assertEqual(plan.status_code, 200)
        generated = self.client.post("/api/rotation/plan", headers=self.headers)
        self.assertEqual(generated.status_code, 200)
        self.assertEqual(generated.json()["created"], {"daily": 2, "upgrade": 1})
        queue = self.client.get("/api/rotation/queue", headers=self.headers).json()
        self.assertEqual(sum(item["task_type"] == "daily" for item in queue), 2)
        self.assertEqual(sum(item["task_type"] == "upgrade" for item in queue), 1)
        repeated = self.client.post("/api/rotation/plan", headers=self.headers)
        self.assertEqual(repeated.json()["total_created"], 0)
        for item in queue:
            self.client.patch(
                f"/api/rotation/queue/{item['id']}",
                json={"status": "completed"}, headers=self.headers,
            )
        after_completion = self.client.post("/api/rotation/plan", headers=self.headers)
        self.assertEqual(after_completion.json()["total_created"], 0)

    def test_plan_generation_queues_work_for_offline_assigned_instances(self):
        account = self.client.post(
            "/api/accounts", json={"label": "Offline assigned"},
            headers=self.headers,
        ).json()
        instance = self.client.post(
            "/api/instances", json={"name": "Offline assigned instance"},
            headers=self.headers,
        ).json()
        self.client.patch(
            f"/api/instances/{instance['id']}/status",
            json={"status": "online"}, headers=self.headers,
        )
        self.client.post(
            "/api/assignments",
            json={"account_id": account["id"], "instance_id": instance["id"]},
            headers=self.headers,
        )
        self.client.patch(
            f"/api/instances/{instance['id']}/status",
            json={"status": "offline"}, headers=self.headers,
        )
        generated = self.client.post("/api/rotation/plan", headers=self.headers)
        self.assertEqual(generated.json()["created"]["daily"], 1)

    def test_plan_generation_skips_accounts_with_daily_disabled(self):
        account = self.client.post(
            "/api/accounts", json={"label": "Daily disabled"},
            headers=self.headers,
        ).json()
        instance = self.client.post(
            "/api/instances", json={"name": "Daily disabled instance"},
            headers=self.headers,
        ).json()
        self.client.patch(
            f"/api/instances/{instance['id']}/status",
            json={"status": "online"}, headers=self.headers,
        )
        self.client.post(
            "/api/assignments",
            json={"account_id": account["id"], "instance_id": instance["id"]},
            headers=self.headers,
        )
        self.client.patch(
            f"/api/accounts/{account['id']}/plan",
            json={"daily_enabled": False}, headers=self.headers,
        )
        generated = self.client.post("/api/rotation/plan", headers=self.headers)
        self.assertEqual(generated.json()["total_created"], 0)

    def test_default_reservation_uses_160_session_ceiling(self):
        self.create_queue_items(22)
        response = self.client.post("/api/rotation/reserve", json={}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reserved_count"], 22)
        self.assertFalse(response.json()["execution_started"])

    def test_operator_can_lower_reservation_ceiling(self):
        self.create_queue_items(22)
        response = self.client.post(
            "/api/rotation/reserve", json={"max_concurrent": 20},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reserved_count"], 20)


    def test_queue_requires_active_account_instance_assignment(self):
        account = self.client.post(
            "/api/accounts", json={"label": "Unassigned"}, headers=self.headers,
        ).json()
        instance = self.client.post(
            "/api/instances", json={"name": "Unassigned instance"},
            headers=self.headers,
        ).json()
        response = self.client.post(
            "/api/rotation/queue",
            json={"account_id": account["id"], "instance_id": instance["id"]},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 409)

    def test_offline_instance_is_not_reserved(self):
        self.create_queue_items(1)
        item = self.client.get("/api/rotation/queue", headers=self.headers).json()[0]
        self.client.patch(
            f"/api/instances/{item['instance_id']}/status",
            json={"status": "offline"}, headers=self.headers,
        )
        response = self.client.post(
            "/api/rotation/reserve", json={}, headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reserved_count"], 0)

    def test_operator_can_read_persisted_screen_observations(self):
        self.create_queue_items(1)
        item = self.client.get(
            "/api/rotation/queue", headers=self.headers
        ).json()[0]
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO rotation_observations
                   (id,queue_item_id,instance_id,observed_at,state,confidence,reason,evidence_json)
                   VALUES(?,?,?,?,?,?,?,?)""",
                ("obs-1", item["id"], item["instance_id"],
                 "2026-12-02T12:00:00+00:00", "unknown", 0.0,
                 "Needs operator review", '{"text_labels":["Unexpected popup"]}'),
            )
        response = self.client.get(
            f"/api/rotation/queue/{item['id']}/observations",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["observations"][0]["evidence"]["text_labels"],
            ["Unexpected popup"],
        )

    def test_rejects_concurrency_outside_one_to_160(self):
        for value in (0, 161):
            response = self.client.post(
                "/api/rotation/reserve", json={"max_concurrent": value},
                headers=self.headers,
            )
            self.assertEqual(response.status_code, 422)

    def test_queue_item_can_be_paused_and_requeued(self):
        self.create_queue_items(1)
        item = self.client.get("/api/rotation/queue", headers=self.headers).json()[0]
        paused = self.client.patch(
            f"/api/rotation/queue/{item['id']}",
            json={"status": "paused"}, headers=self.headers,
        )
        self.assertEqual(paused.status_code, 200)
        queued = self.client.patch(
            f"/api/rotation/queue/{item['id']}",
            json={"status": "queued"}, headers=self.headers,
        )
        self.assertEqual(queued.status_code, 200)
        self.assertEqual(queued.json()["status"], "queued")

    def test_operator_requeue_resets_automatic_retry_history(self):
        self.create_queue_items(1)
        item = self.client.get("/api/rotation/queue", headers=self.headers).json()[0]
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE rotation_queue SET status='paused',attempt_count=5,
                   last_error='repeated provider failure' WHERE id=?""",
                (item["id"],),
            )
        response = self.client.patch(
            f"/api/rotation/queue/{item['id']}",
            json={"status": "queued"}, headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["attempt_count"], 0)
        self.assertIsNone(response.json()["last_error"])

    def test_reserved_task_can_renew_its_lease(self):
        self.create_queue_items(1)
        reserved = self.client.post("/api/rotation/reserve", json={}, headers=self.headers)
        item_id = reserved.json()["reserved"][0]["id"]
        before = reserved.json()["reserved"][0]["lease_expires_at"]
        renewed = self.client.post(
            f"/api/rotation/queue/{item_id}/heartbeat", headers=self.headers,
        )
        self.assertEqual(renewed.status_code, 200)
        self.assertGreaterEqual(renewed.json()["lease_expires_at"], before)

    def test_queued_task_cannot_renew_a_lease(self):
        self.create_queue_items(1)
        item = self.client.get("/api/rotation/queue", headers=self.headers).json()[0]
        response = self.client.post(
            f"/api/rotation/queue/{item['id']}/heartbeat", headers=self.headers,
        )
        self.assertEqual(response.status_code, 409)

    def test_expired_reservation_is_requeued_and_recovered(self):
        self.create_queue_items(1)
        first = self.client.post("/api/rotation/reserve", json={}, headers=self.headers)
        item_id = first.json()["reserved"][0]["id"]
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE rotation_queue SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", item_id),
            )
        recovered = self.client.post(
            "/api/rotation/reserve", json={}, headers=self.headers,
        )
        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(recovered.json()["reserved_count"], 1)
        self.assertEqual(recovered.json()["reserved"][0]["id"], item_id)


    def test_rally_work_can_be_added_as_its_own_task_type(self):
        self.create_queue_items(1)
        daily = self.client.get(
            "/api/rotation/queue", headers=self.headers
        ).json()[0]
        rally = self.client.post(
            "/api/rotation/queue",
            json={
                "account_id": daily["account_id"],
                "instance_id": daily["instance_id"],
                "task_type": "rally",
                "priority": 10,
            },
            headers=self.headers,
        )
        self.assertEqual(rally.status_code, 201)
        self.assertEqual(rally.json()["task_type"], "rally")


if __name__ == "__main__":
    unittest.main()
