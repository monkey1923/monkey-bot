import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.database import connect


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
            queued = self.client.post(
                "/api/rotation/queue",
                json={"account_id": account.json()["id"],
                      "instance_id": instance.json()["id"],
                      "priority": (number % 10) + 1},
                headers=self.headers,
            )
            self.assertEqual(queued.status_code, 201)

    def test_reservation_respects_default_ten_and_configured_twenty(self):
        self.create_queue_items(22)
        first = self.client.post("/api/rotation/reserve", json={}, headers=self.headers)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["reserved_count"], 10)
        self.assertFalse(first.json()["execution_started"])

        second = self.client.post(
            "/api/rotation/reserve", json={"max_concurrent": 20},
            headers=self.headers,
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["reserved_count"], 20)

    def test_rejects_concurrency_outside_ten_to_twenty(self):
        low = self.client.post(
            "/api/rotation/reserve", json={"max_concurrent": 9},
            headers=self.headers,
        )
        high = self.client.post(
            "/api/rotation/reserve", json={"max_concurrent": 21},
            headers=self.headers,
        )
        self.assertEqual(low.status_code, 422)
        self.assertEqual(high.status_code, 422)

    def test_expired_reservation_is_requeued_and_recovered(self):
        self.create_queue_items(1)
        first = self.client.post("/api/rotation/reserve", json={}, headers=self.headers)
        self.assertEqual(first.status_code, 200)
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

    def test_queue_item_can_be_paused_and_requeued(self):
        self.create_queue_items(1)
        item = self.client.get("/api/rotation/queue", headers=self.headers).json()[0]
        paused = self.client.patch(
            f"/api/rotation/queue/{item['id']}",
            json={"status": "paused"}, headers=self.headers,
        )
        self.assertEqual(paused.status_code, 200)
        self.assertEqual(paused.json()["status"], "paused")
        queued = self.client.patch(
            f"/api/rotation/queue/{item['id']}",
            json={"status": "queued"}, headers=self.headers,
        )
        self.assertEqual(queued.status_code, 200)
        self.assertEqual(queued.json()["status"], "queued")


if __name__ == "__main__":
    unittest.main()
