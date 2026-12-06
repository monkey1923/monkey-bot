import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app
from app.provider_api import (
    _is_docker_android_provider, configure_providers_from_environment,
    provider_registry, register_provider,
)
from app.providers import ProviderCapabilities, ProviderError, ProviderInstance, SimulatedAndroidProvider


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


    def test_docker_android_provider_name_match_includes_default_and_context_hosts(self):
        self.assertTrue(_is_docker_android_provider("docker-android"))
        self.assertTrue(_is_docker_android_provider("docker-android-farm-east"))
        self.assertFalse(_is_docker_android_provider("simulated"))
        self.assertFalse(_is_docker_android_provider("docker-other"))

    def test_environment_registers_each_configured_docker_context_as_a_host(self):
        with patch.dict(os.environ, {
            "MONKEY_BOT_ENABLE_DOCKER_ANDROID": "1",
            "MONKEY_BOT_DOCKER_ANDROID_CONTEXTS": "farm-east,farm-west",
        }, clear=False):
            configure_providers_from_environment()
        self.assertEqual(provider_registry.names(), (
            "docker-android-farm-east", "docker-android-farm-west"
        ))
        for name in provider_registry.names():
            provider = provider_registry.get(name)
            self.assertEqual(provider.capabilities.maximum_instances, 4)

    def test_host_heartbeat_is_persisted_and_reported_fresh(self):
        class HostProvider(SimulatedAndroidProvider):
            name = "heartbeat-host"
            capabilities = ProviderCapabilities(True, True, False, 8)
        register_provider(HostProvider())
        response = self.client.post(
            "/api/provider-hosts/heartbeat",
            json={
                "provider_name": "heartbeat-host",
                "status": "online",
                "cpu_count": 16,
                "memory_total_mb": 65536,
                "memory_available_mb": 32768,
                "disk_total_mb": 1000000,
                "disk_available_mb": 700000,
                "kvm_available": True,
                "docker_available": True,
                "active_containers": 3,
                "details": {"architecture": "x86_64"},
            },
        )
        self.assertEqual(response.status_code, 200)
        reports = self.client.get("/api/provider-hosts").json()["hosts"]
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["provider_name"], "heartbeat-host")
        self.assertEqual(reports[0]["effective_status"], "online")
        self.assertTrue(reports[0]["fresh"])
        self.assertEqual(reports[0]["memory_available_mb"], 32768)
        self.assertTrue(reports[0]["kvm_available"])

    def test_future_dated_heartbeat_is_not_treated_as_fresh_or_healthy(self):
        class DockerHost:
            name = "docker-android-future"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def _managed_container_count(self):
                return 0
        register_provider(DockerHost())
        heartbeat = self.client.post(
            "/api/provider-hosts/heartbeat",
            json={
                "provider_name": "docker-android-future",
                "status": "online",
                "kvm_available": True,
                "docker_available": True,
                "memory_available_mb": 12000,
                "disk_available_mb": 40000,
            },
        )
        self.assertEqual(heartbeat.status_code, 200)
        with connect() as db:
            db.execute(
                "UPDATE provider_host_reports SET reported_at=? WHERE provider_name=?",
                ("2099-01-01T00:00:00+00:00", "docker-android-future"),
            )
        report = self.client.get("/api/provider-hosts").json()["hosts"][0]
        self.assertFalse(report["fresh"])
        self.assertEqual(report["effective_status"], "stale")
        host = self.client.get("/api/providers/capacity").json()["hosts"][0]
        self.assertFalse(host["heartbeat_healthy"])
        self.assertEqual(host["heartbeat_status"], "stale")
        self.assertIsNone(host["resource_limited_slot_estimate"])

    def test_host_heartbeat_rejects_impossible_resource_metrics(self):
        class HostProvider(SimulatedAndroidProvider):
            name = "bad-heartbeat-host"
            capabilities = ProviderCapabilities(True, True, False, 8)
        register_provider(HostProvider())
        response = self.client.post(
            "/api/provider-hosts/heartbeat",
            json={
                "provider_name": "bad-heartbeat-host",
                "memory_total_mb": 1000,
                "memory_available_mb": 2000,
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_provider_capacity_reports_independent_host_slots(self):
        class CapacityProvider(SimulatedAndroidProvider):
            name = "capacity-host"
            capabilities = ProviderCapabilities(True, True, False, 6)
        register_provider(CapacityProvider())
        response = self.client.get("/api/providers/capacity")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["fleet_target"], 500)
        self.assertEqual(data["fleet_registered"], 0)
        self.assertEqual(data["fleet_registered_slots_remaining"], 500)
        self.assertEqual(data["fleet_runtime_verified"], 0)
        self.assertEqual(data["fleet_rotation_ready"], 0)
        self.assertEqual(data["fleet_rotation_ready_slots_remaining"], 160)
        self.assertEqual(data["fleet_runtime_online_verified"], 0)
        self.assertEqual(data["initial_active_rotation_limit"], 160)
        created = self.client.post("/api/instances", json={"name": "planned-slot"})
        self.assertEqual(created.status_code, 201)
        updated = self.client.get("/api/providers/capacity").json()
        self.assertEqual(updated["fleet_registered"], 1)
        self.assertEqual(updated["fleet_registered_slots_remaining"], 499)
        self.assertEqual(updated["fleet_runtime_verified"], 0)
        self.assertEqual(data["hosts"][0]["available_slots"], 6)
        self.assertFalse(data["safe_active_capacity_verified"])
        self.assertIn("measured host capacity", data["capacity_note"])
        self.assertIsNone(data["hosts"][0]["safe_concurrency_estimate"])
        self.assertFalse(data["hosts"][0]["capacity_benchmarked"])
        self.assertEqual(data["active_emulators_reported_running"], 0)
        self.assertEqual(data["rotation_tasks_reserved"], 0)

    def test_capacity_estimate_uses_fresh_host_memory_disk_and_provider_limit(self):
        class DockerHost(SimulatedAndroidProvider):
            name = "docker-android-capacity"
            capabilities = ProviderCapabilities(True, True, False, 8)
            def _managed_container_count(self):
                return 1
        register_provider(DockerHost())
        heartbeat = self.client.post(
            "/api/provider-hosts/heartbeat",
            json={
                "provider_name": "docker-android-capacity",
                "status": "online",
                "cpu_count": 8,
                "memory_total_mb": 16384,
                "memory_available_mb": 7000,
                "disk_total_mb": 100000,
                "disk_available_mb": 17000,
                "kvm_available": True,
                "docker_available": True,
                "active_containers": 1,
            },
        )
        self.assertEqual(heartbeat.status_code, 200)
        response = self.client.get("/api/providers/capacity")
        self.assertEqual(response.status_code, 200)
        host = response.json()["hosts"][0]
        self.assertEqual(host["resource_limited_slot_estimate"], 2)
        self.assertEqual(host["memory_mb_per_instance_assumption"], 3072)
        self.assertEqual(host["disk_mb_per_instance_assumption"], 8192)
        self.assertIsNone(host["safe_concurrency_estimate"])
        self.assertFalse(host["capacity_benchmarked"])
        self.assertEqual(response.json()["estimated_resource_limited_slots"], 2)

    def test_capacity_estimate_is_unavailable_for_stale_or_degraded_hosts(self):
        class DockerHost(SimulatedAndroidProvider):
            name = "docker-android-unready"
            capabilities = ProviderCapabilities(True, True, False, 8)
            def _managed_container_count(self):
                return 0
        register_provider(DockerHost())
        self.client.post(
            "/api/provider-hosts/heartbeat",
            json={
                "provider_name": "docker-android-unready",
                "status": "degraded",
                "memory_available_mb": 12000,
                "disk_available_mb": 40000,
                "kvm_available": True,
                "docker_available": True,
            },
        )
        response = self.client.get("/api/providers/capacity")
        host = response.json()["hosts"][0]
        self.assertIsNone(host["resource_limited_slot_estimate"])
        self.assertFalse(host["heartbeat_healthy"])

    def test_capacity_marks_default_docker_host_unhealthy_until_heartbeat(self):
        class DefaultDockerHost:
            name = "docker-android"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def _managed_container_count(self):
                return 0
        register_provider(DefaultDockerHost())
        host = self.client.get("/api/providers/capacity").json()["hosts"][0]
        self.assertEqual(host["heartbeat_status"], "missing")
        self.assertFalse(host["heartbeat_healthy"])
        self.assertIsNone(host["resource_limited_slot_estimate"])
        self.assertFalse(host["eligible_for_auto_placement"])

    def test_auto_provision_requires_heartbeat_for_default_docker_android_host(self):
        class DefaultDockerHost:
            name = "docker-android"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def _managed_container_count(self):
                return 0
        register_provider(DefaultDockerHost())
        instance = self.client.post(
            "/api/instances", json={"name": "default-docker-no-heartbeat"}
        ).json()
        response = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "auto"},
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("verified free provider capacity", response.json()["detail"])

    def test_auto_provision_chooses_least_loaded_real_host(self):
        class HostProvider:
            capabilities = ProviderCapabilities(True, True, False, 4)
            def __init__(self, name):
                self.name = name
                self.created = 0
            def provision(self, *, name, region=None, instance_id=None):
                self.created += 1
                return ProviderInstance(
                    provider=self.name, external_id=f"{self.name}-{self.created}",
                    state="stopped", region=region,
                )
            def start(self, external_id):
                raise AssertionError("not used")
            def stop(self, external_id):
                raise AssertionError("not used")
            def get_instance(self, external_id):
                raise AssertionError("not used")
        east = HostProvider("host-east")
        west = HostProvider("host-west")
        register_provider(east)
        register_provider(west)
        seeded = self.client.post("/api/instances", json={"name": "seed"}).json()
        seeded_response = self.client.post(
            f"/api/instances/{seeded['id']}/provision",
            json={"provider_name": "host-east"},
        )
        self.assertEqual(seeded_response.status_code, 200)
        target = self.client.post("/api/instances", json={"name": "auto-target"}).json()
        response = self.client.post(
            f"/api/instances/{target['id']}/provision",
            json={"provider_name": "auto"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["provider_name"], "host-west")
        self.assertEqual(west.created, 1)

    def test_capacity_api_marks_unreported_docker_host_ineligible(self):
        class DockerHost(SimulatedAndroidProvider):
            name = "docker-android-unreported"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def _managed_container_count(self):
                return 0
        register_provider(DockerHost())
        response = self.client.get("/api/providers/capacity")
        self.assertEqual(response.status_code, 200)
        host = response.json()["hosts"][0]
        self.assertEqual(host["heartbeat_status"], "missing")
        self.assertFalse(host["heartbeat_healthy"])
        self.assertFalse(host["eligible_for_auto_placement"])

    def test_auto_placement_rejects_docker_host_without_fresh_heartbeat(self):
        class DockerHost:
            name = "docker-android-east"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def _managed_container_count(self):
                return 0
            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(self.name, "external-1", "stopped", region=region)
            def start(self, external_id):
                raise AssertionError("not used")
            def stop(self, external_id):
                raise AssertionError("not used")
            def get_instance(self, external_id):
                raise AssertionError("not used")
        register_provider(DockerHost())
        instance = self.client.post("/api/instances", json={"name": "no-heartbeat"}).json()
        response = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "auto"},
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("No configured real emulator host", response.json()["detail"])

    def test_auto_placement_skips_degraded_docker_host_until_healthy_heartbeat(self):
        class DockerHost:
            name = "docker-android-east"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def _managed_container_count(self):
                return 0
            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(self.name, "external-1", "stopped", region=region)
            def start(self, external_id):
                raise AssertionError("not used")
            def stop(self, external_id):
                raise AssertionError("not used")
            def get_instance(self, external_id):
                raise AssertionError("not used")
        register_provider(DockerHost())
        heartbeat = {
            "provider_name": "docker-android-east",
            "status": "degraded",
            "kvm_available": False,
            "docker_available": True,
        }
        self.assertEqual(
            self.client.post("/api/provider-hosts/heartbeat", json=heartbeat).status_code,
            200,
        )
        instance = self.client.post("/api/instances", json={"name": "degraded-host"}).json()
        rejected = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "auto"},
        )
        self.assertEqual(rejected.status_code, 409)
        heartbeat.update({"status": "online", "kvm_available": True})
        self.assertEqual(
            self.client.post("/api/provider-hosts/heartbeat", json=heartbeat).status_code,
            200,
        )
        accepted = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "auto"},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()["provider_name"], "docker-android-east")

    def test_android_status_endpoint_reports_real_provider_runtime_state(self):
        class AndroidHost(SimulatedAndroidProvider):
            name = "android-runtime-host"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(
                    provider=self.name, external_id="real-android-test",
                    state="created", region=region, simulated=False,
                )
            def launch_app(self, external_id, package_name):
                self.launched = (external_id, package_name)
            def install_apk(self, external_id, apk_path):
                with open(apk_path, "rb") as uploaded:
                    self.installed_apk = (external_id, uploaded.read())
                return {"installed": True, "output": "Success"}
            def android_status(self, external_id):
                return {
                    "container_id": external_id,
                    "android_boot_completed": True,
                    "play_store_installed": True,
                    "ready": True,
                    "play_store_ready": True,
                    "game_ready": False,
                }
        register_provider(AndroidHost())
        instance = self.client.post("/api/instances", json={"name": "android-check"}).json()
        provisioned = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "android-runtime-host"},
        )
        self.assertEqual(provisioned.status_code, 200)
        response = self.client.get(f"/api/instances/{instance['id']}/android-status")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["android_boot_completed"])
        self.assertTrue(response.json()["play_store_installed"])
        self.assertTrue(response.json()["play_store_ready"])
        # Play Store presence is not evidence that Ant Legion is installed
        # or launchable; game readiness must remain independently false.
        self.assertFalse(response.json()["game_ready"])
        launch = self.client.post(
            f"/api/instances/{instance['id']}/launch-app",
            json={"package_name": "com.android.vending"},
        )
        self.assertEqual(launch.status_code, 200)
        self.assertTrue(launch.json()["launched"])
        self.assertEqual(provider_registry.get("android-runtime-host").launched,
                         ("real-android-test", "com.android.vending"))
        install = self.client.post(
            f"/api/instances/{instance['id']}/install-apk",
            files={"apk": ("ant-legion.apk", b"fake-apk-content", "application/vnd.android.package-archive")},
        )
        self.assertEqual(install.status_code, 200)
        self.assertTrue(install.json()["installed"])
        self.assertEqual(
            provider_registry.get("android-runtime-host").installed_apk,
            ("real-android-test", b"fake-apk-content"),
        )

    def test_recovery_review_requests_are_idempotent_and_never_restart(self):
        class RecoverableHost(SimulatedAndroidProvider):
            name = "recoverable-review-host"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(
                    provider=self.name, external_id="recoverable-review-emulator",
                    state="stopped", region=region, simulated=False,
                )
            def restart(self, external_id):
                raise AssertionError("review requests must never restart an instance")

        register_provider(RecoverableHost())
        instance = self.client.post(
            "/api/instances", json={"name": "review-only-recovery"}
        ).json()
        provisioned = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "recoverable-review-host"},
        )
        self.assertEqual(provisioned.status_code, 200)

        first = self.client.post(
            "/api/recovery/requests",
            json={"instance_id": instance["id"], "reason": "Runtime heartbeat stopped"},
        )
        self.assertEqual(first.status_code, 201)
        self.assertFalse(first.json()["duplicate"])
        self.assertFalse(first.json()["execution_started"])
        self.assertEqual(first.json()["status"], "pending")

        duplicate = self.client.post(
            "/api/recovery/requests",
            json={"instance_id": instance["id"], "reason": "Second report"},
        )
        self.assertEqual(duplicate.status_code, 201)
        self.assertTrue(duplicate.json()["duplicate"])
        self.assertEqual(duplicate.json()["id"], first.json()["id"])
        self.assertFalse(duplicate.json()["execution_started"])

        listed = self.client.get("/api/recovery/requests?status_filter=pending")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()), 1)
        self.assertEqual(listed.json()[0]["id"], first.json()["id"])

    def test_failed_recovery_attempts_are_capped_at_three(self):
        class FailingHost(SimulatedAndroidProvider):
            name = "failing-recovery-host"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(
                    provider=self.name, external_id="failing-emulator",
                    state="stopped", region=region, simulated=False,
                )
            def restart(self, external_id):
                raise ProviderError("temporary provider outage")

        register_provider(FailingHost())
        profile = self.client.post(
            "/api/instances", json={"name": "retry-ceiling"}
        ).json()
        provisioned = self.client.post(
            f"/api/instances/{profile['id']}/provision",
            json={"provider_name": "failing-recovery-host"},
        )
        self.assertEqual(provisioned.status_code, 200)
        request = self.client.post(
            "/api/recovery/requests",
            json={"instance_id": profile["id"], "reason": "Repeated runtime failure"},
        )
        self.assertEqual(request.status_code, 201)
        reviewed = self.client.patch(
            f"/api/recovery/requests/{request.json()['id']}",
            json={"status": "approved", "reviewed_by": "test operator"},
        )
        self.assertEqual(reviewed.status_code, 200)

        for _ in range(3):
            failed = self.client.post(f"/api/instances/{profile['id']}/recover")
            self.assertEqual(failed.status_code, 409)
            self.assertIn("temporary provider outage", failed.json()["detail"])

        limited = self.client.post(f"/api/instances/{profile['id']}/recover")
        self.assertEqual(limited.status_code, 429)
        self.assertIn("attempt limit", limited.json()["detail"])
        with connect() as db:
            stored = db.execute(
                "SELECT status,attempt_count FROM recovery_requests WHERE id=?",
                (request.json()["id"],),
            ).fetchone()
        self.assertEqual(stored["status"], "approved")
        self.assertEqual(stored["attempt_count"], 3)
        self.assertEqual(stored["last_error"], "Provider recovery failed (ProviderError).")
        summary = self.client.get("/api/recovery/summary")
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.json()["total"], 1)
        self.assertEqual(summary.json()["approved"], 1)
        self.assertEqual(summary.json()["failed"], 1)
        self.assertEqual(summary.json()["exhausted"], 1)
        self.assertEqual(summary.json()["attempts"], 3)
        attention = self.client.get("/api/recovery/attention")
        self.assertEqual(attention.status_code, 200)
        self.assertEqual(attention.json()["count"], 1)
        flagged = attention.json()["items"][0]
        self.assertEqual(flagged["instance_name"], "retry-ceiling")
        self.assertEqual(
            flagged["attention_reasons"],
            ["recovery_failed", "retry_limit_reached"],
        )
        self.assertEqual(flagged["provider_name"], "failing-recovery-host")
        history = self.client.get(
            f"/api/instances/{profile['id']}/recovery-history"
        )
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.json()["instance_name"], "retry-ceiling")
        self.assertEqual(history.json()["total_requests"], 1)
        self.assertEqual(history.json()["failed_requests"], 1)
        self.assertEqual(history.json()["exhausted_requests"], 1)
        self.assertEqual(history.json()["history"][0]["attempt_count"], 3)
        missing = self.client.get("/api/instances/not-a-real-id/recovery-history")
        self.assertEqual(missing.status_code, 404)

    def test_recover_skips_restart_when_android_is_already_healthy(self):
        class HealthyHost(SimulatedAndroidProvider):
            name = "healthy-recovery-host"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(
                    provider=self.name, external_id="healthy-emulator",
                    state="running", region=region, simulated=False,
                )
            def android_status(self, external_id):
                return {"android_boot_completed": True}
            def restart(self, external_id):
                raise AssertionError("healthy emulator must not be restarted")
        register_provider(HealthyHost())
        profile = self.client.post("/api/instances", json={"name": "healthy-recovery"}).json()
        provisioned = self.client.post(
            f"/api/instances/{profile['id']}/provision",
            json={"provider_name": "healthy-recovery-host"},
        )
        self.assertEqual(provisioned.status_code, 200)
        unreviewed = self.client.post(f"/api/instances/{profile['id']}/recover")
        self.assertEqual(unreviewed.status_code, 409)
        request = self.client.post(
            "/api/recovery/requests",
            json={"instance_id": profile["id"], "reason": "Health check recovery test"},
        )
        self.assertEqual(request.status_code, 201)
        approved = self.client.patch(
            f"/api/recovery/requests/{request.json()['id']}",
            json={"status": "approved", "reviewed_by": "test operator"},
        )
        self.assertEqual(approved.status_code, 200)
        response = self.client.post(f"/api/instances/{profile['id']}/recover")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["recovery_performed"])
        self.assertTrue(response.json()["android_boot_verified"])
        self.assertIn("already healthy", response.json()["message"])
        with connect() as db:
            completed = db.execute(
                "SELECT status,last_error FROM recovery_requests WHERE id=?",
                (request.json()["id"],),
            ).fetchone()
        self.assertEqual(completed["status"], "completed")
        self.assertIsNone(completed["last_error"])

    def test_verify_android_app_endpoint_reports_package_manager_result(self):
        class VerifyingHost(SimulatedAndroidProvider):
            name = "verifying-android-host"
            capabilities = ProviderCapabilities(True, True, False, 4)
            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(
                    provider=self.name, external_id="verify-android-test",
                    state="created", region=region, simulated=False,
                )
            def verify_app_installed(self, external_id, package_name):
                self.verified_package = (external_id, package_name)
                return {"package_name": package_name, "installed": True, "verified": True}

        register_provider(VerifyingHost())
        instance = self.client.post("/api/instances", json={"name": "verify-app"}).json()
        provisioned = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "verifying-android-host"},
        )
        self.assertEqual(provisioned.status_code, 200)
        response = self.client.post(
            f"/api/instances/{instance['id']}/verify-app",
            json={"package_name": "com.example.antlegion"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["verified"])
        self.assertEqual(
            provider_registry.get("verifying-android-host").verified_package,
            ("verify-android-test", "com.example.antlegion"),
        )

    def test_verify_android_app_rejects_simulated_resources(self):
        register_provider(SimulatedAndroidProvider())
        instance = self.client.post("/api/instances", json={"name": "simulated-verify"}).json()
        self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "simulated"},
        )
        response = self.client.post(
            f"/api/instances/{instance['id']}/verify-app",
            json={"package_name": "com.example.antlegion"},
        )
        self.assertEqual(response.status_code, 409)

    def test_apk_install_rejects_non_apk_upload(self):
        response = self.client.post(
            "/api/instances/not-used/install-apk",
            files={"apk": ("payload.txt", b"not an apk", "text/plain")},
        )
        self.assertEqual(response.status_code, 400)

    def test_launch_app_rejects_malformed_package_name(self):
        response = self.client.post(
            "/api/instances/unused/launch-app",
            json={"package_name": "bad; package"},
        )
        self.assertEqual(response.status_code, 422)

    def test_android_status_endpoint_rejects_simulated_provider_resources(self):
        register_provider(SimulatedAndroidProvider())
        instance = self.client.post("/api/instances", json={"name": "fake-android"}).json()
        provisioned = self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "simulated"},
        )
        self.assertEqual(provisioned.status_code, 200)
        response = self.client.get(f"/api/instances/{instance['id']}/android-status")
        self.assertEqual(response.status_code, 409)

    def test_host_status_reports_no_configured_host_without_inventing_capacity(self):
        response = self.client.get("/api/provider-host-status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["hosts"], [])
        self.assertIn("No host diagnostics", response.json()["message"])

    def test_host_status_uses_provider_live_preflight_report(self):
        class HostStatusProvider(SimulatedAndroidProvider):
            name = "host-status-test"

            def host_status(self):
                return {
                    "provider": self.name,
                    "docker_available": True,
                    "kvm_accessible": True,
                    "single_emulator_preflight_passed": True,
                    "blockers": [],
                    "capacity_note": "One-emulator preflight only.",
                }

        register_provider(HostStatusProvider())
        response = self.client.get("/api/provider-host-status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["hosts"]), 1)
        self.assertTrue(
            response.json()["hosts"][0]["single_emulator_preflight_passed"]
        )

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


    def test_batch_provisioning_is_bounded_and_reports_each_instance(self):
        class BatchTestProvider(SimulatedAndroidProvider):
            name = "batch-test"
            capabilities = ProviderCapabilities(
                persistent_instances=True, start_stop=True, snapshots=False,
                maximum_instances=5,
            )

        register_provider(BatchTestProvider())
        instances = [
            self.client.post("/api/instances", json={"name": f"batch-{n}"}).json()
            for n in range(2)
        ]
        response = self.client.post(
            "/api/instances/provision-batch",
            json={
                "instance_ids": [item["id"] for item in instances],
                "provider_name": "batch-test",
            },
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["requested"], 2)
        self.assertEqual(body["succeeded"], 2)
        self.assertEqual(body["failed"], 0)
        self.assertEqual(body["batch_limit"], 5)
        self.assertTrue(all(item["ok"] for item in body["results"]))

    def test_batch_provisioning_rejects_more_than_five_instances(self):
        response = self.client.post(
            "/api/instances/provision-batch",
            json={
                "instance_ids": [f"instance-{n}" for n in range(6)],
                "provider_name": "simulated",
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_batch_provisioning_rejects_duplicate_instance_ids(self):
        response = self.client.post(
            "/api/instances/provision-batch",
            json={
                "instance_ids": ["same", "same"],
                "provider_name": "simulated",
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_batch_provisioning_enforces_provider_capacity_before_creating(self):
        class OneSlotProvider(SimulatedAndroidProvider):
            name = "one-slot"
            capabilities = ProviderCapabilities(
                persistent_instances=True, start_stop=True, snapshots=False,
                maximum_instances=1,
            )

        register_provider(OneSlotProvider())
        instances = [
            self.client.post("/api/instances", json={"name": f"capacity-{n}"}).json()
            for n in range(2)
        ]
        response = self.client.post(
            "/api/instances/provision-batch",
            json={
                "instance_ids": [item["id"] for item in instances],
                "provider_name": "one-slot",
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("maximum instance capacity", response.json()["detail"])
        self.assertIsNone(
            self.client.get(
                f"/api/instances/{instances[0]['id']}/provider-status"
            ).json().get("external_id")
        )


    def test_provider_resource_list_separates_created_resources_from_profiles(self):
        register_provider(SimulatedAndroidProvider())
        instance = self.client.post(
            "/api/instances", json={"name": "resource-list-test"}
        ).json()
        self.client.post(
            f"/api/instances/{instance['id']}/provision",
            json={"provider_name": "simulated"},
        )
        response = self.client.get("/api/provider-resources")
        self.assertEqual(response.status_code, 200)
        resources = response.json()["resources"]
        self.assertEqual(len(resources), 1)
        self.assertEqual(resources[0]["instance_id"], instance["id"])
        self.assertEqual(resources[0]["provider_name"], "simulated")
        self.assertTrue(resources[0]["simulated"])

    def test_real_emulator_provisioning_enforces_global_500_fleet_limit(self):
        class LargeCapacityProvider:
            name = "large-host"
            capabilities = ProviderCapabilities(True, True, False, 600)
            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(
                    provider=self.name, external_id="unexpected-new-resource",
                    state="stopped", region=region,
                )
            def start(self, external_id):
                raise AssertionError("not used")
            def stop(self, external_id):
                raise AssertionError("not used")
            def get_instance(self, external_id):
                raise AssertionError("not used")

        register_provider(LargeCapacityProvider())
        with connect() as db:
            db.executemany(
                """INSERT INTO android_instances
                   (id,name,status,provider,created_at,updated_at)
                   VALUES(?,?,'offline','large-host','now','now')""",
                [(f"existing-{n}", f"existing-{n}") for n in range(500)],
            )
            db.executemany(
                """INSERT INTO provider_resources
                   (instance_id,provider_name,external_id,provider_state,
                    simulated,created_at,updated_at)
                   VALUES(?,'large-host',?,'stopped',0,'now','now')""",
                [(f"existing-{n}", f"resource-{n}") for n in range(500)],
            )
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,created_at,updated_at)
                   VALUES('one-too-many','one-too-many','planned','now','now')"""
            )
        response = self.client.post(
            "/api/instances/one-too-many/provision",
            json={"provider_name": "large-host"},
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("fleet limit", response.json()["detail"])
        self.assertEqual(
            self.client.get("/api/instances/one-too-many/provider-status").json()["status"],
            "planned",
        )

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
