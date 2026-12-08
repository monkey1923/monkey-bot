import unittest
from unittest.mock import Mock

from scripts.run_host_agent import (
    assigned_avd_names,
    managed_avd_capacity_ceiling,
    select_managed_avds,
    system_image_is_installed,
)


class RunHostAgentTests(unittest.TestCase):
    def test_reads_all_persistent_avd_reservations(self):
        registry = Mock()
        registry.snapshot.return_value = [
            {"instance_id": "instance-a", "avd_name": "monkeybot_0001", "assigned_at": 1},
            {"instance_id": "instance-b", "avd_name": "monkeybot_0003", "assigned_at": 2},
        ]
        self.assertEqual(assigned_avd_names(registry), {"monkeybot_0001", "monkeybot_0003"})

    def test_rejects_corrupt_registry_rows(self):
        registry = Mock()
        registry.snapshot.return_value = [{"instance_id": "instance-a"}]
        with self.assertRaises(ValueError):
            assigned_avd_names(registry)

    def test_pool_selection_excludes_personal_avds_and_preserves_assignments(self):
        self.assertEqual(
            select_managed_avds(
                ["personal_phone", "monkeybot_0001", "monkeybot_0002", "monkeybot_0003"],
                {"monkeybot_0003"}, 1,
            ),
            ["monkeybot_0003"],
        )

    def test_pool_selection_expands_for_assigned_devices(self):
        self.assertEqual(
            select_managed_avds(["monkeybot_0001", "monkeybot_0002"],
                                {"monkeybot_0001", "monkeybot_0002"}, 1),
            ["monkeybot_0001", "monkeybot_0002"],
        )

    def test_pool_selection_rejects_missing_or_unmanaged_assignment(self):
        for assigned in ({"monkeybot_missing"}, {"personal_phone"}):
            with self.subTest(assigned=assigned), self.assertRaises(ValueError):
                select_managed_avds(["monkeybot_0001"], assigned, 1)

    def test_default_pool_uses_all_managed_devices_only(self):
        installed = ["personal_phone", "monkeybot_0001", "monkeybot_0002"]
        managed_count = len([name for name in installed if name.startswith("monkeybot_")])
        self.assertEqual(
            select_managed_avds(installed, set(), managed_count),
            ["monkeybot_0001", "monkeybot_0002"],
        )

    def test_capacity_never_counts_personal_avds(self):
        # Resource probe sees all installed AVDs, but this host agent owns only 2.
        self.assertEqual(managed_avd_capacity_ceiling(12, 2), 2)
        self.assertEqual(managed_avd_capacity_ceiling(1, 2), 1)

    def test_capacity_ceiling_rejects_negative_values(self):
        with self.assertRaises(ValueError):
            managed_avd_capacity_ceiling(2, -1)

    def test_system_image_check_reads_local_inventory_only(self):
        runner = Mock(return_value=Mock(
            stdout="Installed packages:\nPath | Version | Description | Location\n"
                   "system-images;android-35;google_apis;x86_64 | 2 | Android image | local\n"
        ))
        self.assertTrue(system_image_is_installed(
            "/sdk/sdkmanager", "system-images;android-35;google_apis;x86_64",
            runner=runner,
        ))
        runner.assert_called_once_with(
            ["/sdk/sdkmanager", "--list_installed"],
            capture_output=True, text=True, timeout=30, check=True,
        )

    def test_system_image_check_does_not_match_partial_package(self):
        runner = Mock(return_value=Mock(
            stdout="system-images;android-35;google_apis;x86 | 2 | Android image | local\n"
        ))
        self.assertFalse(system_image_is_installed(
            "/sdk/sdkmanager", "system-images;android-35;google_apis;x86_64",
            runner=runner,
        ))

    def test_system_image_check_requires_package_name(self):
        with self.assertRaises(ValueError):
            system_image_is_installed("/sdk/sdkmanager", " ")


if __name__ == "__main__":
    unittest.main()
