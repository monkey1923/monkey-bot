import tempfile
import unittest
from pathlib import Path

from app.collection_tile_guard import CollectionTileGuard


class CollectionTileGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.guard = CollectionTileGuard(Path(self.tmp.name) / "tiles.sqlite")
    def tearDown(self):
        self.tmp.cleanup()

    def reserve(self, nest="nest-a", march="march-a", tile="tile-10", occupancy="clear"):
        return self.guard.reserve("S507", tile, nest, march, occupancy)

    def test_blocks_tile_already_reserved_by_another_march(self):
        self.assertTrue(self.reserve()[0])
        ok, reason = self.reserve("nest-b", "march-b")
        self.assertFalse(ok)
        self.assertIn("already reserved", reason)

    def test_unknown_or_occupied_tile_fails_closed(self):
        for status in ("unknown", "occupied"):
            ok, _ = self.reserve(march="march-" + status, tile="tile-" + status,
                                 occupancy=status)
            self.assertFalse(ok)

    def test_same_march_reservation_is_idempotent(self):
        self.assertTrue(self.reserve()[0])
        self.assertTrue(self.reserve()[0])
        self.assertEqual(len(self.guard.snapshot()), 1)

    def test_arrival_keeps_tile_blocked_until_confirmed_departure(self):
        self.assertTrue(self.reserve()[0])
        self.assertTrue(self.guard.mark_arrived("S507", "tile-10", "nest-a", "march-a"))
        self.assertEqual(self.guard.snapshot()[0].state, "occupied")
        self.assertFalse(self.guard.release("S507", "tile-10", "nest-a", "march-a",
                                            departure_or_cancel_confirmed=False))
        self.assertFalse(self.reserve("nest-b", "march-b")[0])
        self.assertTrue(self.guard.release("S507", "tile-10", "nest-a", "march-a",
                                           departure_or_cancel_confirmed=True))
        self.assertTrue(self.reserve("nest-b", "march-b")[0])

    def test_wrong_nest_cannot_release_reservation(self):
        self.assertTrue(self.reserve()[0])
        self.assertFalse(self.guard.release("S507", "tile-10", "nest-b", "march-a",
                                            departure_or_cancel_confirmed=True))

    def test_march_cannot_be_assigned_to_two_tiles(self):
        self.assertTrue(self.reserve()[0])
        ok, reason = self.reserve(tile="tile-11")
        self.assertFalse(ok)
        self.assertIn("already assigned", reason)


if __name__ == "__main__":
    unittest.main()
