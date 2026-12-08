import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts.smoke_test_android_guest import run_smoke_test


PNG = b"\x89PNG\r\n\x1a\n" + b"test-image"


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class AndroidGuestSmokeTestTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.output = Path(self.tempdir.name) / "guest.png"
        self.adapter = Mock()
        self.adapter.is_booted.return_value = True

    def test_boots_checks_adb_screenshot_and_stops_guest(self):
        runner = Mock(return_value=subprocess.CompletedProcess(
            args=["adb"], returncode=0, stdout=PNG, stderr=b"",
        ))
        result = run_smoke_test(
            self.adapter, "Test_AVD", "/sdk/platform-tools/adb",
            "emulator-5554", self.output, runner=runner,
        )
        self.assertTrue(result["success"])
        self.assertTrue(result["android_booted"])
        self.assertEqual(self.output.read_bytes(), PNG)
        self.adapter.start.assert_called_once_with("monkeybot-host-smoke-test")
        self.adapter.stop.assert_called_once_with("monkeybot-host-smoke-test")
        runner.assert_called_once_with(
            ["/sdk/platform-tools/adb", "-s", "emulator-5554",
             "exec-out", "screencap", "-p"],
            capture_output=True, timeout=30, check=False,
        )

    def test_timeout_stops_guest_without_attempting_screenshot(self):
        clock = Clock()
        self.adapter.is_booted.return_value = False
        runner = Mock()
        with self.assertRaises(TimeoutError):
            run_smoke_test(
                self.adapter, "Test_AVD", "/sdk/platform-tools/adb",
                "emulator-5554", self.output, timeout_seconds=2,
                poll_seconds=1, runner=runner, clock=clock, sleep=clock.sleep,
            )
        self.adapter.stop.assert_called_once_with("monkeybot-host-smoke-test")
        runner.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_invalid_screenshot_stops_guest_and_does_not_write_file(self):
        runner = Mock(return_value=subprocess.CompletedProcess(
            args=["adb"], returncode=0, stdout=b"not-a-png", stderr=b"",
        ))
        with self.assertRaisesRegex(RuntimeError, "not a PNG"):
            run_smoke_test(
                self.adapter, "Test_AVD", "/sdk/platform-tools/adb",
                "emulator-5554", self.output, runner=runner,
            )
        self.adapter.stop.assert_called_once_with("monkeybot-host-smoke-test")
        self.assertFalse(self.output.exists())

    def test_adb_failure_stops_guest(self):
        runner = Mock(return_value=subprocess.CompletedProcess(
            args=["adb"], returncode=1, stdout=b"", stderr=b"offline",
        ))
        with self.assertRaisesRegex(RuntimeError, "ADB screenshot command failed"):
            run_smoke_test(
                self.adapter, "Test_AVD", "/sdk/platform-tools/adb",
                "emulator-5554", self.output, runner=runner,
            )
        self.adapter.stop.assert_called_once_with("monkeybot-host-smoke-test")

    def test_refuses_to_overwrite_screenshot_before_starting(self):
        self.output.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            run_smoke_test(
                self.adapter, "Test_AVD", "/sdk/platform-tools/adb",
                "emulator-5554", self.output,
            )
        self.adapter.start.assert_not_called()

    def test_invalid_serial_is_rejected_before_starting(self):
        with self.assertRaises(ValueError):
            run_smoke_test(
                self.adapter, "Test_AVD", "/sdk/platform-tools/adb",
                "phone-5554", self.output,
            )
        self.adapter.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
