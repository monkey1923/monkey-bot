import tempfile
import unittest
from pathlib import Path

from app.emulator_port_registry import EmulatorPortRegistry


class EmulatorPortRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.registry = EmulatorPortRegistry(Path(self.tmp.name) / "ports.sqlite",
                                             first_port=5554, last_port=5560)
    def tearDown(self):
        self.tmp.cleanup()

    def test_assigns_unique_even_ports_and_adb_serials(self):
        self.assertEqual(self.registry.assign("nest-a"), 5554)
        self.assertEqual(self.registry.serial("nest-a"), "emulator-5554")
        self.assertEqual(self.registry.assign("nest-b"), 5556)
        self.assertEqual(self.registry.assign("nest-c"), 5558)
        self.assertEqual(self.registry.assign("nest-d"), 5560)

    def test_assignment_is_stable(self):
        first = self.registry.assign("nest-a")
        self.assertEqual(self.registry.assign("nest-a"), first)

    def test_preferred_port_collision_is_rejected(self):
        self.registry.assign("nest-a", 5554)
        with self.assertRaisesRegex(RuntimeError, "already assigned"):
            self.registry.assign("nest-b", 5554)

    def test_invalid_ports_are_rejected(self):
        for port in (5555, 5552, 65536, True):
            with self.assertRaises(ValueError):
                self.registry.assign("nest-a", port)

    def test_exhaustion_and_release(self):
        for i in range(4):
            self.registry.assign(f"nest-{i}")
        with self.assertRaisesRegex(RuntimeError, "No emulator console ports"):
            self.registry.assign("nest-overflow")
        self.assertTrue(self.registry.release("nest-1"))
        self.assertEqual(self.registry.assign("nest-new"), 5556)


if __name__ == "__main__":
    unittest.main()
