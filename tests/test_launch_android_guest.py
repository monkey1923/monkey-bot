import contextlib
import io
import json
import sys
import unittest
from unittest.mock import Mock, patch

from scripts import launch_android_guest


class LaunchAndroidGuestTests(unittest.TestCase):
    def run_cli(self, argv):
        output = io.StringIO()
        with patch.object(sys, "argv", ["launch_android_guest.py", *argv]), contextlib.redirect_stdout(output):
            code = launch_android_guest.main()
        return code, json.loads(output.getvalue())

    def test_missing_emulator_or_adb_blocks_launch(self):
        with patch.object(launch_android_guest, "_find_tool", side_effect=["/sdk/avdmanager", None, None]):
            code, result = self.run_cli(["--instance-id", "nest-1"])
        self.assertEqual(code, 2)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(len(result["blockers"]), 2)

    def test_missing_avd_requires_image_and_avdmanager(self):
        with patch.object(launch_android_guest, "_find_tool", side_effect=["/sdk/avdmanager", "/sdk/emulator", "/sdk/adb"]), \
             patch.object(launch_android_guest.Path, "is_file", return_value=False):
            code, result = self.run_cli(["--instance-id", "nest-1"])
        self.assertEqual(code, 2)
        self.assertIn("--system-image", result["blockers"][0])

    def test_launches_and_waits_for_boot_completion(self):
        adapter = Mock()
        adapter.wait_until_booted.return_value = True
        with patch.object(launch_android_guest, "_find_tool", side_effect=["/sdk/avdmanager", "/sdk/emulator", "/sdk/adb"]), \
             patch.object(launch_android_guest.Path, "is_file", return_value=True), \
             patch.object(launch_android_guest, "AndroidEmulatorAdapter", return_value=adapter):
            code, result = self.run_cli(["--instance-id", "nest-1", "--avd-name", "monkeybot_0007", "--console-port", "5560"])
        self.assertEqual(code, 0)
        self.assertEqual(result["state"], "booted")
        self.assertEqual(result["adb_serial"], "emulator-5560")
        adapter.start.assert_called_once_with("nest-1")
        adapter.wait_until_booted.assert_called_once()
        adapter.stop.assert_not_called()

    def test_boot_timeout_stops_guest(self):
        adapter = Mock()
        adapter.wait_until_booted.return_value = False
        with patch.object(launch_android_guest, "_find_tool", side_effect=["/sdk/avdmanager", "/sdk/emulator", "/sdk/adb"]), \
             patch.object(launch_android_guest.Path, "is_file", return_value=True), \
             patch.object(launch_android_guest, "AndroidEmulatorAdapter", return_value=adapter):
            code, result = self.run_cli(["--instance-id", "nest-1"])
        self.assertEqual(code, 3)
        self.assertEqual(result["state"], "boot_timeout")
        adapter.stop.assert_called_once_with("nest-1")

    def test_rejects_unmanaged_avd_name_before_tool_access(self):
        with patch.object(launch_android_guest, "_find_tool") as find_tool:
            with self.assertRaises(SystemExit):
                self.run_cli(["--instance-id", "nest-1", "--avd-name", "personal_phone"])
        find_tool.assert_not_called()


if __name__ == "__main__":
    unittest.main()
