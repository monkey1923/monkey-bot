import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app
from app.provider_api import provider_registry, register_provider
from app.providers import ProviderCapabilities, ProviderInstance


class InputProvider:
    name = "input-test"
    capabilities = ProviderCapabilities(True, True, False, 2)

    def __init__(self):
        self.taps = []
        self.swipes = []
        self.state = "running"

    def provision(self, *, name, region=None, instance_id=None):
        return ProviderInstance(self.name, "android-1", "stopped")

    def start(self, external_id):
        return ProviderInstance(self.name, external_id, "running")

    def stop(self, external_id):
        return ProviderInstance(self.name, external_id, "stopped")

    def get_instance(self, external_id):
        return ProviderInstance(self.name, external_id, self.state)

    def display_metrics(self, external_id):
        return {"width": 1080, "height": 1920, "density_dpi": 420}

    def screenshot(self, external_id):
        import struct
        return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 1080, 1920)

    def read_ui_text(self, external_id):
        return [{"text": "Daily Rewards", "bounds": "[0,0][100,50]"}]

    def tap(self, external_id, x, y):
        self.taps.append((external_id, x, y))

    def swipe(self, external_id, x1, y1, x2, y2, duration_ms=400):
        self.swipes.append((external_id, x1, y1, x2, y2, duration_ms))


class ProviderInputApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        provider_registry._providers.clear()
        self.provider = InputProvider()
        register_provider(self.provider)
        self.context = TestClient(app, headers={"Authorization": "Bearer test-only-token"})
        self.client = self.context.__enter__()
        self.instance = self.client.post("/api/instances", json={"name": "input-test"}).json()
        provisioned = self.client.post(
            f"/api/instances/{self.instance['id']}/provision",
            json={"provider_name": self.provider.name},
        )
        self.assertEqual(provisioned.status_code, 200)
        self.client.post(f"/api/instances/{self.instance['id']}/start")
        current = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute(
                """UPDATE android_instances
                   SET status='online',runtime_seen_at=?,runtime_verified_at=?
                   WHERE id=?""",
                (current, current, self.instance["id"]),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id=?",
                (self.instance["id"],),
            )

    def tearDown(self):
        self.context.__exit__(None, None, None)
        provider_registry._providers.clear()
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def test_calibrated_tap_and_swipe_reach_provider(self):
        instance_id = self.instance["id"]
        tap = self.client.post(
            f"/api/instances/{instance_id}/input/tap",
            json={"x": 120, "y": 240},
        )
        swipe = self.client.post(
            f"/api/instances/{instance_id}/input/swipe",
            json={"x1": 10, "y1": 20, "x2": 300, "y2": 400, "duration_ms": 500},
        )
        self.assertEqual(tap.status_code, 200)
        self.assertEqual(swipe.status_code, 200)
        self.assertEqual(self.provider.taps, [("android-1", 120, 240)])
        self.assertEqual(self.provider.swipes, [("android-1", 10, 20, 300, 400, 500)])

    def test_input_rejects_coordinates_outside_actual_display(self):
        response = self.client.post(
            f"/api/instances/{self.instance['id']}/input/tap",
            json={"x": 1080, "y": 100},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.provider.taps, [])

    def test_input_rejects_provider_that_stopped_between_heartbeats(self):
        self.provider.state = "stopped"
        response = self.client.post(
            f"/api/instances/{self.instance['id']}/input/tap",
            json={"x": 100, "y": 100},
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.provider.taps, [])


    def test_screen_capture_rejects_stale_runtime_heartbeat(self):
        with connect() as db:
            db.execute(
                "UPDATE android_instances SET runtime_seen_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.instance["id"]),
            )
        response = self.client.get(
            f"/api/instances/{self.instance['id']}/screen-observation"
        )
        self.assertEqual(response.status_code, 409)

    def test_screen_capture_rejects_provider_stopped_since_heartbeat(self):
        self.provider.state = "stopped"
        response = self.client.get(
            f"/api/instances/{self.instance['id']}/ui-text"
        )
        self.assertEqual(response.status_code, 409)

    def test_verified_screen_observation_and_accessibility_text(self):
        instance_id = self.instance["id"]
        observation = self.client.get(f"/api/instances/{instance_id}/screen-observation")
        ui_text = self.client.get(f"/api/instances/{instance_id}/ui-text")
        self.assertEqual(observation.status_code, 200)
        self.assertEqual(observation.json()["width"], 1080)
        self.assertEqual(ui_text.status_code, 200)
        self.assertEqual(ui_text.json()["entries"][0]["text"], "Daily Rewards")

    def test_input_rejects_stale_android_heartbeat(self):
        with connect() as db:
            db.execute(
                "UPDATE android_instances SET runtime_seen_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", self.instance["id"]),
            )
        response = self.client.post(
            f"/api/instances/{self.instance['id']}/input/tap",
            json={"x": 100, "y": 100},
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.provider.taps, [])


if __name__ == "__main__":
    unittest.main()
