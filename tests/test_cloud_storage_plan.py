import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.cloud_storage_plan import plan

class StoragePlanTests(unittest.TestCase):
    def test_new_target(self):
        with tempfile.TemporaryDirectory() as root:
            with patch("scripts.cloud_storage_plan.shutil.disk_usage") as usage:
                usage.return_value.free = 4096 * 1024 * 1024
                result = plan(root, "nest-1", 1024)
                self.assertTrue(result["ready_for_provisioning"])
                self.assertFalse(Path(result["target"]).exists())

    def test_existing_target(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "nest-1").mkdir()
            self.assertFalse(plan(root, "nest-1", 1, 0)["ready_for_provisioning"])

    def test_invalid_identifier(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                plan(root, "../escape", 1)

    def test_insufficient_space(self):
        with tempfile.TemporaryDirectory() as root:
            with patch("scripts.cloud_storage_plan.shutil.disk_usage") as usage:
                usage.return_value.free = 0
                self.assertFalse(plan(root, "nest-1", 1)["ready_for_provisioning"])

if __name__ == "__main__":
    unittest.main()
