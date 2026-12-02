import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts.report_emulator_host import collect_metrics, send_heartbeat


class EmulatorHostAgentTests(unittest.TestCase):
    @patch("scripts.report_emulator_host.shutil.disk_usage")
    @patch("scripts.report_emulator_host.Path.read_text")
    @patch("scripts.report_emulator_host.os.access", return_value=True)
    @patch("scripts.report_emulator_host.Path.exists", return_value=True)
    @patch("scripts.report_emulator_host.os.cpu_count", return_value=8)
    @patch("scripts.report_emulator_host._command")
    def test_collects_kvm_docker_and_resource_metrics(
        self, command, cpu_count, exists, access, read_text, disk_usage
    ):
        command.side_effect = [
            (True, "27.5.1"),
            (True, "container-a\ncontainer-b"),
        ]
        read_text.return_value = (
            "MemTotal:       32768000 kB\nMemAvailable:   16384000 kB\n"
        )
        disk_usage.return_value = SimpleNamespace(
            total=1000 * 1024 * 1024, free=600 * 1024 * 1024
        )
        payload = collect_metrics("docker-android-east")
        self.assertEqual(payload["provider_name"], "docker-android-east")
        self.assertEqual(payload["status"], "online")
        self.assertEqual(payload["cpu_count"], 8)
        self.assertEqual(payload["memory_total_mb"], 32000)
        self.assertEqual(payload["memory_available_mb"], 16000)
        self.assertEqual(payload["active_containers"], 2)
        self.assertTrue(payload["kvm_available"])
        self.assertTrue(payload["docker_available"])

    def test_heartbeat_rejects_non_https_remote_control_plane(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            send_heartbeat(
                "http://control.example.com", "test-token",
                {"provider_name": "docker-android-east"},
            )


if __name__ == "__main__":
    unittest.main()
