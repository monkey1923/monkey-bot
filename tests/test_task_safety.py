import unittest

from app.screen_state import ScreenRecognition
from app.task_safety import ScreenActionPolicy, ScreenActionRule


class ScreenActionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = ScreenActionPolicy([
            ScreenActionRule("daily_rewards", ("tap_claim", "read_reward_count")),
            ScreenActionRule("home", ("open_daily_rewards",)),
        ])

    def test_allows_only_explicit_action_for_recognized_state(self):
        result = self.policy.authorize(
            ScreenRecognition("daily_rewards", 1.0, ("daily rewards", "claim"), "evidence matched"),
            "tap_claim",
            expected_state="daily_rewards",
        )
        self.assertTrue(result.allowed)

    def test_unknown_or_partial_recognition_fails_closed(self):
        for recognition in (
            ScreenRecognition("unknown", 0.0, (), "no evidence"),
            ScreenRecognition("daily_rewards", 0.5, ("daily rewards",), "partial evidence"),
        ):
            result = self.policy.authorize(
                recognition, "tap_claim", expected_state="daily_rewards"
            )
            self.assertFalse(result.allowed)

    def test_wrong_screen_and_unlisted_action_are_rejected(self):
        recognition = ScreenRecognition(
            "home", 1.0, ("home", "nest"), "evidence matched"
        )
        wrong_state = self.policy.authorize(
            recognition, "open_daily_rewards", expected_state="daily_rewards"
        )
        unlisted = self.policy.authorize(
            recognition, "tap_claim", expected_state="home"
        )
        self.assertFalse(wrong_state.allowed)
        self.assertFalse(unlisted.allowed)

    def test_duplicate_state_rules_are_rejected(self):
        with self.assertRaises(ValueError):
            ScreenActionPolicy([
                ScreenActionRule("home", ("open_daily_rewards",)),
                ScreenActionRule("home", ("tap_unknown",)),
            ])

    def test_empty_rules_and_blank_actions_are_rejected(self):
        with self.assertRaises(ValueError):
            ScreenActionRule("home", ())
        with self.assertRaises(ValueError):
            ScreenActionRule("home", (" ",))


if __name__ == "__main__":
    unittest.main()
