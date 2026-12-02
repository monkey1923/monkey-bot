import struct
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


class ScreenshotAccessibilityProvider(FakeAccessibilityProvider):
    def screenshot(self, external_id):
        return (b"\\x89PNG\\r\\n\\x1a\\n" +
                b"\\x00\\x00\\x00\\rIHDR" +
                struct.pack(">II", 1080, 1920))

    def display_metrics(self, external_id):
        return {"width": 1080, "height": 1920}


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
            ["daily rewards", "claim"],
        )

    def test_observation_includes_screenshot_fingerprint_when_provider_supports_it(self):
        provider = ScreenshotAccessibilityProvider([
            {"text": "Daily Rewards"}, {"text": "Claim"},
        ])
        result = self.handler({"id": "task-1"}, provider, "android-6")
        screenshot = result["observation"]["screenshot"]
        self.assertEqual(screenshot["status"], "captured")
        self.assertEqual(screenshot["width"], 1080)
        self.assertEqual(screenshot["height"], 1920)
        self.assertEqual(len(screenshot["sha256"]), 64)
        self.assertNotIn("image", screenshot)

    def test_screenshot_dimension_mismatch_is_recorded_as_capture_failure(self):
        provider = ScreenshotAccessibilityProvider([
            {"text": "Daily Rewards"}, {"text": "Claim"},
        ])
        provider.display_metrics = lambda _external_id: {"width": 720, "height": 1280}
        result = self.handler({"id": "task-1"}, provider, "android-7")
        self.assertEqual(result["observation"]["screenshot"], {"status": "capture_failed"})

    def test_missing_accessibility_support_fails_closed(self):
        result = self.handler({"id": "task-1"}, object(), "android-3")
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("does not expose", result["reason"])

    def test_invalid_provider_observation_fails_closed(self):
        provider = FakeAccessibilityProvider({"text": "Daily Rewards"})
        result = self.handler({"id": "task-1"}, provider, "android-4")
        self.assertEqual(result["status"], "needs_review")
        self.assertIn("invalid accessibility", result["reason"])

    def test_observation_input_is_bounded(self):
        provider = FakeAccessibilityProvider(
            [{"text": "x" * 900} for _ in range(700)]
        )
        result = self.handler({"id": "task-1"}, provider, "android-5")
        labels = result["observation"]["text_labels"]
        self.assertEqual(len(labels), 80)
        self.assertEqual(len(labels[0]), 500)

    def test_factory_enables_only_daily_observation(self):
        handlers = build_observation_handlers(self.recognizer)
        self.assertEqual(set(handlers), {"daily"})


if __name__ == "__main__":
    unittest.main()
