import tempfile
import unittest
from pathlib import Path

from app.host_agent import HostAgent
from app.instance_scheduler import HostCapacity, InstanceScheduler
from app.runtime_worker import RuntimeWorker


class FakeAdapter:
    def __init__(self):
        self.running = set()
        self.stopped = []

    def start(self, instance_id):
        self.running.add(instance_id)

    def stop(self, instance_id):
        self.running.discard(instance_id)
        self.stopped.append(instance_id)

    def is_process_running(self, instance_id):
        return instance_id in self.running


class HostAgentTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.scheduler = InstanceScheduler(
            Path(self.tempdir.name) / "agent.sqlite3", active_limit=160, lease_seconds=30
        )
        self.scheduler.enqueue("nest-1", "android", 1, 512, 100)
        self.capacity = HostCapacity("host-1", "android", 8, 8192, 10000, 4)
        self.adapter = FakeAdapter()
        self.worker = RuntimeWorker(self.scheduler, self.adapter, "host-1", "android")
        self.agent = HostAgent(self.worker, lambda: self.capacity, poll_seconds=0.1)

    def test_agent_registers_host_and_dispatches_one_guest(self):
        result = self.agent.run_once()
        self.assertEqual(result["dispatch"]["state"], "running")
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["hosts"][0]["host_id"], "host-1")
        self.assertEqual(snapshot["states"]["running"], 1)

    def test_agent_rejects_capacity_for_another_host(self):
        self.agent.capacity_provider = lambda: HostCapacity(
            "wrong-host", "android", 8, 8192, 10000, 4
        )
        with self.assertRaises(ValueError):
            self.agent.run_once()

    def test_worker_renews_active_guest_lease(self):
        self.agent.run_once()
        self.assertEqual(self.worker.maintain_running()[0]["state"], "renewed")

    def test_worker_releases_guest_if_process_exits(self):
        self.agent.run_once()
        self.adapter.running.clear()
        self.assertEqual(self.worker.maintain_running()[0]["state"], "process_exited")
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_shutdown_stops_guest_and_releases_capacity(self):
        self.agent.run_once()
        self.assertEqual(self.worker.stop_all(), ["nest-1"])
        self.assertEqual(self.adapter.stopped, ["nest-1"])
        self.assertEqual(self.scheduler.snapshot()["states"]["stopped"], 1)


if __name__ == "__main__":
    unittest.main()
