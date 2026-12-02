import tempfile
import unittest
from pathlib import Path

from app.database import connect, initialize_database
from app.provider_service import ProviderLifecycleService
from app.providers import ProviderError, ProviderInstance, ProviderRegistry, SimulatedAndroidProvider
from app.instance_pool import PoolSnapshot


class ProviderLifecycleServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "monkey.sqlite3"
        initialize_database(self.db_path)
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,created_at,updated_at)
                   VALUES('instance-1','pool-001','planned','now','now')"""
            )
        self.provider = SimulatedAndroidProvider()
        registry = ProviderRegistry()
        registry.register(self.provider)
        self.service = ProviderLifecycleService(registry, self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_provision_start_stop_preserves_resource_and_never_claims_runtime(self):
        provisioned = self.service.provision("instance-1", "simulated", region="test")
        self.assertEqual(provisioned["provider_name"], "simulated")
        self.assertEqual(provisioned["provider_state"], "stopped")
        self.assertEqual(provisioned["status"], "offline")
        self.assertEqual(provisioned["simulated"], 1)

        started = self.service.start("instance-1")
        self.assertEqual(started["provider_state"], "running")
        self.assertEqual(started["status"], "offline")
        self.assertIsNone(started["runtime_seen_at"])

        snapshot = PoolSnapshot.from_instances([{
            "status": started["status"],
            "runtime_seen_at": started["runtime_seen_at"],
            "provider_instance_id": started["external_id"],
            "simulated": bool(started["simulated"]),
        }])
        self.assertEqual(snapshot.rotation_ready, 0)
        self.assertEqual(snapshot.provider_backed, 0)

        stopped = self.service.stop("instance-1")
        self.assertEqual(stopped["provider_state"], "stopped")
        self.assertEqual(stopped["status"], "offline")
        self.assertEqual(stopped["external_id"], provisioned["external_id"])

    def test_unknown_instance_and_unprovisioned_instance_are_rejected(self):
        with self.assertRaises(ProviderError):
            self.service.provision("missing", "simulated")
        with self.assertRaises(ProviderError):
            self.service.start("instance-1")

    def test_provider_capacity_reservation_blocks_an_extra_instance(self):
        from app.providers import ProviderCapabilities

        class SingleSlotProvider(SimulatedAndroidProvider):
            name = "single-slot"
            capabilities = ProviderCapabilities(persistent_instances=True, start_stop=True, snapshots=False, maximum_instances=1)

            def provision(self, *, name, region=None, instance_id=None):
                return ProviderInstance(provider=self.name, external_id='real-' + name, state='stopped', region=region, simulated=False)

        provider = SingleSlotProvider()
        self.service.registry.register(provider)
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,created_at,updated_at)
                   VALUES('instance-2','pool-002','planned','now','now')"""
            )

        self.service.provision("instance-1", "single-slot")
        with self.assertRaisesRegex(ProviderError, "reached its configured capacity"):
            self.service.provision("instance-2", "single-slot")

        with connect(self.db_path) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM provider_resources WHERE provider_name='single-slot'"
            ).fetchone()[0]
            second_status = db.execute(
                "SELECT status FROM android_instances WHERE id='instance-2'"
            ).fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(second_status, "planned")

    def test_failed_provision_keeps_capacity_reserved_until_reconciled(self):
        from app.providers import ProviderCapabilities

        class UncertainProvider(SimulatedAndroidProvider):
            name = "uncertain"
            capabilities = ProviderCapabilities(
                persistent_instances=True,
                start_stop=True,
                snapshots=False,
                maximum_instances=1,
            )

            def provision(self, *, name, region=None, instance_id=None):
                raise TimeoutError("provider response timed out")

        provider = UncertainProvider()
        self.service.registry.register(provider)
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,created_at,updated_at)
                   VALUES('instance-2','pool-002','planned','now','now')"""
            )

        with self.assertRaisesRegex(ProviderError, "failed to provision"):
            self.service.provision("instance-1", "uncertain")
        with self.assertRaisesRegex(ProviderError, "reached its configured capacity"):
            self.service.provision("instance-2", "uncertain")

        with connect(self.db_path) as db:
            first = db.execute(
                "SELECT status,provider FROM android_instances WHERE id='instance-1'"
            ).fetchone()
            second = db.execute(
                "SELECT status FROM android_instances WHERE id='instance-2'"
            ).fetchone()
        self.assertEqual(first["status"], "error")
        self.assertEqual(first["provider"], "uncertain")
        self.assertEqual(second["status"], "planned")

    def test_uncertain_failed_provision_cannot_be_retried_blindly(self):
        class FailingProvider(SimulatedAndroidProvider):
            name = "failing"

            def provision(self, *, name, region=None, instance_id=None):
                raise TimeoutError("unknown remote outcome")

        self.service.registry.register(FailingProvider())
        with self.assertRaises(ProviderError):
            self.service.provision("instance-1", "failing")
        with self.assertRaisesRegex(ProviderError, "cannot safely discover an uncertain resource"):
            self.service.provision("instance-1", "failing")
    def test_uncertain_timeout_with_no_discoverable_resource_keeps_capacity_reserved(self):
        from app.providers import ProviderCapabilities

        class UnrecoverableProvider(SimulatedAndroidProvider):
            name = "unrecoverable"
            capabilities = ProviderCapabilities(
                persistent_instances=True,
                start_stop=True,
                snapshots=False,
                maximum_instances=1,
            )

            def provision(self, *, name, region=None, instance_id=None):
                raise TimeoutError("remote create outcome unknown")

            def find_instance(self, instance_id):
                return None

        provider = UnrecoverableProvider()
        self.service.registry.register(provider)
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,created_at,updated_at)
                   VALUES('instance-2','pool-002','planned','now','now')"""
            )

        with self.assertRaisesRegex(ProviderError, "failed to provision"):
            self.service.provision("instance-1", "unrecoverable")
        with self.assertRaisesRegex(ProviderError, "No matching provider resource"):
            self.service.provision("instance-1", "unrecoverable")
        with self.assertRaisesRegex(ProviderError, "reached its configured capacity"):
            self.service.provision("instance-2", "unrecoverable")

        with connect(self.db_path) as db:
            first = db.execute(
                "SELECT status FROM android_instances WHERE id='instance-1'"
            ).fetchone()
            second = db.execute(
                "SELECT status FROM android_instances WHERE id='instance-2'"
            ).fetchone()
            resources = db.execute(
                "SELECT COUNT(*) FROM provider_resources WHERE provider_name='unrecoverable'"
            ).fetchone()[0]
        self.assertEqual(first["status"], "error")
        self.assertEqual(second["status"], "planned")
        self.assertEqual(resources, 0)

    def test_uncertain_timeout_recovers_verified_existing_provider_resource(self):
        class RecoverableProvider(SimulatedAndroidProvider):
            name = "recoverable"

            def provision(self, *, name, region=None, instance_id=None):
                raise TimeoutError("container created but response was lost")

            def find_instance(self, instance_id):
                return ProviderInstance(
                    provider=self.name,
                    external_id=f"docker-{instance_id}",
                    state="running",
                    region="local",
                    endpoint=f"docker://docker-{instance_id}",
                    simulated=False,
                )

        provider = RecoverableProvider()
        self.service.registry.register(provider)
        with self.assertRaises(ProviderError):
            self.service.provision("instance-1", "recoverable")

        recovered = self.service.provision("instance-1", "recoverable", region="local")
        self.assertEqual(recovered["external_id"], "docker-instance-1")
        self.assertEqual(recovered["provider_state"], "running")
        self.assertEqual(recovered["status"], "offline")

    def test_duplicate_provision_is_rejected(self):
        self.service.provision("instance-1", "simulated")
        with self.assertRaises(ProviderError):
            self.service.provision("instance-1", "simulated")


    def test_reconcile_refreshes_provider_state_without_falsely_verifying_android(self):
        self.service.provision("instance-1", "simulated")
        resource = self.service.get_status("instance-1")
        self.provider.start(resource["external_id"])
        result = self.service.reconcile()
        self.assertEqual(result["refreshed"], ["instance-1"])
        status = self.service.get_status("instance-1")
        self.assertEqual(status["provider_state"], "running")
        self.assertEqual(status["status"], "offline")
        self.assertIsNone(status["runtime_seen_at"])

        from datetime import datetime, timezone
        checked_in = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET runtime_seen_at=?,
                   runtime_verified_at=? WHERE id='instance-1'""",
                (checked_in, checked_in),
            )
        result = self.service.reconcile()
        self.assertEqual(result["count"], 1)
        self.assertEqual(self.service.get_status("instance-1")["status"], "online")

        self.provider.stop(resource["external_id"])
        self.service.reconcile()
        stopped = self.service.get_status("instance-1")
        self.assertEqual(stopped["provider_state"], "stopped")
        self.assertEqual(stopped["status"], "offline")
        self.assertIsNone(stopped["runtime_seen_at"])

    def test_reconcile_reports_provider_inspection_failures_without_mutating_state(self):
        class UnavailableProvider(SimulatedAndroidProvider):
            name = "unavailable"

            def get_instance(self, external_id):
                raise RuntimeError("provider API unavailable")

        provider = UnavailableProvider()
        registry = ProviderRegistry()
        registry.register(provider)
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO provider_resources
                   (instance_id,provider_name,external_id,provider_state,
                    simulated,created_at,updated_at)
                   VALUES('instance-1','unavailable','external-1','starting',
                          0,'now','now')"""
            )
        service = ProviderLifecycleService(registry, self.db_path)
        result = service.reconcile()
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["failure_count"], 1)
        self.assertEqual(result["failed"][0]["instance_id"], "instance-1")
        self.assertEqual(service.get_status("instance-1")["provider_state"], "starting")

    def test_failed_provision_requires_reconciliation_before_retry(self):
        class FailingProvider(SimulatedAndroidProvider):
            name = "failing"

            def provision(self, *, name, region=None, instance_id=None):
                raise RuntimeError("provider timeout")

        self.service.registry.register(FailingProvider())
        with self.assertRaises(ProviderError):
            self.service.provision("instance-1", "failing")
        self.assertEqual(self.service.get_status("instance-1")["status"], "error")
        with self.assertRaises(ProviderError):
            self.service.provision("instance-1", "failing")


if __name__ == "__main__":
    unittest.main()
