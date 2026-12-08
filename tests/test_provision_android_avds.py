import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import provision_android_avds


class ProvisionAndroidAvdsCliTests(unittest.TestCase):
    def _run(self, argv):
        output = io.StringIO()
        with patch.object(sys, "argv", ["provision_android_avds.py", *argv]), \
             contextlib.redirect_stdout(output):
            code = provision_android_avds.main()
        return code, json.loads(output.getvalue())

    def test_missing_sdk_tools_fails_with_actionable_blockers(self):
        with patch.object(provision_android_avds, "_tool", side_effect=[None, None]):
            code, report = self._run(["--system-image", "system-images;android-35;google_apis;x86_64"])
        self.assertEqual(code, 2)
        self.assertIn("avdmanager not found", report["blockers"])
        self.assertIn("emulator not found", report["blockers"])

    def test_creates_pool_and_reports_created_avds(self):
        runner_result = Mock(stdout="personal_phone\nmonkeybot_0001\n")
        with patch.object(provision_android_avds, "_tool", side_effect=["/sdk/avdmanager", "/sdk/emulator"]), \
             patch.object(provision_android_avds.subprocess, "run", return_value=runner_result), \
             patch.object(provision_android_avds.AvdProvisioner, "ensure_pool", return_value=[
                 "monkeybot_0001", "monkeybot_0002"
             ]) as ensure:
            code, report = self._run([
                "--sdk-root", "/sdk",
                "--system-image", "system-images;android-35;google_apis;x86_64",
                "--count", "2",
                "--assigned", "monkeybot_0001",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(report["created"], ["monkeybot_0002"])
        self.assertEqual(report["managed_pool"], ["monkeybot_0001", "monkeybot_0002"])
        ensure.assert_called_once()

    def test_negative_count_is_rejected(self):
        with patch.object(provision_android_avds, "_tool") as tool:
            with self.assertRaises(SystemExit):
                self._run(["--system-image", "image", "--count", "-1"])
        tool.assert_not_called()


if __name__ == "__main__":
    unittest.main()
