"""Syntax and fail-closed registration tests for host runtime entry points."""
import unittest
from pathlib import Path

from app.instance_scheduler import HostCapacity
from scripts.run_host_agent import register_blocked_host


class HostRuntimeScriptSyntaxTests(unittest.TestCase):
    def test_host_agent_entrypoint_compiles(self):
        source = Path("scripts/run_host_agent.py").read_text(encoding="utf-8")
        compile(source, "scripts/run_host_agent.py", "exec")

    def test_android_runtime_checker_compiles(self):
        source = Path("scripts/check_android_runtime.py").read_text(encoding="utf-8")
        compile(source, "scripts/check_android_runtime.py", "exec")

    def test_blocked_registration_zeros_every_schedulable_resource(self):
        class Scheduler:
            def __init__(self):
                self.registered = None

            def register_host(self, capacity):
                self.registered = capacity

        scheduler = Scheduler()
        ready_capacity = HostCapacity(
            "host-test", "android", 8, 8192, 20000, 4,
            readiness_status="ready",
        )
        register_blocked_host(scheduler, ready_capacity, "ADB self-check failed")
        blocked = scheduler.registered
        self.assertEqual(
            (blocked.cpu_slots, blocked.memory_mb, blocked.storage_mb, blocked.max_instances),
            (0, 0, 0, 0),
        )
        self.assertEqual(blocked.readiness_status, "blocked")
        self.assertIn("ADB self-check failed", blocked.readiness_blockers)

    def test_blocked_registration_preserves_probe_blockers_without_duplicates(self):
        class Scheduler:
            def register_host(self, capacity):
                self.registered = capacity

        scheduler = Scheduler()
        capacity = HostCapacity(
            "host-test", "android", 0, 0, 0, 0,
            readiness_status="blocked",
            readiness_blockers=("KVM is unavailable",),
        )
        register_blocked_host(scheduler, capacity, "KVM is unavailable")
        self.assertEqual(scheduler.registered.readiness_blockers, ("KVM is unavailable",))


if __name__ == "__main__":
    unittest.main()
