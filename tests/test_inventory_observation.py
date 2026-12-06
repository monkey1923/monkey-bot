import unittest
from unittest.mock import MagicMock

from app.inventory_observation import (
    InventoryObservationService, InventoryScreenError,
)
from app.screen_observer import ScreenMatch, ScreenObservation


class InventoryObservationServiceTests(unittest.TestCase):
    def test_parses_only_verified_bag_screen_and_preserves_capture_time(self):
        observer = MagicMock()
        observer.observe.return_value = ScreenObservation(
            instance_id="nest-7", captured_at="2026-12-06T12:00:00+00:00",
            width=1080, height=2400,
            text="Food x1,000 4,002\nMystery Token x5 12",
            match=ScreenMatch("bag.resource_speed", 1.0, ("Bag", "Resource")),
        )
        result = InventoryObservationService(observer).capture("nest-7")
        self.assertEqual(result.instance_id, "nest-7")
        self.assertEqual(result.captured_at, "2026-12-06T12:00:00+00:00")
        self.assertEqual(result.screen_id, "bag.resource_speed")
        self.assertEqual(result.snapshot.items[0].count, 4002)
        self.assertTrue(result.snapshot.warnings)

    def test_rejects_non_bag_screen_before_parsing(self):
        observer = MagicMock()
        observer.observe.return_value = ScreenObservation(
            instance_id="nest-7", captured_at="now", width=1, height=1,
            text="Food x1,000 4,002",
            match=ScreenMatch("nest.home", 1.0, ("Queen",)),
        )
        with self.assertRaisesRegex(InventoryScreenError, "expected Bag"):
            InventoryObservationService(observer).capture("nest-7")

    def test_rejects_unrecognized_screen(self):
        observer = MagicMock()
        observer.observe.return_value = ScreenObservation(
            instance_id="nest-7", captured_at="now", width=1, height=1,
            text="Food x1,000 4,002", match=None,
        )
        with self.assertRaisesRegex(InventoryScreenError, "unrecognized"):
            InventoryObservationService(observer).capture("nest-7")


if __name__ == "__main__":
    unittest.main()
