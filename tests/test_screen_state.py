import unittest

from app.screen_state import ScreenSignature, ScreenStateRecognizer, load_screen_signatures


class ScreenStateRecognizerTests(unittest.TestCase):
    def test_requires_all_configured_evidence_groups_by_default(self):
        recognizer = ScreenStateRecognizer([
            ScreenSignature(
                "daily_rewards",
                (("daily rewards", "daily gift"), ("claim", "collect")),
            )
        ])
        self.assertEqual(recognizer.recognize("Daily Rewards - Claim").state, "daily_rewards")
        self.assertEqual(recognizer.recognize("Daily Rewards").state, "unknown")

    def test_forbidden_evidence_blocks_a_match(self):
        recognizer = ScreenStateRecognizer([
            ScreenSignature(
                "home",
                (("home",), ("nest",)),
                forbidden_phrases=("maintenance",),
            )
        ])
        self.assertEqual(recognizer.recognize("Home Nest").state, "home")
        self.assertEqual(recognizer.recognize("Home Nest Maintenance").state, "unknown")

    def test_ambiguous_matches_return_unknown(self):
        recognizer = ScreenStateRecognizer([
            ScreenSignature("state_a", (("home",),)),
            ScreenSignature("state_b", (("home",),)),
        ])
        result = recognizer.recognize("Home")
        self.assertEqual(result.state, "unknown")
        self.assertIn("ambiguous", result.reason)

    def test_empty_or_unrecognized_text_returns_unknown(self):
        recognizer = ScreenStateRecognizer()
        self.assertEqual(recognizer.recognize("").state, "unknown")
        self.assertEqual(recognizer.recognize("random pixels").state, "unknown")

    def test_normalizes_case_and_punctuation(self):
        recognizer = ScreenStateRecognizer([
            ScreenSignature("login", (("sign in",), ("google play",)))
        ])
        self.assertEqual(recognizer.recognize("SIGN-IN | Google Play").state, "login")

    def test_loads_operator_supplied_json_signatures(self):
        signatures = load_screen_signatures(
            '[{"state":"daily_rewards","required_groups":[["daily rewards"],["claim","collect"]],"forbidden_phrases":["maintenance"]}]'
        )
        result = ScreenStateRecognizer(signatures).recognize("Daily Rewards Claim")
        self.assertEqual(result.state, "daily_rewards")
        self.assertEqual(result.confidence, 1.0)

    def test_empty_signature_configuration_stays_fail_closed(self):
        self.assertEqual(load_screen_signatures(None), ())
        self.assertEqual(load_screen_signatures(""), ())
        self.assertEqual(ScreenStateRecognizer(load_screen_signatures("[]")).recognize("Home").state,
                         "unknown")

    def test_rejects_invalid_or_oversized_signature_configuration(self):
        for raw in ("not-json", "{}", '[{"state":"home"}]',
                    '[{"state":"home","required_groups":[["home"]],"forbidden_phrases":[4]}]'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                load_screen_signatures(raw)
        with self.assertRaises(ValueError):
            load_screen_signatures(" " * 20001)

    def test_rejects_invalid_threshold_and_duplicate_states(self):
        with self.assertRaises(ValueError):
            ScreenStateRecognizer(minimum_confidence=0)
        signature = ScreenSignature("home", (("home",),))
        with self.assertRaises(ValueError):
            ScreenStateRecognizer([signature, signature])


if __name__ == "__main__":
    unittest.main()
