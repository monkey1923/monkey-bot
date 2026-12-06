import unittest
from unittest.mock import patch, MagicMock

from app.screen_observer import (
    AndroidScreenObserver, RuleScreenRecognizer, ScreenRule, TesseractOCR,
)


class FakeSession:
    def __init__(self):
        self.capture_calls = []
    def capture(self, instance_id):
        self.capture_calls.append(instance_id)
        return MagicMock(instance_id=instance_id, captured_at="2026-12-06T12:00:00+00:00",
                         width=1080, height=2400, png=b"\x89PNG\r\n\x1a\nimage")


class FakeOCR:
    def __init__(self, text):
        self.text = text
    def recognize(self, png):
        return self.text


class RuleScreenRecognizerTests(unittest.TestCase):
    def test_requires_all_terms_and_one_alternative_anchor(self):
        recognizer = RuleScreenRecognizer([
            ScreenRule("home", all_terms=("world",), any_terms=("mail", "bag")),
        ])
        match = recognizer.classify("WORLD\nMAIL")
        self.assertEqual(match.screen_id, "home")
        self.assertEqual(match.confidence, 1.0)
        self.assertEqual(match.matched_terms, ("world", "mail"))
        self.assertIsNone(recognizer.classify("WORLD settings"))

    def test_exclusion_term_blocks_false_positive(self):
        recognizer = RuleScreenRecognizer([
            ScreenRule("quest", all_terms=("quests",), none_terms=("maintenance",)),
        ])
        self.assertIsNone(recognizer.classify("Quests Maintenance"))

    def test_word_boundaries_avoid_substring_false_matches(self):
        recognizer = RuleScreenRecognizer([ScreenRule("mail", all_terms=("mail",))])
        self.assertIsNone(recognizer.classify("email"))
        self.assertEqual(recognizer.classify("MAIL").screen_id, "mail")

    def test_priority_and_unknown_screens(self):
        recognizer = RuleScreenRecognizer([
            ScreenRule("generic", all_terms=("world",), priority=1),
            ScreenRule("specific", all_terms=("world", "mail"), priority=5),
        ])
        self.assertEqual(recognizer.classify("world mail").screen_id, "specific")
        self.assertIsNone(recognizer.classify("unrecognized text"))

    def test_rejects_ambiguous_rules_and_invalid_confidence(self):
        with self.assertRaises(ValueError):
            RuleScreenRecognizer([ScreenRule("same", all_terms=("a",)),
                                  ScreenRule("same", all_terms=("b",))])
        with self.assertRaises(ValueError):
            ScreenRule("empty")
        with self.assertRaises(ValueError):
            RuleScreenRecognizer([], minimum_confidence=0)


class AndroidScreenObserverTests(unittest.TestCase):
    def test_observes_owned_guest_and_returns_screen_match(self):
        session = FakeSession()
        recognizer = RuleScreenRecognizer([
            ScreenRule("home", all_terms=("world",), any_terms=("mail", "bag"))
        ])
        observer = AndroidScreenObserver(session, FakeOCR("World Mail"), recognizer)
        result = observer.observe("nest-1")
        self.assertEqual(session.capture_calls, ["nest-1"])
        self.assertEqual((result.width, result.height), (1080, 2400))
        self.assertEqual(result.match.screen_id, "home")
        self.assertEqual(result.text, "World Mail")

    def test_unknown_screen_is_not_guessed(self):
        observer = AndroidScreenObserver(
            FakeSession(), FakeOCR("unfamiliar screen"),
            RuleScreenRecognizer([ScreenRule("home", all_terms=("world",))]),
        )
        self.assertIsNone(observer.observe("nest-1").match)


class TesseractOCRTests(unittest.TestCase):
    def test_requires_binary_and_png(self):
        with self.assertRaisesRegex(RuntimeError, "not installed"):
            TesseractOCR(executable="").recognize(b"bad")
        ocr = TesseractOCR(executable="/usr/bin/tesseract")
        with self.assertRaisesRegex(ValueError, "PNG"):
            ocr.recognize(b"bad")

    def test_invokes_tesseract_with_png_on_stdin(self):
        ocr = TesseractOCR(executable="/usr/bin/tesseract")
        with patch("app.screen_observer.subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout=b"World", stderr=b"")
            text = ocr.recognize(b"\x89PNG\r\n\x1a\nimage")
        self.assertEqual(text, "World")
        self.assertEqual(run.call_args.args[0],
                         ["/usr/bin/tesseract", "stdin", "stdout", "--psm", "6"])
        self.assertEqual(run.call_args.kwargs["input"], b"\x89PNG\r\n\x1a\nimage")

    def test_timeout_is_reported(self):
        ocr = TesseractOCR(executable="/usr/bin/tesseract")
        with patch("app.screen_observer.subprocess.run", side_effect=__import__(
                "subprocess").TimeoutExpired("tesseract", 8)):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                ocr.recognize(b"\x89PNG\r\n\x1a\nimage")


if __name__ == "__main__":
    unittest.main()
