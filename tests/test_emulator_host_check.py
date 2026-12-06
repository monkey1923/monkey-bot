import unittest
from unittest.mock import patch

from scripts.check_emulator_host import collect_diagnostics


class EmulatorHostDiagnosticsTests(unittest.TestCase):
    @patch("scripts.check_emulator_host._read_mem_available_mb", return_value=4096)
    @patch("scripts.check_emulator_host.shutil.disk_usage")
    @patch("scripts.check_emulator_host._find_sdk", return_value=None)
    @patch("scripts.check_emulator_host.shutil.which", return_value=None)
    @patch("scripts.check_emulator_host.platform.machine", return_value="x86_64")
    @patch("scripts.check_emulator_host.platform.system", return_value="Linux")
    def test_missing_sdk_and_tools_are_reported_without_side_effects(
        self, _system, _machine, _which, _sdk, disk, _memory
    ):
        disk.return_value.free = 50 * 1024 ** 3
        result = collect_diagnostics()
        self.assertFalse(result["hardware_accelerated_test_ready"])
        self.assertIsNone(result["android_sdk"])
        self.assertIn("Android Emulator executable was not found.", result["blockers_or_warnings"])
        self.assertEqual(result["safety"], "read_only_no_install_or_emulator_created")

    @patch("scripts.check_emulator_host._read_mem_available_mb", return_value=None)
    @patch("scripts.check_emulator_host.shutil.disk_usage")
    @patch("scripts.check_emulator_host._find_sdk", return_value=None)
    @patch("scripts.check_emulator_host.shutil.which", return_value=None)
    @patch("scripts.check_emulator_host.platform.machine", return_value="aarch64")
    @patch("scripts.check_emulator_host.platform.system", return_value="Linux")
    def test_non_x86_host_reports_acceleration_limitation(
        self, _system, _machine, _which, _sdk, disk, _memory
    ):
        disk.return_value.free = 100 * 1024 ** 3
        result = collect_diagnostics()
        self.assertIn(
            "The standard Android Emulator host acceleration path expects x86_64.",
            result["blockers_or_warnings"],
        )


if __name__ == "__main__":
    unittest.main()
