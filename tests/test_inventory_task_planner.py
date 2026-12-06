import unittest

from app.inventory_observation import InventoryObservation
from app.inventory_reader import parse_inventory_ocr
from app.inventory_task_planner import TaskRequirements, plan_task_preflight


def observation(text):
    return InventoryObservation(
        instance_id="nest-1", captured_at="2026-12-06T12:00:00+00:00",
        screen_id="bag.resource_speed", snapshot=parse_inventory_ocr(text),
    )


class InventoryTaskPlannerTests(unittest.TestCase):
    def test_ready_when_full_resource_deficit_is_covered(self):
        result = plan_task_preflight(
            observation("Food x150,000 1\nFood x10,000 2\nFood x1,000 1"),
            TaskRequirements("build-queen-room", {"food": 171000}),
        )
        self.assertTrue(result.ready)
        self.assertEqual(result.resource_plan, (
            ("Food x150,000", 1), ("Food x10,000", 2), ("Food x1,000", 1),
        ))

    def test_insufficient_resources_blocks_and_discards_partial_plan(self):
        result = plan_task_preflight(
            observation("Food x10,000 10\nFood x1,000 10"),
            TaskRequirements("research", {"food": 111000}),
        )
        self.assertFalse(result.ready)
        self.assertEqual(result.resource_plan, ())
        self.assertIn("insufficient observed food packs for full deficit", result.blockers)

    def test_any_ocr_or_unknown_item_warning_blocks_preflight(self):
        result = plan_task_preflight(
            observation("Food x1,000 5\nMystery Token x5 2"),
            TaskRequirements("training", {"food": 1000}),
        )
        self.assertFalse(result.ready)
        self.assertEqual(result.resource_plan, ())
        self.assertIn("inventory snapshot has OCR/catalog warnings", result.blockers)

    def test_protected_choice_box_cannot_be_enabled(self):
        result = plan_task_preflight(
            observation("Food x1,000 5\nDiamond Box 2"),
            TaskRequirements("upgrade", {}, ("Diamond Box",)),
        )
        self.assertFalse(result.ready)
        self.assertEqual(result.enabled_items, ())

    def test_speedup_requires_explicitly_listed_enabled_item(self):
        result = plan_task_preflight(
            observation("Building Speed +30% 3"),
            TaskRequirements("build", {}, ("Building Speed +30%",)),
        )
        self.assertTrue(result.ready)
        self.assertEqual(result.enabled_items, ("Building Speed +30%",))

    def test_invalid_task_and_deficit_rejected_or_blocked(self):
        with self.assertRaises(ValueError):
            plan_task_preflight(observation(""), TaskRequirements(" ", {}))
        result = plan_task_preflight(
            observation("Food x1,000 5"),
            TaskRequirements("bad", {"food": True}),
        )
        self.assertFalse(result.ready)
        self.assertEqual(result.resource_plan, ())


if __name__ == "__main__":
    unittest.main()
