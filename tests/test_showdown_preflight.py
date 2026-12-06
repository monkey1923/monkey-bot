import unittest
from datetime import datetime, timezone

from app.inventory_observation import InventoryObservation
from app.inventory_reader import parse_inventory_ocr
from app.showdown_policy import ShowdownQuest
from app.showdown_preflight import plan_showdown_cards, plan_showdown_fleet, plan_showdown_preflight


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

    def test_multi_card_adapter_returns_independent_read_only_results(self):
        text = "\n".join([
            "Quest: Snail organs", "Points: 120", "Type: snail_organs",
            "Required: 360,000", "Available: 360,000", "",
            "Quest: Mystery task", "Points: 140", "Type: unknown",
        ])
        results = plan_showdown_cards("nest-1", text, bag(), now=NOW)
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0].ready)
        self.assertEqual(results[0].preflight.decision.status, "eligible")
        self.assertFalse(results[1].ready)
        self.assertEqual(results[1].recognition_status, "needs_review")
        self.assertIsNone(results[1].preflight)

    def test_card_adapter_blocks_all_cards_when_bag_is_for_wrong_nest(self):
        text = "\n".join([
            "Quest: Snail organs", "Points: 120", "Type: snail_organs",
            "Required: 360,000", "Available: 360,000",
        ])
        results = plan_showdown_cards(
            "nest-1", text, bag(instance_id="nest-2"), now=NOW,
        )
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].ready)
        self.assertTrue(any("different nest" in reason for reason in results[0].preflight.blockers))

    def test_fleet_planner_keeps_nest_observations_isolated(self):
        good = "\n".join([
            "Quest: Snail organs", "Points: 120", "Type: snail_organs",
            "Required: 360,000", "Available: 360,000",
        ])
        short = "\n".join([
            "Quest: Snail organs", "Points: 120", "Type: snail_organs",
            "Required: 360,000", "Available: 12,000",
        ])
        plans = plan_showdown_fleet({
            "nest-b": (short, bag(instance_id="nest-b")),
            "nest-a": (good, bag(instance_id="nest-a")),
        }, now=NOW)
        self.assertEqual([plan.instance_id for plan in plans], ["nest-a", "nest-b"])
        self.assertEqual(plans[0].ready_count, 1)
        self.assertEqual(plans[1].blocked_count, 1)
        self.assertFalse(plans[1].cards[0].ready)

    def test_malformed_nest_is_counted_for_manual_review(self):
        plans = plan_showdown_fleet({
            "nest-bad": None,
            "nest-good": ("", bag(instance_id="nest-good")),
        }, now=NOW)
        self.assertEqual(plans[0].instance_id, "nest-bad")
        self.assertIsNotNone(plans[0].error)
        self.assertEqual(plans[0].review_count, 1)
        self.assertEqual(plans[0].ready_count, 0)

    def test_card_adapter_keeps_missing_amount_blocked(self):
        text = "\n".join([
            "Quest: Snail organs", "Points: 120", "Type: snail_organs",
            "Required: 360,000",
        ])
        results = plan_showdown_cards("nest-1", text, bag(), now=NOW)
        self.assertFalse(results[0].ready)
        self.assertEqual(results[0].preflight.decision.status, "blocked")


if __name__ == "__main__":
    unittest.main()
