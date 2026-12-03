import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from app.main import app


class ShowdownNotificationHookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "showdown.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "showdown-test-token"
        self.context = TestClient(
            app, headers={"Authorization": "Bearer showdown-test-token"}
        )
        self.client = self.context.__enter__()
        starts = datetime.now(timezone.utc)
        self.event = self.client.post("/api/showdown/events", json={
            "name": "Hook test",
            "starts_at": starts.isoformat(),
            "ends_at": (starts + timedelta(days=7)).isoformat(),
        }).json()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def notifications(self):
        return self.client.get("/api/notifications").json()

    def test_event_creation_and_single_nest_threshold_emit_once(self):
        event_id = self.event["id"]
        items = self.notifications()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["event_key"], f"showdown:{event_id}:created")

        url = f"/api/showdown/events/{event_id}/nests/nest-1"
        self.assertEqual(self.client.put(url, json={"points": 2300}).status_code, 200)
        self.assertEqual(self.client.put(url, json={"points": 2400}).status_code, 200)
        self.assertEqual(self.client.put(url, json={"points": 2500}).status_code, 200)
        items = self.notifications()
        completed = [x for x in items if x["event_key"].endswith(":target-met")]
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]["severity"], "success")

    def test_batch_threshold_crossings_emit_one_per_nest(self):
        event_id = self.event["id"]
        url = f"/api/showdown/events/{event_id}/progress/batch"
        payload = {"nests": [
            {"nest_id": "alpha", "points": 2400},
            {"nest_id": "beta", "points": 2399},
        ]}
        self.assertEqual(self.client.put(url, json=payload).status_code, 200)
        payload["nests"][1]["points"] = 2400
        self.assertEqual(self.client.put(url, json=payload).status_code, 200)
        items = self.notifications()
        completed = [x for x in items if x["event_key"].endswith(":target-met")]
        self.assertEqual(len(completed), 2)
        self.assertEqual(
            {x["event_key"].split(":nest:")[1].split(":")[0] for x in completed},
            {"alpha", "beta"},
        )


if __name__ == "__main__":
    unittest.main()
