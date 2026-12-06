import unittest

from app.ant_legion_profile import build_ant_legion_recognizer


class AntLegionProfileTests(unittest.TestCase):
    def setUp(self):
        self.recognizer = build_ant_legion_recognizer()

    def test_classifies_nest_home_across_map_pan_positions(self):
        # The supplied captures show different map scroll positions, while
        # the fixed bottom navigation and left-side controls remain visible.
        text = "Build Research Mantis Cave Quests Bag Mail Alliance More Queen"
        result = self.recognizer.classify(text)
        self.assertIsNotNone(result)
        self.assertEqual(result.screen_id, "ant_legion_nest_home")

    def test_classifies_alliance_overview(self):
        text = ("Alliance Alliance Territory Alliance War Alliance Tech "
                "Alliance Treasury Rank Alliance Event Alliance Member "
                "Applications Member Log Alliance Shop Alliance Mail Alliance Help")
        result = self.recognizer.classify(text)
        self.assertIsNotNone(result)
        self.assertEqual(result.screen_id, "ant_legion_alliance_overview")

    def test_does_not_confuse_home_and_alliance_or_guess_unknown(self):
        self.assertIsNone(self.recognizer.classify("Alliance Shop Alliance Help"))
        self.assertIsNone(self.recognizer.classify("Research Lab Nursery Food Depot"))
        self.assertIsNone(self.recognizer.classify(""))

    def test_requires_all_fixed_navigation_anchors_for_home(self):
        self.assertIsNone(self.recognizer.classify("Quests Bag Alliance More Build"))
