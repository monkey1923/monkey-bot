import unittest

from app.showdown_quest_reader import parse_showdown_quest_cards


class ShowdownQuestReaderTests(unittest.TestCase):
    def test_parses_explicitly_labelled_cards(self):
        cards = parse_showdown_quest_cards(
            "Quest: Snail organs\nPoints: 120 pts\nType: snail_organs\n"
            "Required: 360,000\nAvailable: 400,000"
        )
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card.recognition_status, "recognized")
        self.assertEqual(card.quest.points, 120)
        self.assertEqual(card.quest.required_amount, 360_000)
        self.assertEqual(card.quest.observed_amount, 400_000)

    def test_missing_or_unrecognized_fields_require_review(self):
        cards = parse_showdown_quest_cards("Snail organs 120 pts\nMaybe 360,000")
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].recognition_status, "needs_review")
        self.assertTrue(any("points missing" in warning for warning in cards[0].warnings))

    def test_duplicate_fields_require_review(self):
        cards = parse_showdown_quest_cards(
            "Quest: Predator rally\nPoints: 140\nPoints: 176\nType: predator_rallies"
        )
        self.assertEqual(cards[0].recognition_status, "needs_review")
        self.assertTrue(any("duplicate points" in warning for warning in cards[0].warnings))

    def test_multiple_cards_require_blank_line_delimiters(self):
        cards = parse_showdown_quest_cards(
            "Quest: First\nPoints: 120\nType: snail_organs\n\n"
            "Quest: Second\nPoints: 140\nType: predator_rallies"
        )
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0].quest.label, "First")
        self.assertEqual(cards[1].quest.label, "Second")


if __name__ == "__main__":
    unittest.main()
