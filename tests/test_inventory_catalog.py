import unittest

from app.inventory_catalog import (
    InventoryAction, choose_resource_items, find_inventory_rule,
    inventory_rules, may_auto_use,
)


class InventoryCatalogTests(unittest.TestCase):
    def test_catalog_covers_screenshot_categories(self):
        categories = {rule.category.value for rule in inventory_rules()}
        self.assertTrue({"resource_speed", "war", "treasure", "misc", "recently_obtained"} <= categories)

    def test_resource_plan_uses_largest_denomination_and_live_counts(self):
        plan = choose_resource_items("food", 171000, {
            "Food x150,000": 1, "Food x10,000": 2, "Food x1,000": 20,
        })
        self.assertEqual(plan, [("Food x150,000", 1), ("Food x10,000", 2), ("Food x1,000", 1)])

    def test_insufficient_inventory_returns_no_partial_spend_plan(self):
        plan = choose_resource_items("food", 111000, {
            "Food x10,000": 10, "Food x1,000": 10,
        })
        self.assertEqual(plan, [])

    def test_exact_resource_deficit_is_fully_covered(self):
        plan = choose_resource_items("food", 11000, {
            "Food x10,000": 1, "Food x1,000": 1,
        })
        self.assertEqual(plan, [("Food x10,000", 1), ("Food x1,000", 1)])

    def test_never_auto_opens_diamond_or_choice_boxes(self):
        for label in ("Diamond Box", "Premium Advance Choice Box", "Optional Army Gene Box",
                      "Advance Choice Box", "Optional Upgrade Box", "Optional Evolving Box"):
            self.assertFalse(may_auto_use(label, task_enabled=True, resource_deficit=999999))

    def test_speedups_and_shields_require_explicit_task(self):
        self.assertFalse(may_auto_use("Building Speed +30%"))
        self.assertTrue(may_auto_use("Building Speed +30%", task_enabled=True))
        self.assertFalse(may_auto_use("8-hour Shield"))
        self.assertTrue(may_auto_use("8-hour Shield", task_enabled=True))
        self.assertFalse(may_auto_use("8-hour Shield", task_enabled="false"))
        self.assertFalse(may_auto_use("Food x1,000", resource_deficit=True))
        self.assertFalse(may_auto_use("Food x1,000", resource_deficit=-1000))

    def test_unknown_items_fail_closed(self):
        self.assertIsNone(find_inventory_rule("Mystery Box"))
        self.assertFalse(may_auto_use("Mystery Box", task_enabled=True))

    def test_bad_inventory_counts_rejected(self):
        with self.assertRaises(ValueError):
            choose_resource_items("food", 1000, {"Food x1,000": -1})


if __name__ == "__main__":
    unittest.main()
