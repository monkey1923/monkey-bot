import unittest
from datetime import datetime, timezone

from app.inventory_observation import InventoryObservation
from app.inventory_reader import parse_inventory_ocr
from app.showdown_policy import ShowdownQuest
from app.showdown_preflight import plan_showdown_preflight


NOW = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)


def bag(instance_id="nest-1", captured_at="2026-12-06T17:59:45+00:00",
        screen_id="bag.resource_speed", text="Food x1,000 4"):
    return InventoryObservation(
        instance_id=instance_id, captured_at=captured_at, screen_id=screen_id,
        snapshot=parse_inventory_ocr(text),
    )


def quest():
    return ShowdownQuest(
        quest_id="sd-1", label="Snail organs", points=120, kind="snail_organs",
        required_amount=360_000,
    )


class ShowdownPreflightTests(unittest.TestCase):
    def test_fresh_matching_bag_and_verified_quest_amount_is_ready(self):
        result = plan_showdown_preflight(
            "nest-1", quest(), bag(), observed_amount=360_000, now=NOW,
        )
        self.assertTrue(result.ready)
        self.assertEqual(result.decision.status, "eligible")

    def test_wrong_nest_stale_screen_and_ocr_warning_block(self):
        cases = [
            (bag(instance_id="nest-2"), "different nest"),
            (bag(captured_at="2026-12-06T17:58:00+00:00"), "stale"),
            (bag(screen_id="nest.home"), "Bag screen"),
            (bag(text="Unknown Mystery Token x5 3"), "warnings"),
        ]
        for observation, expected in cases:
            with self.subTest(expected=expected):
                result = plan_showdown_preflight(
                    "nest-1", quest(), observation, observed_amount=360_000, now=NOW,
                )
                self.assertFalse(result.ready)
                self.assertTrue(any(expected in reason for reason in result.blockers))

    def test_missing_quest_specific_amount_does_not_assume_inventory(self):
        result = plan_showdown_preflight(
            "nest-1", quest(), bag(), observed_amount=None, now=NOW,
        )
        self.assertFalse(result.ready)
        self.assertEqual(result.decision.status, "blocked")


if __name__ == "__main__":
    unittest.main()
