import tempfile
import unittest
from pathlib import Path

from app.avd_registry import AvdRegistry


class AvdRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.registry = AvdRegistry(Path(self.tempdir.name) / "avds.sqlite3")

    def test_assigns_unique_existing_avds_and_persists(self):
        self.assertEqual(self.registry.assign("nest-a", ["A", "B"]), "A")
        self.assertEqual(self.registry.assign("nest-b", ["A", "B"]), "B")
        reopened = AvdRegistry(Path(self.tempdir.name) / "avds.sqlite3")
        self.assertEqual(reopened.get("nest-a"), "A")

    def test_same_instance_keeps_assignment(self):
        self.assertEqual(self.registry.assign("nest-a", ["A", "B"]), "A")
        self.assertEqual(self.registry.assign("nest-a", ["A", "B"]), "A")

    def test_preferred_avd_collision_is_rejected(self):
        self.registry.assign("nest-a", ["A", "B"], "A")
        with self.assertRaises(RuntimeError):
            self.registry.assign("nest-b", ["A", "B"], "A")

    def test_exhausted_pool_is_explicit(self):
        self.registry.assign("nest-a", ["A"])
        with self.assertRaisesRegex(RuntimeError, "No unassigned"):
            self.registry.assign("nest-b", ["A"])

    def test_release_quarantines_avd(self):
        self.registry.assign("nest-a", ["A"])
        self.assertTrue(self.registry.release("nest-a"))
        self.assertIsNone(self.registry.get("nest-a"))
        reopened = AvdRegistry(Path(self.tempdir.name) / "avds.sqlite3")
        with self.assertRaises(RuntimeError):
            reopened.assign("nest-b", ["A"])
        self.assertEqual(reopened.assign("nest-b", ["A", "B"]), "B")


if __name__ == "__main__":
    unittest.main()
