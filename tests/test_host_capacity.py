import unittest

from app.host_capacity import capacity_from_probe


class HostCapacityProbeTests(unittest.TestCase):
    def test_translates_probe_to_conservative_scheduler_limits(self):
        report = {
            "emulator_path": "/opt/android/emulator",
            "avds": ["avd-1"],
            "estimated_safe_guest_ceiling": 3,
            "planning_assumptions": {
                "cpu_bound": 4,
                "memory_per_guest_gb": 1.5,
                "disk_per_guest_gb": 4.0,
            },
        }
        capacity = capacity_from_probe("chromebook", "android", report)
        self.assertEqual(capacity.max_instances, 3)
        self.assertEqual(capacity.cpu_slots, 4)
        self.assertEqual(capacity.memory_mb, 3 * 1536)
        self.assertEqual(capacity.storage_mb, 3 * 4096)

    def test_missing_runtime_forces_zero_schedulable_capacity(self):
        report = {
            "emulator_path": None,
            "avds": [],
            "estimated_safe_guest_ceiling": 10,
            "planning_assumptions": {"cpu_bound": 8},
        }
        capacity = capacity_from_probe("phone", "android", report)
        self.assertEqual(capacity.max_instances, 0)
        self.assertEqual(capacity.cpu_slots, 0)
        self.assertEqual(capacity.memory_mb, 0)
        self.assertEqual(capacity.storage_mb, 0)


if __name__ == "__main__":
    unittest.main()
