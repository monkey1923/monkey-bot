import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.docker_android_provider import _host_capacity_blockers


class EmulatorHostCapacityGuardTests(unittest.TestCase):
    @patch("app.docker_android_provider.shutil.disk_usage")
    @patch("app.docker_android_provider.Path.read_text")
    def test_accepts_minimum_memory_and_disk(self, read_text, disk_usage):
        read_text.return_value = "MemTotal: 16000000 kB\nMemAvailable: 4194304 kB\n"
        disk_usage.return_value = SimpleNamespace(free=20 * 1024**3)
        self.assertEqual(_host_capacity_blockers(), [])

    @patch("app.docker_android_provider.shutil.disk_usage")
    @patch("app.docker_android_provider.Path.read_text")
    def test_reports_low_memory_and_disk_together(self, read_text, disk_usage):
        read_text.return_value = "MemTotal: 4000000 kB\nMemAvailable: 800000 kB\n"
        disk_usage.return_value = SimpleNamespace(free=6 * 1024**3)
        blockers = _host_capacity_blockers()
        self.assertEqual(len(blockers), 2)
        self.assertIn("RAM", blockers[0])
        self.assertIn("disk space", blockers[1])

    @patch("app.docker_android_provider.shutil.disk_usage", side_effect=OSError("unavailable"))
    @patch("app.docker_android_provider.Path.read_text", side_effect=OSError("unavailable"))
    def test_fails_closed_when_host_resources_cannot_be_read(self, _read_text, _disk):
        blockers = _host_capacity_blockers()
        self.assertEqual(len(blockers), 2)
        self.assertIn("Unable to verify available host memory", blockers)
        self.assertIn("Unable to verify free disk space", blockers)


if __name__ == "__main__":
    unittest.main()
