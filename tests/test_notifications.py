import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


class NotificationOutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "notifications.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "notification-test-token"
        self.context = TestClient(
            app, headers={"Authorization": "Bearer notification-test-token"}
        )
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def test_enqueue_is_idempotent_and_never_claims_external_delivery(self):
        payload = {
            "event_key": "instance:node-01:offline",
            "severity": "warning",
            "title": "Instance offline",
            "message": "The host heartbeat is overdue.",
        }
        first = self.client.post("/api/notifications", json=payload)
        second = self.client.post("/api/notifications", json=payload)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertTrue(first.json()["created"])
        self.assertFalse(second.json()["created"])
        self.assertEqual(first.json()["id"], second.json()["id"])
        self.assertEqual(first.json()["status"], "pending")
        self.assertIsNone(first.json()["delivered_at"])

    def test_list_filter_and_mark_read(self):
        created = self.client.post("/api/notifications", json={
            "event_key": "event:showdown:started",
            "severity": "success",
            "title": "Showdown started",
            "message": "The seven-day tracking window is active.",
        }).json()
        self.assertEqual(len(self.client.get(
            "/api/notifications?status=pending&unread_only=true"
        ).json()), 1)
        read = self.client.post(
            f"/api/notifications/{created['id']}/read"
        )
        self.assertEqual(read.status_code, 200)
        self.assertIsNotNone(read.json()["read_at"])
        self.assertEqual(self.client.get(
            "/api/notifications?unread_only=true"
        ).json(), [])

    def test_notification_input_is_bounded_and_severity_validated(self):
        base = {
            "event_key": "bad:severity",
            "title": "Test",
            "message": "Test message",
        }
        self.assertEqual(self.client.post(
            "/api/notifications", json={**base, "severity": "critical"}
        ).status_code, 422)
        self.assertEqual(self.client.post(
            "/api/notifications", json={**base, "message": "x" * 2001}
        ).status_code, 422)

    def test_summary_reports_total_unread_and_delivery_states(self):
        for key in ("summary:one", "summary:two"):
            response = self.client.post("/api/notifications", json={
                "event_key": key,
                "severity": "info",
                "title": "Summary test",
                "message": "Queued notification",
            })
            self.assertEqual(response.status_code, 201)

        summary = self.client.get("/api/notifications/summary")
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.json(), {
            "total": 2, "unread": 2, "pending": 2,
            "delivered": 0, "failed": 0,
        })

        items = self.client.get("/api/notifications").json()
        self.client.post(f"/api/notifications/{items[0]['id']}/read")
        summary = self.client.get("/api/notifications/summary").json()
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["unread"], 1)
        self.assertEqual(summary["pending"], 2)

    def test_empty_summary_returns_zero_counts(self):
        summary = self.client.get("/api/notifications/summary")
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.json(), {
            "total": 0, "unread": 0, "pending": 0,
            "delivered": 0, "failed": 0,
        })

    def test_missing_notification_read_returns_404(self):
        self.assertEqual(
            self.client.post("/api/notifications/not-real/read").status_code,
            404,
        )


if __name__ == "__main__":
    unittest.main()
