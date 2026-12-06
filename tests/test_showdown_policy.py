import unittest

from app.showdown_policy import ShowdownQuest, evaluate_showdown_quest


class ShowdownPolicyTests(unittest.TestCase):
    def quest(self, **kwargs):
        values = dict(quest_id="q1", label="Known quest", points=120, kind="snail_organs",
                      required_amount=360_000, observed_amount=360_000)
        values.update(kwargs)
        return ShowdownQuest(**values)

    def test_confirmed_snail_organ_example_is_eligible(self):
        result = evaluate_showdown_quest(self.quest())
        self.assertEqual(result.status, "eligible")

    def test_unknown_mystery_and_low_point_quests_are_blocked(self):
        self.assertEqual(evaluate_showdown_quest(self.quest(label="?", kind="unknown")).status, "blocked")
        self.assertEqual(evaluate_showdown_quest(self.quest(points=119)).status, "blocked")

    def test_confirmed_box_thresholds(self):
        for points, count in ((120, 20), (176, 80)):
            result = evaluate_showdown_quest(self.quest(
                label="Gear Box quest", points=points, kind="gear_box",
                observed_amount=count,
            ))
            self.assertEqual(result.status, "eligible")
        insufficient = evaluate_showdown_quest(self.quest(
            label="Gene Box quest", points=120, kind="gene_box", observed_amount=19,
        ))
        self.assertEqual(insufficient.status, "blocked")

    def test_protected_and_240_point_box_quests_are_blocked(self):
        for label in ("Evolution Box", "Legacy Box", "Amber Box"):
            self.assertEqual(evaluate_showdown_quest(self.quest(label=label, kind="gene_box")).status, "blocked")
        self.assertEqual(evaluate_showdown_quest(self.quest(
            label="Gear Box quest", points=240, kind="gear_box", observed_amount=100,
        )).status, "blocked")

    def test_diamond_and_predator_examples_need_verified_amounts(self):
        diamond = self.quest(label="Diamond quest", points=132, kind="diamonds",
                             required_amount=25_000, observed_amount=25_000)
        self.assertEqual(evaluate_showdown_quest(diamond).status, "eligible")
        predator = self.quest(label="Predator rally quest", points=140,
                              kind="predator_rallies", required_amount=4, observed_amount=4)
        self.assertEqual(evaluate_showdown_quest(predator).status, "eligible")
        predator_missing = self.quest(label="Predator rally quest", points=140,
                                      kind="predator_rallies", required_amount=4, observed_amount=None)
        self.assertEqual(evaluate_showdown_quest(predator_missing).status, "blocked")

    def test_unconfirmed_quest_types_need_review(self):
        result = evaluate_showdown_quest(self.quest(kind="some_other_task"))
        self.assertEqual(result.status, "needs_review")

    def test_collection_requires_observed_amount_and_keeps_tile_gate_separate(self):
        result = evaluate_showdown_quest(self.quest(kind="collection", required_amount=1, observed_amount=1))
        self.assertEqual(result.status, "eligible")
        self.assertIn("tile safety remains a separate gate", result.reasons[0])


if __name__ == "__main__":
    unittest.main()
