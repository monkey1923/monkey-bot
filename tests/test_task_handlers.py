import unittest

from app.screen_state import ScreenSignature, ScreenStateRecognizer
from app.task_handlers import DailyObservationHandler, build_observation_handlers


class FakeAccessibilityProvider:
    def __init__(self, entries):
        self.entries = entries
        self.read_ids = []

    def read_ui_text(self, external_id):
        self.read_ids.append(external_id)
        return self.entries


class DailyObservationHandlerTests(unittest.TestCase):
    def setUp(self):
        self.recognizer = ScreenStateRecognizer([
            ScreenSignature("daily_rewards", (("daily rewards",), ("claim", "collect")))
        ])
        self.handler = DailyObservationHandler(self.recognizer)

    def test_unknown_screen_pauses_for_review_and_preserves_evidence(self):
        provider = FakeAccessibilityProvider([{"text": "Unexpected popup"}])
        result = self.handler({"id": "task-1"}, provider, "android-1")
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("not recognized", result["reason"])
        self.assertEqual(result["observation"]["state"], "unknown")
        self.assertEqual(provider.read_ids, ["android-1"])

    def test_recognized_screen_still_does_not_claim_daily_work_completed(self):
        provider = FakeAccessibilityProvider([
            {"text": "Daily Rewards"},
            {"text": "Claim"},
            {"text": "Claim", "class": "android.widget.Button"},
        ])
        result = self.handler({"id": "task-1"}, provider, "android-2")
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("no verified daily action workflow", result["reason"])
        self.assertEqual(result["observation"]["state"], "daily_rewards")
        self.assertEqual(
            result["observation"]["matched_phrases"],
            ["daily rewards", "Claim"],
        )

    def test_missing_accessibility_support_fails_closed(self):
        result = self.handler({"id": "task-1"}, object(), "android-3")
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("does not expose", result["reason"])

    def test_invalid_provider_observation_fails_closed(self):
        provider = FakeAccessibilityProvider({"text": "Daily Rewards"})
        result = self.handler({"id": "task-1"}, provider, "android-4")
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("invalid accessibility", result["reason"])

    def test_factory_enables_only_daily_observation(self):
        handlers = build_observation_handlers(self.recognizer)
        self.assertEqual(set(handlers), {"daily"})


if __name__ == "__main__":
    unittest.main()
