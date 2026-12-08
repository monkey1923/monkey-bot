import contextlib
import io
import sys
import unittest
from unittest.mock import patch

from scripts import probe_android_host


class ProbeAndroidHostCliTests(unittest.TestCase):
    def _run(self, report):
        output = io.StringIO()
        with patch.object(sys, "argv", ["probe_android_host.py"]), \
             patch.object(probe_android_host, "probe_host", return_value=report), \
             contextlib.redirect_stdout(output):
            code = probe_android_host.main()
        return code, output.getvalue()

    def test_returns_success_only_when_runtime_is_ready(self):
        code, output = self._run({
            "runtime_ready": True,
            "emulator_path": "/sdk/emulator",
            "adb_path": "/sdk/platform-tools/adb",
            "avds": ["monkeybot_0001"],
            "readiness_blockers": [],
        })
        self.assertEqual(code, 0)
        self.assertIn('"runtime_ready": true', output)

    def test_returns_blocked_when_emulator_exists_but_kvm_or_resources_fail(self):
        code, output = self._run({
            "runtime_ready": False,
            "emulator_path": "/sdk/emulator",
            "adb_path": "/sdk/platform-tools/adb",
            "avds": ["monkeybot_0001"],
            "readiness_blockers": ["KVM is not accessible."],
        })
        self.assertEqual(code, 2)
        self.assertIn("KVM is not accessible.", output)

    def test_returns_blocked_when_runtime_tools_are_missing(self):
        code, _ = self._run({
            "runtime_ready": False,
            "emulator_path": None,
            "adb_path": None,
            "avds": [],
            "readiness_blockers": ["Android Emulator executable was not found."],
        })
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
