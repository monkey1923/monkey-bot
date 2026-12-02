import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app
from app.provider_api import provider_registry, register_provider
from app.providers import SimulatedAndroidProvider


class ProviderLifecycleApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["MONKEY_BOT_DB"] = str(Path(self.temp.name) / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        provider_registry._providers.clear()
        self.context = TestClient(
            app, headers={"Authorization": "Bearer test-only-token"}
        )
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        provider_registry._providers.clear()
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def test_no_provider_is_reported_as_unavailable_not_as_working_capacity(self):
        instance = self.client.post(
            "/api/instances", json={"name": "pool-test"}
        ).json()
        response = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "cloud"},
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.client.get("/api/providers").json(), {"providers": []})

    def test_simulated_provider_lifecycle_is_explicitly_marked_fake(self):
        register_provider(SimulatedAndroidProvider())
        instance = self.client.post(
            "/api/instances", json={"name": "pool-test"}
        ).json()

        providers = self.client.get("/api/providers").json()["providers"]
        self.assertEqual(providers[0]["name"], "simulated")
        self.assertFalse(providers[0]["persistent_instances"])
        self.assertEqual(providers[0]["maximum_instances"], 0)

        provisioned = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "simulated", "region": "test"},
        )
        self.assertEqual(provisioned.status_code, 200)
        self.assertEqual(provisioned.json()["simulated"], 1)

        started = self.client.post(f"/api/instances/{instance['id']}/start")
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json()["provider_state"], "running")
        self.assertEqual(started.json()["status"], "offline")
        self.assertIsNone(started.json()["runtime_seen_at"])

        stopped = self.client.post(f"/api/instances/{instance['id']}/stop")
        self.assertEqual(stopped.status_code, 200)
        self.assertEqual(stopped.json()["provider_state"], "stopped")
        self.assertEqual(stopped.json()["external_id"], provisioned.json()["external_id"])

    def test_lifecycle_routes_require_admin_authentication(self):
        response = TestClient(app).get("/api/providers")
        self.assertEqual(response.status_code, 503 if not os.getenv("MONKEY_BOT_API_TOKEN") else 401)


    def test_pool_endpoint_separates_records_from_real_android_capacity(self):
        register_provider(SimulatedAndroidProvider())
        instance = self.client.post(
            "/api/instances", json={"name": "pool-test"}
        ).json()
        self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "simulated"},
        )
        pool = self.client.get("/api/instance-pool")
        self.assertEqual(pool.status_code, 200)
        self.assertEqual(pool.json()["registered"], 1)
        self.assertEqual(pool.json()["registered_capacity"], 500)
        self.assertEqual(pool.json()["rotation_target"], 160)
        self.assertEqual(pool.json()["provider_backed"], 0)
        self.assertEqual(pool.json()["rotation_ready"], 0)
        self.assertEqual(pool.json()["simulated"], 1)

    def test_live_screen_endpoints_reject_simulated_android_instances(self):
        register_provider(SimulatedAndroidProvider())
        instance = self.client.post(
            "/api/instances", json={"name": "screen-safety-test"}
        ).json()
        provisioned = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "simulated"},
        )
        self.assertEqual(provisioned.status_code, 200)
        self.client.post(f"/api/instances/{instance['id']}/start")

        screenshot = self.client.get(
            f"/api/instances/{instance['id']}/screenshot"
        )
        ui_text = self.client.get(
            f"/api/instances/{instance['id']}/ui-text"
        )
        self.assertEqual(screenshot.status_code, 409)
        self.assertIn("Simulated instances", screenshot.json()["detail"])
        self.assertEqual(ui_text.status_code, 409)
        self.assertIn("Simulated instances", ui_text.json()["detail"])

    def test_live_screen_endpoints_require_admin_authentication(self):
        unauthenticated = TestClient(app)
        for endpoint in (
            "/api/instances/nonexistent/screenshot",
            "/api/instances/nonexistent/ui-text",
        ):
            response = unauthenticated.get(endpoint)
            self.assertEqual(response.status_code, 401)

    def test_instance_registry_rejects_more_than_500_records(self):
        with connect() as db:
            db.executemany(
                """INSERT INTO android_instances
                   (id,name,status,created_at,updated_at)
                   VALUES(?,?,'planned','now','now')""",
                [(f"pool-{number:03d}", f"pool-{number:03d}")
                 for number in range(500)],
            )
        response = self.client.post(
            "/api/instances", json={"name": "instance-501"}
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("500 maximum", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
