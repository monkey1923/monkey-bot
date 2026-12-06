import unittest

from app.inventory_reader import parse_inventory_ocr


class InventoryReaderTests(unittest.TestCase):
    def test_parses_visible_known_item_counts(self):
        snapshot = parse_inventory_ocr(
            "Food x1,000 4,002\nFood x10,000 17\n"
            "Building Speed +30% 3"
        )
        self.assertEqual(
            [(item.label, item.count) for item in snapshot.items],
            [("Food x1,000", 4002), ("Food x10,000", 17),
             ("Building Speed +30%", 3)],
        )
        self.assertTrue(all(item.rule is not None for item in snapshot.items))
        self.assertEqual(snapshot.warnings, ())

    def test_unknown_item_is_retained_but_flagged(self):
        snapshot = parse_inventory_ocr("Mystery Token x5 12")
        self.assertEqual(len(snapshot.items), 1)
        self.assertIsNone(snapshot.items[0].rule)
        self.assertTrue(any("Unknown inventory item" in w for w in snapshot.warnings))

    def test_ignores_tabs_and_footer_labels(self):
        snapshot = parse_inventory_ocr(
            "Resource & Speed\nWar\nTreasure\nMisc\nRecently Obtained\nUse"
        )
        self.assertEqual(snapshot.items, ())
        self.assertEqual(snapshot.warnings, ())

    def test_flags_ambiguous_rows_and_duplicate_labels(self):
        snapshot = parse_inventory_ocr(
            "Food x1,000 4,002\nFood x1,000 4,002\nOdd x???"
        )
        self.assertEqual(len(snapshot.items), 1)
        self.assertTrue(any("Duplicate" in w for w in snapshot.warnings))
        self.assertTrue(any("Could not parse" in w for w in snapshot.warnings))

    def test_empty_capture_does_not_invent_inventory(self):
        snapshot = parse_inventory_ocr("")
        self.assertEqual(snapshot.items, ())
        self.assertEqual(snapshot.warnings, ())


if __name__ == "__main__":
    unittest.main()
