import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.android_device import AndroidDeviceController

class AndroidDeviceControllerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.adb = Path(self.tempdir.name) / "adb"
        self.adb.write_text("#!/bin/sh\\nexit 0\\n", encoding="utf-8")
        self.device = AndroidDeviceController(lambda instance: "emulator-5554", self.adb)

    @patch("app.android_device.subprocess.run")
    def test_tap_is_scoped_to_configured_serial(self, run):
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        self.device.tap("nest-1", 120, 640)
        self.assertEqual(run.call_args.args[0], [str(self.adb), "-s", "emulator-5554", "shell", "input", "tap", "120", "640"])

    @patch("app.android_device.subprocess.run")
    def test_swipe_and_keyevent_use_argument_arrays(self, run):
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        self.device.swipe("nest-1", 1, 2, 300, 400, 450)
        self.assertEqual(run.call_args.args[0][-5:], ["1", "2", "300", "400", "450"])
        self.device.keyevent("nest-1", "KEYCODE_BACK")
        self.assertEqual(run.call_args.args[0][-1], "KEYCODE_BACK")

    def test_rejects_invalid_coordinates_and_keycodes(self):
        with self.assertRaises(ValueError): self.device.tap("nest-1", -1, 4)
        with self.assertRaises(ValueError): self.device.keyevent("nest-1", "KEYCODE_BACK;reboot")

    @patch("app.android_device.subprocess.run")
    def test_screenshot_returns_png_bytes(self, run):
        png = bytes([137,80,78,71,13,10,26,10]) + b"payload"
        run.return_value = MagicMock(returncode=0, stdout=png, stderr=b"")
        self.assertEqual(self.device.screenshot("nest-1"), png)

    def test_rejects_missing_or_invalid_serial(self):
        device = AndroidDeviceController(lambda instance: "", self.adb)
        with self.assertRaises(ValueError): device.tap("nest-1", 1, 2)

if __name__ == "__main__":
    unittest.main()
