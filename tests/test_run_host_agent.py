import unittest
from unittest.mock import Mock

from scripts.run_host_agent import assigned_avd_names


class RunHostAgentTests(unittest.TestCase):
    def test_reads_all_persistent_avd_reservations(self):
        registry = Mock()
        registry.snapshot.return_value = [
            {"instance_id": "instance-a", "avd_name": "monkeybot_0001", "assigned_at": 1},
            {"instance_id": "instance-b", "avd_name": "monkeybot_0003", "assigned_at": 2},
        ]
        self.assertEqual(
            assigned_avd_names(registry),
            {"monkeybot_0001", "monkeybot_0003"},
        )

    def test_rejects_corrupt_registry_rows(self):
        registry = Mock()
        registry.snapshot.return_value = [{"instance_id": "instance-a"}]
        with self.assertRaises(ValueError):
            assigned_avd_names(registry)


if __name__ == "__main__":
    unittest.main()
