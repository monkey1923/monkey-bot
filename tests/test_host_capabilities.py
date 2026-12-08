import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.host_capabilities import probe_host


class HostCapabilityTests(unittest.TestCase):
    @patch("app.host_capabilities.shutil.disk_usage")
    @patch("app.host_capabilities._memory_bytes", return_value=(8 * 1024**3, 6 * 1024**3))
    @patch("app.host_capabilities.os.cpu_count", return_value=8)
    @patch("app.host_capabilities.shutil.which", side_effect=["/fake/emulator", "/fake/adb", "/fake/avdmanager", "/fake/sdkmanager", "/fake/java"])
    @patch("app.host_capabilities.subprocess.run")
    def test_reports_avd_and_resource_limited_estimate(
        self, run, which, cpu, memory, disk
    ):
        run.return_value = MagicMock(stdout="avd_one\navd_two\n")
        disk.return_value = MagicMock(free=20 * 1024**3)
        with tempfile.TemporaryDirectory() as temp:
            result = probe_host(temp, sdk_root=temp)
        self.assertEqual(result["avds"], ["avd_one", "avd_two"])
        self.assertEqual(result["adb_path"], "/fake/adb")
        self.assertEqual(result["avdmanager_path"], "/fake/avdmanager")
        self.assertEqual(result["sdkmanager_path"], "/fake/sdkmanager")
        self.assertEqual(result["java_path"], "/fake/java")
        self.assertTrue(result["avd_provisioning_toolchain_ready"])
        self.assertEqual(result["avd_provisioning_toolchain_blockers"], [])
        self.assertEqual(result["estimated_safe_guest_ceiling"], 4)
        self.assertTrue(result["estimate_is_not_a_load_test"])
        self.assertIn("runtime_ready", result)
        self.assertIn("hardware_acceleration_ready", result)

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
        self.assertFalse(result["runtime_ready"])
        self.assertIn("Android Debug Bridge (adb) was not found.", result["readiness_blockers"])


    @patch("app.host_capabilities.shutil.disk_usage")
    @patch("app.host_capabilities._memory_bytes", return_value=(8 * 1024**3, 512 * 1024**2))
    @patch("app.host_capabilities.os.cpu_count", return_value=4)
    @patch("app.host_capabilities.shutil.which", return_value=None)
    def test_reports_exact_memory_and_disk_blockers(self, which, cpu, memory, disk):
        disk.return_value = MagicMock(free=1 * 1024**3)
        with tempfile.TemporaryDirectory() as temp:
            result = probe_host(temp, sdk_root=temp)
        joined = " ".join(result["readiness_blockers"])
        self.assertIn("Insufficient available RAM", joined)
        self.assertIn("Insufficient free disk", joined)
        self.assertIn("No Android Virtual Devices", joined)
        self.assertIn("Android Emulator executable was not found", joined)
        self.assertIn("Android Debug Bridge (adb) was not found", joined)
        self.assertIn("Not ready:", result["readiness_summary"])

    def test_rejects_nonpositive_resource_assumptions(self):
        with self.assertRaises(ValueError):
            probe_host(memory_per_guest_gb=0)
        with self.assertRaises(ValueError):
            probe_host(disk_per_guest_gb=-1)


if __name__ == "__main__":
    unittest.main()
