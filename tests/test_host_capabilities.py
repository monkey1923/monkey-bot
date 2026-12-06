import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.host_capabilities import probe_host


class HostCapabilityTests(unittest.TestCase):
    @patch("app.host_capabilities.shutil.disk_usage")
    @patch("app.host_capabilities._memory_bytes", return_value=(8 * 1024**3, 6 * 1024**3))
    @patch("app.host_capabilities.os.cpu_count", return_value=8)
    @patch("app.host_capabilities.shutil.which", return_value="/fake/emulator")
    @patch("app.host_capabilities.subprocess.run")
    def test_reports_avd_and_resource_limited_estimate(
        self, run, which, cpu, memory, disk
    ):
        run.return_value = MagicMock(stdout="avd_one\navd_two\n")
        disk.return_value = MagicMock(free=20 * 1024**3)
        with tempfile.TemporaryDirectory() as temp:
            result = probe_host(temp, sdk_root=temp)
        self.assertEqual(result["avds"], ["avd_one", "avd_two"])
        self.assertEqual(result["estimated_safe_guest_ceiling"], 4)
        self.assertTrue(result["estimate_is_not_a_load_test"])

    @patch("app.host_capabilities.shutil.disk_usage")
    @patch("app.host_capabilities._memory_bytes", return_value=(None, None))
    @patch("app.host_capabilities.os.cpu_count", return_value=4)
    @patch("app.host_capabilities.shutil.which", return_value=None)
    def test_missing_runtime_reports_zero_capacity(self, which, cpu, memory, disk):
        disk.return_value = MagicMock(free=100 * 1024**3)
        with tempfile.TemporaryDirectory() as temp:
            result = probe_host(temp, sdk_root=temp)
        self.assertIsNone(result["emulator_path"])
        self.assertEqual(result["estimated_safe_guest_ceiling"], 0)
        self.assertEqual(result["avds"], [])


if __name__ == "__main__":
    unittest.main()
