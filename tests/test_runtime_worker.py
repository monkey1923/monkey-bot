import tempfile
import unittest
from pathlib import Path

from app.instance_scheduler import HostCapacity, InstanceScheduler
from app.runtime_worker import RuntimeWorker


class FakeClock:
    def __init__(self):
        self.value = 1_800_000_000.0

    def __call__(self):
        return self.value


class FakeAdapter:
    def __init__(self, fail=False):
        self.started = []
        self.stopped = []
        self.fail = fail

    def start(self, instance_id):
        if self.fail:
            raise RuntimeError("simulated launch failure")
        self.started.append(instance_id)

    def stop(self, instance_id):
        self.stopped.append(instance_id)


class RuntimeWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.clock = FakeClock()
        self.scheduler = InstanceScheduler(
            Path(self.tempdir.name) / "runtime.sqlite3",
            active_limit=160,
            lease_seconds=30,
            clock=self.clock,
        )
        self.scheduler.register_host(
            HostCapacity("host-a", "android", 8, 8192, 10000, 8)
        )
        self.scheduler.enqueue("nest-a", "android", 1, 512, 100)

    def test_worker_launches_and_acknowledges_guest(self):
        adapter = FakeAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "running")
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)

    def test_worker_does_not_acknowledge_guest_before_android_boots(self):
        class BootTimeoutAdapter(FakeAdapter):
            def wait_until_booted(self, instance_id):
                return False

        adapter = BootTimeoutAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "launch_failed")
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_launch_failure_returns_profile_to_queue(self):
        adapter = FakeAdapter(fail=True)
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "launch_failed")
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_lease_lost_after_launch_stops_guest(self):
        class ExpiringAdapter(FakeAdapter):
            def start(inner_self, instance_id):
                super().start(instance_id)
                self.clock.value += 31

        adapter = ExpiringAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "lease_lost")
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)


if __name__ == "__main__":
    unittest.main()
