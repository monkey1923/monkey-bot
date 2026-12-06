import unittest

from app.ant_legion_screens import build_ant_legion_recognizer


class AntLegionScreenProfileTests(unittest.TestCase):
    def setUp(self):
        self.recognizer = build_ant_legion_recognizer()

    def test_bag_categories_from_supplied_screens(self):
        cases = {
            "Bag Resource & Speed Food x1,000 Owned 4,002 Use": "bag.resource_speed",
            "Bag War Army ATK +20% 2-hour Shield": "bag.war",
            "Bag Treasure Diamond Box Premium Advance Choice Box": "bag.treasure",
            "Bag Misc Pickaxe Command EXP x100": "bag.misc",
            "Bag Recently Obtained Lv.42 Supply Box": "bag.recently_obtained",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                match = self.recognizer.classify(text)
                self.assertIsNotNone(match)
                self.assertEqual(match.screen_id, expected)

    def test_general_bag_screen(self):
        match = self.recognizer.classify("Bag Food x1,000 Owned 4,002 Use")
        self.assertEqual(match.screen_id, "bag")

    def test_alliance_screen(self):
        match = self.recognizer.classify(
            "Alliance Leader Members Alliance Territory Alliance Tech Alliance Member"
        )
        self.assertEqual(match.screen_id, "alliance")

    def test_nest_home_screen(self):
        match = self.recognizer.classify("VIP9 Queen Build Research Adventure")
        self.assertEqual(match.screen_id, "nest.home")

    def test_unrecognized_screen_fails_closed(self):
        self.assertIsNone(self.recognizer.classify("Timed Top-Up First Top-up"))


if __name__ == "__main__":
    unittest.main()
