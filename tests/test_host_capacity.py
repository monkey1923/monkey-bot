import unittest

from app.host_capacity import capacity_from_probe


class HostCapacityProbeTests(unittest.TestCase):
    def ready_report(self):
        return {
            "runtime_ready": True,
            "emulator_path": "/opt/android/emulator",
            "adb_path": "/opt/android/platform-tools/adb",
            "avds": ["avd-1"],
            "kvm_accessible": True,
            "readiness_blockers": [],
            "estimated_safe_guest_ceiling": 3,
            "planning_assumptions": {
                "cpu_bound": 4,
                "memory_per_guest_gb": 1.5,
                "disk_per_guest_gb": 4.0,
            },
        }

    def test_translates_fully_ready_probe_to_conservative_scheduler_limits(self):
        capacity = capacity_from_probe("chromebook", "android", self.ready_report())
        self.assertEqual(capacity.max_instances, 3)
        self.assertEqual(capacity.cpu_slots, 4)
        self.assertEqual(capacity.memory_mb, 3 * 1536)
        self.assertEqual(capacity.storage_mb, 3 * 4096)

    def test_missing_runtime_forces_zero_schedulable_capacity(self):
        report = self.ready_report()
        report.update({"emulator_path": None, "avds": [], "estimated_safe_guest_ceiling": 10})
        capacity = capacity_from_probe("phone", "android", report)
        self.assertEqual(capacity.max_instances, 0)
        self.assertEqual(capacity.cpu_slots, 0)
        self.assertEqual(capacity.memory_mb, 0)
        self.assertEqual(capacity.storage_mb, 0)

    def test_missing_adb_forces_zero_capacity_even_when_estimate_is_positive(self):
        report = self.ready_report()
        report["adb_path"] = None
        capacity = capacity_from_probe("host-no-adb", "android", report)
        self.assertEqual(capacity.max_instances, 0)
        self.assertEqual(capacity.cpu_slots, 0)

    def test_inaccessible_kvm_forces_zero_capacity(self):
        report = self.ready_report()
        report["kvm_accessible"] = False
        report["runtime_ready"] = False
        report["readiness_blockers"] = ["KVM is not accessible"]
        capacity = capacity_from_probe("host-no-kvm", "android", report)
        self.assertEqual(capacity.max_instances, 0)
        self.assertEqual(capacity.memory_mb, 0)

    def test_missing_explicit_readiness_flag_fails_closed(self):
        report = self.ready_report()
        del report["runtime_ready"]
        capacity = capacity_from_probe("legacy-report", "android", report)
        self.assertEqual(capacity.max_instances, 0)


if __name__ == "__main__":
    unittest.main()
