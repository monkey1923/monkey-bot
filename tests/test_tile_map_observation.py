import unittest
from datetime import datetime, timedelta, timezone

from app.tile_map_observation import parse_tile_map_ocr, tile_is_safely_clear


class TileMapObservationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.stamp = self.now.isoformat()

    def parse(self, text, stamp=None):
        return parse_tile_map_ocr(text, state_id="S507", instance_id="nest-a",
                                  captured_at=stamp or self.stamp)

    def test_explicit_clear_tile_can_pass_freshness_check(self):
        obs = self.parse("TILE 12_44 CLEAR")
        self.assertTrue(tile_is_safely_clear(obs, "12_44", now=self.now)[0])

    def test_occupied_and_incoming_marches_are_blocked(self):
        obs = self.parse("TILE 12_44 OCCUPIED\nTILE 12_45 INCOMING")
        self.assertFalse(tile_is_safely_clear(obs, "12_44", now=self.now)[0])
        self.assertFalse(tile_is_safely_clear(obs, "12_45", now=self.now)[0])

    def test_missing_or_unstructured_tile_is_not_clear(self):
        obs = self.parse("Resource tile 12_44 looks empty")
        self.assertFalse(tile_is_safely_clear(obs, "12_44", now=self.now)[0])


    def test_duplicate_tile_rows_become_unknown_and_cannot_authorize_collection(self):
        obs = self.parse("TILE 12_44 OCCUPIED\\nTILE 12_44 CLEAR")
        self.assertEqual(obs.tiles["12_44"].status, "unknown")
        self.assertFalse(tile_is_safely_clear(obs, "12_44", now=self.now)[0])

    def test_duplicate_clear_rows_also_remain_unknown(self):
        obs = self.parse("TILE 12_44 CLEAR\\nTILE 12_44 CLEAR")
        self.assertEqual(obs.tiles["12_44"].status, "unknown")
        self.assertFalse(tile_is_safely_clear(obs, "12_44", now=self.now)[0])

    def test_stale_and_timezone_naive_observations_are_blocked(self):
        stale = self.parse("TILE 12_44 CLEAR",
                           (self.now - timedelta(seconds=8)).isoformat())
        naive = self.parse("TILE 12_44 CLEAR", "2026-12-06T12:00:00")
        self.assertFalse(tile_is_safely_clear(stale, "12_44", now=self.now)[0])
        self.assertFalse(tile_is_safely_clear(naive, "12_44", now=self.now)[0])

    def test_unrelated_ui_text_is_ignored_not_interpreted(self):
        obs = self.parse("Alliance\nMarching\nTILE A-1 UNKNOWN")
        self.assertEqual(obs.tiles["A-1"].status, "unknown")
        self.assertFalse(tile_is_safely_clear(obs, "A-1", now=self.now)[0])


if __name__ == "__main__":
    unittest.main()
