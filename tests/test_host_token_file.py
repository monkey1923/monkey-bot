import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.run_host_agent import load_host_token


class HostTokenFileTests(unittest.TestCase):
    def test_reads_private_enrollment_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "host-token.env"
            path.write_text("MONKEY_BOT_HOST_TOKEN=secret-token-value\n", encoding="utf-8")
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            with patch.dict(os.environ, {"MONKEY_BOT_HOST_TOKEN_FILE": str(path)}, clear=True):
                self.assertEqual(load_host_token({}), "secret-token-value")

    def test_environment_token_takes_precedence(self):
        with patch.dict(os.environ, {"MONKEY_BOT_HOST_TOKEN": "environment-token"}, clear=True):
            self.assertEqual(load_host_token({}), "environment-token")

    def test_rejects_group_or_world_readable_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "host-token.env"
            path.write_text("MONKEY_BOT_HOST_TOKEN=secret-token-value\n", encoding="utf-8")
            path.chmod(0o640)
            with patch.dict(os.environ, {"MONKEY_BOT_HOST_TOKEN_FILE": str(path)}, clear=True):
                with self.assertRaisesRegex(ValueError, "permissions are too broad"):
                    load_host_token({})

    def test_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "actual.env"
            target.write_text("MONKEY_BOT_HOST_TOKEN=secret-token-value\n", encoding="utf-8")
            target.chmod(0o600)
            link = Path(directory) / "linked.env"
            link.symlink_to(target)
            with patch.dict(os.environ, {"MONKEY_BOT_HOST_TOKEN_FILE": str(link)}, clear=True):
                with self.assertRaisesRegex(ValueError, "symbolic link"):
                    load_host_token({})

    def test_configured_token_file_path_is_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "host-token.env"
            path.write_text("MONKEY_BOT_HOST_TOKEN=config-token\n", encoding="utf-8")
            path.chmod(0o600)
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(load_host_token({"host_token_file": str(path)}), "config-token")


if __name__ == "__main__":
    unittest.main()
