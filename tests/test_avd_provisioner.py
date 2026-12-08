import subprocess
import unittest
from unittest.mock import Mock

from app.avd_provisioner import AvdProvisioner


class AvdProvisionerTests(unittest.TestCase):
    def setUp(self):
        self.runner = Mock()
        self.provisioner = AvdProvisioner(
            "/sdk/cmdline-tools/latest/bin/avdmanager",
            "system-images;android-35;google_apis;x86_64",
            "pixel_2", runner=self.runner,
        )

    def test_create_uses_argument_list_and_existing_system_image(self):
        self.provisioner.create("monkeybot_0001")
        args = self.runner.call_args
        self.assertEqual(args.args[0][:3], [
            "/sdk/cmdline-tools/latest/bin/avdmanager", "create", "avd"
        ])
        self.assertIn("system-images;android-35;google_apis;x86_64", args.args[0])
        self.assertEqual(args.kwargs["input"], "no\\n")
        self.assertNotIn("env", args.kwargs)

    def test_create_and_delete_use_configured_sdk_and_avd_environment(self):
        env = {"ANDROID_SDK_ROOT": "/opt/android-sdk", "ANDROID_AVD_HOME": "/data/avds"}
        provisioner = AvdProvisioner(
            "/opt/android-sdk/cmdline-tools/latest/bin/avdmanager",
            "system-images;android-35;google_apis;x86_64",
            "pixel_2", runner=self.runner, env=env,
        )
        provisioner.create("monkeybot_0001")
        self.assertEqual(self.runner.call_args.kwargs["env"], env)
        provisioner.delete("monkeybot_0001")
        self.assertEqual(self.runner.call_args.kwargs["env"], env)
        self.assertIn("delete", self.runner.call_args.args[0])

    def test_refuses_unmanaged_name_for_delete(self):
        with self.assertRaises(ValueError):
            self.provisioner.delete("personal_phone")
        self.runner.assert_not_called()

    def test_ensure_pool_creates_only_missing_bot_devices(self):
        result = self.provisioner.ensure_pool(3, ["personal_phone", "monkeybot_0001"])
        self.assertEqual(result, ["monkeybot_0001", "monkeybot_0002", "monkeybot_0003"])
        self.assertEqual(self.runner.call_count, 2)

    def test_pool_shrink_keeps_all_assigned_devices_visible(self):
        result = self.provisioner.ensure_pool(
            1,
            ["monkeybot_0001", "monkeybot_0002"],
            assigned_avds={"monkeybot_0002"},
        )
        self.assertEqual(result, ["monkeybot_0002"])
        self.runner.assert_not_called()

    def test_pool_rejects_missing_or_unmanaged_assigned_avds(self):
        for assigned in ({"monkeybot_missing"}, {"personal_phone"}):
            with self.subTest(assigned=assigned):
                with self.assertRaises(ValueError):
                    self.provisioner.ensure_pool(1, ["monkeybot_0001"], assigned)
        self.runner.assert_not_called()

    def test_prune_never_deletes_assigned_or_kept_devices(self):
        removed = self.provisioner.prune(
            ["monkeybot_0001", "monkeybot_0002", "personal_phone"],
            keep={"monkeybot_0001"}, assigned_avds={"monkeybot_0002"},
        )
        self.assertEqual(removed, [])
        self.runner.assert_not_called()

    def test_prune_deletes_only_unassigned_managed_devices(self):
        removed = self.provisioner.prune(
            ["monkeybot_0001", "monkeybot_0002"],
            keep={"monkeybot_0001"}, assigned_avds=set(),
        )
        self.assertEqual(removed, ["monkeybot_0002"])
        self.assertIn("delete", self.runner.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
